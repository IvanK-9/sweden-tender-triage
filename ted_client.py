"""Client for querying active Swedish construction tenders from TED Search API v3."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from typing import Any

import requests
import truststore

import config
from models import RawTender

logger = logging.getLogger(__name__)

_SSL_INJECTED = False

# Core Swedish NUTS-3 codes for readable location enrichment (especially Stockholm)
SWEDISH_NUTS_LABELS: dict[str, str] = {
    "SE110": "Stockholms län",
    "SE121": "Uppsala län",
    "SE122": "Södermanlands län",
    "SE123": "Östergötlands län",
    "SE124": "Örebro län",
    "SE125": "Västmanlands län",
    "SE211": "Jönköpings län",
    "SE212": "Kronobergs län",
    "SE213": "Kalmar län",
    "SE214": "Gotlands län",
    "SE221": "Blekinge län",
    "SE224": "Skåne län",
    "SE231": "Hallands län",
    "SE232": "Västra Götalands län",
    "SE311": "Värmlands län",
    "SE312": "Dalarnas län",
    "SE313": "Gävleborgs län",
    "SE321": "Västernorrlands län",
    "SE322": "Jämtlands län",
    "SE331": "Västerbottens län",
    "SE332": "Norrbottens län",
}

TED_SEARCH_FIELDS: list[str] = [
    "publication-number",
    "title-proc",
    "title-lot",
    "notice-title",
    "description-proc",
    "description-lot",
    "buyer-name",
    "buyer-city",
    "estimated-value-proc",
    "estimated-value-cur-proc",
    "estimated-value-lot",
    "estimated-value-cur-lot",
    "framework-estimated-value",
    "framework-estimated-value-cur",
    "framework-maximum-value-lot",
    "framework-maximum-value-cur-lot",
    "deadline-receipt-tender-date-lot",
    "deadline-receipt-request-date-lot",
    "deadline",
    "place-of-performance",
    "place-of-performance-city-lot",
    "place-of-performance-city-proc",
    "selection-criterion-name-lot",
    "selection-criterion-description-lot",
    "exclusion-grounds-description",
    "contract-conditions-description-lot",
    "classification-cpv",
    "publication-date",
    "submission-language",
    "document-url-lot",
]


def ensure_system_truststore() -> None:
    """Inject OS native truststore so Windows/corporate roots work with requests."""
    global _SSL_INJECTED
    if _SSL_INJECTED:
        return
    try:
        truststore.inject_into_ssl()
        _SSL_INJECTED = True
    except Exception as exc:  # pragma: no cover - defensive fallback
        logger.debug("Could not inject system truststore: %s", exc)


def _flatten_strings(value: Any) -> list[str]:
    """Flatten nested lists/scalars into clean non-empty strings."""
    if value is None:
        return []
    if isinstance(value, str):
        cleaned = " ".join(value.split())
        return [cleaned] if cleaned else []
    if isinstance(value, (int, float)):
        return [str(value)]
    if isinstance(value, list):
        items: list[str] = []
        for item in value:
            items.extend(_flatten_strings(item))
        return items
    return [str(value)]


def _extract_localized_text(
    value: Any,
    preferred_langs: tuple[str, ...] = ("swe", "eng", "mul"),
) -> str:
    """Extract readable text from TED multilingual dicts, lists, or scalars."""
    if value is None:
        return ""
    if isinstance(value, dict):
        lowered = {str(k).lower(): v for k, v in value.items()}
        for lang in preferred_langs:
            if lang in lowered:
                parts = _flatten_strings(lowered[lang])
                if parts:
                    return " | ".join(dict.fromkeys(parts))
        for fallback_val in value.values():
            parts = _flatten_strings(fallback_val)
            if parts:
                return " | ".join(dict.fromkeys(parts))
        return ""
    parts = _flatten_strings(value)
    return " | ".join(dict.fromkeys(parts))


def _first_scalar(value: Any) -> str:
    """Return the first non-empty string from a scalar, list, or multilingual dict."""
    if isinstance(value, dict):
        return _extract_localized_text(value)
    parts = _flatten_strings(value)
    return parts[0] if parts else ""


def _extract_value_and_currency(notice: dict[str, Any]) -> tuple[str, str]:
    """Pick the first available estimated value and currency pair."""
    candidates = [
        ("estimated-value-proc", "estimated-value-cur-proc"),
        ("estimated-value-lot", "estimated-value-cur-lot"),
        ("framework-estimated-value", "framework-estimated-value-cur"),
        ("framework-maximum-value-lot", "framework-maximum-value-cur-lot"),
    ]
    for val_key, cur_key in candidates:
        val = _first_scalar(notice.get(val_key))
        if val:
            cur = _first_scalar(notice.get(cur_key)) or "SEK"
            return val, cur
    return "", ""


def _extract_deadline(notice: dict[str, Any]) -> str:
    """Extract the most relevant tender/request submission deadline."""
    for key in (
        "deadline-receipt-tender-date-lot",
        "deadline-receipt-request-date-lot",
        "deadline",
    ):
        raw = _first_scalar(notice.get(key))
        if raw:
            return raw
    return ""


def _build_location_hint(notice: dict[str, Any], nuts_codes: list[str], buyer_city: str) -> str:
    """Combine place-of-performance cities, NUTS labels, and buyer city."""
    parts: list[str] = []
    for key in ("place-of-performance-city-lot", "place-of-performance-city-proc"):
        city = _extract_localized_text(notice.get(key))
        if city:
            parts.append(city)
    for code in nuts_codes:
        label = SWEDISH_NUTS_LABELS.get(code)
        if label:
            parts.append(f"{label} ({code})")
    if not parts and buyer_city:
        parts.append(f"покупатель: {buyer_city}")
    return ", ".join(dict.fromkeys(parts))


def _fetch_xml_excerpt(
    xml_url: str,
    session: requests.Session,
    timeout: int = 15,
    max_chars: int = 3500,
) -> str:
    """Fetch notice eForms XML and extract unique descriptive/requirement snippets."""
    if not xml_url:
        return ""
    try:
        response = session.get(xml_url, timeout=timeout)
        response.raise_for_status()
        root = ET.fromstring(response.content)
    except (requests.RequestException, ET.ParseError) as exc:
        logger.debug("Skipping XML enrichment for %s: %s", xml_url, exc)
        return ""

    target_tags = {"Description", "Note", "CalculationExpression", "Requirement"}
    snippets: list[str] = []
    seen: set[str] = set()
    total_len = 0

    for elem in root.iter():
        tag = elem.tag.split("}")[-1]
        if tag not in target_tags or not elem.text:
            continue
        cleaned = " ".join(elem.text.split())
        if len(cleaned) < 20 or cleaned in seen:
            continue
        seen.add(cleaned)
        snippets.append(cleaned)
        total_len += len(cleaned) + 3
        if total_len >= max_chars:
            break

    return " | ".join(snippets)[:max_chars]


def normalize_notice(
    notice: dict[str, Any],
    *,
    fetch_xml: bool = True,
    session: requests.Session | None = None,
) -> RawTender:
    """Convert a raw TED Search API v3 notice dict into a normalized RawTender."""
    pub_no = _first_scalar(notice.get("publication-number")) or "UNKNOWN"

    title = (
        _extract_localized_text(notice.get("title-proc"))
        or _extract_localized_text(notice.get("title-lot"))
        or _extract_localized_text(notice.get("notice-title"))
        or f"Notice {pub_no}"
    )

    desc_parts = [
        _extract_localized_text(notice.get("description-proc")),
        _extract_localized_text(notice.get("description-lot")),
    ]
    description = "\n".join(dict.fromkeys(p for p in desc_parts if p))

    buyer = _extract_localized_text(notice.get("buyer-name")) or "Не указан"
    buyer_city = _extract_localized_text(notice.get("buyer-city"))

    raw_nuts = _flatten_strings(notice.get("place-of-performance"))
    nuts_codes = list(dict.fromkeys(c for c in raw_nuts if c != config.COUNTRY_CODE))
    location_hint = _build_location_hint(notice, nuts_codes, buyer_city)

    estimated_value, currency = _extract_value_and_currency(notice)
    deadline = _extract_deadline(notice)
    publication_date = _first_scalar(notice.get("publication-date"))
    cpv_codes = list(dict.fromkeys(_flatten_strings(notice.get("classification-cpv"))))
    submission_languages = list(dict.fromkeys(_flatten_strings(notice.get("submission-language"))))
    document_urls = list(dict.fromkeys(_flatten_strings(notice.get("document-url-lot"))))

    sel_parts = [
        _extract_localized_text(notice.get("selection-criterion-name-lot")),
        _extract_localized_text(notice.get("selection-criterion-description-lot")),
        _extract_localized_text(notice.get("exclusion-grounds-description")),
    ]
    selection_criteria = " | ".join(dict.fromkeys(p for p in sel_parts if p))
    contract_conditions = _extract_localized_text(notice.get("contract-conditions-description-lot"))

    links = notice.get("links") if isinstance(notice.get("links"), dict) else {}
    xml_links = links.get("xml") if isinstance(links.get("xml"), dict) else {}
    xml_url = _first_scalar(xml_links.get("MUL")) or f"https://ted.europa.eu/en/notice/{pub_no}/xml"

    html_links = links.get("html") if isinstance(links.get("html"), dict) else {}
    ted_url = (
        _first_scalar(html_links.get("ENG"))
        or config.TED_DETAIL_URL_TEMPLATE.format(publication_number=pub_no)
    )

    xml_excerpt = ""
    if fetch_xml and session is not None:
        xml_excerpt = _fetch_xml_excerpt(xml_url, session=session)

    return RawTender(
        publication_number=pub_no,
        title=title,
        description=description,
        buyer=buyer,
        buyer_city=buyer_city,
        location_hint=location_hint,
        nuts_codes=nuts_codes,
        estimated_value=estimated_value,
        currency=currency,
        deadline=deadline,
        publication_date=publication_date,
        cpv_codes=cpv_codes,
        submission_languages=submission_languages,
        selection_criteria=selection_criteria,
        contract_conditions=contract_conditions,
        document_urls=document_urls,
        xml_url=xml_url,
        xml_excerpt=xml_excerpt,
        ted_url=ted_url,
    )


def build_expert_query(
    country_code: str = config.COUNTRY_CODE,
    cpv_code: str = config.CPV_ROOT_CODE,
    notice_type: str = config.NOTICE_TYPE,
) -> str:
    """Build TED v3 expert search query sorted newest-first."""
    return (
        f"place-of-performance IN ({country_code}) "
        f"AND classification-cpv IN ({cpv_code}) "
        f"AND notice-type IN ({notice_type}) "
        f"SORT BY publication-date DESC"
    )


def fetch_active_swedish_construction_tenders(
    limit: int = config.DEFAULT_LIMIT,
    *,
    fetch_xml: bool = True,
    session: requests.Session | None = None,
) -> list[RawTender]:
    """Fetch active construction Contract Notices in Sweden from TED Search API v3."""
    if limit <= 0:
        raise ValueError("limit must be a positive integer")

    ensure_system_truststore()
    own_session = session is None
    http = session or requests.Session()

    payload = {
        "query": build_expert_query(),
        "fields": TED_SEARCH_FIELDS,
        "limit": limit,
        "page": 1,
        "scope": "ACTIVE",
    }

    try:
        response = http.post(
            config.TED_API_URL,
            json=payload,
            timeout=config.REQUEST_TIMEOUT_SECONDS,
        )
        if not response.ok:
            raise RuntimeError(
                f"TED API returned HTTP {response.status_code}: {response.text[:500]}"
            )
        data = response.json()
    finally:
        if own_session and not fetch_xml:
            http.close()

    notices = data.get("notices", [])
    if not isinstance(notices, list):
        raise RuntimeError(f"Unexpected TED API response shape: {type(notices).__name__}")

    tenders: list[RawTender] = []
    try:
        for notice in notices[:limit]:
            if isinstance(notice, dict):
                tenders.append(normalize_notice(notice, fetch_xml=fetch_xml, session=http))
    finally:
        if own_session:
            http.close()

    return tenders


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    results = fetch_active_swedish_construction_tenders(limit=10, fetch_xml=True)
    print(f"Fetched {len(results)} active Swedish construction tenders:")
    for idx, item in enumerate(results, start=1):
        budget = f"{item.estimated_value} {item.currency}".strip() or "Не указан"
        print(
            f"{idx:2d}. [{item.publication_number}] {item.title[:65]} | "
            f"Buyer: {item.buyer} | Loc: {item.location_hint or '-'} | "
            f"Budget: {budget} | Deadline: {item.deadline or '-'}"
        )
