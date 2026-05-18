from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Iterable

from ..schemas import ArticlePayload


class Collector(ABC):
    name: str

    @abstractmethod
    def fetch(self, since: datetime, until: datetime | None = None) -> Iterable[ArticlePayload]:
        """Верните статьи, опубликованные не ранее даты `since` (и не позже `until`, если задано)."""
        raise NotImplementedError
