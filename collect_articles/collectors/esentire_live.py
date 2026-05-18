from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Iterable, Optional, Set, Tuple
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse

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
)

logger = logging.getLogger(__name__)


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class EsentireLiveCollector(Collector):
    """
    Коллектор eSentire через отрисованный листинг.

    Требования:
      - Сначала собираем статьи из:
          https://www.esentire.com/resources/blog?blogType%5B%5D=Attacks/Breaches
        затем из:
          https://www.esentire.com/resources/blog?blogType%5B%5D=Threat%20Intelligence
      - Пагинация:
          https://www.esentire.com/resources/blog/p2?blogType[0]=Threat+Intelligence
          https://www.esentire.com/resources/blog/p3?blogType[0]=Threat+Intelligence
        и аналогично для Attacks/Breaches.
      - На листинге нет дат → для каждой статьи сразу открываем сам пост,
        вытаскиваем дату и:
          * если дата < since → прекращаем обход этой категории (дальше по страницам не идём);
          * если дата > until (если задано) → просто пропускаем;
          * всё, что в окне [since, until], — парсим и сохраняем.
    """

    name = "esentire_live"

    def __init__(
        self,
        listing_urls: Optional[list[str]] = None,
        timeout: float = 20.0,
        max_pages: int = 100,
    ):
        # порядок важен: сначала Attacks/Breaches, потом Threat Intelligence
        self.listing_urls = listing_urls or [
            "https://www.esentire.com/resources/blog?blogType%5B%5D=Attacks/Breaches",
            "https://www.esentire.com/resources/blog?blogType%5B%5D=Threat%20Intelligence",
        ]
        self.timeout = timeout
        self.max_pages = max_pages
        self.session = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": "collect-articles/0.1"},
            follow_redirects=True,
        )

    # ---------- DrissionPage ----------

    def _build_page(self) -> ChromiumPage:
        co = ChromiumOptions()
        # headless-режим, чтобы не всплывало окно браузера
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

    # ---------- построение URL пагинации ----------

    def _make_page_url(self, base_url: str, page_num: int) -> str:
        """
        Из базового URL листинга вида:
          https://www.esentire.com/resources/blog?blogType%5B%5D=Threat%20Intelligence
        делаем:
          p2: https://www.esentire.com/resources/blog/p2?blogType[0]=Threat+Intelligence
        и т.п.
        """
        if page_num == 1:
            return base_url

        parsed = urlparse(base_url)
        qs = parse_qs(parsed.query)

        # вытаскиваем значения blogType* (blogType[], blogType[0], blogType и т.п.)
        type_values = None
        for key, vals in qs.items():
            if key.startswith("blogType"):
                type_values = vals
                break

        # путь /resources/blog -> /resources/blog/pN
        path = parsed.path.rstrip("/") + f"/p{page_num}"

        if type_values:
            new_q = {}
            for idx, val in enumerate(type_values):
                new_q[f"blogType[{idx}]"] = val
            query_str = urlencode(new_q, doseq=True)
        else:
            # на всякий случай — если что-то изменится
            query_str = parsed.query

        new_parsed = parsed._replace(path=path, query=query_str)
        return urlunparse(new_parsed)

    # ---------- вытаскиваем ссылки статей с конкретной страницы листинга ----------

    def _extract_page_links(self, page: ChromiumPage) -> list[str]:
        anchors = page.eles(
            'css:a[href^="/blog/"], a[href^="https://www.esentire.com/blog/"]'
        )
        links: list[str] = []
        seen: Set[str] = set()

        for a in anchors:
            href = a.attr("href") or ""
            if not href:
                continue

            # нормализуем в абсолютный URL
            if href.startswith("http"):
                full = href
            else:
                full = "https://www.esentire.com" + href

            # только реальные статьи
            parsed = urlparse(full)
            if not parsed.path.startswith("/blog/"):
                continue
            if parsed.path.rstrip("/") == "/blog":
                continue

            if full in seen:
                continue
            seen.add(full)
            links.append(full)

        return links

    # ---------- основной метод ----------

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _utc(since)
        until = _utc(until) if until else None

        page = self._build_page()
        seen_articles: Set[str] = set()

        try:
            # сначала Attacks/Breaches, потом Threat Intelligence
            for listing_url in self.listing_urls:
                logger.info("Начинаем обход категории eSentire: %s", listing_url)
                stop_category = False

                for page_num in range(1, self.max_pages + 1):
                    if stop_category:
                        break

                    page_url = self._make_page_url(listing_url, page_num)
                    logger.info(
                        "Листинг eSentire %s — страница %s: %s",
                        listing_url,
                        page_num,
                        page_url,
                    )

                    try:
                        page.get(page_url, timeout=self.timeout)
                    except Exception:
                        page.stop_loading()
                    time.sleep(2)

                    links_on_page = self._extract_page_links(page)
                    if not links_on_page:
                        logger.info(
                            "На странице %s для %s нет ссылок на статьи, прекращаем обход категории.",
                            page_num,
                            listing_url,
                        )
                        break

                    logger.info(
                        "Страница %s для %s: найдено ссылок %s",
                        page_num,
                        listing_url,
                        len(links_on_page),
                    )

                    for url in links_on_page:
                        if url in seen_articles:
                            continue
                        seen_articles.add(url)

                        try:
                            logger.info("Обработка статьи: %s", url)
                            resp = self.session.get(url)
                            if resp.status_code >= 400:
                                logger.info(
                                    "Пропуск %s: HTTP %s", url, resp.status_code
                                )
                                continue

                            soup = parse_html(resp.text)
                            published_at = extract_date(soup)
                            if not published_at:
                                # если дату вытащить не удалось — считаем её минимальной,
                                # но категорию не останавливаем, просто пропускаем статью
                                logger.info(
                                    "Не удалось извлечь дату для %s, пропуск.",
                                    url,
                                )
                                continue

                            published_at = _utc(published_at)

                            # если статья старше окна — останавливаем обход ЭТОЙ категории
                            if published_at < since:
                                logger.info(
                                    "Статья старше окна (%s < %s), "
                                    "останавливаем обход категории %s.",
                                    published_at.date(),
                                    since.date(),
                                    listing_url,
                                )
                                stop_category = True
                                break

                            if until and published_at > until:
                                logger.info(
                                    "Статья новее верхней границы (%s > %s), пропуск %s.",
                                    published_at.date(),
                                    until.date(),
                                    url,
                                )
                                continue

                            title = extract_title(soup)
                            content = extract_main_text(
                                soup,
                                preferred_keywords=[
                                    "article",
                                    "content",
                                    "blog",
                                    "body",
                                ],
                            )

                            if not content or len(content) < 400:
                                paragraphs = [
                                    p.get_text(" ", strip=True)
                                    for p in soup.find_all("p")
                                ]
                                merged = "\n".join(paragraphs).strip()
                                if len(merged) > len(content or ""):
                                    content = merged

                            if not content or len(content) < 300:
                                logger.info(
                                    "Слишком мало текста, пропуск %s", url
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
                                "Сохранена статья: %s (%s)",
                                title or url,
                                published_at.date(),
                            )
                            time.sleep(0.2)
                        except Exception:
                            logger.exception(
                                "Ошибка при обработке статьи %s", url
                            )
                            continue

        finally:
            try:
                page.quit()
            except Exception:
                logger.debug("Не удалось корректно закрыть браузер", exc_info=True)
