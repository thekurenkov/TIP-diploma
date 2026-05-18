from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from bs4 import BeautifulSoup


EN_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


def parse_html(text: str) -> BeautifulSoup:
    return BeautifulSoup(text, "html.parser")


def load_html(path: Path) -> BeautifulSoup:
    return parse_html(path.read_text(encoding="utf-8", errors="ignore"))


def extract_title(soup: BeautifulSoup) -> str:
    if soup.title and soup.title.string:
        return soup.title.string.strip()
    h1 = soup.find("h1")
    if h1 and h1.get_text():
        return h1.get_text(strip=True)
    return ""


def _parse_iso(dt_str: str) -> Optional[datetime]:
    if not dt_str:
        return None
    dt_str = dt_str.strip()
    dt_str = dt_str.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(dt_str).astimezone(timezone.utc)
    except Exception:
        return None


def _parse_en_date_text(text: str) -> Optional[datetime]:
    if not text:
        return None
    # Примеры: "Nov 12, 2025", "19 Sep 2025", "October 5, 2025"
    patterns = [
        r"(?P<month>[A-Za-z]+)\s+(?P<day>\d{1,2}),\s*(?P<year>20\d{2})",
        r"(?P<day>\d{1,2})\s+(?P<month>[A-Za-z]+)\s+(?P<year>20\d{2})",
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if not m:
            continue
        parts = m.groupdict()
        month = EN_MONTHS.get(parts["month"].lower())
        if not month:
            continue
        day = int(parts["day"])
        year = int(parts["year"])
        return datetime(year, month, day, tzinfo=timezone.utc)
    return None


def extract_date(soup: BeautifulSoup) -> Optional[datetime]:
    # meta article:published_time
    meta = soup.find("meta", {"property": "article:published_time"})
    if meta and meta.get("content"):
        dt = _parse_iso(meta.get("content"))
        if dt:
            return dt

    # Первый time-тег (берем первое значение, чтобы не путать с "Last updated")
    for time_tag in soup.find_all("time"):
        if time_tag.get("datetime"):
            dt = _parse_iso(time_tag.get("datetime"))
            if dt:
                return dt
        txt = time_tag.get_text(" ", strip=True)
        dt = _parse_en_date_text(txt)
        if dt:
            return dt

    # Поиск ISO в тексте
    iso_match = re.search(r"20\d{2}-\d{2}-\d{2}T[^\"<\\s]+", soup.get_text(" ", strip=True))
    if iso_match:
        dt = _parse_iso(iso_match.group(0))
        if dt:
            return dt

    # Поиск текстовой даты (берем первое вхождение)
    text_dt = _parse_en_date_text(soup.get_text(" ", strip=True))
    if text_dt:
        return text_dt

    return None


def extract_canonical(soup: BeautifulSoup) -> Optional[str]:
    link = soup.find("link", {"rel": "canonical"})
    if link and link.get("href"):
        return link["href"]
    return None


def extract_main_text(
    soup: BeautifulSoup, preferred_keywords: Iterable[str] = ()
) -> str:
    keywords = [kw.lower() for kw in preferred_keywords]
    candidates: list[tuple[int, str]] = []

    def _score(tag) -> int:
        text = tag.get_text(" ", strip=True)
        return len(text)

    # Сначала ищем article
    for tag in soup.find_all(["article"]):
        text = tag.get_text(" ", strip=True)
        if text:
            candidates.append((_score(tag), text))

    # Затем дивы/секции с ключами
    for tag in soup.find_all(["div", "section"]):
        cls_list = " ".join(tag.get("class", [])).lower()
        if keywords and not any(kw in cls_list for kw in keywords):
            continue
        text = tag.get_text(" ", strip=True)
        if text:
            candidates.append((_score(tag), text))

    if candidates:
        candidates.sort(key=lambda x: x[0], reverse=True)
        return candidates[0][1]

    # Фолбек: весь текст
    return soup.get_text(" ", strip=True)
