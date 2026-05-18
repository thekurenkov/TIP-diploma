from __future__ import annotations

import logging
logger = logging.getLogger(__name__)

import json
import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse, urlunparse


# =========================
# Справочник APT и алиасов
# =========================
APT_CANONICAL_ALIASES: Dict[str, List[str]] = {
    "APT1": ["apt1", "comment crew", "commentgroup", "unit 61398"],
    "APT3": ["apt3", "gothic panda", "buckeye", "ups team"],
    "APT10": ["apt10", "stone panda", "menupass", "potassium", "cicada"],
    "APT12": ["apt12", "numbered panda", "dynasty panda"],
    "APT15": ["apt15", "ke3chang", "vixen panda"],
    "APT17": ["apt17", "deputy dog", "aurora panda"],
    "APT18": ["apt18", "dynamite panda"],
    "APT27": ["apt27", "emissary panda", "bronze union", "lucky mouse"],
    "APT28": ["apt28", "fancy bear", "sofacy", "sednit", "pawn storm", "strontium", "forest blizzard"],
    "APT29": ["apt29", "cozy bear", "the dukes", "nobelium", "unc2452", "midnight blizzard"],
    "APT31": ["apt31", "zirconium", "judgment panda", "violet typhoon"],
    "APT32": ["apt32", "oceanlotus"],
    "APT33": ["apt33", "elfin", "refined kitten", "holmium"],
    "APT34": ["apt34", "oilrig", "helix kitten", "hazel sandstorm"],
    "APT35": ["apt35", "charming kitten", "phosphorus", "mint sandstorm"],
    "APT36": ["apt36", "transparent tribe", "mythic leopard"],
    "APT37": ["apt37", "reaper", "scarcruft", "ricochet chomollima"],
    "APT38": ["apt38", "stardust cholima", "bluenoroff"],
    "APT39": ["apt39", "chafer", "remix kitten", "cobalt hickman"],
    "APT40": ["apt40", "leviathan", "kryptonite panda", "bronze mohawk"],
    "APT41": ["apt41", "winnti", "barium", "double dragon", "wicked panda", "brass typhoon"],
    "Lazarus Group": ["lazarus", "lazarus group", "hidden cobra", "zinc", "diamond slytherin", "andariel"],
    "Sandworm": ["sandworm", "telebots", "iridium", "seashell blizzard", "apt44"],
    "Turla": ["turla", "snake", "uroburos", "venomous bear", "waterbug", "secret blizzard"],
    "MuddyWater": ["muddywater", "seedworm", "static kitten", "mercury"],
    "Kimsuky": ["kimsuky", "thallium", "velvet chollima", "emerald sleet"],
    "Mustang Panda": ["mustang panda", "ta416", "reddelta", "bronze president"],
    "Volt Typhoon": ["volt typhoon", "vanguard panda"],
    "Flax Typhoon": ["flax typhoon", "ethereal panda"],
    "Gallium": ["gallium", "soft cell", "g0094"],
    "DarkHydrus": ["darkhydrus"],
    "DarkHotel": ["darkhotel", "dubinina"],
    "Gamaredon": ["gamaredon", "primitive bear", "armageddon", "shuckworm"],
    "TA505": ["ta505", "chimborazo"],
    "TA551": ["ta551", "shathak"],
    "FIN7": ["fin7", "carbanak", "sangria tempest"],
    "FIN8": ["fin8"],
    "FIN11": ["fin11"],
    "FIN12": ["fin12"],
    "FIN13": ["fin13"],
}

_BASE_APT_CANONICAL_ALIASES: Dict[str, List[str]] = {
    canonical: list(aliases)
    for canonical, aliases in APT_CANONICAL_ALIASES.items()
}

_GENERIC_APT_NAMES = {
    "apt",
    "apt group",
    "apt name",
    "group",
    "threat actor",
    "actor",
    "unknown",
    "unknown actor",
    "unknown group",
    "malware operator",
    "attacker",
    "hackers",
}

_APT_PATTERN = re.compile(r"^(APT|TA|FIN|UNC|CLUSTER)\s*[-_ ]?\s*([0-9]{1,5}[A-Z]?)$", re.IGNORECASE)


# =========================
# Валидация IoC
# =========================
_HASH_PATTERN = re.compile(r"^(?:[A-Fa-f0-9]{32}|[A-Fa-f0-9]{40}|[A-Fa-f0-9]{64}|[A-Fa-f0-9]{128})$")
_EMAIL_PATTERN = re.compile(r"^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}$")
_DOMAIN_PATTERN = re.compile(
    r"^(?=.{1,253}$)(?!-)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
_CVE_PATTERN = re.compile(r"\bCVE-([0-9]{4})-([0-9]{4,7})\b", re.IGNORECASE)


# Домены, которые считаются шумом (референсы/доки/публичные сервисы).
BLOCKED_DOMAINS = {
    "example.com",
    "test.com",
    "localhost",
    "github.com",
    "gitlab.com",
    "bitbucket.org",
    "microsoft.com",
    "learn.microsoft.com",
    "office.com",
    "google.com",
    "googleusercontent.com",
    "gstatic.com",
    "youtube.com",
    "wikipedia.org",
    "mitre.org",
    "cisa.gov",
    "nist.gov",
    "virustotal.com",
    "abuse.ch",
    "cloudflare.com",
    "amazonaws.com",
    "azure.com",
    "kaspersky.com",
    "securelist.com",
    "symantec.com",
    "trendmicro.com",
    "rapid7.com",
    "fortinet.com",
    "checkpoint.com",
}

_BASE_BLOCKED_DOMAINS = set(BLOCKED_DOMAINS)

BLOCKED_EMAIL_LOCALS = {
    "noreply",
    "no-reply",
    "info",
    "support",
    "admin",
    "contact",
    "example",
    "test",
}

_BASE_BLOCKED_EMAIL_LOCALS = set(BLOCKED_EMAIL_LOCALS)

BLOCKED_EMAILS: set[str] = set()
_BASE_BLOCKED_EMAILS: set[str] = set()

BLOCKED_HASHES = {
    "d41d8cd98f00b204e9800998ecf8427e",  # пустой MD5
    "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",  # пустой SHA256
    "00000000000000000000000000000000",
    "0000000000000000000000000000000000000000",
    "0000000000000000000000000000000000000000000000000000000000000000",
}

BLOCKED_IPS = {
    "8.8.8.8",
    "1.1.1.1",
    "9.9.9.9",
}

ENTITY_PLACEHOLDERS = {
    "n/a",
    "na",
    "none",
    "unknown",
    "not specified",
    "not available",
    "null",
    "-",
}

COUNTRY_ALIASES = {
    "us": "United States",
    "u.s.": "United States",
    "usa": "United States",
    "united states": "United States",
    "uk": "United Kingdom",
    "u.k.": "United Kingdom",
    "great britain": "United Kingdom",
    "russian federation": "Russia",
    "russia": "Russia",
    "china": "China",
    "prc": "China",
    "iran": "Iran",
    "north korea": "North Korea",
    "dprk": "North Korea",
    "south korea": "South Korea",
    "india": "India",
    "pakistan": "Pakistan",
    "vietnam": "Vietnam",
    "taiwan": "Taiwan",
    "japan": "Japan",
    "germany": "Germany",
    "france": "France",
    "italy": "Italy",
    "spain": "Spain",
    "poland": "Poland",
    "ukraine": "Ukraine",
    "belarus": "Belarus",
    "israel": "Israel",
    "turkey": "Turkey",
    "uae": "United Arab Emirates",
    "united arab emirates": "United Arab Emirates",
    "australia": "Australia",
    "canada": "Canada",
    "brazil": "Brazil",
    "mexico": "Mexico",
}

INDUSTRY_ALIASES = {
    "government": "Government",
    "public sector": "Government",
    "defense": "Defense",
    "military": "Defense",
    "finance": "Finance",
    "financial": "Finance",
    "banking": "Finance",
    "healthcare": "Healthcare",
    "medical": "Healthcare",
    "telecom": "Telecommunications",
    "telecommunications": "Telecommunications",
    "energy": "Energy",
    "oil and gas": "Energy",
    "education": "Education",
    "technology": "Technology",
    "it": "Technology",
    "manufacturing": "Manufacturing",
    "retail": "Retail",
    "transportation": "Transportation",
    "logistics": "Transportation",
    "media": "Media",
    "critical infrastructure": "Critical Infrastructure",
    "industrial": "Manufacturing",
    "aerospace": "Aerospace",
    "pharmaceutical": "Healthcare",
}


def _load_corpus_overrides() -> Dict[str, Any]:
    """
    Загружает словари-оверрайды из файла, собранного на фактических данных БД.
    Формат файла: process_articles/corpus_overrides.json.
    """
    if not _CORPUS_OVERRIDES_PATH.exists():
        return {}

    try:
        data = json.loads(_CORPUS_OVERRIDES_PATH.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}

    if not isinstance(data, dict):
        return {}
    return data


_CORPUS_OVERRIDES_PATH = Path(__file__).with_name("corpus_overrides.json")
_CORPUS_OVERRIDES: Dict[str, Any] = {}

APT_CANONICAL_ALIASES = {
    canonical: list(aliases)
    for canonical, aliases in _BASE_APT_CANONICAL_ALIASES.items()
}
APT_BLOCKLIST: set[str] = set()
BLOCKED_DOMAINS = set(_BASE_BLOCKED_DOMAINS)
BLOCKED_EMAIL_LOCALS = set(_BASE_BLOCKED_EMAIL_LOCALS)
BLOCKED_EMAILS = set(_BASE_BLOCKED_EMAILS)


def _squash(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower()).strip()


def _normalize_spaces(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _clean_token(value: str) -> str:
    return _normalize_spaces(value.strip().strip("\"'`<>[](){}"))


def _unique_keep_order(items: List[str]) -> List[str]:
    seen = set()
    output: List[str] = []
    for item in items:
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        output.append(item)
    return output


def _is_placeholder(value: str) -> bool:
    return value.strip().lower() in ENTITY_PLACEHOLDERS


def _refang(value: str) -> str:
    refanged = value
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


_ALIAS_TO_CANONICAL: Dict[str, str] = {}


def _to_clean_string_list(values: Any) -> List[str]:
    items: List[str] = []
    if not isinstance(values, list):
        return items
    for value in values:
        if not isinstance(value, str):
            continue
        cleaned = _clean_token(value)
        if not cleaned:
            continue
        items.append(cleaned)
    return _unique_keep_order(items)


def _build_alias_map() -> Dict[str, str]:
    alias_map: Dict[str, str] = {}
    for canonical, aliases in APT_CANONICAL_ALIASES.items():
        alias_map[_squash(canonical)] = canonical
        for alias in aliases:
            alias_map[_squash(alias)] = canonical
    return alias_map


def refresh_corpus_overrides() -> Dict[str, int]:
    """
    Перечитывает process_articles/corpus_overrides.json и пересобирает
    runtime-словари для валидации сущностей.
    """

    global _CORPUS_OVERRIDES
    global APT_CANONICAL_ALIASES
    global APT_BLOCKLIST
    global BLOCKED_DOMAINS
    global BLOCKED_EMAIL_LOCALS
    global BLOCKED_EMAILS
    global _ALIAS_TO_CANONICAL

    overrides = _load_corpus_overrides()

    apt_aliases: Dict[str, List[str]] = {
        canonical: list(aliases)
        for canonical, aliases in _BASE_APT_CANONICAL_ALIASES.items()
    }
    for canonical, aliases in (overrides.get("apt_aliases") or {}).items():
        if not isinstance(canonical, str):
            continue
        cleaned_canonical = _clean_token(canonical)
        if not cleaned_canonical:
            continue
        current = apt_aliases.setdefault(cleaned_canonical, [])
        current.extend(_to_clean_string_list(aliases))
    for canonical in list(apt_aliases.keys()):
        apt_aliases[canonical] = _unique_keep_order(apt_aliases[canonical])

    apt_blocklist = {
        str(x).strip().lower()
        for x in (overrides.get("apt_blocklist") or [])
        if isinstance(x, str) and str(x).strip()
    }

    blocked_domains = set(_BASE_BLOCKED_DOMAINS)
    for domain in (overrides.get("domain_blocklist") or []):
        if isinstance(domain, str) and domain.strip():
            blocked_domains.add(domain.strip().lower())

    blocked_email_locals = set(_BASE_BLOCKED_EMAIL_LOCALS)
    for local in (overrides.get("email_local_blocklist") or []):
        if isinstance(local, str) and local.strip():
            blocked_email_locals.add(local.strip().lower())

    blocked_emails = set(_BASE_BLOCKED_EMAILS)
    for email in (overrides.get("email_blocklist") or []):
        if isinstance(email, str) and email.strip():
            blocked_emails.add(email.strip().lower())

    APT_CANONICAL_ALIASES = apt_aliases
    APT_BLOCKLIST = apt_blocklist
    BLOCKED_DOMAINS = blocked_domains
    BLOCKED_EMAIL_LOCALS = blocked_email_locals
    BLOCKED_EMAILS = blocked_emails
    _ALIAS_TO_CANONICAL = _build_alias_map()
    _CORPUS_OVERRIDES = overrides

    return {
        "apt_groups": len(APT_CANONICAL_ALIASES),
        "apt_alias_total": sum(len(v) for v in APT_CANONICAL_ALIASES.values()),
        "apt_blocklist": len(APT_BLOCKLIST),
        "domain_blocklist": len(BLOCKED_DOMAINS),
        "email_local_blocklist": len(BLOCKED_EMAIL_LOCALS),
        "email_blocklist": len(BLOCKED_EMAILS),
    }


# Инициализируем runtime-словари при импорте модуля.
refresh_corpus_overrides()


def canonicalize_apt_name(raw_name: str) -> Tuple[Optional[str], List[str]]:
    """Нормализует имя APT и возвращает причины нормализации."""
    reasons: List[str] = []
    cleaned = _clean_token(raw_name)
    if not cleaned:
        return None, []

    lowered = cleaned.lower()
    if lowered in _GENERIC_APT_NAMES or lowered in APT_BLOCKLIST:
        return None, []

    alias_key = _squash(cleaned)
    if alias_key in _ALIAS_TO_CANONICAL:
        canonical = _ALIAS_TO_CANONICAL[alias_key]
        if canonical.casefold() != cleaned.casefold():
            reasons.append("apt_name_mapped_from_alias")
        return canonical, reasons

    match = _APT_PATTERN.match(cleaned)
    if match:
        prefix, tail = match.groups()
        canonical = f"{prefix.upper()}{tail.upper()}"
        reasons.append("apt_name_pattern_match_not_in_dictionary")
        return canonical, reasons

    # Вариант B: неизвестное имя пропускаем как есть, помечаем suspicious
    logger.debug("APT имя не найдено в словаре, пропускаем as-is: '%s'", cleaned)
    return cleaned, ["unrecognized_apt_name"]


def get_known_aliases_for(apt_name: str) -> List[str]:
    aliases = APT_CANONICAL_ALIASES.get(apt_name, [])
    return _unique_keep_order([apt_name] + aliases)


def _extract_host(value: str) -> Optional[str]:
    candidate = _refang(_clean_token(value))
    if not candidate:
        return None

    if "://" in candidate:
        parsed = urlparse(candidate)
        return parsed.hostname

    host_candidate = candidate.split("/", 1)[0]
    if host_candidate.startswith("[") and host_candidate.endswith("]"):
        host_candidate = host_candidate[1:-1]

    # Убираем порт из хоста, если это не IPv6-адрес.
    if host_candidate.count(":") == 1 and re.match(r"^[^:]+:\d{1,5}$", host_candidate):
        host_candidate = host_candidate.rsplit(":", 1)[0]

    return host_candidate or None


def _is_blocked_domain(domain: str) -> bool:
    if domain in BLOCKED_DOMAINS:
        return True
    return any(domain.endswith(f".{blocked}") for blocked in BLOCKED_DOMAINS)


def validate_hash(value: str) -> Optional[str]:
    candidate = _clean_token(value).replace(" ", "").lower()
    if not candidate:
        return None
    if candidate in BLOCKED_HASHES:
        return None
    if not _HASH_PATTERN.fullmatch(candidate):
        return None
    return candidate


def validate_ip(value: str) -> Optional[str]:
    candidate = _refang(_clean_token(value))
    if not candidate:
        return None

    host = _extract_host(candidate) or candidate

    if host.count(":") == 1 and re.match(r"^\d{1,3}(?:\.\d{1,3}){3}:\d{1,5}$", host):
        host = host.rsplit(":", 1)[0]

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        return None

    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_multicast
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return None

    normalized = ip_obj.compressed
    if normalized in BLOCKED_IPS:
        return None
    return normalized


def validate_domain(value: str) -> Optional[str]:
    host = _extract_host(value)
    if not host:
        return None

    host = host.lower().strip().strip(".")
    if not host:
        return None

    # Если хост оказался IP-адресом, это не домен.
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass

    if not _DOMAIN_PATTERN.fullmatch(host):
        return None
    if _is_blocked_domain(host):
        return None
    return host


def validate_email(value: str) -> Optional[str]:
    candidate = _refang(_clean_token(value)).lower()
    if candidate.startswith("mailto:"):
        candidate = candidate[len("mailto:") :]
    if not _EMAIL_PATTERN.fullmatch(candidate):
        return None
    if candidate in BLOCKED_EMAILS:
        return None

    local, domain = candidate.split("@", 1)
    if local in BLOCKED_EMAIL_LOCALS:
        return None

    domain_normalized = validate_domain(domain)
    if not domain_normalized:
        return None

    return f"{local}@{domain_normalized}"


def validate_url(value: str) -> Optional[str]:
    candidate = _refang(_clean_token(value))
    if not candidate:
        return None

    if "://" not in candidate:
        candidate = f"http://{candidate}"

    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in {"http", "https", "ftp"}:
        return None
    if not parsed.hostname:
        return None

    host = parsed.hostname.lower().strip(".")

    normalized_host: Optional[str]
    try:
        normalized_host = validate_ip(host)
    except Exception:
        normalized_host = None

    if not normalized_host:
        normalized_host = validate_domain(host)
    if not normalized_host:
        return None

    netloc = normalized_host
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"

    normalized = urlunparse(
        (
            parsed.scheme.lower(),
            netloc,
            parsed.path or "",
            parsed.params or "",
            parsed.query or "",
            "",  # убираем fragment для стабильной дедупликации
        )
    )

    return normalized


def normalize_cve_list(value: Any) -> Optional[List[str]]:
    cves: List[str] = []
    year_limit = datetime.now(timezone.utc).year + 1

    for item in _to_string_list(value):
        cleaned = _refang(_clean_token(item))
        if not cleaned:
            continue

        for year_raw, number_raw in _CVE_PATTERN.findall(cleaned):
            year = int(year_raw)
            if year < 1999 or year > year_limit:
                continue
            cves.append(f"CVE-{year_raw}-{number_raw}")

    cves = _unique_keep_order(cves)
    return cves or None


def _to_string_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        items: List[str] = []
        for item in value:
            if item is None:
                continue
            items.append(str(item))
        return items
    return []


def _normalize_entity_list(
    value: Any,
    *,
    min_len: int = 2,
    max_len: int = 128,
    mapper: Optional[Dict[str, str]] = None,
    blocked_terms: Optional[set[str]] = None,
) -> Optional[List[str]]:
    items: List[str] = []
    blocked = blocked_terms or set()

    for raw in _to_string_list(value):
        cleaned = _clean_token(raw)
        if not cleaned:
            continue

        lowered = cleaned.lower()
        if _is_placeholder(lowered):
            continue
        if lowered in blocked:
            continue

        if mapper and lowered in mapper:
            cleaned = mapper[lowered]

        if len(cleaned) < min_len or len(cleaned) > max_len:
            continue

        # Отбрасываем значения, похожие на целое предложение.
        if cleaned.count(" ") > 7:
            continue

        items.append(cleaned)

    items = _unique_keep_order(items)
    return items or None


MALWARE_BLOCKED_TERMS = {
    "malware",
    "tool",
    "tools",
    "campaign",
    "threat actor",
    "apt",
}

ORGANIZATION_BLOCKED_TERMS = {
    "victims",
    "organizations",
    "company",
    "companies",
    "government organizations",
}

COUNTRY_BLOCKED_TERMS = {
    "global",
    "multiple countries",
    "worldwide",
    "unknown",
}

INDUSTRY_BLOCKED_TERMS = {
    "industry",
    "various",
    "multiple sectors",
    "unknown",
}


@dataclass
class ValidatedExtraction:
    apt_name: str
    raw_apt_name: str

    ioc_hash: Optional[List[str]]
    ioc_ip: Optional[List[str]]
    ioc_domain: Optional[List[str]]
    ioc_email: Optional[List[str]]
    ioc_url: Optional[List[str]]

    cve_ids: Optional[List[str]]
    malware_tools: Optional[List[str]]
    countries: Optional[List[str]]
    organizations: Optional[List[str]]
    industries: Optional[List[str]]

    is_suspicious: bool
    suspicious_reasons: Optional[List[str]]


def _validate_ioc_list(value: Any, validator) -> Tuple[Optional[List[str]], int, int]:
    original = _to_string_list(value)
    kept: List[str] = []
    dropped = 0

    for raw in original:
        normalized = validator(raw)
        if not normalized:
            dropped += 1
            continue
        kept.append(normalized)

    kept = _unique_keep_order(kept)
    return (kept or None), dropped, len(original)


def validate_extraction_record(record: Dict[str, Any]) -> Optional[ValidatedExtraction]:
    reasons: List[str] = []

    raw_apt = str(record.get("apt_name") or "")
    apt_name, apt_reasons = canonicalize_apt_name(raw_apt)
    if not apt_name:
        logger.debug("ОТБРОС (canonicalize): raw_apt='%s'", raw_apt)
        return None
    reasons.extend(apt_reasons)

    ioc_hash, hash_dropped, hash_total = _validate_ioc_list(record.get("ioc_hash"), validate_hash)
    ioc_ip, ip_dropped, ip_total = _validate_ioc_list(record.get("ioc_ip"), validate_ip)
    ioc_domain, domain_dropped, domain_total = _validate_ioc_list(record.get("ioc_domain"), validate_domain)
    ioc_email, email_dropped, email_total = _validate_ioc_list(record.get("ioc_email"), validate_email)
    ioc_url, url_dropped, url_total = _validate_ioc_list(record.get("ioc_url"), validate_url)

    cve_ids = normalize_cve_list(record.get("cve_ids"))
    malware_tools = _normalize_entity_list(
        record.get("malware_tools"),
        blocked_terms=MALWARE_BLOCKED_TERMS,
    )
    countries = _normalize_entity_list(
        record.get("countries"),
        mapper=COUNTRY_ALIASES,
        blocked_terms=COUNTRY_BLOCKED_TERMS,
    )
    organizations = _normalize_entity_list(
        record.get("organizations"),
        blocked_terms=ORGANIZATION_BLOCKED_TERMS,
    )
    industries = _normalize_entity_list(
        record.get("industries"),
        mapper=INDUSTRY_ALIASES,
        blocked_terms=INDUSTRY_BLOCKED_TERMS,
    )

    dropped_summary = {
        "ioc_hash": (hash_dropped, hash_total),
        "ioc_ip": (ip_dropped, ip_total),
        "ioc_domain": (domain_dropped, domain_total),
        "ioc_email": (email_dropped, email_total),
        "ioc_url": (url_dropped, url_total),
    }
    for field, (dropped, total) in dropped_summary.items():
        if total > 0 and dropped > 0:
            reasons.append(f"{field}_filtered_{dropped}_of_{total}")

    has_technical_ioc = any([ioc_hash, ioc_ip, ioc_domain, ioc_email, ioc_url])
    has_profile_signal = any([cve_ids, malware_tools, countries, organizations, industries])

    # Оставляем только строки, где есть хотя бы один полезный сигнал.
    if not has_technical_ioc and not has_profile_signal:
        logger.debug(
            "ОТБРОС (нет сигналов): apt_name='%s' ioc_hash=%s ioc_ip=%s cve=%s malware=%s countries=%s", apt_name, ioc_hash, ioc_ip, cve_ids, malware_tools, countries,
        )
        return None

    # Если технических IoC нет, сохраняем как контекстную, но помечаем сомнительной.
    if not has_technical_ioc:
        reasons.append("context_only_without_ioc")

    suspicious_reasons = _unique_keep_order(reasons) or None

    return ValidatedExtraction(
        apt_name=apt_name,
        raw_apt_name=_clean_token(raw_apt),
        ioc_hash=ioc_hash,
        ioc_ip=ioc_ip,
        ioc_domain=ioc_domain,
        ioc_email=ioc_email,
        ioc_url=ioc_url,
        cve_ids=cve_ids,
        malware_tools=malware_tools,
        countries=countries,
        organizations=organizations,
        industries=industries,
        is_suspicious=bool(suspicious_reasons),
        suspicious_reasons=suspicious_reasons,
    )
