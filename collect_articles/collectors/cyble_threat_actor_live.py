from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Iterable, Optional, Set, Tuple, Any

from DrissionPage import ChromiumOptions, ChromiumPage
from DrissionPage.errors import ContextLostError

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


class CybleThreatActorLiveCollector(Collector):
    """
    Коллектор Cyble Threat Actor Profiles через DrissionPage.
    """

    name = "cyble_threat_actor_live"

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float = 15.0,
        max_pages: int = 100,
    ):
        self.base_url = base_url or "https://cyble.com/threat-actor-profiles/"
        self.timeout = timeout
        self.max_pages = max_pages

    # ---------- браузер ----------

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
        page.set.load_mode.eager()
        page.set.timeouts(base=self.timeout)
        return page

    # ---------- утилиты по листингу ----------

    def _safe_get_html(self, page: ChromiumPage) -> str:
        """
        Безопасно получить page.html с обработкой ContextLostError.
        При ошибке делает одну попытку дождаться загрузки и повторяет.
        """
        try:
            return page.html
        except ContextLostError:
            logger.warning(
                "ContextLostError при получении HTML (страница обновилась). "
                "Ожидаю и повторяю попытку..."
            )
            try:
                # даём странице время на догрузку
                time.sleep(1.5)
                return page.html
            except Exception as e:
                logger.error("Повторная попытка получить HTML не удалась: %r", e)
                raise

    def _detect_pagination(self, page: ChromiumPage) -> Tuple[Optional[str], int]:
        """
        Пытаемся вытащить:
        - имя параметра пагинации (e-page-XXXX)
        - максимальное количество страниц из data-max-page.

        Возвращает (param_name, max_page). param_name может быть None.
        """
        param_name: Optional[str] = None
        max_page = self.max_pages

        anchor = page.ele('css:div.e-load-more-anchor')
        if anchor:
            max_attr = anchor.attr("data-max-page")
            if max_attr and str(max_attr).isdigit():
                try:
                    max_page = int(max_attr)
                except Exception:
                    pass

            next_url = anchor.attr("data-next-page") or ""
            if "?" in next_url:
                try:
                    query_part = next_url.split("?", 1)[1]
                    param_name = query_part.split("=", 1)[0]
                except Exception:
                    param_name = None

        # fallback: парсим HTML регуляркой, если вдруг не нашли
        if param_name is None:
            try:
                html = self._safe_get_html(page)
                m = re.search(r"\?(e-page-[^=]+)=", html)
                if m:
                    param_name = m.group(1)
            except Exception:
                logger.debug("Не удалось получить HTML для детекта пагинации", exc_info=True)

        # ещё один fallback: смотрим пагинацию <nav class="elementor-pagination">
        if anchor is None:
            nav = page.ele('css:nav.elementor-pagination')
            if nav:
                nums: list[int] = []
                for a in nav.eles('css:a.page-numbers'):
                    t = (a.text or "").strip()
                    if t.isdigit():
                        nums.append(int(t))
                if nums:
                    max_page = max(nums)

        max_page = max(1, min(max_page, self.max_pages))
        return param_name, max_page

    def _parse_card(self, card) -> Tuple[Optional[str], Optional[datetime]]:
        """
        Находит ссылку и дату в одной карточке threat actor.
        """
        # ссылка
        a_ele = card.ele('css:h3.elementor-heading-title a')
        if not a_ele:
            a_ele = card.ele('css:a[href*="/threat-actor-profiles/"]')

        if not a_ele:
            return None, None

        href = a_ele.attr("href") or ""
        if not href.startswith("http"):
            href = "https://cyble.com" + href

        # дата
        time_ele = card.ele('css:span.elementor-post-info__item--type-date time')
        dt: Optional[datetime] = None
        if time_ele:
            date_text = (time_ele.text or "").strip()
            if date_text:
                dt = _parse_en_date_text(date_text)

        return href, dt

    def _collect_links_from_listing(
        self,
        page: ChromiumPage,
        since: datetime,
        until: Optional[datetime],
    ) -> list[tuple[str, Optional[datetime]]]:
        """
        Ходим по страницам листинга, собираем (url, dt_from_listing), фильтруем по окну дат.
        """
        links: list[tuple[str, Optional[datetime]]] = []
        seen: Set[str] = set()

        # --- первая страница ---
        logger.info("Переход на страницу листинга 1: %s", self.base_url)
        try:
            page.get(self.base_url, timeout=self.timeout)
        except Exception:
            logger.warning("Ошибка загрузки первой страницы, прерываю попытку.")
            page.stop_loading()
        time.sleep(2.0)

        # детектим пагинацию
        try:
            param_name, max_page_dom = self._detect_pagination(page)
        except ContextLostError as e:
            logger.error("ContextLostError при детекте пагинации: %r", e)
            return []

        total_pages = max_page_dom or 1
        stop_by_age = False

        for page_num in range(1, total_pages + 1):
            # первая страница уже загружена
            if page_num > 1:
                if param_name:
                    url = f"{self.base_url}?{param_name}={page_num}"
                else:
                    url = self.base_url.rstrip("/") + f"/page/{page_num}/"

                logger.info("Переход на страницу листинга %s: %s", page_num, url)
                try:
                    page.get(url, timeout=self.timeout)
                except Exception:
                    logger.warning("Ошибка загрузки страницы %s, останавливаю загрузку", page_num)
                    page.stop_loading()
                time.sleep(1.5)

            # ждём карточки
            try:
                page.wait.eles_loaded(
                    'css:div.e-loop-item.threat_actor',
                    timeout=10,
                )
            except Exception:
                logger.debug("ele(s)_loaded timeout на странице %s", page_num, exc_info=True)

            try:
                cards = page.eles('css:div.e-loop-item.threat_actor')
            except ContextLostError:
                logger.warning(
                    "ContextLostError при получении карточек на странице %s, пропускаю страницу",
                    page_num,
                )
                continue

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

                    if oldest is None or dt_utc < oldest:
                        oldest = dt_utc

                    if dt_utc < since:
                        stop_by_age = True
                        continue

                    if until and dt_utc > until:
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
                    "Достигнута статья старше окна (или 3 лет) на странице %s, остановка пагинации.",
                    page_num,
                )
                break

        return links

    # ---------- основной метод ----------

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _utc(since)
        until = _utc(until) if until else None

        page = self._build_page()

        try:
            # 1) Собираем ссылки по листингу с фильтром по датам
            try:
                links_with_dates = self._collect_links_from_listing(page, since, until)
            except ContextLostError as e:
                logger.error("ContextLostError при обходе листинга: %r", e)
                links_with_dates = []

            if not links_with_dates:
                logger.info("В листинге не найдено статей в заданном окне дат.")
                return

            total = len(links_with_dates)

            # 2) Обрабатываем сами статьи
            for idx, (url, dt_from_listing) in enumerate(links_with_dates, start=1):
                try:
                    logger.info("[%s/%s] Обработка статьи: %s", idx, total, url)

                    try:
                        page.get(url, timeout=self.timeout)
                    except Exception:
                        logger.warning("Ошибка загрузки статьи, stop_loading(): %s", url)
                        page.stop_loading()
                        continue

                    time.sleep(1.0)

                    try:
                        html = self._safe_get_html(page)
                    except Exception:
                        logger.warning("Не удалось получить HTML статьи, пропуск: %s", url)
                        continue

                    soup = parse_html(html)

                    published_at = extract_date(soup) or dt_from_listing or since
                    published_at = _utc(published_at)

                    # финальная проверка окна по точной дате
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
                        preferred_keywords=[
                            "post-content",
                            "entry-content",
                            "article",
                            "content",
                        ],
                    )

                    # фолбек, если извлечённый текст короткий
                    if not content or len(content) < 300:
                        paragraphs = [
                            p.get_text(" ", strip=True)
                            for p in soup.find_all("p")
                        ]
                        joined = "\n".join(paragraphs).strip()
                        if len(joined) > len(content or ""):
                            content = joined

                    if not content or len(content) < 300:
                        logger.info("Пустой/короткий текст, пропуск: %s", url)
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
