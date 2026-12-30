"""Export analyzed Swedish construction tenders to CSV, Markdown, and JSON cache."""

from __future__ import annotations

import csv
import io
import json
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import config
from analyzer import TenderAnalysis

CSV_FIELDNAMES: list[str] = [
    "source",
    "publication_number",
    "small_firm_verdict",
    "title_ru",
    "buyer",
    "location",
    "budget_sek",
    "deadline",
    "cpv_codes",
    "plain_summary",
    "risk_and_catch",
    "recommended_action",
    "entry_checklist",
    "skallkrav_summary",
    "verdict_reason",
    "ted_url",
]

VERDICT_BADGE: dict[str, str] = {
    "GO": "🟢 GO",
    "MAYBE": "🟡 MAYBE",
    "NO-GO": "🔴 NO-GO",
}


@dataclass(frozen=True)
class CachedReport:
    """Loaded JSON snapshot from output/tenders_YYYY-MM-DD.json."""

    path: Path
    report_date: str
    generated_at: str
    dry_run: bool
    analyses: list[TenderAnalysis]


def _escape_md_cell(value: str) -> str:
    """Escape pipe characters and normalize line breaks for clean Markdown tables."""
    return " ".join(value.replace("|", "\\|").splitlines()).strip()


def render_csv_bytes(analyses: list[TenderAnalysis]) -> bytes:
    """Render tender triage results as UTF-8 BOM CSV bytes for Excel."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_FIELDNAMES)
    writer.writeheader()
    for item in analyses:
        writer.writerow(
            {
                "source": item.source,
                "publication_number": item.publication_number,
                "small_firm_verdict": item.small_firm_verdict,
                "title_ru": item.title_ru,
                "buyer": item.buyer,
                "location": item.location,
                "budget_sek": item.budget_sek,
                "deadline": item.deadline,
                "cpv_codes": ", ".join(item.cpv_codes),
                "plain_summary": item.plain_summary,
                "risk_and_catch": item.risk_and_catch,
                "recommended_action": item.recommended_action,
                "entry_checklist": item.entry_checklist,
                "skallkrav_summary": "; ".join(item.skallkrav_summary),
                "verdict_reason": item.verdict_reason,
                "ted_url": item.ted_url,
            }
        )
    return buffer.getvalue().encode("utf-8-sig")


def export_csv(analyses: list[TenderAnalysis], output_path: Path) -> Path:
    """Write tender triage results to UTF-8 BOM CSV for direct opening in Excel."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(render_csv_bytes(analyses))
    return output_path


def render_markdown_text(
    analyses: list[TenderAnalysis],
    *,
    report_date: date,
    dry_run: bool = False,
) -> str:
    """Render a client-ready Markdown digest with summary table and tender cards."""
    counts = Counter(item.small_firm_verdict for item in analyses)
    source_counts = Counter(item.source for item in analyses)
    sources_str = ", ".join(f"{src}: {cnt}" for src, cnt in source_counts.items()) or "—"
    stockholm_count = sum(1 for item in analyses if "stockholm" in item.location.lower())
    mode_note = (
        "⚠️ Режим: **DRY-RUN (мок-анализ без вызова Gemini API)**"
        if dry_run
        else "🤖 Режим: **Gemini LLM**"
    )

    lines: list[str] = [
        f"# Строительные тендеры Швеции — триаж от {report_date.isoformat()}",
        "",
        f"{mode_note} | Проанализировано: **{len(analyses)}** ({sources_str}) | "
        f"🟢 GO: **{counts['GO']}** · 🟡 MAYBE: **{counts['MAYBE']}** · 🔴 NO-GO: **{counts['NO-GO']}** | "
        f"📍 Стокгольм: **{stockholm_count}**",
        "",
        "## Сводная таблица",
        "",
        "| № | Источник | Вердикт | Тендер | Заказчик | Локация | Бюджет | Дедлайн | Ссылка |",
        "|---|---|---|---|---|---|---|---|---|",
    ]

    for idx, item in enumerate(analyses, start=1):
        badge = VERDICT_BADGE.get(item.small_firm_verdict, item.small_firm_verdict)
        lines.append(
            "| "
            + " | ".join(
                [
                    str(idx),
                    _escape_md_cell(item.source),
                    badge,
                    _escape_md_cell(item.title_ru),
                    _escape_md_cell(item.buyer),
                    _escape_md_cell(item.location),
                    _escape_md_cell(item.budget_sek),
                    _escape_md_cell(item.deadline),
                    f"[{item.publication_number}]({item.ted_url})",
                ]
            )
            + " |"
        )

    lines.extend(["", "## Карточки тендеров", ""])

    for idx, item in enumerate(analyses, start=1):
        badge = VERDICT_BADGE.get(item.small_firm_verdict, item.small_firm_verdict)
        cpv_display = ", ".join(item.cpv_codes) if item.cpv_codes else "Не указаны"
        lines.extend(
            [
                f"### {idx}. {badge} [{item.source}] — {item.title_ru}",
                "",
                f"- **Источник / ID:** {item.source} — [{item.publication_number}]({item.ted_url})",
                f"- **Заказчик:** {item.buyer}",
                f"- **Локация:** {item.location}",
                f"- **Бюджет:** {item.budget_sek}",
                f"- **Дедлайн:** {item.deadline}",
                f"- **CPV:** {cpv_display}",
                f"- **Суть работ:** {item.plain_summary or item.title_ru}",
                f"- **Подвох и оценка (5–20 чел.):** {item.risk_and_catch or item.verdict_reason}",
                f"- **Следующий шаг:** {item.recommended_action or 'Проверить документацию на портале'}",
                f"- **Что подготовить:** {item.entry_checklist or 'См. требования ниже'}",
                "- **Ключевые требования (skallkrav):**",
            ]
        )
        if item.skallkrav_summary:
            for req in item.skallkrav_summary:
                lines.append(f"  - {req}")
        else:
            lines.append("  - Не указаны в краткой сводке")
        lines.append("")

    return "\n".join(lines)


def export_markdown(
    analyses: list[TenderAnalysis],
    output_path: Path,
    *,
    report_date: date,
    dry_run: bool = False,
) -> Path:
    """Write a client-ready Markdown digest with summary table and tender cards."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    text = render_markdown_text(analyses, report_date=report_date, dry_run=dry_run)
    output_path.write_text(text, encoding="utf-8")
    return output_path


def export_json(
    analyses: list[TenderAnalysis],
    output_path: Path,
    *,
    report_date: date,
    dry_run: bool = False,
) -> Path:
    """Write structured TenderAnalysis records to JSON cache for instant dashboard loading."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "report_date": report_date.isoformat(),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "dry_run": dry_run,
        "count": len(analyses),
        "tenders": [item.model_dump(mode="json") for item in analyses],
    }
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return output_path


def list_cached_json_files(output_dir: Path = config.OUTPUT_DIR) -> list[Path]:
    """Return available tenders_YYYY-MM-DD.json cache files sorted newest-first."""
    if not output_dir.is_dir():
        return []
    return sorted(output_dir.glob("tenders_*.json"), reverse=True)


def load_json_cache(json_path: Path) -> CachedReport:
    """Load a tenders_*.json cache file into validated TenderAnalysis objects."""
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        items = [TenderAnalysis.model_validate(entry) for entry in raw]
        return CachedReport(
            path=json_path,
            report_date=json_path.stem.removeprefix("tenders_"),
            generated_at="",
            dry_run=False,
            analyses=items,
        )

    tenders_raw = raw.get("tenders", []) if isinstance(raw, dict) else []
    items = [TenderAnalysis.model_validate(entry) for entry in tenders_raw]
    return CachedReport(
        path=json_path,
        report_date=str(raw.get("report_date") or json_path.stem.removeprefix("tenders_")),
        generated_at=str(raw.get("generated_at") or ""),
        dry_run=bool(raw.get("dry_run", False)),
        analyses=items,
    )


def export_all(
    analyses: list[TenderAnalysis],
    *,
    output_dir: Path = config.OUTPUT_DIR,
    report_date: date | None = None,
    dry_run: bool = False,
) -> tuple[Path, Path, Path]:
    """Generate dated CSV, Markdown, and JSON cache reports in output_dir."""
    target_date = report_date or date.today()
    stamp = target_date.isoformat()
    csv_path = export_csv(analyses, output_dir / f"tenders_{stamp}.csv")
    md_path = export_markdown(
        analyses,
        output_dir / f"tenders_{stamp}.md",
        report_date=target_date,
        dry_run=dry_run,
    )
    json_path = export_json(
        analyses,
        output_dir / f"tenders_{stamp}.json",
        report_date=target_date,
        dry_run=dry_run,
    )
    return csv_path, md_path, json_path


def export_reports(
    analyses: list[TenderAnalysis],
    *,
    output_dir: Path = config.OUTPUT_DIR,
    report_date: date | None = None,
    dry_run: bool = False,
) -> tuple[Path, Path]:
    """Generate CSV, Markdown, and JSON cache reports, returning (csv_path, md_path)."""
    csv_path, md_path, _ = export_all(
        analyses,
        output_dir=output_dir,
        report_date=report_date,
        dry_run=dry_run,
    )
    return csv_path, md_path
