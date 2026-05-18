from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Sequence

from sqlalchemy.dialects.postgresql import insert as pg_insert

from .collectors.base import Collector
from .db import get_session, init_db
from .models import Article, CollectorState
from .schemas import ArticlePayload

logger = logging.getLogger(__name__)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _insert_article(session, collector: Collector, payload: ArticlePayload, fetched_at: datetime) -> int:
    published_at = _ensure_utc(payload.published_at)
    values = dict(
        source=collector.name,
        external_id=payload.external_id,
        title=payload.title,
        content=payload.content,
        url=payload.url,
        published_at=published_at,
        fetched_at=fetched_at,
        raw=payload.raw,
    )

    dialect = session.bind.dialect.name if session.bind else "postgresql"
    if dialect == "postgresql":
        stmt = (
            pg_insert(Article)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["source", "external_id"])
        )
        result = session.execute(stmt)
        return result.rowcount or 0

    existing = (
        session.query(Article)
        .filter(Article.source == collector.name, Article.external_id == payload.external_id)
        .first()
    )
    if existing:
        return 0
    article = Article(**values)
    session.add(article)
    session.flush()
    return 1


def _collect_for_source(session, collector: Collector, default_since: datetime, now: datetime) -> dict:
    state = session.get(CollectorState, collector.name)
    if state is None:
        state = CollectorState(source=collector.name)
        session.add(state)
        session.flush()

    since = _ensure_utc(state.last_published_at) if state.last_published_at else default_since
    inserted = 0
    max_published = _ensure_utc(state.last_published_at) if state.last_published_at else None

    try:
        articles = collector.fetch(since=since, until=now)
    except Exception:
        logger.exception("Коллектор %s упал при выборке", collector.name)
        state.last_run_at = now
        session.commit()
        return {"inserted": 0, "since": since, "error": True}

    for payload in articles:
        try:
            published_at = _ensure_utc(payload.published_at)
            if published_at < default_since:
                continue

            added = _insert_article(session, collector, payload, fetched_at=now)
            if added:
                inserted += added
                if max_published is None or published_at > max_published:
                    max_published = published_at
        except Exception:
            logger.exception("Коллектор %s упал при сохранении статьи %s", collector.name, payload.external_id)
            session.rollback()
            continue

    state.last_run_at = now
    if max_published:
        state.last_published_at = max_published
    elif state.last_published_at is None:
        state.last_published_at = since

    session.commit()
    logger.info("Коллектор %s завершил работу: новых статей %s", collector.name, inserted)
    return {"inserted": inserted, "since": since, "error": False}


def run_collectors(collectors: Sequence[Collector], lookback_years: int = 3) -> dict[str, dict]:
    logger.info("run_collectors() started, lookback_years=%s", lookback_years)

    logger.info("Calling init_db() ...")
    init_db()
    logger.info("DB init done")

    now = datetime.now(timezone.utc)
    default_since = now - timedelta(days=365 * lookback_years)

    logger.info(
        "Time window: since=%s, until=%s, collectors=%s",
        default_since,
        now,
        [c.name for c in collectors],
    )

    results: dict[str, dict] = {}
    with get_session() as session:
        logger.info("DB session opened")
        for idx, collector in enumerate(collectors, start=1):
            logger.info("Starting collector %s/%s: %s", idx, len(collectors), collector.name)
            results[collector.name] = _collect_for_source(session, collector, default_since, now)
            logger.info("Collector %s finished: %s", collector.name, results[collector.name])

    logger.info("run_collectors() finished")
    return results
