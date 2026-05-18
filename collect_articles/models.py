from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Article(Base):
    __tablename__ = "articles"

    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True)
    source: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    external_id: Mapped[str] = mapped_column(sa.String(512), nullable=False)
    title: Mapped[str] = mapped_column(sa.String(1024), nullable=False)
    url: Mapped[str] = mapped_column(sa.String(2048), nullable=False)
    content: Mapped[str] = mapped_column(sa.Text, nullable=False)
    published_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), index=True, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    raw: Mapped[Optional[dict]] = mapped_column(sa.JSON, nullable=True)
    is_processed: Mapped[bool] = mapped_column(
        sa.Boolean, 
        default=False,
        server_default=sa.false(),
        nullable=False
    )
    processed_at: Mapped[Optional[datetime]] = mapped_column(
        sa.DateTime(timezone=True), 
        nullable=True,
        default=None
    )

    __table_args__ = (
        sa.UniqueConstraint("source", "external_id", name="uq_articles_source_external_id"),
        sa.Index("ix_articles_source_published", "source", "published_at"),
        sa.Index("ix_articles_is_processed", "is_processed"),
    )


class CollectorState(Base):
    __tablename__ = "collector_state"

    source: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    last_published_at: Mapped[Optional[datetime]] = mapped_column(sa.DateTime(timezone=True), nullable=True)
