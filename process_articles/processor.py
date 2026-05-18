from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List

import sqlalchemy as sa
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .db import get_session_factory
from .models import ProcessedData
from .openrouter_client import (
    call_openrouter,
    OpenRouterTransportError,
    OpenRouterInvalidJSON,
)
from .validation import validate_extraction_record
from pipeline.config import get_pipeline_settings

logger = logging.getLogger(__name__)

ARTICLES = sa.Table(
    "articles",
    sa.MetaData(),
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("url", sa.String),
    sa.Column("content", sa.Text),
    sa.Column("is_processed", sa.Boolean),
    sa.Column("processed_at", sa.DateTime(timezone=True)),
    extend_existing=True,
)


def _fetch_unprocessed_articles(session: Session, limit: int) -> List[Dict[str, Any]]:
    stmt = (
        select(
            ARTICLES.c.id.label("id"),
            ARTICLES.c.url.label("url"),
            ARTICLES.c.content.label("content"),
        )
        .where(ARTICLES.c.is_processed.is_(False))
        .limit(limit)
    )
    return list(session.execute(stmt).mappings().all())


def _mark_article_processed(session: Session, article_id: int) -> None:
    stmt = (
        update(ARTICLES)
        .where(ARTICLES.c.id == article_id)
        .values(
            is_processed=True,
            processed_at=datetime.now(timezone.utc),
        )
    )
    session.execute(stmt)


def _split_text_into_chunks(text: str, max_chars : int) -> List[str]:
    """Делит текст на чанки по границам предложений, не превышая max_chars."""
    if len(text) <= max_chars:
        return [text]

    sentence_endings = re.compile(r'(?<=[.!?])\s+|\n{2,}')
    sentences = sentence_endings.split(text)

    chunks = []
    current = []
    current_len = 0

    for sentence in sentences:
        s_len = len(sentence) + 1
        if current_len + s_len > max_chars and current:
            chunks.append(" ".join(current))
            current = [sentence]
            current_len = s_len
        else:
            current.append(sentence)
            current_len += s_len

    if current:
        chunks.append(" ".join(current))

    return chunks


def _process_chunk(
    chunk: str,
    article_id: int,
    chunk_idx: int,
    max_retries: int = 3,
) -> list:
    """
    Отправляет один чанк в LLM. Возвращает apt_list.
    Ретраи только при транспортных ошибках и невалидном JSON.
    При финальной неудаче — бросает исключение.
    """
    last_exc = None
    for attempt in range(1, max_retries + 1):
        try:
            apt_list, elapsed, raw_json = call_openrouter(chunk)
            logger.info(
                "Чанк %s article_id=%s: ответ LLM за %.2fс",
                chunk_idx, article_id, elapsed,
            )
            logger.debug("Сырой JSON чанка %s: %s", chunk_idx, raw_json)
            return apt_list
        except OpenRouterInvalidJSON as e:
            last_exc = e
            logger.warning(
                "Чанк %s article_id=%s: невалидный JSON, попытка %s/%s: %s",
                chunk_idx, article_id, attempt, max_retries, e,
            )
        except OpenRouterTransportError as e:
            last_exc = e
            logger.warning(
                "Чанк %s article_id=%s: транспортная ошибка, попытка %s/%s: %s",
                chunk_idx, article_id, attempt, max_retries, e,
            )

    raise last_exc


def process_single_article(session: Session, article_row: Dict[str, Any]) -> Dict[str, Any]:
    settings = get_pipeline_settings()
    article_id = int(article_row["id"])
    url = article_row.get("url")
    text = article_row.get("content") or ""

    logger.info("Обработка статьи id=%s url=%s", article_id, url)
    chunks = _split_text_into_chunks(text, max_chars=settings.ti_max_article_chars)
    if len(chunks) > 1:
        logger.info(
            "Статья id=%s разбита на %s чанков (всего %s символов)",
            article_id, len(chunks), len(text),
        )

    saved = 0
    suspicious_rows = 0
    dropped_records = 0
    failed_chunks = []

    for idx, chunk in enumerate(chunks, start=1):
        try:
            apt_list = _process_chunk(chunk, article_id, chunk_idx=idx)
        except Exception as e:
            logger.error(
                "Чанк %s/%s article_id=%s: финальная ошибка после ретраев: %s",
                idx, len(chunks), article_id, e,
            )
            failed_chunks.append(idx)
            continue

        if not apt_list:
            logger.info("Чанк %s/%s article_id=%s: APT не найдены", idx, len(chunks), article_id)
            continue

        for obj in apt_list:
            if not isinstance(obj, dict):
                dropped_records += 1
                continue

            normalized = validate_extraction_record(obj)
            if not normalized:
                dropped_records += 1
                continue

            session.add(
                ProcessedData(
                    article_id=article_id,
                    apt_name=normalized.apt_name,
                    raw_apt_name=normalized.raw_apt_name,
                    ioc_hash=normalized.ioc_hash,
                    ioc_ip=normalized.ioc_ip,
                    ioc_domain=normalized.ioc_domain,
                    ioc_email=normalized.ioc_email,
                    ioc_url=normalized.ioc_url,
                    cve_ids=normalized.cve_ids,
                    malware_tools=normalized.malware_tools,
                    countries=normalized.countries,
                    organizations=normalized.organizations,
                    industries=normalized.industries,
                    is_suspicious=normalized.is_suspicious,
                    suspicious_reasons=normalized.suspicious_reasons,
                )
            )
            saved += 1
            if normalized.is_suspicious:
                suspicious_rows += 1

    if failed_chunks:
        logger.warning(
            "Статья id=%s: чанки %s не обработаны, откат записей, is_processed=False",
            article_id, failed_chunks,
        )
        session.query(ProcessedData).filter(
            ProcessedData.article_id == article_id
        ).delete(synchronize_session=False)
        return {
            "article_id": article_id,
            "saved_rows": 0,
            "suspicious_rows": 0,
            "dropped_records": dropped_records,
            "marked_processed": False,
            "failed_chunks": failed_chunks,
        }

    _mark_article_processed(session, article_id)
    logger.info(
        "Статья обработана id=%s: чанков=%s, сохранено=%s, сомнительных=%s, отброшено=%s",
        article_id, len(chunks), saved, suspicious_rows, dropped_records,
    )

    return {
        "article_id": article_id,
        "saved_rows": saved,
        "suspicious_rows": suspicious_rows,
        "dropped_records": dropped_records,
        "marked_processed": True,
        "chunks_count": len(chunks),
    }


def process_batch(limit: int) -> Dict[str, int]:
    session_local = get_session_factory()

    with session_local() as session:
        rows = _fetch_unprocessed_articles(session, limit)

    if not rows:
        logger.info("Нет необработанных статей")
        return {
            "picked": 0,
            "processed": 0,
            "saved_rows": 0,
            "suspicious_rows": 0,
            "dropped_records": 0,
            "skipped_invalid_json": 0,
            "skipped_transport_errors": 0,
        }

    processed = 0
    saved_rows = 0
    suspicious_rows = 0
    dropped_records = 0
    skipped_invalid_json = 0
    skipped_transport_errors = 0

    for row in rows:
        try:
            with session_local.begin() as session:
                res = process_single_article(session, row)

            if res.get("failed_chunks"):
                skipped_transport_errors += 1
                logger.error(
                    "Статья article_id=%s не обработана из-за сгоревших чанков %s",
                    res["article_id"], res["failed_chunks"],
                )
            else:
                processed += 1
                saved_rows += int(res.get("saved_rows", 0))
                suspicious_rows += int(res.get("suspicious_rows", 0))
                dropped_records += int(res.get("dropped_records", 0))

        except OpenRouterInvalidJSON as e:
            skipped_invalid_json += 1
            logger.error(
                "Невалидный JSON от LLM для article_id=%s (пропуск в этом цикле): %s",
                row.get("id"), e,
            )
            continue

        except OpenRouterTransportError as e:
            skipped_transport_errors += 1
            logger.error(
                "Транспортная ошибка OpenRouter для article_id=%s (пропуск в этом цикле): %s",
                row.get("id"), e,
            )
            continue

    return {
        "picked": len(rows),
        "processed": processed,
        "saved_rows": saved_rows,
        "suspicious_rows": suspicious_rows,
        "dropped_records": dropped_records,
        "skipped_invalid_json": skipped_invalid_json,
        "skipped_transport_errors": skipped_transport_errors,
    }