from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional

from sqlalchemy import select, update

from process_articles.db import get_session_factory
from process_articles.models import AptProfile, ProcessedData
from process_articles.validation import get_known_aliases_for

logger = logging.getLogger(__name__)


PROFILE_LIST_FIELDS = (
    "ioc_hash",
    "ioc_ip",
    "ioc_domain",
    "ioc_email",
    "ioc_url",
    "cve_ids",
    "malware_tools",
    "countries",
    "organizations",
    "industries",
)


def _unique_keep_order(items: Iterable[str]) -> List[str]:
    seen = set()
    output: List[str] = []
    for item in items:
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        output.append(item)
    return output


def _merge_lists(existing: Optional[List[str]], incoming: Iterable[str]) -> Optional[List[str]]:
    merged = list(existing or []) + list(incoming)
    merged = [item for item in merged if item]
    merged = _unique_keep_order(merged)
    return merged or None


def aggregate_apt_profiles(limit: int | None = None) -> Dict[str, int]:
    """
    Инкрементально агрегирует строки из processed_data (is_analyzed = false)
    в таблицу apt_profiles по полю apt_name.
    """

    session_local = get_session_factory()

    with session_local.begin() as session:
        stmt = (
            select(ProcessedData)
            .where(ProcessedData.is_analyzed.is_(False))
            .order_by(ProcessedData.id.asc())
        )
        if limit is not None and limit > 0:
            stmt = stmt.limit(limit)

        rows = list(session.execute(stmt).scalars().all())

        if not rows:
            logger.info("Нет необработанных строк для агрегации APT-профилей")
            return {
                "picked_rows": 0,
                "groups_touched": 0,
                "profiles_created": 0,
                "profiles_updated": 0,
                "marked_analyzed": 0,
            }

        grouped: Dict[str, List[ProcessedData]] = defaultdict(list)
        for row in rows:
            grouped[row.apt_name].append(row)

        profiles_created = 0
        profiles_updated = 0
        now = datetime.now(timezone.utc)

        for apt_name, apt_rows in grouped.items():
            profile = session.execute(
                select(AptProfile).where(AptProfile.apt_name == apt_name)
            ).scalar_one_or_none()

            article_ids = [str(r.article_id) for r in apt_rows]
            linked_article_ids = [int(v) for v in _unique_keep_order(article_ids)]

            collected: Dict[str, List[str]] = {field: [] for field in PROFILE_LIST_FIELDS}
            aliases: List[str] = []
            first_seen = None
            last_seen = None

            for row in apt_rows:
                for field in PROFILE_LIST_FIELDS:
                    values = getattr(row, field) or []
                    collected[field].extend(values)

                if row.raw_apt_name and row.raw_apt_name.casefold() != row.apt_name.casefold():
                    aliases.append(row.raw_apt_name)

                if first_seen is None or row.created_at < first_seen:
                    first_seen = row.created_at
                if last_seen is None or row.created_at > last_seen:
                    last_seen = row.created_at

            aliases.extend(get_known_aliases_for(apt_name))

            if profile is None:
                profile = AptProfile(
                    apt_name=apt_name,
                    aliases=_unique_keep_order(aliases) or None,
                    linked_article_ids=linked_article_ids or None,
                    processed_rows_count=len(apt_rows),
                    first_seen_at=first_seen,
                    last_seen_at=last_seen,
                    created_at=now,
                    updated_at=now,
                )

                for field in PROFILE_LIST_FIELDS:
                    setattr(profile, field, _unique_keep_order(collected[field]) or None)

                session.add(profile)
                profiles_created += 1
            else:
                profile.aliases = _merge_lists(profile.aliases, aliases)
                profile.linked_article_ids = _merge_lists(
                    [str(v) for v in (profile.linked_article_ids or [])],
                    [str(v) for v in linked_article_ids],
                )
                if profile.linked_article_ids:
                    profile.linked_article_ids = [int(v) for v in profile.linked_article_ids]

                for field in PROFILE_LIST_FIELDS:
                    merged_values = _merge_lists(getattr(profile, field), collected[field])
                    setattr(profile, field, merged_values)

                profile.processed_rows_count = int(profile.processed_rows_count or 0) + len(apt_rows)
                if first_seen and (profile.first_seen_at is None or first_seen < profile.first_seen_at):
                    profile.first_seen_at = first_seen
                if last_seen and (profile.last_seen_at is None or last_seen > profile.last_seen_at):
                    profile.last_seen_at = last_seen
                profile.updated_at = now
                profiles_updated += 1

        row_ids = [row.id for row in rows]
        session.execute(
            update(ProcessedData)
            .where(ProcessedData.id.in_(row_ids))
            .values(is_analyzed=True)
        )

    return {
        "picked_rows": len(rows),
        "groups_touched": len(grouped),
        "profiles_created": profiles_created,
        "profiles_updated": profiles_updated,
        "marked_analyzed": len(rows),
    }

