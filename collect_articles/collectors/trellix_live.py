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


class TrellixLiveCollector(Collector):
    """
    Коллектор Trellix Research через DrissionPage.
    """

    name = "trellix_live"

    def __init__(
            self,
            base_url: str | None = None,
            timeout: float = 20.0,
            max_pages: int = 100,
    ):
        self.base_url = base_url or "https://www.trellix.com/blogs/research/"
        self.timeout = timeout
        self.max_pages = max_pages

    def _build_page(self) -> ChromiumPage:
        co = ChromiumOptions()
        co.headless(True)
        co.auto_port()
        co.set_argument("--no-sandbox")
        co.set_argument("--disable-gpu")
        # Маскировка
        co.set_user_agent(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )

        page = ChromiumPage(addr_or_opts=co)
        # Normal режим, чтобы JS точно отработал
        page.set.load_mode.normal()
        page.set.timeouts(base=self.timeout)
        return page

    def _parse_card(self, card) -> Tuple[Optional[str], Optional[datetime]]:
        # Ссылка внутри карточки
        a_ele = card.ele('tag:a')
        if not a_ele:
            return None, None

        href = a_ele.attr("href") or ""
        if not href:
            return None, None

        if not href.startswith("http"):
            href = "https://www.trellix.com" + href

        # Фильтр ссылок
        if "/blogs/research/" not in href or href.rstrip("/") == "https://www.trellix.com/blogs/research":
            return None, None

        # Дата: ищем любой текст в карточке
        card_text = card.text
        dt: Optional[datetime] = None
        if card_text:
            dt = _parse_en_date_text(card_text)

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

        logger.info("Открываем страницу листинга: %s", self.base_url)
        try:
            page.get(self.base_url, retry=2, interval=1)
        except Exception:
            pass

        # Ждем, пока внутри #mresults появится контент
        try:
            if not page.wait.ele_displayed("css:#mresults a", timeout=20):
                logger.error("Таймаут: Контент в #mresults не появился.")
        except Exception:
            pass

        for page_num in range(1, self.max_pages + 1):
            # Собираем контейнеры статей
            container = page.ele("css:#mresults")
            if not container:
                logger.error("Контейнер #mresults не найден в DOM.")
                break

            # Ищем прямых потомков (карточки)
            cards = container.eles("xpath:./div")

            if not cards:
                logger.warning(f"На странице {page_num} не найдено карточек (div внутри #mresults).")
                break

            logger.info(f"Найдено карточек: {len(cards)}")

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
                        stop_by_age = True
                        continue

                    if until and dt_utc > until:
                        continue

                links.append((url_post, dt_utc))
                page_added += 1

            logger.info(f"Стр {page_num}: добавлено {page_added} статей.")

            if stop_by_age:
                logger.info("Достигнут предел по дате.")
                break

            # --- ИСПРАВЛЕНИЕ: Пагинация "Show More" ---
            btn = page.ele('css:#show-more-data')

            # 1. Проверяем наличие элемента в DOM
            if not btn:
                logger.info("Кнопка Show More не найдена в DOM.")
                break

            # 2. ИСПРАВЛЕНО: Проверяем видимость через .states.is_displayed
            if not btn.states.is_displayed:
                logger.info("Кнопка Show More скрыта (конец списка).")
                break

            try:
                # Скроллим к кнопке
                btn.scroll.to_see()
                time.sleep(1)

                # Кликаем
                btn.click()
                logger.info("Нажата кнопка Show More")

                # Ждем подгрузки (у Trellix медленный API, даем 5 сек)
                time.sleep(5)

                # Проверяем, увеличилось ли количество карточек
                new_count = len(container.eles("xpath:./div"))
                if new_count <= len(cards):
                    logger.warning(f"Количество статей не увеличилось ({new_count}). Возможно, конец списка.")
                    break

            except Exception as e:
                logger.warning(f"Ошибка при клике Show More: {e}")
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
            logger.info(f"Начинаем сбор {total} статей...")

            for idx, (url, dt_from_listing) in enumerate(links_with_dates, start=1):
                try:
                    logger.info(f"[{idx}/{total}] Загрузка: {url}")

                    page.get(url)
                    # Ждем загрузки заголовка статьи
                    if not page.wait.ele_displayed("css:h1", timeout=10):
                        pass

                    html = page.html
                    soup = parse_html(html)

                    published_at = extract_date(soup) or dt_from_listing or since
                    published_at = _utc(published_at)

                    if published_at < since:
                        continue

                    title = extract_title(soup)

                    content = extract_main_text(
                        soup,
                        preferred_keywords=["rich-text", "article-content", "blog-content"],
                    )

                    if not content or len(content) < 200:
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