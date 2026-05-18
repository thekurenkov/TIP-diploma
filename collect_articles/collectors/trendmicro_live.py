from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Iterable, Optional, Set, Tuple

import httpx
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


class TrendMicroLiveCollector(Collector):
    """Коллектор Trend Micro (фильтр APT & Targeted Attacks) через DrissionPage с Load More."""

    name = "trendmicro_live"

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float = 15.0,
        max_pages: int = 100,
    ):
        # фильтр Threats=APT & Targeted Attacks
        self.base_url = base_url or (
            "https://www.trendmicro.com/en_us/research.html"
            "?threats=trend-micro-research:threats/apt-and-targeted-attacks"
        )
        self.timeout = timeout
        self.max_pages = max_pages
        self.session = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": "collect-articles/0.1"},
            follow_redirects=True,
        )

    # ---------- браузер ----------

    def _build_page(self) -> ChromiumPage:
        co = ChromiumOptions()
        # headless-режим
        co.headless(True)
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

    def _ensure_listing_data_loaded(self, page: ChromiumPage) -> None:
        """Принудительно дергаем JS страницы, чтобы заполнился список статей.

        Без этого в headless-запуске window.filterListObject.queryResults остаётся
        пустым и кнопка Load More не подгружает новые карточки.
        """
        try:
            if "apt-and-targeted-attacks" in (self.base_url or ""):
                page.run_js(
                    """
                    try {
                        const cb = document.querySelector(
                            "input[value='trend-micro-research:threats/apt-and-targeted-attacks']"
                        );
                        if (cb && !cb.checked) { cb.click(); }
                    } catch (e) {}
                    """
                )
                time.sleep(1)
        except Exception:
            logger.info("Не удалось проставить фильтр APT перед загрузкой списка.")

        for _ in range(3):
            try:
                total = page.run_js(
                    """
                    try {
                        return (window.filterListObject
                            && window.filterListObject.queryResults
                            && window.filterListObject.queryResults.totalResults) || 0;
                    } catch (e) { return 0; }
                    """,
                    timeout=8,
                )
            except Exception:
                total = 0

            if total:
                return

            try:
                page.run_js(
                    """
                    try {
                        if (window.filterListObject
                            && typeof window.filterListObject.submitAjaxQuery === 'function') {
                            window.filterListObject.submitAjaxQuery(false);
                        }
                    } catch (e) {}
                    """,
                    timeout=8,
                )
            except Exception:
                logger.info("Не удалось дернуть submitAjaxQuery() для листинга Trend Micro.")
                break

            time.sleep(2)

    # ---------- вытаскивание ссылок с листинга ----------

    def _parse_card(self, card) -> Tuple[Optional[str], Optional[datetime]]:
        """Достаём ссылку и дату из карточки статьи на листинге."""
        # ссылка
        a_ele = card.ele('css:h3.heading a') or card.ele('css:a.heading')
        if not a_ele:
            return None, None

        href = a_ele.attr("href") or ""
        if href.startswith("/"):
            href = "https://www.trendmicro.com" + href

        # дата из блока свойств (там "Latest News · Nov 20, 2025")
        props = card.ele("css:div.properties")
        dt = None
        if props:
            dt = _parse_en_date_text(props.text)
        if not dt:
            # на всякий случай пробуем весь текст карточки
            dt = _parse_en_date_text(card.text)

        return href, dt

    def _collect_links_from_listing(
        self,
        page: ChromiumPage,
        since: datetime,
        until: Optional[datetime],
    ) -> list[Tuple[str, Optional[datetime]]]:
        """
        Кликаем Load More, пока:
        - не достигнем статей старше since
        - не упрёмся в отсутствие кнопки
        - не пройдём max_pages итераций
        Список ссылок сразу фильтруем по дате (по дате с листинга).
        """
        links: list[Tuple[str, Optional[datetime]]] = []
        seen: Set[str] = set()
        stop_by_age = False

        logger.info("Переход на листинг Trend Micro: %s", self.base_url)
        try:
            page.get(self.base_url, timeout=self.timeout)
        except Exception:
            page.stop_loading()
        time.sleep(2)
        self._ensure_listing_data_loaded(page)

        page_index = 1
        while page_index <= self.max_pages:
            # ждём карточки
            try:
                page.wait.eles_loaded("css:section.filter-list article.grid-item", timeout=12)
            except Exception:
                pass

            cards = page.eles("css:section.filter-list article.grid-item")
            if not cards:
                logger.info("Листинг пуст или не загрузился, остановка.")
                break

            added_now = 0
            oldest: Optional[datetime] = None

            for card in cards:
                url, dt = self._parse_card(card)
                if not url or url in seen:
                    continue
                seen.add(url)

                dt_utc = _utc(dt) if dt else None

                # обновляем самый старый
                if dt_utc:
                    if oldest is None or dt_utc < oldest:
                        oldest = dt_utc

                    # режем по окну дат прямо на листинге
                    if dt_utc < since:
                        # слишком старая — больше загружать нет смысла
                        stop_by_age = True
                        continue
                    if until and dt_utc > until:
                        # слишком новая (выше until), просто не берём
                        continue

                links.append((url, dt_utc))
                added_now += 1

            logger.info(
                "Страница листинга %s: добавлено ссылок %s (всего %s)",
                page_index,
                added_now,
                len(links),
            )

            if stop_by_age:
                logger.info("Встретили статью старше окна, прекращаем загрузку новых карточек.")
                break

            # пробуем нажать Load More
            load_more_btn = page.ele("css:button.load-more-btn")
            if not load_more_btn or not load_more_btn.states.is_enabled:
                logger.info("Кнопка Load More недоступна, остановка.")
                break

            prev_count = len(cards)
            try:
                load_more_btn.scroll.to_see()
                time.sleep(0.5)
                load_more_btn.click()
            except Exception:
                logger.info("Не удалось нажать Load More, остановка.")
                break

            # ждём появления новых карточек
            grew = False
            for _ in range(12):
                time.sleep(1)
                cur = len(page.eles("css:section.filter-list article.grid-item"))
                if cur > prev_count:
                    grew = True
                    break
            if not grew:
                logger.info("После Load More новых карточек не появилось, остановка.")
                break

            page_index += 1
            time.sleep(1)

        return links

    # ---------- основной ход ----------

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        # нормализуем окно дат к UTC
        since = _utc(since)
        until = _utc(until) if until else None

        # 1) собираем ссылки из листинга через DrissionPage (headless, Load More, фильтр по датам)
        page = self._build_page()
        try:
            links = self._collect_links_from_listing(page, since, until)
        finally:
            try:
                page.quit()
            except Exception:
                pass

        logger.info("Trend Micro: найдено ссылок на статьи %s", len(links))

        # 2) ходим по самим статьям уже обычным httpx
        for idx, (url, dt_from_listing) in enumerate(links, start=1):
            try:
                resp = self.session.get(url)
                if resp.status_code >= 400:
                    logger.info(
                        "[%s/%s] Пропуск %s: HTTP %s",
                        idx,
                        len(links),
                        url,
                        resp.status_code,
                    )
                    continue

                soup = parse_html(resp.text)

                # дата: сначала из статьи, иначе из листинга
                published_at = extract_date(soup) or dt_from_listing
                if not published_at:
                    logger.info(
                        "[%s/%s] Нет даты публикации, пропуск %s",
                        idx,
                        len(links),
                        url,
                    )
                    continue
                published_at = _utc(published_at)
                if published_at < since or (until and published_at > until):
                    continue

                title = extract_title(soup)
                content = extract_main_text(
                    soup,
                    preferred_keywords=["article", "content", "main", "body"],
                )
                if len(content) < 400:
                    paragraphs = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
                    merged = "\n".join(paragraphs).strip()
                    if len(merged) > len(content):
                        content = merged
                if len(content) < 300:
                    logger.info(
                        "[%s/%s] Слишком мало текста, пропуск %s",
                        idx,
                        len(links),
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
                    len(links),
                    title or url,
                )
                time.sleep(0.3)
            except Exception:
                logger.exception("Ошибка при обработке статьи %s", url)
                continue
