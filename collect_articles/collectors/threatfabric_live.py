from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Iterable, Optional, Set, Tuple, List

from DrissionPage import ChromiumOptions, ChromiumPage

from .base import Collector
from ..schemas import ArticlePayload
from ..utils.html_parse import (
    extract_canonical,
    extract_date,
    extract_main_text,
    extract_title,
    parse_html,
    _parse_en_date_text,
)

logger = logging.getLogger(__name__)


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class ThreatFabricLiveCollector(Collector):
    """
    Коллектор ThreatFabric через DrissionPage.

    Листинг: https://www.threatfabric.com/blogs
    Пагинация: /blogs/page/2, /blogs/page/3, ...

    В листинге берём только карточки с тегом Research,
    сначала фильтруем по дате (по дате в карточке),
    затем заходим в сами статьи и ещё раз проверяем дату и вытаскиваем контент.
    """

    name = "threatfabric_live"

    def __init__(
        self,
        listing_url: str | None = None,
        timeout: float = 15.0,
        max_pages: int = 100,
    ):
        self.listing_url = listing_url or "https://www.threatfabric.com/blogs"
        self.timeout = timeout
        self.max_pages = max_pages

    # ---------- браузер ----------

    def _build_page(self) -> ChromiumPage:
        co = ChromiumOptions()
        co.headless(True)          # <<< ВАЖНО: headless, чтобы окно не открывалось
        co.auto_port()
        co.set_argument("--no-sandbox")
        co.set_argument("--disable-gpu")
        co.set_user_agent(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )

        page = ChromiumPage(addr_or_opts=co)
        page.set.load_mode.eager()
        page.set.timeouts(base=self.timeout)
        return page

    # ---------- вспомогательные ----------

    def _build_page_url(self, page_num: int) -> str:
        if page_num == 1:
            return self.listing_url
        return self.listing_url.rstrip("/") + f"/page/{page_num}"

    def _extract_links_from_html(
        self,
        html: str,
        since: datetime,
        until: Optional[datetime],
    ) -> Tuple[List[Tuple[str, Optional[datetime]]], Optional[datetime]]:
        """
        Возвращает:
          - список (url, dt_utc) только для статей с тегом Research и попадающих в диапазон дат,
          - минимальную дату (oldest) среди всех карточек на странице (по листингу).
        """
        soup = parse_html(html)
        links: list[Tuple[str, Optional[datetime]]] = []
        seen: Set[str] = set()
        page_oldest: Optional[datetime] = None

        for card in soup.select("div.blog-item"):
            # 1) дата карточки (обычно что-то вроде "30 Sep 2025")
            date_span = card.find(
                "span",
                string=lambda x: x and any(ch.isdigit() for ch in x),
            )
            card_dt_utc: Optional[datetime] = None
            if date_span:
                try:
                    raw = date_span.get_text(strip=True)
                    parsed = _parse_en_date_text(raw)
                    if parsed:
                        card_dt_utc = _utc(parsed)
                        if page_oldest is None or card_dt_utc < page_oldest:
                            page_oldest = card_dt_utc
                except Exception:
                    card_dt_utc = None

            # 2) фильтр по тегу Research (в тексте карточки)
            text_lower = card.get_text(" ", strip=True).lower()
            if "research" not in text_lower:
                continue

            # 3) ссылка
            a = card.find("a", href=True)
            if not a:
                continue
            href = a["href"]

            if href.startswith("/"):
                href = "https://www.threatfabric.com" + href
            elif href.startswith("blogs/"):
                href = "https://www.threatfabric.com/" + href.lstrip("/")

            # 4) фильтрация по окну дат по дате из листинга
            if card_dt_utc:
                if card_dt_utc < since:
                    continue
                if until and card_dt_utc > until:
                    continue

            if href not in seen:
                seen.add(href)
                links.append((href, card_dt_utc))

        return links, page_oldest

    # ---------- основной метод ----------

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _utc(since)
        until = _utc(until) if until else None

        page = self._build_page()

        try:
            all_links: list[Tuple[str, Optional[datetime]]] = []

            # 1) обходим листинг и собираем только Research-карточки по датам
            for page_num in range(1, self.max_pages + 1):
                page_url = self._build_page_url(page_num)
                logger.info(
                    "ThreatFabric: переход на страницу листинга %s: %s",
                    page_num,
                    page_url,
                )

                try:
                    page.get(page_url, timeout=self.timeout)
                except Exception:
                    logger.exception("Не удалось загрузить страницу %s", page_url)
                    page.stop_loading()

                time.sleep(2.0)
                html = page.html

                if "blog-item" not in html:
                    logger.info(
                        "ThreatFabric: на странице %s нет блоговых карточек, останавливаемся.",
                        page_num,
                    )
                    break

                page_links, page_oldest = self._extract_links_from_html(
                    html,
                    since,
                    until,
                )

                logger.info(
                    "ThreatFabric: страница %s: отобрано research статей в окне %s",
                    page_num,
                    len(page_links),
                )

                all_links.extend(page_links)

                # если самая старая дата на странице уже меньше since – дальше будут только старее
                if page_oldest and page_oldest < since:
                    logger.info(
                        "ThreatFabric: oldest=%s на странице %s < since=%s, "
                        "останавливаем пагинацию.",
                        page_oldest.date(),
                        page_num,
                        since.date(),
                    )
                    break

                time.sleep(0.3)

            logger.info(
                "ThreatFabric: всего отобрано ссылок Research с листинга: %s",
                len(all_links),
            )

            # 2) по отобранным ссылкам заходим в статьи и парсим контент
            total = len(all_links)
            for idx, (url, dt_from_list) in enumerate(all_links, start=1):
                try:
                    logger.info("[%s/%s] Обработка статьи: %s", idx, total, url)
                    try:
                        page.get(url, timeout=self.timeout)
                    except Exception:
                        page.stop_loading()
                    time.sleep(1.0)

                    html = page.html
                    soup = parse_html(html)

                    published_at = extract_date(soup) or dt_from_list
                    if not published_at:
                        logger.info(
                            "[%s/%s] Нет даты публикации, пропуск: %s",
                            idx,
                            total,
                            url,
                        )
                        continue

                    published_at = _utc(published_at)
                    if published_at < since or (until and published_at > until):
                        logger.info(
                            "[%s/%s] Статья вне окна по дате (%s), пропуск: %s",
                            idx,
                            total,
                            published_at.date(),
                            url,
                        )
                        continue

                    title = extract_title(soup)
                    content = extract_main_text(
                        soup,
                        preferred_keywords=["article", "post", "content", "text"],
                    )

                    if not content or len(content) < 400:
                        paragraphs = [
                            p.get_text(" ", strip=True) for p in soup.find_all("p")
                        ]
                        merged = "\n".join(paragraphs).strip()
                        if len(merged) > len(content or ""):
                            content = merged

                    if not content or len(content) < 300:
                        logger.info(
                            "[%s/%s] Слишком мало текста, пропуск: %s",
                            idx,
                            total,
                            url,
                        )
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
                    logger.info(
                        "[%s/%s] Сохранена статья: %s",
                        idx,
                        total,
                        title or url,
                    )

                    time.sleep(0.3)
                except Exception:
                    logger.exception("Ошибка при обработке статьи %s", url)
                    continue
        finally:
            try:
                page.quit()
            except Exception:
                logger.debug("Не удалось корректно закрыть ChromiumPage", exc_info=True)
