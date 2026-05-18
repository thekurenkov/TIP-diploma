from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional


@dataclass
class ArticlePayload:
    external_id: str
    title: str
    content: str
    published_at: datetime
    url: str
    raw: Optional[Any] = None
