from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Iterable, Optional, Set

from DrissionPage import ChromiumOptions, ChromiumPage

from .base import Collector
from ..schemas import ArticlePayload
from ..utils.html_parse import extract_canonical, extract_date, extract_main_text, extract_title, parse_html

logger = logging.getLogger(__name__)


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)

class PTSecurityLiveCollector(Collector):
    """
    Коллектор PT ESC Threat Intelligence (DrissionPage, пагинация ?page=N).

    Логика:
    - ходим по страницам листинга (?page=2, ?page=3, ...)
    - в каждом листинге:
        * берём только статьи из основной ленты (article.ArticleList_list-item__gvqH4)
        * читаем дату из <time> внутри статьи
        * фильтруем по since / until уже на уровне листинга
        * вычисляем минимальную дату на странице; если она < since — дальше по страницам не идём
    - затем по отфильтрованным ссылкам загружаем сами статьи и добираем полный текст.
    """

    name = "ptsecurity_live"

    def __init__(
        self,
        listing_url: str | None = None,
        timeout: float = 15.0,
        max_pages: int = 100,
    ):

        self.listing_url = listing_url or "https://www.ptsecurity.com/research/pt-esc-threat-intelligence/"
        self.timeout = timeout
        self.max_pages = max_pages

        co = ChromiumOptions()
        co.headless(True)  # <-- скрытый браузер
        co.auto_port()
        co.set_argument("--no-sandbox")
        co.set_argument("--disable-gpu")
        co.set_user_agent(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )

        self.page = ChromiumPage(addr_or_opts=co)
        # Немного ограничим таймаут загрузки страницы
        try:
            self.page.set.timeouts(page_load=timeout)
        except Exception:

            pass

    # ---------- Вспомогательные методы ----------

    @staticmethod
    def _parse_listing_date(text: str) -> Optional[datetime]:
        """Парсинг даты из листинга вида '27 ноября 2025'."""
        if not text:
            return None

        s = text.strip().lower().replace("\xa0", " ")

        m = re.search(r"(\d{1,2})\s+([а-яё]+)\s+(\d{4})", s)
        if not m:
            return None

        day = int(m.group(1))
        month_name = m.group(2)
        year = int(m.group(3))

        months = {
            "января": 1,
            "февраля": 2,
            "марта": 3,
            "апреля": 4,
            "мая": 5,
            "июня": 6,
            "июля": 7,
            "августа": 8,
            "сентября": 9,
            "октября": 10,
            "ноября": 11,
            "декабря": 12,
        }

        month = months.get(month_name)
        if not month:
            return None

        # сразу в UTC, время по умолчанию 00:00
        return datetime(year, month, day, tzinfo=timezone.utc)

    def _build_page_url(self, page_num: int) -> str:
        base = self.listing_url.rstrip("/")
        if page_num <= 1:
            return base
        # по твоему примеру: ?page=2 и т.д.
        return f"{base}?page={page_num}"

    def _collect_links_from_listing(
        self,
        since: datetime,
        until: Optional[datetime],
    ) -> list[str]:
        """
        Обходит страницы листинга, собирает ссылки на статьи,
        отфильтрованные по окну [since, until], и останавливается,
        когда на странице встречаются статьи старше since.
        """
        collected: list[str] = []
        seen: Set[str] = set()
        stop = False

        base_for_relative = self.listing_url.rstrip("/")

        for page_num in range(1, self.max_pages + 1):
            if stop:
                break

            url = self._build_page_url(page_num)
            logger.info("PT ESC listing — страница %s: %s", page_num, url)

            try:
                self.page.get(url)
            except Exception:
                logger.exception("Не удалось загрузить страницу листинга %s", url)
                break

            # Основная лента статей — <article class="ArticleList_list-item__gvqH4 ...">
            # (см. HTML листинга) :contentReference[oaicite:0]{index=0}
            articles = self.page.eles("css:article.ArticleList_list-item__gvqH4")
            if not articles:
                logger.info("PT ESC listing: статей не найдено на странице %s", page_num)
                break

            page_oldest: Optional[datetime] = None
            page_selected = 0

            for art in articles:
                # Дата из <time>
                pub_dt: Optional[datetime] = None
                try:
                    time_el = art.ele("css:time")
                    if time_el:
                        dt_str = (time_el.text or "").strip()
                        parsed = self._parse_listing_date(dt_str)
                        if parsed:
                            pub_dt = _utc(parsed)

                    # обновляем минимальную дату на странице
                    if pub_dt:
                        if page_oldest is None or pub_dt < page_oldest:
                            page_oldest = pub_dt
                except Exception:
                    pub_dt = None

                # Фильтрация по окну дат
                if pub_dt and pub_dt < since:
                    # Слишком старая статья, её не берём
                    continue
                if until and pub_dt and pub_dt > until:
                    # Слишком новая (выше until) — тоже пропускаем
                    continue

                # Ссылка на статью
                link_el = art.ele("css:a[href]")
                if not link_el:
                    continue
                href = (link_el.attr("href") or "").strip()
                if not href:
                    continue

                if href.startswith("http"):
                    full = href
                elif href.startswith("/"):
                    full = "https://www.ptsecurity.com" + href
                else:
                    full = base_for_relative + "/" + href.lstrip("/")

                if full in seen:
                    continue

                seen.add(full)
                collected.append(full)
                page_selected += 1

            logger.info(
                "PT ESC listing, страница %s: отобрано статей в окне %s",
                page_num,
                page_selected,
            )

            # Если на этой странице уже встречаются статьи старше since,
            # то дальше (page_num+1, page_num+2, ...) будут только ещё старше
            if page_oldest and page_oldest < since:
                stop = True
                break

            time.sleep(0.5)

        logger.info("PT ESC: итогово собрано ссылок из листинга: %s", len(collected))
        return collected

    # ---------- Основной метод ----------

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _utc(since)
        until = _utc(until) if until else None

        # 1) сначала собираем ссылки из листинга по датам
        links = self._collect_links_from_listing(since, until)

        # 2) потом уже идём по самим статьям
        for idx, url in enumerate(links, start=1):
            try:
                self.page.get(url)
                html = self.page.html
                soup = parse_html(html)

                published_at = extract_date(soup) or since
                published_at = _utc(published_at)

                if published_at < since or (until and published_at > until):
                    continue

                title = extract_title(soup)
                content = extract_main_text(
                    soup,
                    preferred_keywords=["article", "content", "entry"],
                )
                if len(content) < 400:
                    paragraphs = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
                    joined = "\n".join(paragraphs).strip()
                    if len(joined) > len(content):
                        content = joined

                if not content or len(content) < 300:
                    logger.info("Пустой/короткий текст, пропуск: %s", url)
                    continue

                canonical = extract_canonical(soup) or url

                yield ArticlePayload(
                    external_id=canonical,
                    title=title,
                    content=content,
                    published_at=published_at,
                    url=canonical,
                    raw={"url": url},
                )
                logger.info("[%s/%s] Готово: %s", idx, len(links), title or url)
                time.sleep(0.2)
            except Exception:
                logger.exception("Ошибка при обработке %s", url)
                continue
