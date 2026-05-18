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


class SymantecLiveCollector(Collector):
    """
    Коллектор Symantec Threat Intelligence (security.com) через DrissionPage.
    """

    name = "symantec_live"

    def __init__(
            self,
            base_url: str | None = None,
            timeout: float = 20.0,
            max_pages: int = 100,
    ):
        self.base_url = base_url or "https://www.security.com/threat-intelligence"
        self.timeout = timeout
        self.max_pages = max_pages

    def _build_page(self) -> ChromiumPage:
        co = ChromiumOptions()
        co.headless(True)
        co.auto_port()
        co.set_argument("--no-sandbox")
        co.set_argument("--disable-gpu")
        # Скрываем признаки автоматизации
        co.set_argument("--disable-blink-features=AutomationControlled")

        co.set_user_agent(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )

        page = ChromiumPage(addr_or_opts=co)
        # Normal, чтобы Next.js успел отрисовать карточки
        page.set.load_mode.normal()
        page.set.timeouts(base=self.timeout)
        return page

    def _parse_card(self, card) -> Tuple[Optional[str], Optional[datetime]]:
        # Ссылка
        a_ele = card.ele('tag:a')
        if not a_ele:
            return None, None

        href = a_ele.attr("href") or ""
        if not href:
            return None, None

        if href.startswith("http"):
            full_url = href
        else:
            full_url = "https://www.security.com" + href

        # Дата
        dt: Optional[datetime] = None
        # Ищем список деталей. Обычно дата в первом li
        details_list = card.eles('css:.blog-post-teaser__details--item')

        for item in details_list:
            text = item.text.strip()
            # Проверяем, похоже ли на дату (например "22 Oct 2025")
            # Игнорируем "7 Min Read"
            if any(month in text for month in
                   ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]):
                try:
                    dt = _parse_en_date_text(text)
                    if dt:
                        break
                except:
                    pass

        return full_url, dt

    def _collect_links_from_listing(
            self,
            page: ChromiumPage,
            since: datetime,
            until: Optional[datetime],
    ) -> list[tuple[str, Optional[datetime]]]:

        links: list[tuple[str, Optional[datetime]]] = []
        seen: Set[str] = set()
        stop_by_age = False

        logger.info("Открываем листинг: %s", self.base_url)
        try:
            page.get(self.base_url, retry=2, interval=1)
        except Exception:
            pass

        # --- Обработка Cookie баннера (OneTrust) ---
        try:
            if page.ele('#onetrust-accept-btn-handler', timeout=2):
                page.ele('#onetrust-accept-btn-handler').click()
                logger.info("Cookie баннер закрыт.")
                time.sleep(1)
        except Exception:
            pass

        # Ждем появления первых карточек
        try:
            if not page.wait.ele_displayed('css:article.blog-post-teaser', timeout=20):
                logger.warning("Карточки статей не появились. Возможно, защита сработала.")
                return links
        except Exception:
            pass

        load_clicks = 0

        # Сразу собираем то, что есть на экране
        while True:
            # 1. Собираем текущие карточки
            cards = page.eles('css:article.blog-post-teaser')

            if not cards:
                logger.warning("Список карточек пуст.")
                break

            current_total = len(cards)
            logger.info(f"Всего карточек на странице: {current_total}")

            # 2. Обрабатываем карточки (добавляем в links)
            page_added = 0
            for card in cards:


                url_post, dt = self._parse_card(card)

                if not url_post:
                    continue
                if url_post in seen:
                    continue

                seen.add(url_post)

                dt_utc: Optional[datetime] = None
                if dt:
                    dt_utc = _utc(dt)
                    if until and dt_utc > until:
                        continue
                    if dt_utc < since:
                        logger.info(f"Статья старше окна: {dt_utc.date()}. Стоп.")
                        stop_by_age = True
                        break

                links.append((url_post, dt_utc))
                page_added += 1

            logger.info(f"Добавлено новых статей: {page_added}")

            if stop_by_age:
                break

            # 3. Пагинация (Load More)
            if load_clicks >= self.max_pages:
                logger.info(f"Достигнут лимит кликов ({self.max_pages}).")
                break

            load_more_btn = page.ele('css:button.blog-post-feed__load-more--button')

            if not load_more_btn or not load_more_btn.states.is_displayed:
                logger.info("Кнопка Load More не найдена или скрыта.")
                break

            try:
                load_more_btn.scroll.to_see()
                time.sleep(0.5)

                load_more_btn.click(by_js=True)
                logger.info(f"Нажата кнопка Load More ({load_clicks + 1})")
                load_clicks += 1

                wait_start = time.time()
                articles_increased = False

                while time.time() - wait_start < 15:
                    time.sleep(1)  # Проверяем раз в секунду
                    new_count = len(page.eles('css:article.blog-post-teaser'))
                    if new_count > current_total:
                        logger.info(f"Успешная подгрузка! Стало статей: {new_count}")
                        articles_increased = True
                        break

                if not articles_increased:
                    logger.warning(f"Таймаут: за 15 сек количество статей ({current_total}) не изменилось.")

                    break
                # -------------------------------------------

            except Exception as e:
                logger.warning(f"Ошибка при клике Load More: {e}")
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
                    # Ждем контент
                    if not page.wait.ele_displayed('css:div.blog-post-detail__content', timeout=10):
                        pass  # Пробуем парсить даже если не дождались явного элемента

                    html = page.html
                    soup = parse_html(html)

                    published_at = extract_date(soup) or dt_from_listing or since
                    published_at = _utc(published_at)

                    if published_at < since:
                        continue

                    title = extract_title(soup)

                    # Селектор контента (div.blog-post-detail__content или rich_text)
                    content = extract_main_text(
                        soup,
                        preferred_keywords=[
                            "blog-post-detail__content",
                            "rich_text",
                            "prose"
                        ],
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
