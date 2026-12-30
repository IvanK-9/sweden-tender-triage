"""Shared normalized tender models for all procurement sources."""

from __future__ import annotations

from pydantic import BaseModel, Field


class RawTender(BaseModel):
    """Normalized representation of a construction notice from TED or Swedish portals."""

    source: str = "TED"
    publication_number: str
    title: str
    description: str
    buyer: str
    buyer_city: str = ""
    location_hint: str = ""
    nuts_codes: list[str] = Field(default_factory=list)
    estimated_value: str = ""
    currency: str = ""
    deadline: str = ""
    publication_date: str = ""
    cpv_codes: list[str] = Field(default_factory=list)
    submission_languages: list[str] = Field(default_factory=list)
    selection_criteria: str = ""
    contract_conditions: str = ""
    document_urls: list[str] = Field(default_factory=list)
    xml_url: str = ""
    xml_excerpt: str = ""
    ted_url: str = ""
