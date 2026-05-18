from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Iterable, Optional, Set

from DrissionPage import ChromiumOptions, ChromiumPage

from .base import Collector
from ..schemas import ArticlePayload

logger = logging.getLogger(__name__)


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class F6Collector(Collector):
    """Коллектор для https://www.f6.ru/blog/ с постраничной прокруткой."""

    name = "f6"

    def __init__(self, base_url: str | None = None, max_pages: int = 100):
        self.base_url = base_url or "https://www.f6.ru/blog/"
        self.max_pages = max_pages

    def _build_page(self) -> ChromiumPage:
        co = ChromiumOptions()
        co.headless(True)

        co.auto_port()

        co.set_argument("--no-sandbox")
        co.set_argument("--disable-gpu")
        co.set_user_agent(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        page = ChromiumPage(addr_or_opts=co)
        page.set.timeouts(base=20)
        return page

    def _parse_russian_date(self, date_str: str) -> Optional[datetime]:
        if not date_str:
            return None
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
        try:
            clean = re.sub(r"[^\w\s.,]", "", date_str).strip()
            match = re.search(r"(\d{1,2})\s+([а-яА-Я]+)[,.]?\s+(\d{4})", clean)
            if not match:
                return None
            day, m_name, year = match.groups()
            m_num = months.get(m_name.lower())
            if not m_num:
                return None
            return datetime(int(year), m_num, int(day), tzinfo=timezone.utc)
        except Exception:
            logger.debug("Не удалось разобрать дату: %s", date_str, exc_info=True)
            return None

    def _get_full_text(self, page: ChromiumPage) -> Optional[str]:
        selectors = [".single-blog-post__content", ".blog-post-content", ".text--default", ".blog-post", "article"]
        for sel in selectors:
            container = page.ele(sel)
            if container:
                text = container.text
                for word in ["Поделиться:", "Читайте также", "Share:"]:
                    if word in text:
                        text = text.split(word)[0]
                text = text.strip()
                if text:
                    return text
        return None

    def _extract_date(self, page: ChromiumPage) -> Optional[datetime]:
        date_ele = page.ele(".post-info__date")
        date_str = date_ele.text if date_ele else ""
        if not date_str:
            for c in page.eles("text:202"):
                if re.search(r"\d+\s+[а-яА-Я]+\,?\s+202\d", c.text):
                    date_str = c.text
                    break
        if date_str:
            clean_date = date_str.split("·")[0].strip()
            return self._parse_russian_date(clean_date)
        return None

    def _collect_links(self, page: ChromiumPage, since: datetime) -> list[str]:
        logger.info("Переход на %s", self.base_url)
        page.get(self.base_url)
        time.sleep(3)

        ordered_links: list[str] = []
        seen_links: Set[str] = set()
        stop_collection = False

        for i in range(1, self.max_pages + 1):
            if stop_collection:
                logger.info("Останавливаю сбор ссылок: достигли старых статей.")
                break

            page.scroll.to_bottom()
            time.sleep(1.5)

            cards = page.eles('xpath://a[contains(@href, "/blog/") and not(contains(@href, "/tag/"))]')
            new_on_page = 0

            for card in cards:
                url = card.attr("href")
                text = card.text or ""
                if not url:
                    continue
                if url.startswith("/"):
                    url = "https://www.f6.ru" + url
                if url in (self.base_url.rstrip("/"), self.base_url.rstrip("/")+ "/"):
                    continue
                if url not in seen_links:
                    seen_links.add(url)
                    ordered_links.append(url)
                    new_on_page += 1

                    year_match = re.search(r"(20\d{2})", text)
                    if year_match:
                        year = int(year_match.group(1))
                        if year < since.year:
                            stop_collection = True

            logger.info("Страница %s: всего ссылок %s (+%s новых)", i, len(ordered_links), new_on_page)

            if stop_collection:
                break

            if new_on_page == 0 and i > 1:
                logger.info("Нет новых ссылок, прекращаем прокрутку.")
                break

            try:
                next_btn = page.ele('text:Показать еще') or page.ele(".pagination__next")
                if next_btn and next_btn.states.is_displayed:
                    next_btn.scroll.to_see()
                    time.sleep(1)
                    next_btn.click()
                    start_len = len(page.eles("tag:a"))
                    for _ in range(10):
                        time.sleep(0.8)
                        if len(page.eles("tag:a")) > start_len:
                            break
                else:
                    logger.info("Кнопка 'Показать еще' недоступна, конец списка.")
                    break
            except Exception:
                logger.debug("Не удалось нажать 'Показать еще', прекращаем сбор.", exc_info=True)
                break

        return ordered_links

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _to_utc(since)
        until = _to_utc(until) if until else None
        page = self._build_page()

        try:
            links = self._collect_links(page, since)
            logger.info("Собрано ссылок: %s шт.", len(links))

            for idx, url in enumerate(links, start=1):
                try:
                    page.get(url)
                    time.sleep(1.0)

                    published_at = self._extract_date(page)
                    if published_at:
                        if published_at < since:
                            logger.info("Достигли старых статей (%s), останавливаемся.", published_at.date())
                            break
                        if until and published_at > until:
                            logger.info("Статья позже окна до %s, пропускаем %s", until.date(), url)
                            continue
                    text = self._get_full_text(page)
                    if not text or len(text) < 300:
                        logger.info("Текст статьи пустой или короткий, пропуск: %s", url)
                        continue
                    title_ele = page.ele("tag:h1")
                    title = title_ele.text.strip() if title_ele and title_ele.text else ""

                    yield ArticlePayload(
                        external_id=url,
                        title=title,
                        content=text,
                        published_at=published_at or datetime.now(tz=timezone.utc),
                        url=url,
                        raw={"url": url},
                    )
                    logger.info("[%s/%s] Готово: %s", idx, len(links), title or url)
                except Exception:
                    logger.exception("Ошибка при обработке %s", url)
                    continue
        finally:
            try:
                page.quit()
            except Exception:
                logger.debug("Не удалось корректно закрыть браузер", exc_info=True)