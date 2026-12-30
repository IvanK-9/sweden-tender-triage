"""Base protocol for procurement notice sources."""

from __future__ import annotations

from typing import Protocol

from models import RawTender


class TenderSource(Protocol):
    """Unified interface for fetching active construction tenders from a portal."""

    name: str

    def fetch(self, *, limit: int, cpv_prefix: str = "45") -> list[RawTender]:
        """Fetch up to `limit` active tenders matching `cpv_prefix`."""
        ...
