from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Iterable, Optional, Set, Tuple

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


class CybleLiveCollector(Collector):
    """
    Коллектор Cyble Blog через DrissionPage.
    Собирает статьи ТОЛЬКО из основной ленты (Loop Grid).
    """

    name = "cyble_live"

    def __init__(
            self,
            base_url: str | None = None,
            timeout: float = 20.0,
            max_pages: int = 100,
    ):
        self.base_url = base_url or "https://cyble.com/blog"
        self.timeout = timeout
        self.max_pages = max_pages

    def _build_page(self) -> ChromiumPage:
        co = ChromiumOptions()
        co.headless(True)
        co.auto_port()
        co.set_argument("--no-sandbox")
        co.set_argument("--disable-gpu")

        page = ChromiumPage(addr_or_opts=co)
        # Используем normal, чтобы скрипты Elementor успели построить Grid
        page.set.load_mode.normal()
        page.set.timeouts(base=self.timeout)
        return page

    def _parse_card(self, card) -> Tuple[Optional[str], Optional[datetime]]:
        """
        Парсит карточку специфично для Loop Grid.
        """
        # 1. Ссылка (обычно на картинке или заголовке)
        a_ele = card.ele('tag:a')
        if not a_ele:
            return None, None

        href = a_ele.attr("href") or ""
        if not href.startswith("http"):
            href = "https://cyble.com" + href

        # 2. Дата
        # В Loop Grid дата лежит в .elementor-post-info__item--type-date
        # (см. listing.html line 4627)
        dt: Optional[datetime] = None
        date_ele = card.ele('css:.elementor-post-info__item--type-date')

        if date_ele:
            # Часто внутри лежит тег <time> или просто текст
            date_text = date_ele.text.strip()
            if date_text:
                dt = _parse_en_date_text(date_text)

        return href, dt

    def _collect_links_from_listing(
            self,
            page: ChromiumPage,
            since: datetime,
            until: Optional[datetime],
    ) -> list[tuple[str, Optional[datetime]]]:

        links: list[tuple[str, Optional[datetime]]] = []
        seen: Set[str] = set()
        stop_by_age = False

        for page_num in range(1, self.max_pages + 1):
            url = self.base_url if page_num == 1 else f"{self.base_url}/page/{page_num}/"
            logger.info("Переход на страницу листинга %s: %s", page_num, url)

            try:
                page.get(url, retry=2, interval=1)
                # Ждем появления ИМЕННО контейнера основной ленты
                # data-widget_type="loop-grid.post" - это уникальный признак основной сетки
                if not page.wait.ele_displayed('css:div[data-widget_type="loop-grid.post"]', timeout=15):
                    logger.warning(f"Основная лента (loop-grid) не найдена на стр {page_num}.")
                    break
            except Exception:
                logger.exception("Ошибка загрузки страницы")
                break

            # --- СТРОГИЙ ВЫБОР КОНТЕЙНЕРА ---
            # Берем только тот div, который является loop-grid
            main_grid = page.ele('css:div[data-widget_type="loop-grid.post"]')

            if not main_grid:
                logger.warning("Не удалось захватить контейнер loop-grid.")
                break

            # Ищем карточки ТОЛЬКО внутри этого контейнера
            # В Loop Grid карточки имеют класс .e-loop-item (см. HTML line 4611)
            cards = main_grid.eles('css:.e-loop-item')

            if not cards:
                logger.warning(f"Внутри loop-grid не найдено карточек .e-loop-item на стр {page_num}")
                break

            logger.info(f"Найдено карточек в основной ленте: {len(cards)}")
            # Должно быть 9 или меньше (на последней странице)

            page_added = 0

            for card in cards:
                url_post, dt = self._parse_card(card)

                if not url_post or url_post in seen:
                    continue

                seen.add(url_post)
                dt_utc = _utc(dt) if dt else None

                if dt_utc:
                    if dt_utc < since:
                        logger.info(f"Статья старше окна: {dt_utc.date()} (нужно >= {since.date()})")
                        # Поскольку это основная хронологическая лента, здесь можно делать break
                        stop_by_age = True
                        break

                    if until and dt_utc > until:
                        continue

                links.append((url_post, dt_utc))
                page_added += 1

            logger.info(f"Страница {page_num}: добавлено {page_added} целевых статей.")

            if stop_by_age:
                logger.info("Достигнут предел по дате в основной ленте. Остановка.")
                break

            if len(cards) < 3:
                break

        return links

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _utc(since)
        until = _utc(until) if until else None

        page = self._build_page()

        try:
            links_with_dates = self._collect_links_from_listing(page, since, until)

            if not links_with_dates:
                logger.info("Новых статей не найдено.")
                return

            total = len(links_with_dates)
            logger.info(f"Начинаем сбор контента для {total} статей...")

            for idx, (url, dt_from_listing) in enumerate(links_with_dates, start=1):
                try:
                    logger.info(f"[{idx}/{total}] Загрузка: {url}")

                    page.get(url)

                    # Ждем появления контента
                    if not page.wait.ele_displayed('css:body', timeout=25):
                        continue

                    html = page.html
                    soup = parse_html(html)

                    published_at = extract_date(soup) or dt_from_listing or since
                    published_at = _utc(published_at)

                    if published_at < since:
                        continue

                    title = extract_title(soup)

                    # Селекторы контента (Cyble использует Elementor)
                    content = extract_main_text(
                        soup,
                        preferred_keywords=[
                            "elementor-widget-theme-post-content",
                            "elementor-post__content",
                            "post-content",
                            "entry-content"
                        ],
                    )

                    if not content or len(content) < 200:
                        ps = soup.find_all('p')
                        content = "\n\n".join([p.get_text(strip=True) for p in ps if len(p.get_text(strip=True)) > 50])

                    if not content:
                        logger.warning(f"Не удалось извлечь текст: {url}")
                        continue

                    yield ArticlePayload(
                        external_id=url,
                        title=title,
                        content=content,
                        published_at=published_at,
                        url=url,
                        raw={"url": url},
                    )

                except Exception:
                    logger.exception(f"Ошибка обработки {url}")
                    continue

        finally:
            try:
                page.quit()
            except:
                pass