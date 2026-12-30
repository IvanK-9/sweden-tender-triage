"""Deduplication utilities across TED and national Swedish procurement portals."""

from __future__ import annotations

import re

from models import RawTender


def _normalize_key_part(text: str) -> str:
    """Normalize tender title or buyer name for cross-source deduplication."""
    cleaned = re.sub(r"[^\w\s]", " ", text.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def deduplicate_tenders(tenders: list[RawTender]) -> list[RawTender]:
    """Remove cross-portal duplicates while preserving order and priority."""
    seen: set[tuple[str, str]] = set()
    unique: list[RawTender] = []
    for tender in tenders:
        key = (_normalize_key_part(tender.title), _normalize_key_part(tender.buyer))
        if key in seen:
            continue
        seen.add(key)
        unique.append(tender)
    return unique
