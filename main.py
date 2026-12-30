"""CLI entrypoint and shared triage pipeline for sweden-tender-triage."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from google import genai

import config
from analyzer import (
    TenderAnalysis,
    analyze_tender,
    analyze_tender_mock,
    create_genai_client,
)
from dedup import deduplicate_tenders
from exporter import export_all
from models import RawTender
from sources import EAvropSource, KommersSource, TedSource, TenderSource

logger = logging.getLogger("sweden_tender_triage")

DEFAULT_SOURCES = "ted,eavrop,kommers"
ProgressCallback = Callable[[int, int, str], None]


@dataclass
class TriageRunResult:
    """Summary of a completed triage run across one or more sources."""

    analyses: list[TenderAnalysis]
    dry_run: bool
    csv_path: Path | None = None
    md_path: Path | None = None
    json_path: Path | None = None
    failed_count: int = 0
    source_errors: dict[str, str] = field(default_factory=dict)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line options."""
    parser = argparse.ArgumentParser(
        description="Fetch active Swedish construction tenders from TED, e-Avrop, and KommersAnnons and run triage."
    )
    parser.add_argument(
        "--sources",
        default=DEFAULT_SOURCES,
        help=f"Comma-separated sources to query: ted,eavrop,kommers (default: {DEFAULT_SOURCES}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch real tenders from selected portals, but use mock analysis instead of calling Gemini API.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=config.DEFAULT_LIMIT,
        help=f"Maximum number of tenders to fetch per source (default: {config.DEFAULT_LIMIT}).",
    )
    parser.add_argument(
        "--no-xml",
        action="store_true",
        help="Skip fetching per-notice XML details from TED for faster execution.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=config.OUTPUT_DIR,
        help=f"Output directory for CSV, Markdown, and JSON reports (default: {config.OUTPUT_DIR}).",
    )
    return parser.parse_args(argv)


def _build_source_registry(*, fetch_xml: bool) -> dict[str, TenderSource]:
    """Instantiate configured portal adapters."""
    return {
        "ted": TedSource(fetch_xml=fetch_xml),
        "eavrop": EAvropSource(),
        "kommers": KommersSource(),
    }


def parse_sources_list(sources: str | list[str], registry: dict[str, TenderSource]) -> list[str]:
    """Validate and normalize source keys."""
    raw_items = sources.split(",") if isinstance(sources, str) else sources
    keys = [part.strip().lower() for part in raw_items if part.strip()]
    unknown = [k for k in keys if k not in registry]
    if unknown:
        supported = ", ".join(registry.keys())
        raise ValueError(f"Unknown source(s): {', '.join(unknown)}. Supported: {supported}")
    if not keys:
        raise ValueError("At least one source must be specified.")
    return list(dict.fromkeys(keys))


def run_triage(
    *,
    sources: str | list[str] = DEFAULT_SOURCES,
    limit: int = config.DEFAULT_LIMIT,
    fetch_xml: bool = True,
    dry_run: bool = False,
    output_dir: Path = config.OUTPUT_DIR,
    progress_cb: ProgressCallback | None = None,
) -> TriageRunResult:
    """Execute multi-source fetch, deduplication, LLM/mock analysis, and export."""
    if limit <= 0:
        raise ValueError(f"limit must be a positive integer (got {limit}).")

    registry = _build_source_registry(fetch_xml=fetch_xml)
    selected_keys = parse_sources_list(sources, registry)

    effective_dry_run = dry_run
    if not effective_dry_run and not config.GEMINI_API_KEY:
        logger.warning(
            "GEMINI_API_KEY is not set. Automatically enabling --dry-run mode "
            "(add GEMINI_API_KEY to .env for live Gemini analysis)."
        )
        effective_dry_run = True

    all_tenders: list[RawTender] = []
    source_errors: dict[str, str] = {}

    for key in selected_keys:
        adapter = registry[key]
        logger.info("Fetching up to %d CPV %s tenders from %s...", limit, config.CPV_PREFIX, adapter.name)
        try:
            items = adapter.fetch(limit=limit, cpv_prefix="45")
            logger.info("  -> %s returned %d construction tender(s).", adapter.name, len(items))
            all_tenders.extend(items)
        except Exception as exc:
            source_errors[adapter.name] = str(exc)
            logger.error("  -> Source %s failed: %s (continuing with other sources)", adapter.name, exc)

    tenders = deduplicate_tenders(all_tenders)
    if not tenders:
        logger.warning("No matching active tenders collected from selected sources.")
        return TriageRunResult(
            analyses=[],
            dry_run=effective_dry_run,
            source_errors=source_errors,
        )

    if len(tenders) < len(all_tenders):
        logger.info(
            "Deduplicated %d -> %d unique tender(s) across %s.",
            len(all_tenders),
            len(tenders),
            ", ".join(selected_keys),
        )
    else:
        logger.info("Collected %d unique tender(s).", len(tenders))

    client: genai.Client | None = None
    if not effective_dry_run:
        client = create_genai_client(config.GEMINI_API_KEY)
        logger.info("Using Gemini model: %s", config.GEMINI_MODEL)
    else:
        logger.info("Running in --dry-run mode (mock analysis, no Gemini API calls).")

    analyses: list[TenderAnalysis] = []
    failed_count = 0

    for idx, tender in enumerate(tenders, start=1):
        logger.info(
            "[%d/%d] [%s] Analyzing %s — %s",
            idx,
            len(tenders),
            tender.source,
            tender.publication_number,
            tender.title[:60],
        )
        if progress_cb is not None:
            progress_cb(idx, len(tenders), f"[{tender.source}] {tender.title[:60]}")
        try:
            if effective_dry_run:
                result = analyze_tender_mock(tender)
            else:
                assert client is not None
                result = analyze_tender(tender, client=client, model=config.GEMINI_MODEL)
            analyses.append(result)
            logger.info("  -> %s | %s | %s", result.small_firm_verdict, result.budget_sek, result.location)
        except Exception as exc:
            failed_count += 1
            logger.error(
                "  -> Failed to analyze %s: %s (continuing with remaining tenders)",
                tender.publication_number,
                exc,
            )

    if not analyses:
        raise RuntimeError(f"No tenders were successfully analyzed ({failed_count} failed).")

    csv_path, md_path, json_path = export_all(
        analyses,
        output_dir=output_dir,
        dry_run=effective_dry_run,
    )
    logger.info("Saved CSV report: %s", csv_path)
    logger.info("Saved Markdown report: %s", md_path)
    logger.info("Saved JSON cache: %s", json_path)

    return TriageRunResult(
        analyses=analyses,
        dry_run=effective_dry_run,
        csv_path=csv_path,
        md_path=md_path,
        json_path=json_path,
        failed_count=failed_count,
        source_errors=source_errors,
    )


def run_pipeline(args: argparse.Namespace) -> int:
    """Execute CLI triage run and map errors to exit codes."""
    try:
        result = run_triage(
            sources=args.sources,
            limit=args.limit,
            fetch_xml=not args.no_xml,
            dry_run=args.dry_run,
            output_dir=args.output_dir,
        )
    except (ValueError, RuntimeError) as exc:
        logger.error("%s", exc)
        return 1

    if not result.analyses:
        return 0

    if result.failed_count:
        logger.warning(
            "Completed with %d failed tender(s) out of %d.",
            result.failed_count,
            len(result.analyses) + result.failed_count,
        )
    else:
        logger.info("Done! Successfully triaged %d tenders.", len(result.analyses))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Configure logging and run CLI pipeline."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    args = parse_args(argv)
    return run_pipeline(args)


if __name__ == "__main__":
    sys.exit(main())
