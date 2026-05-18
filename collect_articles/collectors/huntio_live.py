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


class HuntIoLiveCollector(Collector):
    """Коллектор Hunt.io (фильтр Threat Research, листинг через DrissionPage)."""

    name = "huntio_live"

    def __init__(
        self,
        listing_url: str | None = None,
        timeout: float = 20.0,
        max_batches: int = 100,
    ):
        # Базовый URL блога
        self.listing_url = listing_url or "https://hunt.io/blog"
        self.timeout = timeout
        # Сколько раз максимум жать "Show More Posts"
        self.max_batches = max_batches

        # Для загрузки самих статей используем httpx (JS не нужен)
        self.session = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": "collect-articles/0.1"},
            follow_redirects=True,
        )

    # ---------- вспомогательные методы ----------

    def _build_page(self) -> ChromiumPage:
        """Создание headless-страницы Chromium."""
        co = ChromiumOptions()
        co.headless(True)          # важное — чтобы окно не открывалось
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

    def _parse_card(self, card) -> Tuple[Optional[str], Optional[datetime]]:
        """
        Достаём ссылку и дату из карточки Hunt.io.

        card — контейнер с data-blog="wrapper-product".
        """
        # ссылка на пост
        a_ele = card.ele('css:a[href]')
        if not a_ele:
            return None, None

        href = a_ele.attr("href") or ""
        # нормализуем относительные ссылки вида "./blog/..." или "/blog/..."
        if href.startswith("./"):
            href = href[1:]
        if href.startswith("/"):
            href = "https://hunt.io" + href
        elif not href.startswith("http"):
            href = "https://hunt.io/" + href.lstrip("/")

        # дата — пробуем найти любой <p>, в котором парсится английская дата
        dt: Optional[datetime] = None
        for p in card.eles("tag:p"):
            text = (p.text or "").strip()
            if not text:
                continue
            candidate = _parse_en_date_text(text)
            if candidate:
                dt = candidate
                break

        # если не нашли отдельным параграфом — пробуем из общего текста карточки
        if not dt:
            full_text = (card.text or "").strip()
            if full_text:
                dt = _parse_en_date_text(full_text)

        return href, dt

    def _collect_links_from_listing(
        self,
        page: ChromiumPage,
        since: datetime,
        until: Optional[datetime],
    ) -> list[Tuple[str, Optional[datetime]]]:
        """
        Скроллим листинг, жмём Show More Posts и собираем ссылки на статьи
        только типа Threat Research, сразу фильтруя по дате.
        """
        links: list[Tuple[str, Optional[datetime]]] = []
        seen: Set[str] = set()
        stop_by_age = False

        logger.info("Переход на листинг Hunt.io: %s", self.listing_url)
        try:
            page.get(self.listing_url, timeout=self.timeout)
        except Exception:
            page.stop_loading()
        time.sleep(3)

        batch_idx = 0
        while batch_idx < self.max_batches:
            batch_idx += 1

            # Ждём появления карточек
            try:
                page.wait.eles_loaded('css:[data-blog="wrapper-product"]', timeout=10)
            except Exception:
                pass

            cards = page.eles('css:[data-blog="wrapper-product"]')
            if not cards:
                logger.info("На листинге Hunt.io не найдено карточек, остановка.")
                break

            logger.info("Листинг Hunt.io: карточек всего %s", len(cards))

            added_now = 0
            oldest: Optional[datetime] = None

            for card in cards:
                text_lower = (card.text or "").lower()
                # Нас интересуют только посты типа Threat Research
                if "threat research" not in text_lower:
                    continue

                url, dt = self._parse_card(card)
                if not url or url in seen:
                    continue

                dt_utc: Optional[datetime] = _utc(dt) if dt else None

                # обновляем "самую старую" статью среди релевантных
                if dt_utc:
                    if oldest is None or dt_utc < oldest:
                        oldest = dt_utc
                    # отбрасываем статьи, выходящие за окно
                    if dt_utc < since:
                        # ниже порога — помечаем, что дальше можно не грузить
                        stop_by_age = True
                        continue
                    if until and dt_utc > until:
                        continue

                seen.add(url)
                links.append((url, dt_utc))
                added_now += 1

            logger.info(
                "Партия %s: добавлено ссылок Threat Research %s (всего %s)",
                batch_idx,
                added_now,
                len(links),
            )

            if stop_by_age:
                logger.info(
                    "Обнаружены статьи старше окна (или 3 лет) — прекращаем подгружать новые."
                )
                break

            # Пробуем найти кнопку "Show More Posts"
            show_more_btn = (
                    page.ele('tag:button@text=Show More Posts')
                    or page.ele('xpath://button[contains(., "Show More")]')
            )
            if not show_more_btn or not show_more_btn.states.is_enabled:
                logger.info("Кнопка Show More Posts недоступна, остановка.")
                break

            prev_count = len(cards)
            try:
                show_more_btn.scroll.to_see()
                time.sleep(0.5)
                show_more_btn.click()
            except Exception:
                logger.info("Не удалось нажать Show More Posts, остановка.")
                break

            # ждём, пока появятся новые карточки
            grew = False
            for _ in range(12):
                time.sleep(1)
                cur = len(page.eles('css:[data-blog="wrapper-product"]'))
                if cur > prev_count:
                    grew = True
                    break
            if not grew:
                logger.info(
                    "После нажатия Show More Posts новые карточки не появились, остановка."
                )
                break

        return links

    # ---------- основной ход ----------

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _utc(since)
        until = _utc(until) if until else None

        page = self._build_page()
        try:
            links = self._collect_links_from_listing(page, since, until)
        finally:
            try:
                page.quit()
            except Exception:
                pass

        logger.info("Hunt.io: итоговое количество ссылок Threat Research %s", len(links))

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
                    preferred_keywords=["article", "content", "body", "blog"],
                )
                if len(content) < 400:
                    paragraphs = [
                        p.get_text(" ", strip=True) for p in soup.find_all("p")
                    ]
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
                time.sleep(0.2)
            except Exception:
                logger.exception("Ошибка при обработке статьи %s", url)
                continue
