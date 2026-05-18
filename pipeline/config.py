"""
Конфигурация пайплайна
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class PipelineSettings:
    database_url: str
    lookback_years: int = 3
    interval_hours: int = 8

    process_limit: int = 5
    openrouter_api_key: str = "sk-or-v1-"
    openrouter_model: str = "openai/gpt-oss-120b"
    openrouter_base_url: str = "https://openrouter.ai/api/v1/chat/completions"
    openrouter_timeout_seconds: int = 240
    openrouter_max_retries: int = 2
    openrouter_retry_delay_seconds: float = 2.0

    auto_overrides_enabled: bool = True
    auto_overrides_apply: bool = True
    auto_overrides_write_report: bool = False
    auto_overrides_report_path: str = "process_articles/corpus_report.json"
    auto_overrides_min_alias_count: int = 2
    auto_overrides_min_domain_count: int = 5
    auto_overrides_min_email_local_count: int = 3
    auto_overrides_min_email_count: int = 3
    ti_max_article_chars: int = 25000

    log_level: str = "INFO"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    return default


@lru_cache(maxsize=1)
def get_pipeline_settings() -> PipelineSettings:
    defaults = PipelineSettings(
        database_url=os.getenv("DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/articles")
    )
    return PipelineSettings(
        database_url=defaults.database_url,
        lookback_years=int(os.getenv("LOOKBACK_YEARS", str(defaults.lookback_years))),
        interval_hours=int(os.getenv("INTERVAL_HOURS", str(defaults.interval_hours))),
        process_limit=int(os.getenv("PROCESS_LIMIT", str(defaults.process_limit))),
        openrouter_api_key=os.getenv("OPENROUTER_API_KEY", defaults.openrouter_api_key),
        openrouter_model=os.getenv("OPENROUTER_MODEL", defaults.openrouter_model),
        openrouter_base_url=os.getenv("OPENROUTER_BASE_URL", defaults.openrouter_base_url),
        openrouter_timeout_seconds=int(os.getenv("OPENROUTER_TIMEOUT_SECONDS", str(defaults.openrouter_timeout_seconds))),
        openrouter_max_retries=int(os.getenv("OPENROUTER_MAX_RETRIES", str(defaults.openrouter_max_retries))),
        openrouter_retry_delay_seconds=float(
            os.getenv("OPENROUTER_RETRY_DELAY_SECONDS", str(defaults.openrouter_retry_delay_seconds))
        ),
        auto_overrides_enabled=_env_bool("AUTO_OVERRIDES_ENABLED", defaults.auto_overrides_enabled),
        auto_overrides_apply=_env_bool("AUTO_OVERRIDES_APPLY", defaults.auto_overrides_apply),
        auto_overrides_write_report=_env_bool("AUTO_OVERRIDES_WRITE_REPORT", defaults.auto_overrides_write_report),
        auto_overrides_report_path=os.getenv("AUTO_OVERRIDES_REPORT_PATH", defaults.auto_overrides_report_path),
        auto_overrides_min_alias_count=int(
            os.getenv("AUTO_OVERRIDES_MIN_ALIAS_COUNT", str(defaults.auto_overrides_min_alias_count))
        ),
        auto_overrides_min_domain_count=int(
            os.getenv("AUTO_OVERRIDES_MIN_DOMAIN_COUNT", str(defaults.auto_overrides_min_domain_count))
        ),
        auto_overrides_min_email_local_count=int(
            os.getenv(
                "AUTO_OVERRIDES_MIN_EMAIL_LOCAL_COUNT",
                str(defaults.auto_overrides_min_email_local_count),
            )
        ),
        auto_overrides_min_email_count=int(
            os.getenv("AUTO_OVERRIDES_MIN_EMAIL_COUNT", str(defaults.auto_overrides_min_email_count))
        ),
        ti_max_article_chars=int(os.getenv("TI_MAX_ARTICLE_CHARS", str(defaults.ti_max_article_chars))),
        log_level=os.getenv("LOG_LEVEL", defaults.log_level),
    )
