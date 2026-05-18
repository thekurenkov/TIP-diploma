from __future__ import annotations

import logging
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


class Rapid7LiveCollector(Collector):
    """Коллектор Rapid7 Research (боевой, headless Chromium)."""

    name = "rapid7_live"

    def __init__(self, base_url: str | None = None, max_pages: int = 100):
        self.base_url = base_url or "https://www.rapid7.com/blog/tag/research/"
        self.max_pages = max_pages

    def _build_page(self) -> ChromiumPage:
        co = ChromiumOptions()

        # Основные настройки для стабильной работы в фоне
        co.headless(True)
        co.auto_port()  # Автоматический подбор порта и создание временного профиля

        co.set_argument("--no-sandbox")
        co.set_argument("--disable-gpu")
        co.set_user_agent(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )

        page = ChromiumPage(addr_or_opts=co)
        page.set.timeouts(base=20)

        return page

    def _collect_links(self, page: ChromiumPage) -> list[str]:
        """
        Вспомогательный метод для сбора ссылок (если нужно отдельно от fetch).
        В основном методе fetch логика дублируется для оптимизации прохода.
        """
        links: list[str] = []
        seen: Set[str] = set()

        for page_num in range(1, self.max_pages + 1):
            if page_num == 1:
                url = self.base_url
            else:
                url = self.base_url.rstrip("/") + f"/page/{page_num}/"
            logger.info("Переход на страницу %s: %s", page_num, url)
            page.get(url)
            time.sleep(3)

            cards = page.eles('xpath://a[contains(@href, "/blog/")]')
            new_on_page = 0
            for card in cards:
                href = card.attr("href") or ""
                if not href.startswith("http"):
                    href = "https://www.rapid7.com" + href
                if "/blog/tag/" in href or "/rss" in href:
                    continue
                if "/blog/" not in href:
                    continue
                if href not in seen:
                    seen.add(href)
                    links.append(href)
                    new_on_page += 1

            logger.info("Страница %s: всего ссылок %s (+%s новых)", page_num, len(links), new_on_page)
            if new_on_page == 0:
                break

        return links

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _utc(since)
        until = _utc(until) if until else None

        # Инициализируем браузер
        page = self._build_page()

        try:
            seen: Set[str] = set()
            article_idx = 0
            stop_pagination = False

            for page_num in range(1, self.max_pages + 1):
                if page_num == 1:
                    url_page = self.base_url
                else:
                    url_page = self.base_url.rstrip("/") + f"/page/{page_num}/"

                logger.info("Переход на страницу %s: %s", page_num, url_page)
                page.get(url_page)
                time.sleep(3)

                # Сбор ссылок со страницы списка
                cards = page.eles('xpath://a[contains(@href, "/blog/")]')
                links: list[str] = []
                for card in cards:
                    href = card.attr("href") or ""
                    if not href.startswith("http"):
                        href = "https://www.rapid7.com" + href
                    # Фильтрация мусорных ссылок
                    if "/blog/tag/" in href or "/rss" in href or "/page/" in href:
                        continue
                    if "/blog/" not in href:
                        continue
                    if href not in seen:
                        seen.add(href)
                        links.append(href)

                logger.info("Страница %s: найдено новых ссылок %s", page_num, len(links))

                if not links:
                    break

                oldest_on_page: Optional[datetime] = None

                # Обход статей
                for url in links:
                    try:
                        page.get(url)
                        time.sleep(1.2)
                        soup = parse_html(page.html)

                        # Если дату не удалось извлечь, считаем статью "старой" как since, чтобы не ломать логику
                        # (или можно ставить datetime.now(), зависит от требований)
                        extracted_date = extract_date(soup)
                        published_at: datetime = _utc(extracted_date) if extracted_date else since

                        # Отслеживаем самую старую дату на странице для остановки пагинации
                        if oldest_on_page is None or published_at < oldest_on_page:
                            oldest_on_page = published_at

                        if published_at < since:
                            logger.info("Статья старше окна: %s (%s)", url, published_at.date())
                            stop_pagination = True
                            continue

                        if until and published_at > until:
                            logger.info("Статья новее окна: %s (%s)", url, published_at.date())
                            continue

                        title = extract_title(soup)
                        content = extract_main_text(soup, preferred_keywords=["blog-content", "rich-text", "article"])

                        if not content or len(content) < 300:
                            logger.info("Пустой или короткий текст, пропуск: %s", url)
                            continue

                        canonical = extract_canonical(soup) or url

                        article_idx += 1
                        yield ArticlePayload(
                            external_id=canonical,
                            title=title,
                            content=content,
                            published_at=published_at,
                            url=canonical,
                            raw={"url": url},
                        )
                        logger.info("[%s] Готово: %s", article_idx, title or url)

                    except Exception:
                        logger.exception("Ошибка при обработке %s", url)
                        continue

                # Проверка условий выхода из пагинации
                if stop_pagination:
                    logger.info("Достигнута статья старше окна, прекращаем пагинацию.")
                    break

                # Если самая старая статья на текущей странице уже старее `since`,
                # то на следующей странице, скорее всего, всё будет еще старее.
                if oldest_on_page and oldest_on_page < since:
                    logger.info("На странице %s есть статьи старше окна, прекращаем пагинацию.", page_num)
                    break

        finally:
            try:
                page.quit()
            except Exception:
                logger.debug("Не удалось закрыть браузер", exc_info=True)