from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional, Set, Tuple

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


class TheDfirReportLiveCollector(Collector):
    """Коллектор The DFIR Report (WordPress, пагинация /page/N/) через DrissionPage.

    Главная лента: https://thedfirreport.com
    Пагинация: https://thedfirreport.com/page/2/, /page/3/ и т.д.

    В листинге:
      - карточка: <article class="post ... entry">
      - ссылка:   h2.entry-title a
      - дата:     time.entry-date[datetime]
    """

    name = "thedfir_live"

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float = 15.0,
        max_pages: int = 100,
    ):
        self.base_url = base_url or "https://thedfirreport.com"
        self.timeout = timeout
        self.max_pages = max_pages

    # -------- работа с браузером --------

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

    # -------- генерация URL листинга --------

    def _page_builders(self) -> list[Callable[[int], str]]:
        # У DFIR нормальная пагинация /page/N/
        return [
            lambda n: self.base_url if n == 1 else self.base_url.rstrip("/") + f"/page/{n}/",
        ]

    # -------- парсинг карточки на странице листинга --------

    def _parse_card(self, card) -> Tuple[Optional[str], Optional[datetime]]:
        """
        card — элемент:
            <article class="post ... entry">
        Внутри:
            <h2 class="entry-title"><a href="..."></a></h2>
            <time class="entry-date" datetime="2025-11-17T13:00:28+00:00">...</time>
        """
        # ссылка на пост
        a_ele = card.ele('css:h2.entry-title a')
        if not a_ele:
            return None, None

        href = a_ele.attr("href") or ""
        if not href:
            return None, None

        if not href.startswith("http"):
            href = "https://thedfirreport.com" + href

        # Дата публикации (берём сначала datetime-атрибут)
        dt: Optional[datetime] = None
        time_ele = card.ele('css:time.entry-date')
        if time_ele:
            dt_iso = (time_ele.attr("datetime") or "").strip()
            if dt_iso:
                try:
                    dt = datetime.fromisoformat(dt_iso.replace("Z", "+00:00"))
                except Exception:
                    dt = None

        return href, dt

    # -------- сбор ссылок из листинга с фильтром по датам --------

    def _collect_links_from_listing(
        self,
        page: ChromiumPage,
        since: datetime,
        until: Optional[datetime],
    ) -> list[tuple[str, Optional[datetime]]]:
        links: list[tuple[str, Optional[datetime]]] = []
        seen: Set[str] = set()

        stop_by_age = False

        for build in self._page_builders():
            if stop_by_age:
                break

            for page_num in range(1, self.max_pages + 1):
                url = build(page_num)
                logger.info("Переход на страницу листинга %s: %s", page_num, url)

                try:
                    page.get(url, timeout=self.timeout)
                except Exception:
                    # если зависла загрузка — останавливаем
                    page.stop_loading()
                time.sleep(2)

                # ждём появления карточек
                try:
                    page.wait.eles_loaded("css:article.post", timeout=10)
                except Exception:
                    pass

                cards = page.eles("css:article.post")
                if not cards:
                    logger.info(
                        "На странице %s нет карточек, прекращаем пагинацию.",
                        page_num,
                    )
                    break

                page_added = 0
                oldest_on_page: Optional[datetime] = None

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

                        # обновляем самую старую дату на странице
                        if oldest_on_page is None or dt_utc < oldest_on_page:
                            oldest_on_page = dt_utc

                        # если уже на листинге видим статью старше окна — не добавляем её
                        if dt_utc < since:
                            continue
                        if until and dt_utc > until:
                            # новее верхней границы
                            continue

                    links.append((url_post, dt_utc))
                    page_added += 1

                logger.info(
                    "Страница %s: отобрано статей в окне %s",
                    page_num,
                    page_added,
                )

                # Ключевой момент: если на странице есть статьи старше окна,
                # дальше пагинацию продолжаем уже бессмысленно — останавливаемся.
                if oldest_on_page and oldest_on_page < since:
                    logger.info(
                        "На странице %s найдена статья старше окна (%s < %s), "
                        "останавливаем пагинацию.",
                        page_num,
                        oldest_on_page.date(),
                        since.date(),
                    )
                    stop_by_age = True
                    break

                # если по этой разметке больше ничего подходящего нет — выходим
                if page_added == 0:
                    break

                time.sleep(0.5)

        return links

    # -------- основной метод --------

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _utc(since)
        until = _utc(until) if until else None

        page = self._build_page()

        try:
            # 1) собираем ссылки по листингу с фильтрацией по датам
            links_with_dates = self._collect_links_from_listing(page, since, until)
            if not links_with_dates:
                logger.info("В листинге не найдено статей в заданном окне дат.")
                return

            total = len(links_with_dates)
            logger.info("Всего статей в окне дат: %s", total)

            # 2) обрабатываем сами статьи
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

                    # финальная проверка окна по точной дате
                    if published_at < since:
                        logger.info(
                            "Статья старше окна (по точной дате): %s (%s)",
                            url,
                            published_at.date(),
                        )
                        continue
                    if until and published_at > until:
                        logger.info(
                            "Статья новее верхней границы (по точной дате): %s (%s)",
                            url,
                            published_at.date(),
                        )
                        continue

                    title = extract_title(soup)
                    content = extract_main_text(
                        soup,
                        preferred_keywords=[
                            "entry-content",
                            "post-content",
                            "post",
                            "content",
                            "article",
                        ],
                    )

                    # fallback — если основной парсер дал мало текста
                    if not content or len(content) < 400:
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

                    logger.info("[%s/%s] Готово: %s", idx, total, title or url)
                except Exception:
                    logger.exception("Ошибка при обработке %s", url)
                    continue
        finally:
            try:
                page.quit()
            except Exception:
                logger.debug("Не удалось закрыть браузер", exc_info=True)
