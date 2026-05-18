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


class CheckPointLiveCollector(Collector):
    """
    Коллектор Check Point Research через DrissionPage.
    """

    name = "checkpoint_live"

    def __init__(
            self,
            base_url: str | None = None,
            timeout: float = 20.0,
            max_pages: int = 100,
    ):
        self.base_url = base_url or "https://research.checkpoint.com/latest-publications/"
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
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )

        page = ChromiumPage(addr_or_opts=co)
        # Normal, чтобы JS успел отработать
        page.set.load_mode.normal()
        page.set.timeouts(base=self.timeout)
        return page

    def _parse_card(self, card) -> Tuple[Optional[str], Optional[datetime]]:
        # Ссылка. В HTML ссылка обычно внутри .background-image onclick или в заголовке h3
        # Вариант 1: onclick атрибут (часто встречается на этом сайте)
        onclick = card.ele('css:.background-image').attr('onclick')
        href = ""
        if onclick and "location.href" in onclick:
            href = onclick.split("'")[1]

        # Вариант 2: Заголовок
        if not href:
            a_ele = card.ele('css:h3 a')
            if a_ele:
                href = a_ele.attr('href')

        if not href:
            return None, None

        if not href.startswith("http"):
            href = "https://research.checkpoint.com" + href

        # Дата. Находится в блоке .blog-wrap-top .date
        dt: Optional[datetime] = None
        date_ele = card.ele('css:.date')

        if date_ele:
            # Текст может быть "November 13, 2025" или с иконкой
            date_text = date_ele.text.strip()
            # Убираем лишние пробелы и переносы
            date_text = " ".join(date_text.split())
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

        base = self.base_url.rstrip("/")

        for page_num in range(1, self.max_pages + 1):
            url = base if page_num == 1 else f"{base}/page/{page_num}/"
            logger.info("Переход на страницу листинга %s: %s", page_num, url)

            try:
                page.get(url, retry=2)
            except Exception:
                pass


            try:
                if not page.wait.ele_displayed('css:.top-section-wrap, .bottom-section-wrapper', timeout=15):
                    logger.warning(f"Карточки не появились на странице {page_num}.")
                    break
            except Exception:
                pass
            # -----------------------

            # Ищем только в основной левой колонке (flex-8)
            main_col = page.ele('css:.flex-8')
            if not main_col:
                logger.warning("Не найдена основная колонка (.flex-8).")
                break

            # Собираем все карточки
            cards = main_col.eles('css:.top-section-wrap, .bottom-section-wrapper')

            if not cards:
                logger.info("На странице %s не найдено карточек статей, выходим.", page_num)
                break

            logger.info(f"Найдено {len(cards)} карточек.")

            page_added = 0

            for card in cards:
                url_post, dt = self._parse_card(card)

                if not url_post:
                    continue
                if url_post in seen:
                    continue

                seen.add(url_post)
                dt_utc = _utc(dt) if dt else None

                if dt_utc:
                    if dt_utc < since:
                        logger.info(f"Статья старше окна: {dt_utc.date()}. Стоп.")
                        stop_by_age = True
                        break

                    if until and dt_utc > until:
                        continue

                links.append((url_post, dt_utc))
                page_added += 1

            logger.info(f"Страница {page_num}: добавлено {page_added} статей.")

            if stop_by_age:
                logger.info("Достигнут предел по дате.")
                break

            if page_added == 0 and len(cards) > 0:

                pass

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
            logger.info(f"Начинаем сбор {total} статей...")

            for idx, (url, dt_from_listing) in enumerate(links_with_dates, start=1):
                try:
                    logger.info(f"[{idx}/{total}] Загрузка: {url}")

                    page.get(url, timeout=self.timeout)

                    # Ждем контента
                    page.wait.ele_displayed('css:.single-post-content', timeout=10)

                    html = page.html
                    soup = parse_html(html)

                    published_at = extract_date(soup) or dt_from_listing or since
                    published_at = _utc(published_at)

                    if published_at < since:
                        continue

                    title = extract_title(soup)

                    # Селектор контента: .single-post-content или .entry-content
                    content = extract_main_text(
                        soup,
                        preferred_keywords=[
                            "single-post-content",
                            "entry-content",
                            "post-content"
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