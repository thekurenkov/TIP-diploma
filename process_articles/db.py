from __future__ import annotations

import logging

import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from pipeline.config import get_pipeline_settings
from process_articles.models import AptProfile, ProcessedData

logger = logging.getLogger(__name__)

_engine = None
_session_local = None


def get_engine():
    """Создаёт и кеширует SQLAlchemy engine для модуля обработки."""
    global _engine
    if _engine is None:
        settings = get_pipeline_settings()
        db_url = settings.database_url
        logger.info("[process_articles] создаю engine для %s", db_url)
        _engine = create_engine(
            db_url,
            future=True,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 5},
        )
        logger.info("[process_articles] engine создан")
    return _engine


def get_session_factory():
    """Возвращает фабрику SQLAlchemy-сессий (singleton)."""
    global _session_local
    if _session_local is None:
        _session_local = sessionmaker(bind=get_engine(), expire_on_commit=False, future=True)
    return _session_local


def _ensure_processed_data_columns(engine) -> None:
    """Добавляет недостающие поля в processed_data, если таблица уже существовала."""
    if engine.dialect.name != "postgresql":
        return

    ddl = [
        "ALTER TABLE processed_data ADD COLUMN IF NOT EXISTS raw_apt_name VARCHAR(256)",
        "ALTER TABLE processed_data ADD COLUMN IF NOT EXISTS cve_ids VARCHAR[]",
        "ALTER TABLE processed_data ADD COLUMN IF NOT EXISTS malware_tools VARCHAR[]",
        "ALTER TABLE processed_data ADD COLUMN IF NOT EXISTS countries VARCHAR[]",
        "ALTER TABLE processed_data ADD COLUMN IF NOT EXISTS organizations VARCHAR[]",
        "ALTER TABLE processed_data ADD COLUMN IF NOT EXISTS industries VARCHAR[]",
        "ALTER TABLE processed_data ADD COLUMN IF NOT EXISTS is_suspicious BOOLEAN NOT NULL DEFAULT false",
        "ALTER TABLE processed_data ADD COLUMN IF NOT EXISTS suspicious_reasons VARCHAR[]",
    ]

    with engine.begin() as conn:
        for stmt in ddl:
            conn.execute(sa.text(stmt))


def init_db():
    """Инициализирует схему таблиц обработки и профилей."""
    logger.info("[process_articles] init_db(): проверка и создание таблиц")
    engine = get_engine()
    ProcessedData.__table__.create(bind=engine, checkfirst=True)
    AptProfile.__table__.create(bind=engine, checkfirst=True)
    _ensure_processed_data_columns(engine)
    logger.info("[process_articles] схема готова")
