from __future__ import annotations

import re
from typing import Any, Iterable

import sqlalchemy as sa
from flask import Flask, abort, redirect, render_template_string, request, url_for

from collect_articles.db import init_db as init_collect_db
from process_articles.db import get_engine, init_db as init_process_db


MAX_LIMIT = 500
HASH_LENGTHS = {32, 40, 56, 64, 96, 128}
_ZERO_WIDTH_TRANSLATION = str.maketrans("", "", "\u200b\u200c\u200d\u2060\ufeff")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1F\x7F]+")
_SPLIT_TERMS_RE = re.compile(r"[\s,;]+")
_STRIP_TOKEN_CHARS = "\"'`<>[](){}"


BASE_TEMPLATE = """
<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{{ title }}</title>
  <style>
    :root {
      --bg: #f4efe6;
      --paper: #fffaf2;
      --line: #d8c9af;
      --ink: #1f2933;
      --accent: #0b7285;
      --accent-strong: #9c4221;
      --muted: #5b6670;
      --warn: #b54708;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: "IBM Plex Sans", "Source Sans Pro", "Segoe UI", sans-serif;
      color: var(--ink);
      background:
        radial-gradient(circle at 15% 10%, #f6dcbf 0%, transparent 35%),
        radial-gradient(circle at 85% 15%, #c8e6e9 0%, transparent 30%),
        var(--bg);
      min-height: 100vh;
    }
    .topbar {
      position: sticky;
      top: 0;
      z-index: 5;
      border-bottom: 1px solid var(--line);
      background: rgba(255, 250, 242, 0.92);
      backdrop-filter: blur(8px);
    }
    .topbar nav {
      max-width: 1200px;
      margin: 0 auto;
      padding: 0.85rem 1rem;
      display: flex;
      gap: 0.75rem;
      align-items: center;
      flex-wrap: wrap;
    }
    .brand {
      font-family: "Space Grotesk", "Avenir Next", sans-serif;
      font-weight: 700;
      margin-right: 0.5rem;
      color: var(--accent-strong);
      letter-spacing: 0.03em;
    }
    .nav-link {
      text-decoration: none;
      color: var(--accent);
      border: 1px solid transparent;
      border-radius: 999px;
      padding: 0.35rem 0.75rem;
      font-size: 0.95rem;
    }
    .nav-link:hover {
      border-color: var(--line);
      background: #fff;
    }
    main {
      max-width: 1200px;
      margin: 1rem auto 2rem auto;
      padding: 0 1rem;
    }
    .panel {
      background: var(--paper);
      border: 1px solid var(--line);
      border-radius: 14px;
      box-shadow: 0 8px 24px rgba(50, 40, 20, 0.08);
      padding: 1rem;
      margin-bottom: 1rem;
    }
    h1 {
      margin: 0 0 0.75rem 0;
      font-family: "Space Grotesk", "Avenir Next", sans-serif;
      letter-spacing: 0.01em;
      font-size: 1.7rem;
    }
    h2 {
      margin: 0 0 0.6rem 0;
      font-family: "Space Grotesk", "Avenir Next", sans-serif;
      font-size: 1.15rem;
    }
    form.filters {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(170px, 1fr));
      gap: 0.55rem;
      align-items: end;
    }
    label {
      display: flex;
      flex-direction: column;
      gap: 0.25rem;
      font-size: 0.86rem;
      color: var(--muted);
    }
    input, select, button {
      font: inherit;
      padding: 0.45rem 0.55rem;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fff;
      color: var(--ink);
    }
    button {
      cursor: pointer;
      background: var(--accent);
      color: #fff;
      border-color: var(--accent);
      transition: transform 0.08s ease;
    }
    button:hover { transform: translateY(-1px); }
    .hint {
      color: var(--muted);
      font-size: 0.9rem;
      margin-top: 0.35rem;
    }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.92rem;
    }
    th, td {
      border-bottom: 1px solid #eadfce;
      padding: 0.48rem;
      text-align: left;
      vertical-align: top;
    }
    th {
      color: #4a5562;
      font-weight: 600;
      background: #f9f4ec;
      position: sticky;
      top: 53px;
      z-index: 2;
    }
    a { color: var(--accent); }
    .mono {
      font-family: "JetBrains Mono", "Consolas", monospace;
      font-size: 0.84rem;
      white-space: normal;
      overflow-wrap: anywhere;
      word-break: break-word;
    }
    .badge {
      display: inline-block;
      border: 1px solid var(--line);
      border-radius: 999px;
      padding: 0.1rem 0.45rem;
      font-size: 0.75rem;
      background: #fff;
    }
    .badge.warn {
      border-color: #f5cc85;
      background: #fff3db;
      color: var(--warn);
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));
      gap: 0.8rem;
    }
    .kv {
      display: grid;
      grid-template-columns: 130px 1fr;
      gap: 0.35rem;
      margin-bottom: 0.3rem;
      font-size: 0.9rem;
    }
    .kv strong { color: #47515b; }
    .kv span {
      overflow-wrap: anywhere;
      word-break: break-word;
    }
    ul.flat {
      margin: 0;
      padding-left: 1.1rem;
    }
    .empty {
      color: var(--muted);
      font-style: italic;
    }
    @media (max-width: 768px) {
      th { top: 98px; }
      .kv { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <header class="topbar">
    <nav>
      <span class="brand">Панель APT-аналитики</span>
      <a class="nav-link" href="{{ url_for('articles_view') }}">Статьи</a>
      <a class="nav-link" href="{{ url_for('processed_view') }}">Обработанные данные</a>
      <a class="nav-link" href="{{ url_for('profiles_view') }}">Профили APT</a>
    </nav>
  </header>
  <main>
    {{ body | safe }}
  </main>
</body>
</html>
"""


def _render(title: str, body: str, **context: Any):
    return render_template_string(
        BASE_TEMPLATE,
        title=title,
        body=render_template_string(body, **context),
    )


def _sanitize_limit(value: str | None, default: int = 100) -> int:
    if not value:
        return default
    try:
        parsed = int(value)
    except ValueError:
        return default
    return max(1, min(parsed, MAX_LIMIT))


def _array_to_text(items: Any) -> str:
    if not items:
        return ""
    if isinstance(items, list):
        return ", ".join(str(x) for x in items)
    return str(items)


def _normalize_int_list(values: Iterable[Any]) -> list[int]:
    output: list[int] = []
    seen = set()
    for value in values:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            continue
        if parsed in seen:
            continue
        seen.add(parsed)
        output.append(parsed)
    return output


def _build_search_terms(query: str) -> list[str]:
    base = _normalize_search_query(query)
    if not base:
        return []

    terms: list[str] = [base]
    seen = {base.casefold()}

    for token in _SPLIT_TERMS_RE.split(base):
        normalized = token.strip(_STRIP_TOKEN_CHARS)
        if len(normalized) < 3:
            continue
        key = normalized.casefold()
        if key in seen:
            continue
        seen.add(key)
        terms.append(normalized)

    for hash_term in _extract_hash_terms(base):
        key = hash_term.casefold()
        if key in seen:
            continue
        seen.add(key)
        terms.append(hash_term)

    return terms


def _normalize_search_query(query: str) -> str:
    cleaned = query.translate(_ZERO_WIDTH_TRANSLATION)
    cleaned = _CONTROL_CHARS_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def _normalize_hash_term(value: str) -> str | None:
    compact = re.sub(r"[^0-9a-fA-F]", "", value).lower()
    if len(compact) not in HASH_LENGTHS:
        return None
    if not any(ch.isdigit() for ch in compact):
        return None
    return compact


def _extract_hash_terms(query: str) -> list[str]:
    terms: list[str] = []
    seen = set()

    def _push(raw: str) -> None:
        normalized = _normalize_hash_term(raw)
        if not normalized or normalized in seen:
            return
        seen.add(normalized)
        terms.append(normalized)

    for token in _SPLIT_TERMS_RE.split(query):
        trimmed = token.strip(_STRIP_TOKEN_CHARS)
        if trimmed:
            _push(trimmed)

    _push(query)
    return terms


def create_app() -> Flask:
    init_collect_db()
    init_process_db()

    app = Flask(__name__)
    engine = get_engine()

    metadata = sa.MetaData()
    articles = sa.Table("articles", metadata, autoload_with=engine)
    processed = sa.Table("processed_data", metadata, autoload_with=engine)
    profiles = sa.Table("apt_profiles", metadata, autoload_with=engine)

    @app.get("/")
    def index():
        return redirect(url_for("profiles_view"))

    @app.get("/articles")
    def articles_view():
        q = (request.args.get("q") or "").strip()
        source_filter = (request.args.get("source") or "").strip()
        processed_filter = (request.args.get("processed") or "all").strip().lower()
        limit = _sanitize_limit(request.args.get("limit"), default=100)

        conditions = []
        if source_filter:
            conditions.append(articles.c.source == source_filter)

        if processed_filter == "yes":
            conditions.append(articles.c.is_processed.is_(True))
        elif processed_filter == "no":
            conditions.append(articles.c.is_processed.is_(False))

        if q:
            pattern = f"%{q}%"
            conditions.append(
                sa.or_(
                    articles.c.title.ilike(pattern),
                    articles.c.url.ilike(pattern),
                    articles.c.content.ilike(pattern),
                )
            )

        stmt = (
            sa.select(
                articles.c.id,
                articles.c.source,
                articles.c.title,
                articles.c.url,
                articles.c.published_at,
                articles.c.is_processed,
                articles.c.processed_at,
            )
            .order_by(articles.c.published_at.desc().nullslast(), articles.c.id.desc())
            .limit(limit)
        )
        if conditions:
            stmt = stmt.where(sa.and_(*conditions))

        with engine.connect() as conn:
            rows = list(conn.execute(stmt).mappings().all())
            sources = list(
                conn.execute(
                    sa.select(articles.c.source).distinct().order_by(articles.c.source.asc())
                ).scalars().all()
            )

        body = """
        <section class="panel">
          <h1>Статьи</h1>
          <form class="filters" method="get">
            <label>Поиск
              <input type="text" name="q" value="{{ q }}" placeholder="заголовок / url / текст" />
            </label>
            <label>Источник
              <select name="source">
                <option value="">Все</option>
                {% for src in sources %}
                  <option value="{{ src }}" {% if src == source_filter %}selected{% endif %}>{{ src }}</option>
                {% endfor %}
              </select>
            </label>
            <label>Обработано
              <select name="processed">
                <option value="all" {% if processed_filter == 'all' %}selected{% endif %}>Все</option>
                <option value="yes" {% if processed_filter == 'yes' %}selected{% endif %}>Да</option>
                <option value="no" {% if processed_filter == 'no' %}selected{% endif %}>Нет</option>
              </select>
            </label>
            <label>Лимит
              <input type="number" name="limit" value="{{ limit }}" min="1" max="500" />
            </label>
            <button type="submit">Применить</button>
          </form>
          <p class="hint">Строк: {{ rows|length }}</p>
        </section>

        <section class="panel">
          {% if rows %}
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>Источник</th>
                <th>Заголовок</th>
                <th>Опубликовано</th>
                <th>Обработано</th>
                <th>Ссылки</th>
              </tr>
            </thead>
            <tbody>
              {% for row in rows %}
              <tr>
                <td class="mono">{{ row.id }}</td>
                <td>{{ row.source }}</td>
                <td>{{ row.title }}</td>
                <td>{{ row.published_at }}</td>
                <td>
                  {% if row.is_processed %}
                    <span class="badge">да</span>
                  {% else %}
                    <span class="badge warn">нет</span>
                  {% endif %}
                </td>
                <td>
                  <a href="{{ row.url }}" target="_blank" rel="noreferrer">источник</a>
                  |
                  <a href="{{ url_for('processed_view', article_id=row.id) }}">обработка</a>
                </td>
              </tr>
              {% endfor %}
            </tbody>
          </table>
          {% else %}
            <p class="empty">Нет статей по текущим фильтрам.</p>
          {% endif %}
        </section>
        """

        return _render(
            "Статьи",
            body,
            rows=rows,
            q=q,
            source_filter=source_filter,
            sources=sources,
            processed_filter=processed_filter,
            limit=limit,
        )

    @app.get("/processed")
    def processed_view():
        q = _normalize_search_query(request.args.get("q") or "")
        apt = (request.args.get("apt") or "").strip()
        suspicious = (request.args.get("suspicious") or "all").strip().lower()
        article_id_raw = (request.args.get("article_id") or "").strip()
        limit = _sanitize_limit(request.args.get("limit"), default=100)

        conditions = []

        if apt:
            conditions.append(processed.c.apt_name.ilike(f"%{apt}%"))

        if suspicious == "yes":
            conditions.append(processed.c.is_suspicious.is_(True))
        elif suspicious == "no":
            conditions.append(processed.c.is_suspicious.is_(False))

        if article_id_raw:
            try:
                article_id = int(article_id_raw)
                conditions.append(processed.c.article_id == article_id)
            except ValueError:
                pass

        if q:
            term_conditions = []
            for term in _build_search_terms(q):
                pattern = f"%{term}%"
                term_or_conditions = [
                    processed.c.apt_name.ilike(pattern),
                    processed.c.raw_apt_name.ilike(pattern),
                    sa.cast(processed.c.ioc_hash, sa.Text).ilike(pattern),
                    sa.cast(processed.c.ioc_domain, sa.Text).ilike(pattern),
                    sa.cast(processed.c.ioc_ip, sa.Text).ilike(pattern),
                    sa.cast(processed.c.ioc_email, sa.Text).ilike(pattern),
                    sa.cast(processed.c.ioc_url, sa.Text).ilike(pattern),
                    sa.cast(processed.c.cve_ids, sa.Text).ilike(pattern),
                    articles.c.title.ilike(pattern),
                ]
                hash_term = _normalize_hash_term(term)
                if hash_term:
                    term_or_conditions.append(processed.c.ioc_hash.any(hash_term))

                term_conditions.append(
                    sa.or_(*term_or_conditions)
                )
            if term_conditions:
                conditions.append(sa.or_(*term_conditions))

        stmt = (
            sa.select(
                processed.c.id,
                processed.c.article_id,
                processed.c.apt_name,
                processed.c.raw_apt_name,
                processed.c.ioc_hash,
                processed.c.ioc_ip,
                processed.c.ioc_domain,
                processed.c.ioc_email,
                processed.c.ioc_url,
                processed.c.cve_ids,
                processed.c.malware_tools,
                processed.c.countries,
                processed.c.organizations,
                processed.c.industries,
                processed.c.is_suspicious,
                processed.c.suspicious_reasons,
                processed.c.created_at,
                articles.c.title.label("article_title"),
                articles.c.url.label("article_url"),
                articles.c.source.label("article_source"),
            )
            .select_from(processed.outerjoin(articles, processed.c.article_id == articles.c.id))
            .order_by(processed.c.created_at.desc().nullslast(), processed.c.id.desc())
            .limit(limit)
        )

        if conditions:
            stmt = stmt.where(sa.and_(*conditions))

        with engine.connect() as conn:
            rows = list(conn.execute(stmt).mappings().all())

        body = """
        <section class="panel">
          <h1>Обработанные данные</h1>
          <form class="filters" method="get">
            <label>Поиск
              <input type="text" name="q" value="{{ q }}" placeholder="APT / IoC / CVE / статья" />
            </label>
            <label>Название APT
              <input type="text" name="apt" value="{{ apt }}" placeholder="APT28" />
            </label>
            <label>Сомнительность
              <select name="suspicious">
                <option value="all" {% if suspicious == 'all' %}selected{% endif %}>Все</option>
                <option value="yes" {% if suspicious == 'yes' %}selected{% endif %}>Да</option>
                <option value="no" {% if suspicious == 'no' %}selected{% endif %}>Нет</option>
              </select>
            </label>
            <label>ID статьи
              <input type="text" name="article_id" value="{{ article_id_raw }}" />
            </label>
            <label>Лимит
              <input type="number" name="limit" value="{{ limit }}" min="1" max="500" />
            </label>
            <button type="submit">Применить</button>
          </form>
          <p class="hint">Строк: {{ rows|length }}</p>
        </section>

        <section class="panel">
          {% if rows %}
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>APT</th>
                <th>Статья</th>
                <th>IOC/CVE</th>
                <th>Поля профиля</th>
                <th>Флаги</th>
              </tr>
            </thead>
            <tbody>
              {% for row in rows %}
              <tr>
                <td class="mono">{{ row.id }}</td>
                <td>
                  <a href="{{ url_for('profiles_view', q=row.apt_name) }}">{{ row.apt_name }}</a>
                  {% if row.raw_apt_name and row.raw_apt_name != row.apt_name %}
                    <div class="hint">исходное: {{ row.raw_apt_name }}</div>
                  {% endif %}
                </td>
                <td>
                  <div class="mono">{{ row.article_id }}</div>
                  <div>{{ row.article_title or '-' }}</div>
                  {% if row.article_url %}
                    <a href="{{ row.article_url }}" target="_blank" rel="noreferrer">источник</a>
                  {% endif %}
                </td>
                <td class="mono">
                  {% if row.ioc_domain %}<div><strong>домен:</strong> {{ row.ioc_domain|join(', ') }}</div>{% endif %}
                  {% if row.ioc_ip %}<div><strong>IP:</strong> {{ row.ioc_ip|join(', ') }}</div>{% endif %}
                  {% if row.ioc_hash %}<div><strong>хэш:</strong> {{ row.ioc_hash|join(', ') }}</div>{% endif %}
                  {% if row.ioc_email %}<div><strong>почта:</strong> {{ row.ioc_email|join(', ') }}</div>{% endif %}
                  {% if row.ioc_url %}<div><strong>URL:</strong> {{ row.ioc_url|join(', ') }}</div>{% endif %}
                  {% if row.cve_ids %}<div><strong>CVE:</strong> {{ row.cve_ids|join(', ') }}</div>{% endif %}
                </td>
                <td>
                  {% if row.malware_tools %}<div><strong>ПО/инструменты:</strong> {{ row.malware_tools|join(', ') }}</div>{% endif %}
                  {% if row.countries %}<div><strong>страны:</strong> {{ row.countries|join(', ') }}</div>{% endif %}
                  {% if row.organizations %}<div><strong>организации:</strong> {{ row.organizations|join(', ') }}</div>{% endif %}
                  {% if row.industries %}<div><strong>отрасли:</strong> {{ row.industries|join(', ') }}</div>{% endif %}
                </td>
                <td>
                  {% if row.is_suspicious %}
                    <span class="badge warn">сомнительно</span>
                    {% if row.suspicious_reasons %}
                      <div class="hint">{{ row.suspicious_reasons|join(', ') }}</div>
                    {% endif %}
                  {% else %}
                    <span class="badge">чисто</span>
                  {% endif %}
                </td>
              </tr>
              {% endfor %}
            </tbody>
          </table>
          {% else %}
            <p class="empty">Нет обработанных строк по текущим фильтрам.</p>
          {% endif %}
        </section>
        """

        return _render(
            "Обработанные данные",
            body,
            rows=rows,
            q=q,
            apt=apt,
            suspicious=suspicious,
            article_id_raw=article_id_raw,
            limit=limit,
        )

    @app.get("/profiles")
    def profiles_view():
        q = (request.args.get("q") or "").strip()
        country = (request.args.get("country") or "").strip()
        industry = (request.args.get("industry") or "").strip()
        limit = _sanitize_limit(request.args.get("limit"), default=100)

        conditions = []
        if q:
            conditions.append(profiles.c.apt_name.ilike(f"%{q}%"))
        if country:
            conditions.append(sa.cast(profiles.c.countries, sa.Text).ilike(f"%{country}%"))
        if industry:
            conditions.append(sa.cast(profiles.c.industries, sa.Text).ilike(f"%{industry}%"))

        stmt = (
            sa.select(
                profiles.c.id,
                profiles.c.apt_name,
                profiles.c.processed_rows_count,
                profiles.c.countries,
                profiles.c.industries,
                profiles.c.last_seen_at,
                profiles.c.updated_at,
            )
            .order_by(profiles.c.updated_at.desc().nullslast(), profiles.c.id.desc())
            .limit(limit)
        )
        if conditions:
            stmt = stmt.where(sa.and_(*conditions))

        with engine.connect() as conn:
            rows = list(conn.execute(stmt).mappings().all())

        body = """
        <section class="panel">
          <h1>Профили APT</h1>
          <form class="filters" method="get">
            <label>Название APT
              <input type="text" name="q" value="{{ q }}" placeholder="APT28 / Lazarus" />
            </label>
            <label>Страна
              <input type="text" name="country" value="{{ country }}" placeholder="Россия" />
            </label>
            <label>Отрасль
              <input type="text" name="industry" value="{{ industry }}" placeholder="Финансы" />
            </label>
            <label>Лимит
              <input type="number" name="limit" value="{{ limit }}" min="1" max="500" />
            </label>
            <button type="submit">Применить</button>
          </form>
          <p class="hint">Строк: {{ rows|length }}</p>
        </section>

        <section class="panel">
          {% if rows %}
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>Название APT</th>
                <th>Строк</th>
                <th>Страны</th>
                <th>Отрасли</th>
                <th>Последнее упоминание</th>
                <th>Обновлено</th>
              </tr>
            </thead>
            <tbody>
              {% for row in rows %}
              <tr>
                <td class="mono">{{ row.id }}</td>
                <td><a href="{{ url_for('profile_card', profile_id=row.id) }}">{{ row.apt_name }}</a></td>
                <td>{{ row.processed_rows_count }}</td>
                <td>{{ row.countries|join(', ') if row.countries else '-' }}</td>
                <td>{{ row.industries|join(', ') if row.industries else '-' }}</td>
                <td>{{ row.last_seen_at or '-' }}</td>
                <td>{{ row.updated_at or '-' }}</td>
              </tr>
              {% endfor %}
            </tbody>
          </table>
          {% else %}
            <p class="empty">Профили APT не найдены. Сначала запустите обработку и агрегацию.</p>
          {% endif %}
        </section>
        """

        return _render(
            "Профили APT",
            body,
            rows=rows,
            q=q,
            country=country,
            industry=industry,
            limit=limit,
        )

    @app.get("/profiles/<int:profile_id>")
    def profile_card(profile_id: int):
        with engine.connect() as conn:
            profile = conn.execute(
                sa.select(profiles).where(profiles.c.id == profile_id)
            ).mappings().first()

            if not profile:
                abort(404)

            processed_rows = list(
                conn.execute(
                    sa.select(
                        processed.c.id,
                        processed.c.article_id,
                        processed.c.ioc_hash,
                        processed.c.ioc_ip,
                        processed.c.ioc_domain,
                        processed.c.ioc_email,
                        processed.c.ioc_url,
                        processed.c.cve_ids,
                        processed.c.is_suspicious,
                        processed.c.suspicious_reasons,
                        processed.c.created_at,
                        articles.c.title.label("article_title"),
                        articles.c.url.label("article_url"),
                        articles.c.source.label("article_source"),
                    )
                    .select_from(processed.outerjoin(articles, processed.c.article_id == articles.c.id))
                    .where(processed.c.apt_name == profile["apt_name"])
                    .order_by(processed.c.created_at.desc().nullslast(), processed.c.id.desc())
                    .limit(150)
                ).mappings().all()
            )

            article_ids = _normalize_int_list(profile.get("linked_article_ids") or [])
            article_ids = _normalize_int_list(article_ids + [row["article_id"] for row in processed_rows])

            related_articles = []
            if article_ids:
                related_articles = list(
                    conn.execute(
                        sa.select(
                            articles.c.id,
                            articles.c.source,
                            articles.c.title,
                            articles.c.url,
                            articles.c.published_at,
                        )
                        .where(articles.c.id.in_(article_ids))
                        .order_by(articles.c.published_at.desc().nullslast(), articles.c.id.desc())
                        .limit(200)
                    ).mappings().all()
                )

        body = """
        <section class="panel">
          <h1>Профиль APT: {{ profile.apt_name }}</h1>
          <div class="grid">
            <article class="panel">
              <h2>Метаданные</h2>
              <div class="kv"><strong>ID</strong><span class="mono">{{ profile.id }}</span></div>
              <div class="kv"><strong>Обработанных строк</strong><span>{{ profile.processed_rows_count }}</span></div>
              <div class="kv"><strong>Первое упоминание</strong><span>{{ profile.first_seen_at or '-' }}</span></div>
              <div class="kv"><strong>Последнее упоминание</strong><span>{{ profile.last_seen_at or '-' }}</span></div>
              <div class="kv"><strong>Обновлено</strong><span>{{ profile.updated_at or '-' }}</span></div>
              <div class="kv"><strong>Алиасы</strong><span>{{ profile.aliases|join(', ') if profile.aliases else '-' }}</span></div>
              <div class="kv"><strong>Ссылки</strong>
                <span>
                  <a href="{{ url_for('processed_view', apt=profile.apt_name) }}">обработанные строки</a>
                  |
                  <a href="{{ url_for('articles_view', q=profile.apt_name) }}">поиск статей</a>
                </span>
              </div>
            </article>

            <article class="panel">
              <h2>Индикаторы и контекст</h2>
              <div class="kv"><strong>IOC хэш</strong><span class="mono">{{ profile.ioc_hash|join(', ') if profile.ioc_hash else '-' }}</span></div>
              <div class="kv"><strong>IOC IP</strong><span class="mono">{{ profile.ioc_ip|join(', ') if profile.ioc_ip else '-' }}</span></div>
              <div class="kv"><strong>IOC домен</strong><span class="mono">{{ profile.ioc_domain|join(', ') if profile.ioc_domain else '-' }}</span></div>
              <div class="kv"><strong>IOC почта</strong><span class="mono">{{ profile.ioc_email|join(', ') if profile.ioc_email else '-' }}</span></div>
              <div class="kv"><strong>IOC URL</strong><span class="mono">{{ profile.ioc_url|join(', ') if profile.ioc_url else '-' }}</span></div>
              <div class="kv"><strong>CVE</strong><span class="mono">{{ profile.cve_ids|join(', ') if profile.cve_ids else '-' }}</span></div>
              <div class="kv"><strong>ПО/инструменты</strong><span>{{ profile.malware_tools|join(', ') if profile.malware_tools else '-' }}</span></div>
              <div class="kv"><strong>Страны</strong><span>{{ profile.countries|join(', ') if profile.countries else '-' }}</span></div>
              <div class="kv"><strong>Организации</strong><span>{{ profile.organizations|join(', ') if profile.organizations else '-' }}</span></div>
              <div class="kv"><strong>Отрасли</strong><span>{{ profile.industries|join(', ') if profile.industries else '-' }}</span></div>
            </article>
          </div>
        </section>

        <section class="panel">
          <h2>Связанные обработанные строки</h2>
          {% if processed_rows %}
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>Статья</th>
                <th>IOC/CVE</th>
                <th>Флаги</th>
              </tr>
            </thead>
            <tbody>
              {% for row in processed_rows %}
              <tr>
                <td class="mono">{{ row.id }}</td>
                <td>
                  <div class="mono">id статьи={{ row.article_id }}</div>
                  <div>{{ row.article_title or '-' }}</div>
                  {% if row.article_url %}
                    <a href="{{ row.article_url }}" target="_blank" rel="noreferrer">источник</a>
                  {% endif %}
                </td>
                <td class="mono">
                  {% if row.ioc_domain %}<div><strong>домен:</strong> {{ row.ioc_domain|join(', ') }}</div>{% endif %}
                  {% if row.ioc_ip %}<div><strong>IP:</strong> {{ row.ioc_ip|join(', ') }}</div>{% endif %}
                  {% if row.ioc_hash %}<div><strong>хэш:</strong> {{ row.ioc_hash|join(', ') }}</div>{% endif %}
                  {% if row.ioc_email %}<div><strong>почта:</strong> {{ row.ioc_email|join(', ') }}</div>{% endif %}
                  {% if row.ioc_url %}<div><strong>URL:</strong> {{ row.ioc_url|join(', ') }}</div>{% endif %}
                  {% if row.cve_ids %}<div><strong>CVE:</strong> {{ row.cve_ids|join(', ') }}</div>{% endif %}
                </td>
                <td>
                  {% if row.is_suspicious %}
                    <span class="badge warn">сомнительно</span>
                    {% if row.suspicious_reasons %}
                      <div class="hint">{{ row.suspicious_reasons|join(', ') }}</div>
                    {% endif %}
                  {% else %}
                    <span class="badge">чисто</span>
                  {% endif %}
                </td>
              </tr>
              {% endfor %}
            </tbody>
          </table>
          {% else %}
            <p class="empty">Нет связанных обработанных строк.</p>
          {% endif %}
        </section>

        <section class="panel">
          <h2>Связанные исходные статьи</h2>
          {% if related_articles %}
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>Источник</th>
                <th>Заголовок</th>
                <th>Опубликовано</th>
                <th>Ссылки</th>
              </tr>
            </thead>
            <tbody>
              {% for row in related_articles %}
              <tr>
                <td class="mono">{{ row.id }}</td>
                <td>{{ row.source }}</td>
                <td>{{ row.title }}</td>
                <td>{{ row.published_at or '-' }}</td>
                <td>
                  <a href="{{ url_for('processed_view', article_id=row.id) }}">обработка</a>
                  |
                  <a href="{{ row.url }}" target="_blank" rel="noreferrer">источник</a>
                </td>
              </tr>
              {% endfor %}
            </tbody>
          </table>
          {% else %}
            <p class="empty">Связанные исходные статьи не найдены.</p>
          {% endif %}
        </section>
        """

        return _render(
            f"Профиль APT: {profile['apt_name']}",
            body,
            profile=profile,
            processed_rows=processed_rows,
            related_articles=related_articles,
        )

    @app.get("/health")
    def health():
        return {"status": "ok"}

    return app


if __name__ == "__main__":
    app = create_app()
    app.run(host="127.0.0.1", port=8000, debug=False)
