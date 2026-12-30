"""TED Search API v3 source adapter."""

from __future__ import annotations

from models import RawTender
from ted_client import fetch_active_swedish_construction_tenders


class TedSource:
    """Fetches active Swedish construction tenders from TED Search API v3."""

    name = "TED"

    def __init__(self, *, fetch_xml: bool = True) -> None:
        self.fetch_xml = fetch_xml

    def fetch(self, *, limit: int, cpv_prefix: str = "45") -> list[RawTender]:
        del cpv_prefix  # TED query uses CPV_ROOT_CODE (45000000), covering all 45* codes.
        return fetch_active_swedish_construction_tenders(
            limit=limit,
            fetch_xml=self.fetch_xml,
        )
