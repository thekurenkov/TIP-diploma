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
)

logger = logging.getLogger(__name__)


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_asec_date(text: str) -> Optional[datetime]:
    """
    Парсим даты вида:
      - 'Nov 14 2025'
      - 'April 3, 2024'
    """
    text = text.replace(",", " ").strip()
    for fmt in ("%b %d %Y", "%B %d %Y"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


class AsecliveCollector(Collector):
    """
    Коллектор ASEC (AhnLab) через страницы категорий + DrissionPage.

    Категории:
      - https://asec.ahnlab.com/en/category/smishing-en/
      - https://asec.ahnlab.com/en/category/darkweb-en/
      - https://asec.ahnlab.com/en/category/apt-en/
      - https://asec.ahnlab.com/en/category/phishing-scam-en/

    Логика:
    1) Для каждой категории проходим /page/N/.
    2) На странице берём только основную ленту (без Popular posts).
    3) Из каждой карточки берём URL + дату (li.slider-meta-date).
    4) Фильтруем по [since, until], останавливаемся, когда страница
       уже содержит статьи старше since (старше 3 лет).
    5) Затем по собранным ссылкам парсим статьи.
    """

    name = "asec_live"

    def __init__(
        self,
        timeout: float = 15.0,
        max_pages: int = 100,
    ):
        # 4 категории
        self.categories = [
            "https://asec.ahnlab.com/en/category/smishing-en/",
            "https://asec.ahnlab.com/en/category/darkweb-en/",
            "https://asec.ahnlab.com/en/category/apt-en/",
            "https://asec.ahnlab.com/en/category/phishing-scam-en/",
        ]
        self.timeout = timeout
        self.max_pages = max_pages

    # ---------- браузер ----------

    def _build_page(self) -> ChromiumPage:
        co = ChromiumOptions()
        co.headless(True)  # можешь поставить False для визуальной отладки
        co.auto_port()
        co.set_argument("--no-sandbox")
        co.set_argument("--disable-gpu")
        co.set_user_agent(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        )

        page = ChromiumPage(addr_or_opts=co)
        page.set.load_mode.eager()  # не ждём все ресурсы
        page.set.timeouts(base=self.timeout)
        return page

    # ---------- парсинг карточки статьи в листинге ----------

    def _parse_card(self, card) -> Tuple[Optional[str], Optional[datetime]]:
        """
        card — блок из основной ленты:
          <div class="post-block-wrapper-latest ... blog-block-latest-single-item ...">

        Внутри:
          <h3 class="post-title"><a href="...">...</a></h3>
          <li class="slider-meta-date">Nov 14 2025</li>
        """
        # ссылка
        a_ele = card.ele('css:h3.post-title a') or card.ele('css:a.latest-post-block-thumbnail')
        if not a_ele:
            return None, None

        href = a_ele.attr("href") or ""
        if not href:
            return None, None
        if not href.startswith("http"):
            href = "https://asec.ahnlab.com" + href

        # отсекаем корневой /en или саму категорию
        if href.rstrip("/") in {
            "https://asec.ahnlab.com/en",
        }:
            return None, None

        # дата
        date_ele = card.ele('css:li.slider-meta-date')
        dt: Optional[datetime] = None
        if date_ele:
            date_text = (date_ele.text or "").strip()
            if date_text:
                dt = _parse_asec_date(date_text)

        return href, dt

    # ---------- сбор ссылок по одной категории ----------

    def _collect_links_from_category(
        self,
        page: ChromiumPage,
        category_url: str,
        since: datetime,
        until: Optional[datetime],
        seen_global: Set[str],
    ) -> list[tuple[str, Optional[datetime]]]:
        """
        Обходит /page/N/ для одной категории, собирает (url, dt),
        останавливаясь как только на странице появляются статьи старше since.
        """
        links: list[tuple[str, Optional[datetime]]] = []

        base = category_url.rstrip("/")

        for page_num in range(1, self.max_pages + 1):
            url = base if page_num == 1 else f"{base}/page/{page_num}/"
            logger.info("ASEC category %s — страница %s: %s", category_url, page_num, url)

            try:
                page.get(url, timeout=self.timeout)
            except Exception:
                page.stop_loading()
            time.sleep(2)

            # основная лента (без сайдбаров)
            main_container = page.ele('css:div.main-content-inner.category-layout-one')
            if not main_container:
                logger.info(
                    "Категория %s: контейнер основной ленты не найден на странице %s",
                    category_url,
                    page_num,
                )
                break

            cards = main_container.eles(
                'css:div.post-block-wrapper-latest'
            )
            if not cards:
                logger.info(
                    "Категория %s: на странице %s карточки не найдены, прерываем пагинацию.",
                    category_url,
                    page_num,
                )
                break

            page_added = 0
            oldest_on_page: Optional[datetime] = None

            for card in cards:
                post_url, dt = self._parse_card(card)
                if not post_url:
                    continue
                if post_url in seen_global:
                    continue

                dt_utc: Optional[datetime] = None
                if dt:
                    dt_utc = _utc(dt)

                    # обновляем минимальную дату на этой странице
                    if oldest_on_page is None or dt_utc < oldest_on_page:
                        oldest_on_page = dt_utc

                    # окно дат
                    if dt_utc < since:
                        # старая статья — в окно не попадает
                        continue
                    if until and dt_utc > until:
                        # слишком новая при наличии верхней границы
                        continue

                links.append((post_url, dt_utc))
                seen_global.add(post_url)
                page_added += 1

            logger.info(
                "Категория %s, страница %s: отобрано статей в окне %s",
                category_url,
                page_num,
                page_added,
            )

            # --- КЛЮЧЕВОЕ: стоп по дате ---
            # если на странице вообще есть дата и минимальная дата < since,
            # значит дальше будут только ещё более старые статьи -> останавливаемся
            if oldest_on_page and oldest_on_page < since:
                logger.info(
                    "Категория %s: достигнут предел по дате на странице %s "
                    "(min=%s < since=%s), дальше не идём.",
                    category_url,
                    page_num,
                    oldest_on_page.date(),
                    since.date(),
                )
                break

            # если в окно дат на странице ничего не попало — дальше листать нет смысла
            if page_added == 0:
                logger.info(
                    "Категория %s: на странице %s нет статей в окне дат, прекращаем пагинацию.",
                    category_url,
                    page_num,
                )
                break

            time.sleep(0.5)

        return links

    # ---------- основной метод ----------

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _utc(since)
        until = _utc(until) if until else None

        page = self._build_page()

        try:
            # 1) собираем ссылки из всех 4 категорий
            seen_global: Set[str] = set()
            all_links: list[tuple[str, Optional[datetime]]] = []

            for cat in self.categories:
                cat_links = self._collect_links_from_category(
                    page=page,
                    category_url=cat,
                    since=since,
                    until=until,
                    seen_global=seen_global,
                )
                all_links.extend(cat_links)

            if not all_links:
                logger.info("ASEC: в заданном окне дат ссылки не найдены.")
                return

            total = len(all_links)
            logger.info("ASEC: всего статей для обработки: %s", total)

            # 2) обрабатываем статьи по собранным ссылкам
            for idx, (url, dt_from_listing) in enumerate(all_links, start=1):
                try:
                    logger.info("[%s/%s] Загрузка статьи: %s", idx, total, url)

                    try:
                        page.get(url, timeout=self.timeout)
                    except Exception:
                        page.stop_loading()
                    time.sleep(1.0)

                    html = page.html
                    soup = parse_html(html)

                    published_at = extract_date(soup) or dt_from_listing or since
                    published_at = _utc(published_at)

                    if published_at < since:
                        logger.info(
                            "Статья старше окна: %s (%s)",
                            url,
                            published_at.date(),
                        )
                        continue
                    if until and published_at > until:
                        logger.info(
                            "Статья новее окна: %s (%s)",
                            url,
                            published_at.date(),
                        )
                        continue

                    title = extract_title(soup)
                    content = extract_main_text(
                        soup,
                        preferred_keywords=[
                            "entry-content",
                            "post",
                            "content",
                            "article",
                        ],
                    )

                    # фолбек, если текст короткий
                    if not content or len(content) < 300:
                        from bs4 import BeautifulSoup  # на всякий случай

                        paragraphs = [
                            p.get_text(" ", strip=True)
                            for p in soup.find_all("p")
                        ]
                        joined = "\n".join(paragraphs).strip()
                        if len(joined) > len(content or ""):
                            content = joined

                    if not content or len(content) < 300:
                        logger.info(
                            "Пустой/короткий текст, пропуск: %s",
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

                    logger.info("[%s/%s] Готово: %s", idx, total, title or url)

                except Exception:
                    logger.exception("Ошибка при обработке %s", url)
                    continue

        finally:
            try:
                page.quit()
            except Exception:
                logger.debug("Не удалось закрыть браузер", exc_info=True)
