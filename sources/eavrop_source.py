"""Scraper for active Swedish public tenders on e-Avrop (below & above EU threshold)."""

from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

import config
from models import RawTender
from ted_client import ensure_system_truststore

logger = logging.getLogger(__name__)

EAVROP_BASE_URL = "https://www.e-avrop.com"
EAVROP_LIST_URL = "https://www.e-avrop.com/e-Upphandling/Default.aspx"


def _extract_asp_form_fields(soup: BeautifulSoup) -> dict[str, str]:
    """Collect ASP.NET WebForms hidden/text state fields for GridView pagination."""
    fields: dict[str, str] = {}
    for inp in soup.find_all("input"):
        name = inp.get("name")
        if name and inp.get("type") in ("hidden", None, "text"):
            fields[name] = str(inp.get("value", ""))
    return fields


def parse_eavrop_page(
    html: str,
    *,
    cpv_prefix: str = "45",
    seen_ids: set[str] | None = None,
) -> list[RawTender]:
    """Parse matching construction tenders from a single e-Avrop HTML page."""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", id=re.compile(r"tenderGridView", re.I))
    if not table:
        return []

    seen = seen_ids if seen_ids is not None else set()
    results: list[RawTender] = []

    for row in table.find_all("tr")[1:]:
        tds = row.find_all("td")
        if len(tds) < 5:
            continue

        link_el = tds[0].find("a")
        raw_title = link_el.get_text(" ", strip=True) if link_el else tds[0].get_text(" ", strip=True)
        title = " ".join(raw_title.split())
        if not title:
            continue

        pub_date = tds[1].get_text(" ", strip=True)
        buyer = tds[2].get_text(" ", strip=True) or "Не указан"
        cpv_raw = tds[3].get_text(" ", strip=True)
        deadline_raw = tds[4].get_text(" ", strip=True)

        cpv_codes = list(dict.fromkeys(re.findall(r"\b\d{8}\b", cpv_raw)))
        if cpv_prefix and not any(code.startswith(cpv_prefix) for code in cpv_codes):
            continue

        href = str(link_el.get("href", "")) if link_el else ""
        detail_url = urljoin(EAVROP_BASE_URL, href) if href else EAVROP_LIST_URL
        id_match = re.search(r"[?&]id=(\d+)", detail_url)
        pub_no = f"eavrop-{id_match.group(1)}" if id_match else f"eavrop-{abs(hash(title)) % 10**6}"
        if pub_no in seen:
            continue
        seen.add(pub_no)

        dl_match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", deadline_raw)
        deadline = dl_match.group(1) if dl_match else deadline_raw

        results.append(
            RawTender(
                source="e-Avrop",
                publication_number=pub_no,
                title=title,
                description=f"Категории CPV на e-Avrop: {cpv_raw}",
                buyer=buyer,
                deadline=deadline,
                publication_date=pub_date,
                cpv_codes=cpv_codes,
                submission_languages=["SWE"],
                ted_url=detail_url,
            )
        )

    return results


class EAvropSource:
    """Fetches active Swedish construction tenders from e-Avrop public listings."""

    name = "e-Avrop"

    def __init__(self, *, max_pages: int = 8, session: requests.Session | None = None) -> None:
        self.max_pages = max_pages
        self._session = session

    def fetch(self, *, limit: int, cpv_prefix: str = "45") -> list[RawTender]:
        if limit <= 0:
            return []

        ensure_system_truststore()
        own_session = self._session is None
        http = self._session or requests.Session()
        http.headers.setdefault("User-Agent", "Mozilla/5.0")

        collected: list[RawTender] = []
        seen_ids: set[str] = set()

        try:
            resp = http.get(EAVROP_LIST_URL, timeout=config.REQUEST_TIMEOUT_SECONDS)
            resp.raise_for_status()
            html = resp.text
            collected.extend(parse_eavrop_page(html, cpv_prefix=cpv_prefix, seen_ids=seen_ids))

            page_num = 2
            while len(collected) < limit and page_num <= self.max_pages:
                soup = BeautifulSoup(html, "html.parser")
                form_data = _extract_asp_form_fields(soup)
                if "__VIEWSTATE" not in form_data:
                    break
                form_data["__EVENTTARGET"] = "ctl00$mainContent$tenderGridView"
                form_data["__EVENTARGUMENT"] = f"Page${page_num}"
                page_resp = http.post(
                    EAVROP_LIST_URL,
                    data=form_data,
                    timeout=config.REQUEST_TIMEOUT_SECONDS,
                )
                page_resp.raise_for_status()
                html = page_resp.text
                page_items = parse_eavrop_page(html, cpv_prefix=cpv_prefix, seen_ids=seen_ids)
                collected.extend(page_items)
                page_num += 1
        finally:
            if own_session:
                http.close()

        return collected[:limit]
