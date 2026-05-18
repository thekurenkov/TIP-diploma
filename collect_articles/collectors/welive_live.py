from __future__ import annotations

import logging
import time
from datetime import datetime, timezone, timedelta
from typing import Iterable, Optional, Set, Tuple

from DrissionPage import ChromiumOptions, ChromiumPage

from .base import Collector
from ..schemas import ArticlePayload
from ..utils.html_parse import (
    extract_canonical,
    extract_date,
    extract_main_text,
    extract_title,
    _parse_en_date_text,
    parse_html,
)

logger = logging.getLogger(__name__)


def _utc(dt: datetime) -> datetime:
    """Приводим datetime к UTC (если без tzinfo – просто навешиваем UTC)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class WeLiveSecurityLiveCollector(Collector):
    """Коллектор ESET WeLiveSecurity Research через DrissionPage."""

    name = "welivesecurity_live"

    def __init__(self, listing_base: str | None = None, max_pages: int = 100, timeout: float = 20.0):
        # Канонический листинг: /en/eset-research/
        self.listing_base = listing_base or "https://www.welivesecurity.com/en/eset-research/"
        self.max_pages = max_pages
        self.timeout = timeout

    def _build_page(self) -> ChromiumPage:
        co = ChromiumOptions()
        co.headless(True)
        co.auto_port()
        co.set_argument("--no-sandbox")
        co.set_argument("--disable-gpu")
        co.set_user_agent(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )

        page = ChromiumPage(addr_or_opts=co)
        # Eager режим – не ждём все ресурсы
        page.set.load_mode.eager()
        page.set.timeouts(base=self.timeout)
        return page

    def _extract_links_with_dates(self, page: ChromiumPage) -> list[Tuple[str, Optional[datetime]]]:
        """
        Парсим карточки статей из листинга.

        Берём:
        - ссылку из <div class="article-card"> -> <a>
        - дату из <div class="article-title-info"> (через _parse_en_date_text)
        """
        links: list[Tuple[str, Optional[datetime]]] = []
        seen: Set[str] = set()

        # Ждём появления карточек, но не падаем, если не дождались
        try:
            page.wait.eles_loaded('css:div.article-card', timeout=5)
        except Exception:
            pass

        cards = page.eles('css:div.article-card')

        for card in cards:
            # Ссылка лежит прямо внутри article-card
            a_ele = card.ele('tag:a')
            if not a_ele:
                continue

            href = a_ele.attr("href") or ""
            if not href:
                continue

            # Делаем абсолютный URL
            if not href.startswith("http"):
                href = "https://www.welivesecurity.com" + href

            # Локальный дедуп на странице (глобальный будет дальше)
            if href in seen:
                continue
            seen.add(href)

            # Дата: <div class="article-title-info">...</div>
            meta = card.ele('css:div.article-title-info')
            card_text = (meta.text if meta else "") or card.text or ""

            dt = _parse_en_date_text(card_text)
            date_dt = dt.replace(tzinfo=timezone.utc) if dt else None

            links.append((href, date_dt))

        return links

    def fetch(self, since: datetime | None, until: datetime | None = None) -> Iterable[ArticlePayload]:
        """
        Идём по страницам листинга, собираем ссылки в окне [since, until],
        при этом никогда не уходим старше 3 лет (cutoff_3y).
        """
        now_utc = datetime.now(timezone.utc)
        cutoff_3y = now_utc - timedelta(days=365 * 3)

        # Если since не передали – берем 3 года назад.
        # Если передали более старую дату – подрезаем до 3 лет назад.
        if since is None:
            since = cutoff_3y
        else:
            since = _utc(since)
            if since < cutoff_3y:
                since = cutoff_3y

        until = _utc(until) if until else None

        page = self._build_page()

        try:
            stop_pagination = False
            all_links: list[Tuple[str, Optional[datetime]]] = []
            seen_global: Set[str] = set()

            for page_num in range(1, self.max_pages + 1):
                url = self.listing_base if page_num == 1 else f"{self.listing_base}?page={page_num}"
                logger.info("Переход на страницу листинга %s: %s", page_num, url)

                # Защита от зависания при загрузке листинга
                try:
                    page.get(url, timeout=10)
                except Exception:
                    logger.warning("Таймаут/ошибка загрузки листинга %s, принудительная остановка загрузки", url)
                page.stop_loading()
                time.sleep(2)

                page_links = self._extract_links_with_dates(page)
                logger.info("Страница %s: найдено ссылок %s", page_num, len(page_links))

                if not page_links:
                    # либо поменялась верстка, либо нас забанили – выходим
                    break

                oldest: Optional[datetime] = None

                for href, dt in page_links:
                    if href in seen_global:
                        continue
                    seen_global.add(href)

                    if dt:
                        dt = _utc(dt)

                        if oldest is None or dt < oldest:
                            oldest = dt

                        # *** КЛЮЧЕВОЕ МЕСТО: фильтр по 3 годам и since ***
                        # Сначала режем по "три года назад":
                        if dt < cutoff_3y:
                            stop_pagination = True
                            continue

                        # Дальше обычное окно since/until:
                        if dt < since:
                            stop_pagination = True
                            continue

                        if until and dt > until:
                            continue

                    all_links.append((href, dt))

                if stop_pagination:
                    logger.info(
                        "Достигнута статья старше окна (или 3 лет) на странице %s, остановка пагинации.",
                        page_num,
                    )
                    break

                if oldest and (oldest < since or oldest < cutoff_3y):
                    logger.info(
                        "На странице %s есть статьи старше окна или 3 лет, остановка пагинации.",
                        page_num,
                    )
                    break

            for idx, (url, dt_from_listing) in enumerate(all_links, start=1):
                try:
                    logger.info("[%s/%s] Обработка статьи: %s", idx, len(all_links), url)

                    try:
                        page.get(url, timeout=10)
                    except Exception:
                        logger.warning("Таймаут/ошибка загрузки статьи %s, принудительная остановка загрузки", url)
                    page.stop_loading()
                    time.sleep(1.0)

                    soup = parse_html(page.html)

                    published_at = extract_date(soup) or dt_from_listing or since
                    published_at = _utc(published_at)

                    # финальная проверка по окну и 3 годам на всякий случай
                    if published_at < cutoff_3y:
                        logger.info("Статья старше 3 лет: %s (%s)", url, published_at.date())
                        continue
                    if published_at < since:
                        logger.info("Статья старше окна: %s (%s)", url, published_at.date())
                        continue
                    if until and published_at > until:
                        logger.info("Статья новее окна: %s (%s)", url, published_at.date())
                        continue

                    title = extract_title(soup)
                    content = extract_main_text(
                        soup,
                        preferred_keywords=["article-body", "content", "article__body"],
                    )

                    if not content or len(content) < 300:
                        logger.info("Пустой или короткий текст, пропуск: %s", url)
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

                except Exception:
                    logger.exception("Ошибка при обработке %s", url)
                    continue

        finally:
            try:
                page.quit()
            except Exception:
                logger.debug("Не удалось закрыть браузер", exc_info=True)
