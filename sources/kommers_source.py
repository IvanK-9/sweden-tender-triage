"""Scraper for active Swedish public tenders on KommersAnnons."""

from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

import config
from models import RawTender
from ted_client import SWEDISH_NUTS_LABELS, ensure_system_truststore

logger = logging.getLogger(__name__)

KOMMERS_LIST_URL = "https://www.kommersannons.se/elite/Notice/NoticeList.aspx"
KOMMERS_DETAIL_BASE = "https://www.kommersannons.se/elite/Notice/"


def extract_active_kommers_candidates(html: str) -> list[dict[str, str]]:
    """Extract active notice links and card metadata from KommersAnnons list HTML."""
    soup = BeautifulSoup(html, "html.parser")
    candidates: list[dict[str, str]] = []
    seen_ids: set[str] = set()

    for card in soup.select("div.row.mt-4"):
        card_text = card.get_text(" ", strip=True)
        if not card_text:
            continue
        # Skip awarded/closed notices (Efterannons) and prior information notices (Förhandsannons)
        if "Efterannons" in card_text or "Förhandsannons" in card_text:
            continue

        link = card.find("a", href=re.compile(r"NoticeOverview\.aspx\?ProcurementId=\d+", re.I))
        if not link:
            continue

        href = str(link.get("href", ""))
        pid_match = re.search(r"ProcurementId=(\d+)", href)
        if not pid_match:
            continue

        pid = pid_match.group(1)
        if pid in seen_ids:
            continue
        seen_ids.add(pid)

        h2 = card.find(["h2", "h3"])
        raw_title = h2.get_text(" ", strip=True) if h2 else link.get_text(" ", strip=True)
        # Strip leading reference code like "KS 25/0447 - " if present
        title = re.sub(r"^.*?\s+-\s+", "", raw_title).strip() or raw_title

        candidates.append(
            {
                "pid": pid,
                "url": urljoin(KOMMERS_DETAIL_BASE, href),
                "title": title,
                "card_text": card_text,
            }
        )

    return candidates


def parse_kommers_overview(
    html: str,
    *,
    pid: str,
    url: str,
    fallback_title: str = "",
    cpv_prefix: str = "45",
) -> RawTender | None:
    """Parse a KommersAnnons NoticeOverview page and filter by CPV prefix."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    content = soup.find(id="Content") or soup
    lines = [line.strip() for line in content.get_text("\n").splitlines() if line.strip()]
    full_text = "\n".join(lines)

    cpv_codes = list(dict.fromkeys(re.findall(r"\b(\d{8})(?:-\d)?\b", " ".join(re.findall(r"CPV\s+\d{8}(?:-\d)?", full_text)))))
    if not cpv_codes:
        cpv_codes = list(dict.fromkeys(re.findall(r"\b45\d{6}\b", full_text)))
    if cpv_prefix and not any(code.startswith(cpv_prefix) for code in cpv_codes):
        return None

    def _next_line_after(label: str) -> str:
        for i, line in enumerate(lines[:-1]):
            if label.lower() in line.lower():
                return lines[i + 1]
        return ""

    buyer = _next_line_after("Ansvarig upphandlande organisation") or "Не указан"
    location = _next_line_after("Utförandeort")
    deadline = _next_line_after("Sista dagen för inlämning")
    if deadline and not re.match(r"^\d{4}-\d{2}-\d{2}", deadline):
        dl_match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", full_text)
        deadline = dl_match.group(1) if dl_match else ""

    nuts_codes = list(dict.fromkeys(re.findall(r"\b(SE\d{3})\b", full_text)))
    loc_parts = [location] if location else []
    for code in nuts_codes:
        label = SWEDISH_NUTS_LABELS.get(code)
        if label and label not in location:
            loc_parts.append(f"{label} ({code})")
    location_hint = ", ".join(dict.fromkeys(p for p in loc_parts if p))

    h1 = soup.find("h1")
    raw_h1 = " ".join(h1.get_text(" ", strip=True).split()) if h1 else ""
    title = raw_h1 or " ".join(fallback_title.split()) or f"Kommers #{pid}"

    return RawTender(
        source="KommersAnnons",
        publication_number=f"kommers-{pid}",
        title=title,
        description=full_text[:3500],
        buyer=buyer,
        location_hint=location_hint,
        nuts_codes=nuts_codes,
        deadline=deadline,
        cpv_codes=cpv_codes,
        submission_languages=["SWE"],
        ted_url=url,
    )


class KommersSource:
    """Fetches active Swedish construction tenders from KommersAnnons."""

    name = "KommersAnnons"

    def __init__(self, *, max_detail_checks: int = 35, session: requests.Session | None = None) -> None:
        self.max_detail_checks = max_detail_checks
        self._session = session

    def fetch(self, *, limit: int, cpv_prefix: str = "45") -> list[RawTender]:
        if limit <= 0:
            return []

        ensure_system_truststore()
        own_session = self._session is None
        http = self._session or requests.Session()
        http.headers.setdefault("User-Agent", "Mozilla/5.0")

        results: list[RawTender] = []
        try:
            resp = http.get(KOMMERS_LIST_URL, timeout=config.REQUEST_TIMEOUT_SECONDS)
            resp.raise_for_status()
            candidates = extract_active_kommers_candidates(resp.text)

            for cand in candidates[: self.max_detail_checks]:
                try:
                    detail_resp = http.get(cand["url"], timeout=config.REQUEST_TIMEOUT_SECONDS)
                    if not detail_resp.ok:
                        continue
                except requests.RequestException as exc:
                    logger.debug("KommersAnnons detail fetch failed for %s: %s", cand["pid"], exc)
                    continue

                tender = parse_kommers_overview(
                    detail_resp.text,
                    pid=cand["pid"],
                    url=cand["url"],
                    fallback_title=cand["title"],
                    cpv_prefix=cpv_prefix,
                )
                if tender is not None:
                    results.append(tender)
                    if len(results) >= limit:
                        break
        finally:
            if own_session:
                http.close()

        return results
