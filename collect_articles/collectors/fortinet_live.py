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


class FortinetLiveCollector(Collector):
    """
    Коллектор Fortinet Threat Research через DrissionPage.
    На странице листинга есть кнопка LOAD MORE, которая подгружает статьи.
    Мы кликаем её несколько раз (max_pages) и собираем ссылки, пока не дойдём
    до статьи старше окна (since).
    """

    name = "fortinet_live"

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float = 15.0,
        max_pages: int = 100,
    ):
        self.base_url = base_url or "https://www.fortinet.com/blog/threat-research"
        self.timeout = timeout
        self.max_pages = max_pages

    # ---------- работа с браузером ----------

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
        # Eager — не ждём загрузки картинок и прочего мусора
        page.set.load_mode.eager()
        page.set.timeouts(base=self.timeout)
        return page

    # ---------- разбор листинга ----------

    def _parse_card(
        self, card
    ) -> Tuple[Optional[str], Optional[datetime]]:
        """
        Извлекаем URL и дату публикации из карточки листинга.
        card — элемент div.b3-blog-list__post[data-loadmore-post="true"].
        """
        # Ссылка на статью
        a_ele = card.ele('css:h2.b3-blog-list__title a')
        if not a_ele:
            # fallback — любая ссылка внутри карточки
            a_ele = card.ele('css:a[href*="/blog/threat-research/"]')

        if not a_ele:
            return None, None

        href = a_ele.attr("href") or ""
        if not href.startswith("http"):
            href = "https://www.fortinet.com" + href

        # Дата в листинге: <p class="b3-blog-list__meta"> ... <span>October 31, 2025</span>
        meta = card.ele('css:p.b3-blog-list__meta')
        card_text = (meta.text if meta else "") or ""
        dt: Optional[datetime] = None
        if card_text:
            dt = _parse_en_date_text(card_text)

        return href, dt

    def _collect_links_from_listing(
        self,
        page: ChromiumPage,
        since: datetime,
        until: Optional[datetime],
    ) -> list[Tuple[str, Optional[datetime]]]:
        """
        Кликает LOAD MORE до max_pages раз, собирает ссылки и даты из карточек.
        Фильтрует по окну дат и старается остановиться, как только встречает
        статью старше since.
        """
        links: list[Tuple[str, Optional[datetime]]] = []
        seen: Set[str] = set()

        stop_by_age = False
        page_num = 1

        # Первое открытие
        logger.info("Переход на страницу листинга %s: %s", page_num, self.base_url)
        try:
            page.get(self.base_url, timeout=self.timeout)
        except Exception:
            # на всякий случай
            page.stop_loading()
        time.sleep(2)

        while page_num <= self.max_pages:
            # Ждем появления карточек
            try:
                page.wait.eles_loaded(
                    'css:div.b3-blog-list__post[data-loadmore-post="true"]',
                    timeout=10,
                )
            except Exception:
                # если не подгрузилось – будем работать с тем, что есть
                pass

            cards = page.eles('css:div.b3-blog-list__post[data-loadmore-post="true"]')
            if not cards:
                logger.info("На странице %s нет карточек, выходим из листинга", page_num)
                break

            page_added = 0
            oldest: Optional[datetime] = None

            for card in cards:
                url, dt = self._parse_card(card)
                if not url:
                    continue
                if url in seen:
                    continue
                seen.add(url)

                dt_utc: Optional[datetime] = None
                if dt:
                    dt_utc = _utc(dt)
                    # обновляем минимальную дату на этой «странице»
                    if oldest is None or dt_utc < oldest:
                        oldest = dt_utc

                    # если в листинге уже дата старше окна — дальше нам неинтересно
                    if dt_utc < since:
                        stop_by_age = True
                        continue

                    if until and dt_utc > until:
                        # слишком новая, если есть верхняя граница
                        continue

                links.append((url, dt_utc))
                page_added += 1

            logger.info(
                "Страница %s: отобрано статей в окне %s",
                page_num,
                page_added,
            )

            if stop_by_age:
                logger.info(
                    "Достигнута статья старше окна (или 3 лет) на странице %s, "
                    "остановка пагинации.",
                    page_num,
                )
                break

            # Пробуем нажать LOAD MORE, если есть.
            load_more_btn = page.ele('css:button[data-loadmore]')
            if not load_more_btn:
                logger.info("Кнопка LOAD MORE не найдена, дальше листинга нет.")
                break

            # часто на таких сайтах есть атрибуты типа data-loadmore-enabled
            enabled = load_more_btn.attr("data-loadmore-enabled")
            if enabled is not None and enabled.lower() == "false":
                logger.info("LOAD MORE отключен (data-loadmore-enabled=false).")
                break

            prev_count = len(cards)
            try:
                load_more_btn.click()
            except Exception:
                logger.info("Не удалось кликнуть LOAD MORE, выходим.")
                break

            # ждём, пока подгрузятся новые карточки
            increased = False
            for _ in range(30):
                time.sleep(0.5)
                new_cards = page.eles('css:div.b3-blog-list__post[data-loadmore-post="true"]')
                if len(new_cards) > prev_count:
                    increased = True
                    break

            if not increased:
                logger.info(
                    "После клика LOAD MORE количество карточек не увеличилось, выходим."
                )
                break

            page_num += 1

        return links

    # ---------- основной метод ----------

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _utc(since)
        until = _utc(until) if until else None

        page = self._build_page()

        try:
            # 1) Собираем ссылки только в нужном окне по датам листинга
            links_with_dates = self._collect_links_from_listing(page, since, until)

            if not links_with_dates:
                logger.info("В листинге не найдено статей в заданном окне дат.")
                return

            # 2) Обрабатываем статьи по собранным ссылкам
            total = len(links_with_dates)
            for idx, (url, dt_from_listing) in enumerate(links_with_dates, start=1):
                try:
                    logger.info("[%s/%s] Обработка статьи: %s", idx, total, url)

                    try:
                        page.get(url, timeout=self.timeout)
                    except Exception:
                        page.stop_loading()
                    time.sleep(1.0)

                    html = page.html
                    soup = parse_html(html)

                    published_at = extract_date(soup) or dt_from_listing or since
                    published_at = _utc(published_at)

                    # финальная проверка окна по уже точной дате статьи
                    if published_at < since:
                        logger.info(
                            "Статья старше окна: %s (%s)", url, published_at.date()
                        )
                        continue
                    if until and published_at > until:
                        logger.info(
                            "Статья новее окна: %s (%s)", url, published_at.date()
                        )
                        continue

                    title = extract_title(soup)
                    content = extract_main_text(
                        soup,
                        preferred_keywords=["content-body", "article", "post"],
                    )

                    if not content or len(content) < 300:
                        # Фолбек: пробуем собрать все <p>, вдруг разметка хитрая
                        from bs4 import BeautifulSoup  # на всякий случай, если нужно

                        paragraphs = [
                            p.get_text(" ", strip=True)
                            for p in soup.find_all("p")
                        ]
                        joined = "\n".join(paragraphs).strip()
                        if len(joined) > len(content or ""):
                            content = joined

                    if not content or len(content) < 300:
                        logger.info(
                            "Пустой или короткий текст, пропуск: %s", url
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
                        "[%s/%s] Готово: %s", idx, total, title or url
                    )
                except Exception:
                    logger.exception("Ошибка при обработке %s", url)
                    continue
        finally:
            try:
                page.quit()
            except Exception:
                logger.debug("Не удалось закрыть браузер", exc_info=True)
