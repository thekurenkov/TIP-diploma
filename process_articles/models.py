from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional

import sqlalchemy as sa
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Table
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class ProcessBase(DeclarativeBase):
    """Базовый metadata-класс для таблиц обработки и профилей."""


metadata = ProcessBase.metadata

# Теневая декларация таблицы articles, чтобы корректно работал ForeignKey("articles.id").
articles_table = Table(
    "articles",
    metadata,
    Column("id", Integer, primary_key=True),
    extend_existing=True,
)


class ProcessedData(ProcessBase):
    """
    Извлечённые TI-сущности по одной статье.
    В одной статье может быть несколько строк по разным APT.
    """

    __tablename__ = "processed_data"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    article_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("articles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    apt_name: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    raw_apt_name: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)

    ioc_hash: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    ioc_ip: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    ioc_domain: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    ioc_email: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    ioc_url: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)

    cve_ids: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    malware_tools: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    countries: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    organizations: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    industries: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)

    is_suspicious: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=sa.text("false"),
        nullable=False,
    )
    suspicious_reasons: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)

    is_analyzed: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=sa.text("false"),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )


class AptProfile(ProcessBase):
    """Агрегированный профиль одной APT-группы."""

    __tablename__ = "apt_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    apt_name: Mapped[str] = mapped_column(String(256), nullable=False, unique=True, index=True)
    aliases: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)

    ioc_hash: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    ioc_ip: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    ioc_domain: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    ioc_email: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    ioc_url: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)

    cve_ids: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    malware_tools: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    countries: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    organizations: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)
    industries: Mapped[Optional[List[str]]] = mapped_column(ARRAY(String), nullable=True)

    linked_article_ids: Mapped[Optional[List[int]]] = mapped_column(ARRAY(Integer), nullable=True)

    processed_rows_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=sa.text("0"),
    )

    first_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
