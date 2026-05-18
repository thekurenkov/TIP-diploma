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


class BizoneLiveCollector(Collector):
    """
    Коллектор BI.ZONE blog через DrissionPage.

    Логика:
    1. Открываем страницу.
    2. В UI фильтре выбираем тематики "Группировки" и "Фишинг".
    3. Листаем вниз кнопкой "Показать еще" до достижения даты since.
    4. Парсим статьи.
    """

    name = "bizone_live"

    def __init__(
            self,
            listing_url: str | None = None,
            timeout: float = 20.0,
            max_load_more: int = 100,
    ):
        self.listing_url = listing_url or "https://bi.zone/expertise/blog/"
        self.timeout = timeout
        self.max_load_more = max_load_more

    def _build_page(self) -> ChromiumPage:
        co = ChromiumOptions()
        # False обязательно для работы Vue.js и прохождения проверок
        co.headless(True)
        co.auto_port()
        co.set_argument("--no-sandbox")
        co.set_argument("--disable-gpu")

        page = ChromiumPage(addr_or_opts=co)
        page.set.load_mode.normal()
        page.set.timeouts(base=self.timeout)
        return page

    def _parse_card(self, card) -> Tuple[Optional[str], Optional[datetime]]:
        """Парсит карточку (ссылка + дата)."""
        # Ссылка
        a_ele = card.ele("css:a.card-preview__title") or card.ele("css:a.card-preview__image")
        if not a_ele:
            return None, None

        href = a_ele.attr("href") or ""
        if not href.startswith("http"):
            href = "https://bi.zone" + href

        if "/expertise/blog/" not in href:
            return None, None

        # Дата
        dt: Optional[datetime] = None
        time_ele = card.ele("css:time.card-preview__date")

        if time_ele:
            iso = time_ele.attr("datetime")
            if iso:
                try:
                    dt = datetime.fromisoformat(iso)
                except ValueError:
                    pass

        return href, dt

    def _apply_ui_filters(self, page: ChromiumPage):
        """
        Находит фильтр по тематикам и активирует 'Группировки' и 'Фишинг'.
        """
        logger.info("Настройка фильтров...")

        try:
            # 1. Ищем кнопку/дропдаун "Тематика"
            # Используем поиск по тексту, это самый надежный способ для кнопок
            topic_filter = page.ele('text:Тематика', timeout=5)

            if not topic_filter:
                logger.warning("Кнопка 'Тематика' не найдена.")
                return

            # Кликаем, чтобы раскрыть
            logger.info("Открываем список 'Тематика'...")
            topic_filter.click()
            time.sleep(1)  # Ждем анимации раскрытия

            # 2. Кликаем по нужным тегам
            targets = ["Группировки", "Фишинг"]
            filters_applied = 0

            for target in targets:
                # Ищем элемент, СОДЕРЖАЩИЙ текст (не точное совпадение, чтобы игнорировать пробелы)
                # Ищем внутри открытого списка.
                try:
                    # Ждем появления элемента
                    btn = page.wait.ele_displayed(f'text:{target}', timeout=3)

                    if btn:
                        # ВАЖНО: Скроллим к элементу, если список длинный
                        btn.scroll.to_see()
                        time.sleep(0.2)
                        btn.click()
                        logger.info(f"Выбрано: {target}")
                        filters_applied += 1
                        time.sleep(0.5)
                    else:
                        logger.warning(f"Пункт '{target}' не найден в списке.")
                except Exception:
                    logger.warning(f"Не удалось кликнуть по '{target}'.")

            # 3. Закрываем фильтр (обычно клик по заголовку сворачивает список и применяет фильтр)
            if filters_applied > 0:
                logger.info("Применяем фильтры (закрываем список)...")
                topic_filter.click()

                # Ждем перезагрузки списка статей (AJAX)
                # Обычно старые карточки исчезают или появляются новые.
                time.sleep(3)
                page.wait.eles_loaded("css:.card-preview", timeout=10)
                logger.info("Список обновлен.")
            else:
                logger.warning("Не выбрано ни одной тематики.")

        except Exception as e:
            logger.warning(f"Ошибка при настройке фильтров: {e}")

    def _collect_links_from_listing(
            self,
            page: ChromiumPage,
            since: datetime,
            until: Optional[datetime],
    ) -> list[tuple[str, Optional[datetime]]]:

        links: list[tuple[str, Optional[datetime]]] = []
        seen: Set[str] = set()
        stop_by_age = False

        logger.info("Открываем листинг BI.ZONE: %s", self.listing_url)
        try:
            page.get(self.listing_url, retry=2)
        except Exception:
            pass

        # Ждем загрузки JS
        time.sleep(3)

        # --- ШАГ 1: ПРИМЕНЯЕМ ФИЛЬТРЫ ---
        self._apply_ui_filters(page)
        # --------------------------------

        # Проверяем, есть ли карточки после фильтрации
        cards = page.eles("css:.card-preview")
        logger.info(f"Найдено карточек после фильтрации: {len(cards)}")

        load_more_clicks = 0

        while True:
            # Обновляем список карточек
            cards = page.eles("css:.card-preview")
            current_count = len(cards)

            page_added = 0

            # Собираем ссылки
            for card in cards:
                url_post, dt = self._parse_card(card)

                if not url_post:
                    continue
                if url_post in seen:
                    continue

                # Дата
                dt_utc: Optional[datetime] = None
                if dt:
                    dt_utc = _utc(dt)
                    if until and dt_utc > until:
                        continue
                    if dt_utc < since:
                        logger.info(f"Статья старше окна: {dt_utc.date()}. Стоп.")
                        stop_by_age = True
                        break

                seen.add(url_post)
                links.append((url_post, dt_utc))
                page_added += 1

            logger.info(f"Добавлено новых статей: {page_added}")

            if stop_by_age:
                break

            # --- ПАГИНАЦИЯ ---
            if load_more_clicks >= self.max_load_more:
                logger.info("Лимит кликов.")
                break

            # Ищем кнопку "Показать еще"
            # В HTML это <a class="button button--transparent button--more">
            load_more_btn = page.ele("css:.button--more")

            # Проверяем видимость
            if not load_more_btn or not load_more_btn.states.is_displayed:
                logger.info("Кнопка 'Показать еще' не найдена или скрыта (конец списка).")
                break

            try:
                load_more_btn.scroll.to_see()
                time.sleep(0.5)
                load_more_btn.click()
                logger.info(f"Нажата 'Показать еще' ({load_more_clicks + 1})")
                load_more_clicks += 1

                # Ждем подгрузки
                wait_start = time.time()
                articles_increased = False
                while time.time() - wait_start < 15:
                    time.sleep(1)
                    new_count = len(page.eles("css:.card-preview"))
                    if new_count > current_count:
                        articles_increased = True
                        break

                if not articles_increased:
                    logger.warning("Новые карточки не появились после клика.")
                    break

            except Exception as e:
                logger.warning(f"Ошибка клика: {e}")
                break

        return links

    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        since = _utc(since)
        until = _utc(until) if until else None

        page = self._build_page()

        try:
            links_with_dates = self._collect_links_from_listing(page, since, until)

            if not links_with_dates:
                logger.info("BI.ZONE: подходящих статей не найдено.")
                return

            total = len(links_with_dates)
            logger.info(f"Сбор контента для {total} статей...")

            for idx, (url, dt_from_listing) in enumerate(links_with_dates, start=1):
                try:
                    logger.info(f"[{idx}/{total}] Загрузка: {url}")

                    page.get(url, timeout=self.timeout)

                    # Ждем заголовок
                    if not page.wait.ele_displayed("css:h1", timeout=10):
                        pass

                    html = page.html
                    soup = parse_html(html)

                    published_at = extract_date(soup) or dt_from_listing or since
                    published_at = _utc(published_at)

                    if published_at < since:
                        continue

                    title = extract_title(soup)

                    content = extract_main_text(
                        soup,
                        preferred_keywords=[
                            "article-detail__content",
                            "article__content",
                            "content"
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