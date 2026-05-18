from __future__ import annotations

import logging

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from pipeline.config import get_pipeline_settings
from .models import Base

logger = logging.getLogger(__name__)

_engine = None
_SessionLocal = None


def get_engine():
    global _engine
    if _engine is None:
        settings = get_pipeline_settings()
        db_url = settings.database_url
        logger.info("get_engine(): создаю engine для %s", db_url)

        _engine = create_engine(
            db_url,
            future=True,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 5},  # <– чтобы не висеть вечно
        )
        logger.info("get_engine(): engine создан")
    return _engine


def get_session():
    global _SessionLocal
    if _SessionLocal is None:
        logger.info("get_session(): создаю SessionLocal")
        _SessionLocal = sessionmaker(
            bind=get_engine(),
            autoflush=False,
            autocommit=False,
            future=True,
        )
    return _SessionLocal()


def init_db() -> None:
    logger.info("init_db(): вызываю Base.metadata.create_all(...)")
    engine = get_engine()
    Base.metadata.create_all(bind=engine)
    logger.info("init_db(): Base.metadata.create_all() завершён")
