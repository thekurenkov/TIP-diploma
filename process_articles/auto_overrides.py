from __future__ import annotations

import json
import logging
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple
from urllib.parse import urlparse

import sqlalchemy as sa

from .db import get_engine

logger = logging.getLogger(__name__)

_OVERRIDES_PATH = Path(__file__).with_name("corpus_overrides.json")
_DEFAULT_REPORT_PATH = Path(__file__).with_name("corpus_report.json")

_DOMAIN_PATTERN = re.compile(
    r"^(?=.{1,253}$)(?!-)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)

# Набор суффиксов доменов.
# в blocklist только при высокой частоте встречаемости.
_BENIGN_DOMAIN_SUFFIX_HINTS = {
    "google.com",
    "googleusercontent.com",
    "gstatic.com",
    "microsoft.com",
    "office.com",
    "github.com",
    "gitlab.com",
    "bitbucket.org",
    "wikipedia.org",
    "mitre.org",
    "cisa.gov",
    "nist.gov",
    "amazonaws.com",
    "cloudflare.com",
    "azure.com",
    "youtube.com",
}

_GENERIC_EMAIL_LOCAL_HINTS = {
    "info",
    "support",
    "admin",
    "contact",
    "noreply",
    "no-reply",
    "sales",
    "service",
    "marketing",
    "hello",
}


def _clean_token(value: str) -> str:
    return re.sub(r"\s+", " ", str(value).strip().strip('"\'`<>[](){}'))


def _refang(value: str) -> str:
    refanged = _clean_token(value).lower()
    replacements = {
        "[.]": ".",
        "(.)": ".",
        "{.}": ".",
        "[dot]": ".",
        "(dot)": ".",
        "[:]": ":",
    }
    for src, dst in replacements.items():
        refanged = refanged.replace(src, dst)

    refanged = re.sub(r"^hxxps://", "https://", refanged, flags=re.IGNORECASE)
    refanged = re.sub(r"^hxxp://", "http://", refanged, flags=re.IGNORECASE)
    return refanged


def _to_string_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value if item is not None]
    return []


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


def _extract_domain(value: str) -> str | None:
    candidate = _refang(value)
    if not candidate:
        return None

    host = candidate
    if "@" in host and "://" not in host:
        host = host.rsplit("@", 1)[1]

    if "://" in host:
        parsed = urlparse(host)
        host = parsed.hostname or ""
    else:
        host = host.split("/", 1)[0]

    host = host.strip().strip(".").lower()
    if not host:
        return None

    if host.count(":") == 1 and re.match(r"^[^:]+:\d{1,5}$", host):
        host = host.rsplit(":", 1)[0]

    if not _DOMAIN_PATTERN.fullmatch(host):
        return None
    return host


def _extract_email_local(value: str) -> str | None:
    candidate = _refang(value)
    if "@" not in candidate:
        return None
    local = candidate.split("@", 1)[0].strip()
    if not local:
        return None
    return local


def _is_blocked_domain(domain: str, blocked_domains: set[str]) -> bool:
    if domain in blocked_domains:
        return True
    return any(domain.endswith(f".{blocked}") for blocked in blocked_domains)


def _is_benign_hint_domain(domain: str) -> bool:
    if domain in _BENIGN_DOMAIN_SUFFIX_HINTS:
        return True
    return any(domain.endswith(f".{suffix}") for suffix in _BENIGN_DOMAIN_SUFFIX_HINTS)


def _read_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return data


def _normalize_overrides(data: Dict[str, Any]) -> Dict[str, Any]:
    overrides: Dict[str, Any] = {
        "generated_from": str(data.get("generated_from") or "") or "auto-generated",
        "notes": str(data.get("notes") or "") or "Автоматическое обновление по processed_data",
        "apt_aliases": {},
        "apt_blocklist": [],
        "domain_blocklist": [],
        "email_local_blocklist": [],
        "email_blocklist": [],
    }

    raw_aliases = data.get("apt_aliases")
    if isinstance(raw_aliases, dict):
        for canonical, aliases in raw_aliases.items():
            if not isinstance(canonical, str):
                continue
            canonical_clean = _clean_token(canonical)
            if not canonical_clean:
                continue
            alias_items = _unique_keep_order(_to_string_list(aliases))
            if alias_items:
                overrides["apt_aliases"][canonical_clean] = alias_items

    for key in ("apt_blocklist", "domain_blocklist", "email_local_blocklist", "email_blocklist"):
        overrides[key] = _unique_keep_order(
            [
                _refang(v) if key == "domain_blocklist" else _clean_token(v).lower()
                for v in _to_string_list(data.get(key))
                if _clean_token(v)
            ]
        )

    return overrides


def _write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def collect_corpus_metrics() -> Dict[str, Any]:
    """Собирает частотные метрики из processed_data для автоподстройки словарей."""

    engine = get_engine()

    apt_counter: Counter[str] = Counter()
    alias_counter: Counter[Tuple[str, str]] = Counter()
    domain_counter: Counter[str] = Counter()
    email_counter: Counter[str] = Counter()
    email_local_counter: Counter[str] = Counter()

    rows_scanned = 0

    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                """
                SELECT apt_name, raw_apt_name, ioc_domain, ioc_email, ioc_url
                FROM processed_data
                """
            )
        )

        for apt_name, raw_apt_name, ioc_domain, ioc_email, ioc_url in rows:
            rows_scanned += 1

            apt = _clean_token(str(apt_name or ""))
            if apt:
                apt_counter[apt] += 1

            raw = _clean_token(str(raw_apt_name or ""))
            if apt and raw and raw.casefold() != apt.casefold():
                alias_counter[(apt, raw)] += 1

            for domain_raw in _to_string_list(ioc_domain):
                domain = _extract_domain(domain_raw)
                if domain:
                    domain_counter[domain] += 1

            for email_raw in _to_string_list(ioc_email):
                email = _refang(email_raw)
                if "@" not in email:
                    continue
                local = _extract_email_local(email)
                domain = _extract_domain(email)
                if not domain or not local:
                    continue
                normalized_email = f"{local}@{domain}"
                email_counter[normalized_email] += 1
                email_local_counter[local] += 1
                domain_counter[domain] += 1

            for url_raw in _to_string_list(ioc_url):
                domain = _extract_domain(url_raw)
                if domain:
                    domain_counter[domain] += 1

    alias_rows = [
        {"apt_name": apt_name, "alias": alias, "count": count}
        for (apt_name, alias), count in alias_counter.most_common(500)
    ]

    return {
        "rows_scanned": rows_scanned,
        "top_apt_names": apt_counter.most_common(300),
        "top_domains": domain_counter.most_common(1000),
        "top_emails": email_counter.most_common(500),
        "top_email_locals": email_local_counter.most_common(300),
        "alias_pairs": alias_rows,
    }


def _infer_safe_updates(
    metrics: Dict[str, Any],
    overrides: Dict[str, Any],
    *,
    min_alias_count: int,
    min_domain_count: int,
    min_email_local_count: int,
    min_email_count: int,
) -> Dict[str, Any]:
    """Готовит безопасные кандидаты для автоматического обновления словарей."""

    from .validation import BLOCKED_DOMAINS, BLOCKED_EMAILS, BLOCKED_EMAIL_LOCALS, get_known_aliases_for

    apt_alias_additions: Dict[str, List[str]] = defaultdict(list)

    for row in metrics.get("alias_pairs", []):
        apt_name = _clean_token(str(row.get("apt_name") or ""))
        alias = _clean_token(str(row.get("alias") or ""))
        count = int(row.get("count") or 0)

        if not apt_name or not alias or count < min_alias_count:
            continue

        known_aliases = {item.casefold() for item in get_known_aliases_for(apt_name)}
        known_aliases.update(
            item.casefold()
            for item in _to_string_list((overrides.get("apt_aliases") or {}).get(apt_name))
        )

        if alias.casefold() in known_aliases:
            continue
        apt_alias_additions[apt_name].append(alias)

    domain_blocklist_additions: List[str] = []
    blocked_domains = set(BLOCKED_DOMAINS)
    blocked_domains.update(_to_string_list(overrides.get("domain_blocklist")))

    for domain, count in metrics.get("top_domains", []):
        domain_clean = _extract_domain(str(domain))
        if not domain_clean or int(count) < min_domain_count:
            continue
        if _is_blocked_domain(domain_clean, blocked_domains):
            continue
        if not _is_benign_hint_domain(domain_clean):
            continue
        domain_blocklist_additions.append(domain_clean)
        blocked_domains.add(domain_clean)

    email_local_additions: List[str] = []
    blocked_email_locals = set(BLOCKED_EMAIL_LOCALS)
    blocked_email_locals.update(_to_string_list(overrides.get("email_local_blocklist")))

    for local, count in metrics.get("top_email_locals", []):
        local_clean = _clean_token(str(local)).lower()
        if not local_clean or int(count) < min_email_local_count:
            continue
        if local_clean in blocked_email_locals:
            continue
        if local_clean not in _GENERIC_EMAIL_LOCAL_HINTS:
            continue
        email_local_additions.append(local_clean)
        blocked_email_locals.add(local_clean)

    email_blocklist_additions: List[str] = []
    blocked_emails = set(BLOCKED_EMAILS)
    blocked_emails.update(_to_string_list(overrides.get("email_blocklist")))

    for email, count in metrics.get("top_emails", []):
        email_clean = _refang(str(email))
        if "@" not in email_clean or int(count) < min_email_count:
            continue
        if email_clean in blocked_emails:
            continue

        domain = _extract_domain(email_clean)
        if not domain or not _is_blocked_domain(domain, blocked_domains):
            continue

        email_blocklist_additions.append(email_clean)
        blocked_emails.add(email_clean)

    return {
        "apt_aliases": {
            apt_name: _unique_keep_order(values)
            for apt_name, values in apt_alias_additions.items()
            if values
        },
        "domain_blocklist": _unique_keep_order(domain_blocklist_additions),
        "email_local_blocklist": _unique_keep_order(email_local_additions),
        "email_blocklist": _unique_keep_order(email_blocklist_additions),
    }


def _merge_updates(overrides: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
    merged = _normalize_overrides(overrides)

    apt_aliases = merged.setdefault("apt_aliases", {})
    for apt_name, alias_values in (updates.get("apt_aliases") or {}).items():
        current = _to_string_list(apt_aliases.get(apt_name))
        apt_aliases[apt_name] = _unique_keep_order(current + _to_string_list(alias_values))

    for key in ("domain_blocklist", "email_local_blocklist", "email_blocklist"):
        merged[key] = _unique_keep_order(_to_string_list(merged.get(key)) + _to_string_list(updates.get(key)))

    merged["generated_from"] = f"processed_data auto-update {datetime.now(timezone.utc).isoformat()}"
    merged["notes"] = "Автоматически обновляется безопасными правилами из processed_data"
    return merged


def auto_update_overrides(
    *,
    enabled: bool,
    apply_changes: bool,
    write_report: bool,
    report_path: str | None = None,
    min_alias_count: int = 2,
    min_domain_count: int = 5,
    min_email_local_count: int = 3,
    min_email_count: int = 3,
) -> Dict[str, Any]:
    """
    Автоматически собирает кандидаты обновления corpus_overrides.

    В apply-режиме изменяет corpus_overrides.json только безопасными правилами.
    """

    if not enabled:
        return {
            "enabled": False,
            "applied": False,
            "rows_scanned": 0,
            "reason": "disabled",
        }

    overrides_raw = _read_json(_OVERRIDES_PATH)
    overrides = _normalize_overrides(overrides_raw)

    metrics = collect_corpus_metrics()
    updates = _infer_safe_updates(
        metrics,
        overrides,
        min_alias_count=min_alias_count,
        min_domain_count=min_domain_count,
        min_email_local_count=min_email_local_count,
        min_email_count=min_email_count,
    )

    applied = False

    has_updates = bool(
        updates.get("apt_aliases")
        or updates.get("domain_blocklist")
        or updates.get("email_local_blocklist")
        or updates.get("email_blocklist")
    )

    if apply_changes and has_updates:
        _write_json(_OVERRIDES_PATH, _merge_updates(overrides, updates))
        applied = True
        logger.info(
            "Автообновление overrides: apt_aliases=%s domain=%s email_local=%s email=%s",
            sum(len(v) for v in updates.get("apt_aliases", {}).values()),
            len(updates.get("domain_blocklist", [])),
            len(updates.get("email_local_blocklist", [])),
            len(updates.get("email_blocklist", [])),
        )

    if write_report:
        report_target = Path(report_path) if report_path else _DEFAULT_REPORT_PATH
        report_payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "rows_scanned": metrics.get("rows_scanned", 0),
            "candidates": updates,
            "applied": applied,
            "applied_mode": "apply" if apply_changes else "dry-run",
            "top_apt_names": metrics.get("top_apt_names", []),
            "top_domains": metrics.get("top_domains", []),
            "top_emails": metrics.get("top_emails", []),
            "top_email_locals": metrics.get("top_email_locals", []),
            "alias_pairs": metrics.get("alias_pairs", []),
        }
        _write_json(report_target, report_payload)

    return {
        "enabled": True,
        "applied": applied,
        "rows_scanned": int(metrics.get("rows_scanned", 0)),
        "candidate_aliases": int(sum(len(v) for v in updates.get("apt_aliases", {}).values())),
        "candidate_domain_blocklist": int(len(updates.get("domain_blocklist", []))),
        "candidate_email_local_blocklist": int(len(updates.get("email_local_blocklist", []))),
        "candidate_email_blocklist": int(len(updates.get("email_blocklist", []))),
        "report_written": bool(write_report),
    }
