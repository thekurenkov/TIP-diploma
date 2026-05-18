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
)

logger = logging.getLogger(__name__)


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class RtSolarLiveCollector(Collector):
    """
    Коллектор RT-Solar 4rays.
    Собирает все статьи из блога без фильтрации по темам.
    """

    name = "rt_solar_live"

    def __init__(
            self,
            listing_url: str | None = None,
            timeout: float = 20.0,
            max_load_more: int = 100,
    ):
        self.listing_url = listing_url or "https://rt-solar.ru/solar-4rays/blog/"
        self.timeout = timeout
        self.max_load_more = max_load_more

    def _build_page(self) -> ChromiumPage:
        co = ChromiumOptions()

        co.headless(True)
        co.auto_port()
        co.set_argument("--no-sandbox")
        co.set_argument("--disable-gpu")
        co.set_argument("--window-size=1920,1080")

        page = ChromiumPage(addr_or_opts=co)
        page.set.load_mode.normal()
        page.set.timeouts(base=self.timeout)
        return page

    def _parse_card(self, card) -> Tuple[Optional[str], Optional[datetime]]:
        a_ele = card.ele("css:a.blog-list__link")
        if not a_ele:
            a_ele = card.ele("tag:a")

        if not a_ele:
            return None, None

        href = a_ele.attr("href") or ""
        if not href.startswith("http"):
            href = "https://rt-solar.ru" + href

        if "/solar-4rays/blog/" not in href:
            return None, None

        dt: Optional[datetime] = None
        time_ele = card.ele("css:time.blog-list__date")

        if time_ele:
            text = time_ele.text.strip()
            if text:
                try:
                    dt = datetime.strptime(text, "%d.%m.%Y")
                except ValueError:
                    pass

            if not dt:
                iso = time_ele.attr("datetime")
                if iso:
                    try:
                        dt = datetime.fromisoformat(iso)
                    except ValueError:
                        pass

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

        logger.info("Открываем листинг: %s", self.listing_url)
        try:
            page.get(self.listing_url, retry=2)
        except Exception:
            pass

        # Ждем первоначальной загрузки списка
        try:
            page.wait.ele_displayed("css:article.blog-list__item", timeout=15)
        except Exception:
            logger.warning("Карточки статей не появились при загрузке.")

        load_more_clicks = 0

        while True:
            # 1. Собираем текущие карточки на странице
            cards = page.eles("css:article.blog-list__item")
            current_count = len(cards)

            if not cards:
                logger.warning("Список статей пуст.")
                break

            logger.info(f"Всего карточек на странице: {current_count}")

            page_added = 0

            # 2. Обрабатываем карточки
            for card in cards:
                try:
                    url_post, dt = self._parse_card(card)
                except Exception:
                    continue

                if not url_post:
                    continue

                if url_post in seen:
                    continue

                # Проверка даты
                dt_utc: Optional[datetime] = None
                if dt:
                    dt_utc = _utc(dt)
                    if until and dt_utc > until:
                        continue
                    if dt_utc < since:
                        logger.info(f"Встречена статья старше окна: {dt_utc.date()}. Стоп.")
                        stop_by_age = True
                        break

                seen.add(url_post)
                links.append((url_post, dt_utc))
                page_added += 1

            logger.info(f"Добавлено новых статей в очередь: {page_added}")

            if stop_by_age:
                break

            # 3. Пагинация (Load More)
            if load_more_clicks >= self.max_load_more:
                logger.info(f"Достигнут лимит кликов ({self.max_load_more}).")
                break

            # Ищем кнопку "Показать еще статьи"
            load_more_btn = page.ele("css:button.blog-pagination__btn")

            # Если кнопки нет или она скрыта (display: none) - значит конец списка
            if not load_more_btn or not load_more_btn.states.is_displayed:
                logger.info("Кнопка 'Показать еще' не найдена или скрыта (конец списка).")
                break

            try:
                load_more_btn.scroll.to_see()
                time.sleep(0.5)
                load_more_btn.click(by_js=True)
                logger.info(f"Нажата 'Показать еще' ({load_more_clicks + 1})")
                load_more_clicks += 1

                # Ждем подгрузки (увеличения количества карточек)
                wait_start = time.time()
                articles_increased = False
                while time.time() - wait_start < 15:
                    time.sleep(1)
                    new_count = len(page.eles("css:article.blog-list__item"))
                    if new_count > current_count:
                        articles_increased = True
                        break

                if not articles_increased:
                    logger.warning("Новые статьи не появились за 15 сек. Возможно, конец списка.")
                    break

            except Exception as e:
                logger.warning(f"Ошибка при клике 'Показать еще': {e}")
                break

        return links

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _utc(since)
        until = _utc(until) if until else None

        page = self._build_page()

        try:
            links_with_dates = self._collect_links_from_listing(page, since, until)

            if not links_with_dates:
                logger.info("Статей не найдено.")
                return

            total = len(links_with_dates)
            logger.info(f"Начинаем сбор контента для {total} статей...")

            for idx, (url, dt_from_listing) in enumerate(links_with_dates, start=1):
                try:
                    logger.info(f"[{idx}/{total}] Загрузка: {url}")

                    page.get(url, timeout=self.timeout)

                    # Ждем заголовок, чтобы убедиться, что статья загрузилась
                    if not page.wait.ele_displayed("css:h1", timeout=10):
                        pass

                    html = page.html
                    soup = parse_html(html)

                    published_at = extract_date(soup) or dt_from_listing or since
                    published_at = _utc(published_at)

                    if published_at < since:
                        continue

                    title = extract_title(soup)

                    # Контент: обычно в .blog-detail__content
                    content = extract_main_text(
                        soup,
                        preferred_keywords=[
                            "blog-detail__content",
                            "article-content",
                            "content"
                        ],
                    )

                    if not content or len(content) < 300:
                        ps = soup.find_all('p')
                        content = "\n\n".join([p.get_text(strip=True) for p in ps if len(p.get_text(strip=True)) > 50])

                    if not content:
                        logger.warning(f"Пустой контент: {url}")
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
            except Exception:
                pass