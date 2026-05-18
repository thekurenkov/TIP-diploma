# Обзор пайплайна сбора статей

## Зачем и чем собирам
- Цель: регулярно стягивать новые материалы по безопасности из набора источников и класть их в одну БД.
- Инструменты: Python 3 + SQLAlchemy (ORM), APScheduler (периодический запуск), DrissionPage (headless Chromium для динамических сайтов), httpx (обычные запросы), BeautifulSoup + regex для парсинга HTML.
- Формат данных в коде: `ArticlePayload` (см. `collect_articles/schemas.py`) с полями `external_id`, `title`, `content`, `published_at`, `url`, `raw`.

### Коротко про DrissionPage
- Это обертка над Chromium/Chrome DevTools, похожая на Playwright/Selenium, но с упором на быстрые селекторы (`ele`, `eles`) и удобные таймауты.
- Мы включаем headless-режим, `--no-sandbox`, `--disable-gpu`, задаем user-agent и `auto_port()`, чтобы не конфликтовать с уже запущенными экземплярами.
- Применяем для сайтов, где нужен рендер JS, кнопки “Show more” или прокрутка (в большинстве `*_live` коллекторов).
- Шаблон использования: собрать ссылки на листинге → открыть каждую, дождаться загрузки (`page.set.timeouts(base=20)` в большинстве) → взять `page.html` или `ele(...).text`, дальше парсить обычными инструментами.
- После обхода стараемся вызывать `page.quit()` в `finally`, чтобы не оставлять подвисших процессов Chromium.

## Поток выполнения (от запуска до записи в БД)
1) Запуск (`python -m collect_articles --mode once|schedule` или `.\run.ps1`):
   - читаются настройки из env (`DATABASE_URL`, `INTERVAL_HOURS`, `LOOKBACK_YEARS`);
   - настраивается логирование.
2) `run_collectors()` (`collect_articles/service.py`):
   - `init_db()` создаёт таблицы, открывается сессия БД;
   - вычисляется временное окно: `default_since = now - lookback_years` (по умолчанию 3 года), `until = now`.
3) Для каждого коллектора из `ALL_COLLECTORS` (`collect_articles/collectors/__init__.py`):
   - читается состояние в `collector_state`; если записи нет — создаётся;
   - берётся `since = last_published_at` из состояния либо `default_since`;
   - вызывается `collector.fetch(since, until)` — генератор `ArticlePayload`.
4) Каждая статья проходит `_insert_article()`:
   - дата приводится к UTC;
   - попытка вставки с `ON CONFLICT DO NOTHING` по (`source`, `external_id`) — дубликаты игнорируются;
   - считается число вставленных строк.
5) После обхода источника обновляется `collector_state.last_run_at` и максимальная `last_published_at`, изменения коммитятся.
6) В режиме `schedule` APScheduler (`collect_articles/scheduler.py`) запускает этот цикл раз в `INTERVAL_HOURS` (по умолчанию 4 ч), первый прогон идёт сразу.

## Что лежит в БД (PostgreSQL по умолчанию)
- Таблица `articles` (`collect_articles/models.py`):
  - `id` (PK), `source` (строка ≤64), `external_id` (≤512), `title` (≤1024), `url` (≤2048), `content` (TEXT), `published_at` (UTC, индекс), `fetched_at` (UTC now по умолчанию), `raw` (JSON, опционально).
  - Ограничения: `UNIQUE (source, external_id)`; индекс `ix_articles_source_published` по `source, published_at`.
- Таблица `collector_state`:
  - `source` (PK), `last_run_at`, `last_published_at` (обе datetime с TZ, могут быть NULL).
  - Используется для инкрементального обхода и для вычисления `since` на следующих запусках.
- Подключение: `DATABASE_URL` (по умолчанию `postgresql+psycopg://postgres:postgres@localhost:60000/articles`, см. `run.ps1` и `docker-compose.yml`).

## Как работают коллекторы
- Общий контракт: класс наследует `Collector` и реализует `fetch(since, until) -> Iterable[ArticlePayload]`.
- Типовой алгоритм:
  1. Открыть листинг (страницу каталога постов), собирать ссылки, убирая дубликаты.
  2. Остановить пагинацию, если дошли до дат старше `since` или карточки кончились.
  3. Для каждой ссылки загрузить HTML (DrissionPage для сайтов с JS или `httpx` для статичных) и распарсить:
     - даты: `utils/html_parse.extract_date()` ищет `meta property="article:published_time"`, теги `<time>`, ISO-дату в тексте; для русских дат есть частные парсеры в конкретных коллекторах;
     - заголовок: `extract_title()` (title/h1);
     - основной текст: `extract_main_text()` — берёт `<article>` или самые длинные блоки `<div>/<section>`;
     - canonical: `extract_canonical()`.
  4. Пропустить материалы, уходящие за окно [since, until], и короткие тексты (<~300 символов в большинстве коллекторов).
  5. Отдать `ArticlePayload` с `external_id` обычно равным каноническому URL.
- Ошибки внутри конкретной статьи приводят к `logger.exception` и continue; весь источник при падении помечается `error=True`, но цикл продолжается.

## Какие источники покрываем (name -> базовый листинг, основной подход)
- `f6` → https://www.f6.ru/blog/ — DrissionPage, прокрутка вниз и кнопка пагинации, парсинг русских дат.
- `rapid7_live` → https://www.rapid7.com/blog/tag/research/ — DrissionPage, перелистывание /page/N, парсинг дат из текста/meta.
- `welive_live` → https://www.welivesecurity.com/en/eset-research/ — DrissionPage.
- `fortinet_live` → https://www.fortinet.com/blog/threat-research — DrissionPage.
- `cyble_live` → https://cyble.com/blog — DrissionPage.
- `cyble_threat_actor_live` → https://cyble.com/threat-actor-profiles/ — DrissionPage, особая пагинация с `?e-page-XXXX`.
- `trellix_live` → https://www.trellix.com/blogs/research/ — DrissionPage.
- `symantec_live` → https://www.security.com/threat-intelligence — DrissionPage.
- `checkpoint_live` → https://research.checkpoint.com/latest-publications/ — DrissionPage.
- `asec_live` → https://asec.ahnlab.com/en/category/... — DrissionPage, обход нескольких категорий.
- `thedfir_live` → https://thedfirreport.com — DrissionPage, пагинация /page/N.
- `ptsecurity_live` → https://www.ptsecurity.com/research/pt-esc-threat-intelligence/ — DrissionPage.
- `securelist_live` → https://securelist.ru/all — DrissionPage.
- `bizone_live` → https://bi.zone/expertise/blog/ — DrissionPage.
- `rt_solar_live` → https://rt-solar.ru/solar-4rays/blog/ — DrissionPage.
- `trendmicro_live` → https://www.trendmicro.com/en_us/research.html — DrissionPage для листинга, httpx для самих статей.
- `threatfabric_live` → https://www.threatfabric.com/blogs — DrissionPage.
- `huntio_live` → https://hunt.io/blog — DrissionPage для кнопки “Show More”, httpx для статей.
- `esentire_live` → https://www.esentire.com/resources/blog?... — DrissionPage для листинга, httpx для статей, разная пагинация по категориям.

## Настройки и запуск
- Env:
  - `DATABASE_URL` — DSN к Postgres/другой БД.
  - `INTERVAL_HOURS` — шаг планировщика (4 по умолчанию).
  - `LOOKBACK_YEARS` — сколько лет брать назад при первом/без state запуске (3 по умолчанию).
- `run.ps1` готовит venv, ставит зависимости, поднимает Postgres из `docker-compose.yml` (порт 60000), устанавливает `DATABASE_URL` и запускает `python -m collect_articles --mode once`.
- Для продакшена можно запускать `python -m collect_articles --mode schedule` (см. `__main__.py`), чтобы APScheduler держал цикл.

## Кратко про надёжность
- Все даты приводятся к UTC `_ensure_utc()` перед записью.
- Дедупликация через `UNIQUE (source, external_id)`, поэтому idempotent‑перезапуски безопасны.
- При ошибке отдельной статьи — откат текущей транзакции и переход к следующей; при ошибке fetch всего источника состояние (`last_run_at`) фиксируется, чтобы не застревать.
