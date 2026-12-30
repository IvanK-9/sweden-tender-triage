"""Telegram digest sender for sweden-tender-triage."""

from __future__ import annotations

import html
import logging
import time
from pathlib import Path

import requests

from analyzer import TenderAnalysis

logger = logging.getLogger(__name__)


def load_sent_ids(state_file: Path) -> set[str]:
    """Read previously notified publication numbers from disk."""
    if not state_file.exists():
        return set()
    return {
        line.strip()
        for line in state_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }


def save_sent_ids(state_file: Path, ids: set[str]) -> None:
    """Persist notified publication numbers to disk."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text("\n".join(sorted(ids)) + "\n", encoding="utf-8")


def format_digest_html(analyses: list[TenderAnalysis], *, dry_run: bool, max_items: int = 8) -> str:
    """Format prioritized GO/MAYBE tenders into a Telegram HTML message."""
    priority = {"GO": 0, "MAYBE": 1, "NO-GO": 2}
    ordered = sorted(analyses, key=lambda a: priority.get(a.small_firm_verdict, 3))
    go_count = sum(1 for a in analyses if a.small_firm_verdict == "GO")
    maybe_count = sum(1 for a in analyses if a.small_firm_verdict == "MAYBE")

    mode_badge = "dry-run" if dry_run else "Gemini AI"
    lines = [
        f"🇸🇪 <b>Шведские строительные тендеры ({mode_badge})</b>",
        f"Новых: <b>{len(analyses)}</b> | GO: <b>{go_count}</b> | MAYBE: <b>{maybe_count}</b>\n",
    ]

    for item in ordered[:max_items]:
        icon = "🟢" if item.small_firm_verdict == "GO" else ("🟡" if item.small_firm_verdict == "MAYBE" else "🔴")
        title = html.escape(item.title_ru[:85])
        loc = html.escape(item.location[:50])
        budget = html.escape(item.budget_sek)
        deadline = html.escape(item.deadline)
        url = html.escape(item.ted_url, quote=True)
        lines.append(
            f"{icon} <b>[{html.escape(item.small_firm_verdict)}] {title}</b>\n"
            f"📍 {loc} | 💰 {budget} | ⏳ {deadline}\n"
            f"🔗 <a href=\"{url}\">{html.escape(item.source)}: {html.escape(item.publication_number)}</a>\n"
        )

    if len(ordered) > max_items:
        lines.append(f"<i>...и ещё {len(ordered) - max_items} в приложенном CSV-отчёте.</i>")

    return "\n".join(lines)


def send_telegram_digest(
    analyses: list[TenderAnalysis],
    *,
    bot_token: str,
    chat_id: str,
    csv_path: Path,
    dry_run: bool,
    state_file: Path | None = None,
) -> int:
    """Send new tender digest and CSV file to Telegram. Returns number of new tenders sent."""
    if not bot_token or not chat_id:
        logger.warning("TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID missing; skipping Telegram notification.")
        return 0

    sent_ids = load_sent_ids(state_file) if state_file else set()
    fresh = [a for a in analyses if a.publication_number not in sent_ids]

    if not fresh:
        logger.info("No new tenders since last notification (%d already sent).", len(analyses))
        return 0

    msg_html = format_digest_html(fresh, dry_run=dry_run)
    api_base = f"https://api.telegram.org/bot{bot_token}"

    def _post_retry(url: str, **kwargs) -> requests.Response:
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                r = requests.post(url, timeout=20, **kwargs)
                r.raise_for_status()
                return r
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
        assert last_exc is not None
        raise last_exc

    _post_retry(
        f"{api_base}/sendMessage",
        json={
            "chat_id": chat_id,
            "text": msg_html[:4000],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
    )

    if csv_path.exists():
        with csv_path.open("rb") as f:
            _post_retry(
                f"{api_base}/sendDocument",
                data={"chat_id": chat_id, "caption": f"📎 Полный отчёт ({len(analyses)} тендеров)"},
                files={"document": (csv_path.name, f, "text/csv")},
            )

    if state_file:
        sent_ids.update(a.publication_number for a in fresh)
        save_sent_ids(state_file, sent_ids)

    logger.info("Sent Telegram tender digest with %d new tender(s).", len(fresh))
    return len(fresh)
