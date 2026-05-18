from __future__ import annotations

import logging

from pipeline.config import get_pipeline_settings
from process_articles.auto_overrides import auto_update_overrides
from process_articles.db import init_db
from process_articles.processor import process_batch
from process_articles.validation import refresh_corpus_overrides

logger = logging.getLogger(__name__)


def run_processing(limit: int) -> dict:
    settings = get_pipeline_settings()

    key = settings.openrouter_api_key or ""
    logger.info("OpenRouter key present=%s len=%d prefix=%s", bool(key.strip()), len(key.strip()), key.strip()[:6])
    logger.info("OpenRouter base_url=%s model=%s", settings.openrouter_base_url, settings.openrouter_model)

    if (not settings.openrouter_api_key) or settings.openrouter_api_key.strip().startswith("sk-or-***"):
        raise RuntimeError("OPENROUTER_API_KEY is not set")

    init_db()
    validation_before_stats = refresh_corpus_overrides()
    stats = process_batch(limit=limit)

    try:
        auto_overrides_stats = auto_update_overrides(
            enabled=settings.auto_overrides_enabled,
            apply_changes=settings.auto_overrides_apply,
            write_report=settings.auto_overrides_write_report,
            report_path=settings.auto_overrides_report_path,
            min_alias_count=settings.auto_overrides_min_alias_count,
            min_domain_count=settings.auto_overrides_min_domain_count,
            min_email_local_count=settings.auto_overrides_min_email_local_count,
            min_email_count=settings.auto_overrides_min_email_count,
        )
    except Exception as exc:
        logger.exception("Автообновление corpus_overrides завершилось с ошибкой: %s", exc)
        auto_overrides_stats = {
            "enabled": settings.auto_overrides_enabled,
            "applied": False,
            "error": str(exc),
        }

    validation_after_stats = refresh_corpus_overrides()

    return {
        "processed_limit": limit,
        "auto_overrides": auto_overrides_stats,
        "validation_overrides_before": validation_before_stats,
        "validation_overrides_after": validation_after_stats,
        **stats,
    }
