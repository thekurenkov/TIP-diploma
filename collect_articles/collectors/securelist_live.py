from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Iterable, Optional, Set

from DrissionPage import ChromiumOptions, ChromiumPage

from .base import Collector
from ..schemas import ArticlePayload
from ..utils.html_parse import (
    extract_canonical,
    extract_date,
    extract_main_text,
    extract_title,
    parse_html,
)

logger = logging.getLogger(__name__)


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class SecurelistLiveCollector(Collector):
    """
    Коллектор Securelist (Kaspersky) через DrissionPage.

    Листинг:  https://securelist.ru/all
    Пагинация: https://securelist.ru/all/page/2/, /page/3/, ...

    Берём статьи ТОЛЬКО из блока "Архив" (основная лента) —
    контейнер div.js-post-items-wrapper, внутри article.c-card.

    На листинге нет дат, поэтому:
      - на каждой странице собираем ссылки из Архива,
      - сразу по очереди открываем каждую статью,
      - извлекаем дату и проверяем окно [since, until],
      - как только встречаем статью старше since — полностью останавливаемся
        и больше по страницам не ходим.
    """

    name = "securelist_live"

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float = 15.0,
        max_pages: int = 100,
    ):
        self.base_url = base_url or "https://securelist.ru/all"
        self.timeout = timeout
        self.max_pages = max_pages

    # ---------- браузер ----------

    def _build_page(self) -> ChromiumPage:
        co = ChromiumOptions()
        co.headless(True)  # скрытый режим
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

    def _page_url(self, page_num: int) -> str:
        if page_num == 1:
            return self.base_url
        return self.base_url.rstrip("/") + f"/page/{page_num}/"

    # ---------- извлечение даты из статьи ----------

    def _extract_published_at(self, soup) -> Optional[datetime]:
        """
        Пытаемся вытащить дату публикации:
        - сначала из <time datetime="...">
        - если не получилось — через extract_date()
        """
        dt: Optional[datetime] = None

        time_el = soup.find("time")
        if time_el and time_el.has_attr("datetime"):
            raw = (time_el["datetime"] or "").strip()
            if raw:
                try:
                    # Пример: 2025-11-21T13:00:54+03:00 или с 'Z'
                    raw = raw.replace("Z", "+00:00")
                    dt = datetime.fromisoformat(raw)
                except Exception:
                    dt = None

        if not dt:
            dt = extract_date(soup)

        return dt

    # ---------- основной метод ----------

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _utc(since)
        until = _utc(until) if until else None

        page = self._build_page()
        seen: Set[str] = set()
        stop_by_age = False

        try:
            for page_num in range(1, self.max_pages + 1):
                if stop_by_age:
                    break

                list_url = self._page_url(page_num)
                logger.info("Переход на страницу листинга %s: %s", page_num, list_url)

                try:
                    page.get(list_url, timeout=self.timeout)
                except Exception:
                    page.stop_loading()
                time.sleep(2)

                # Контейнер Архива
                wrapper = page.ele('css:div.js-post-items-wrapper')
                if not wrapper:
                    logger.info(
                        "На странице %s не найден контейнер js-post-items-wrapper, остановка листинга.",
                        page_num,
                    )
                    break

                cards = wrapper.eles('css:article.c-card')
                if not cards:
                    logger.info(
                        "На странице %s нет карточек статей в архиве, остановка листинга.",
                        page_num,
                    )
                    break

                # Собираем ссылки этой страницы (чтобы не потерять порядок),
                # но даты будем смотреть уже внутри цикла обхода статей.
                page_links = []
                for card in cards:
                    a_ele = card.ele('css:h3.c-card__title a') or card.ele('tag:a')
                    if not a_ele:
                        continue

                    href = a_ele.attr("href") or ""
                    if not href:
                        continue

                    if not href.startswith("http"):
                        href = "https://securelist.ru" + href

                    if href in seen:
                        continue

                    seen.add(href)
                    page_links.append(href)

                logger.info(
                    "Страница %s: найдено статей в архиве %s",
                    page_num,
                    len(page_links),
                )

                if not page_links:
                    # На странице нет новых ссылок — можно завершать.
                    break

                # Теперь ОБРАБАТЫВАЕМ статьи ЭТОЙ страницы по очереди
                for url in page_links:
                    if stop_by_age:
                        break

                    try:
                        logger.info("Обработка статьи: %s", url)

                        try:
                            page.get(url, timeout=self.timeout)
                        except Exception:
                            page.stop_loading()
                        time.sleep(1.0)

                        html = page.html
                        soup = parse_html(html)

                        published_at = self._extract_published_at(soup) or since
                        published_at = _utc(published_at)

                        # если статья старше окна — ставим флаг и полностью выходим
                        if published_at < since:
                            logger.info(
                                "Статья старше окна: %s (%s). "
                                "Останавливаем дальнейшую пагинацию.",
                                url,
                                published_at.date(),
                            )
                            stop_by_age = True
                            break

                        if until and published_at > until:
                            logger.info(
                                "Статья новее верхней границы окна: %s (%s)",
                                url,
                                published_at.date(),
                            )
                            continue

                        title = extract_title(soup)
                        content = extract_main_text(
                            soup,
                            preferred_keywords=[
                                "entry-content",
                                "post",
                                "content",
                                "article",
                            ],
                        )

                        # Фолбек, если текста мало
                        if not content or len(content) < 300:
                            paragraphs = [
                                p.get_text(" ", strip=True)
                                for p in soup.find_all("p")
                            ]
                            joined = "\n".join(paragraphs).strip()
                            if len(joined) > len(content or ""):
                                content = joined

                        if not content or len(content) < 300:
                            logger.info(
                                "Пустой/короткий текст, пропуск: %s", url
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

                        logger.info("Готово: %s", title or url)
                    except Exception:
                        logger.exception("Ошибка при обработке %s", url)
                        continue
        finally:
            try:
                page.quit()
            except Exception:
                logger.debug("Не удалось закрыть браузер", exc_info=True)
