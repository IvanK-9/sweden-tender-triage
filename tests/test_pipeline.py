"""Unit tests for sweden-tender-triage modules and multi-source adapters."""

from __future__ import annotations

import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import analyzer
import app
import dedup
import exporter
import main
import ted_client
from models import RawTender
from sources.eavrop_source import parse_eavrop_page
from sources.kommers_source import extract_active_kommers_candidates, parse_kommers_overview


class TestTedClient(unittest.TestCase):
    def test_normalize_notice_extracts_multilingual_and_stockholm(self) -> None:
        raw_notice = {
            "publication-number": "827603-2026",
            "title-proc": {"swe": "Boardingdiskar Pir F"},
            "description-lot": {"swe": ["Montering av diskar i pir F på Stockholm Arlanda Airport."]},
            "buyer-name": {"swe": ["Swedavia AB"]},
            "buyer-city": {"mul": ["Stockholm Arlanda"]},
            "place-of-performance": ["SE110", "SWE"],
            "estimated-value-proc": "6000000",
            "estimated-value-cur-proc": "SEK",
            "deadline-receipt-request-date-lot": ["2027-01-07+01:00"],
            "publication-date": "2026-11-27+01:00",
            "classification-cpv": ["45421150", "45421150"],
            "submission-language": ["SWE"],
            "links": {
                "xml": {"MUL": "https://ted.europa.eu/en/notice/827603-2026/xml"},
                "html": {"ENG": "https://ted.europa.eu/en/notice/-/detail/827603-2026"},
            },
        }
        tender = ted_client.normalize_notice(raw_notice, fetch_xml=False)
        self.assertEqual(tender.source, "TED")
        self.assertEqual(tender.publication_number, "827603-2026")
        self.assertEqual(tender.title, "Boardingdiskar Pir F")
        self.assertEqual(tender.buyer, "Swedavia AB")
        self.assertIn("Stockholms län (SE110)", tender.location_hint)
        self.assertEqual(tender.estimated_value, "6000000")
        self.assertEqual(tender.currency, "SEK")
        self.assertEqual(tender.deadline, "2027-01-07+01:00")
        self.assertEqual(tender.cpv_codes, ["45421150"])
        self.assertEqual(tender.ted_url, "https://ted.europa.eu/en/notice/-/detail/827603-2026")

    def test_fetch_raises_on_http_error(self) -> None:
        mock_session = MagicMock()
        mock_resp = MagicMock(ok=False, status_code=400, text="Bad query")
        mock_session.post.return_value = mock_resp

        with self.assertRaises(RuntimeError):
            ted_client.fetch_active_swedish_construction_tenders(
                limit=5, fetch_xml=False, session=mock_session
            )


class TestNationalSourcesAndDedup(unittest.TestCase):
    def test_parse_eavrop_page_filters_cpv_45(self) -> None:
        html = """
        <table id="ctl00_mainContent_tenderGridView">
          <tr><th>Rubrik</th><th>Publicerad</th><th>Org</th><th>Område</th><th>Datum</th></tr>
          <tr>
            <td><a href="/sfab/visa/upphandling.aspx?id=75198">Kylcentral Slagsta Strand</a></td>
            <td>2026-11-10</td>
            <td>sfab</td>
            <td>45000000: Anläggningsarbete<br/>31214000: Ställverk</td>
            <td>2026-12-15</td>
          </tr>
          <tr>
            <td><a href="/halland/visa/upphandling.aspx?id=99999">Lyftselar</a></td>
            <td>2026-11-10</td>
            <td>Region Halland</td>
            <td>33190000: Medicinteknik</td>
            <td>2026-12-15</td>
          </tr>
        </table>
        """
        items = parse_eavrop_page(html, cpv_prefix="45")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].source, "e-Avrop")
        self.assertEqual(items[0].publication_number, "eavrop-75198")
        self.assertEqual(items[0].title, "Kylcentral Slagsta Strand")
        self.assertEqual(items[0].ted_url, "https://www.e-avrop.com/sfab/visa/upphandling.aspx?id=75198")

    def test_kommers_list_skips_efterannons_and_parses_overview(self) -> None:
        list_html = """
        <div class="row mt-4">
          <div class="col-md-8">
            <h2><a href="NoticeOverview.aspx?ProcurementId=74340">- Utbyte av sticketak</a></h2>
            <span>Meddelande om upphandling</span>
          </div>
        </div>
        <div class="row mt-4">
          <div class="col-md-8">
            <h2><a href="NoticeOverview.aspx?ProcurementId=70001">- Gammalt avtal</a></h2>
            <span>Efterannons</span>
          </div>
        </div>
        """
        cands = extract_active_kommers_candidates(list_html)
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["pid"], "74340")

        overview_html = """
        <div id="Content">
          <h1>Utbyte av sticketak</h1>
          <div>Utförandeort</div><div>Stockholms län</div>
          <div>Ansvarig upphandlande organisation för den här upphandlingen är</div><div>Nacka kommun</div>
          <div>Sista dagen för inlämning</div><div>2027-01-11</div>
          <div>CPV 45261210-9 Takarbeten</div>
          <div>Nuts SE110</div>
        </div>
        """
        tender = parse_kommers_overview(
            overview_html,
            pid="74340",
            url="https://www.kommersannons.se/elite/Notice/NoticeOverview.aspx?ProcurementId=74340",
            cpv_prefix="45",
        )
        self.assertIsNotNone(tender)
        assert tender is not None
        self.assertEqual(tender.source, "KommersAnnons")
        self.assertEqual(tender.buyer, "Nacka kommun")
        self.assertEqual(tender.deadline, "2027-01-11")
        self.assertIn("SE110", tender.nuts_codes)

    def test_deduplicate_tenders_keeps_first_source(self) -> None:
        t1 = RawTender(
            source="TED",
            publication_number="123-2026",
            title="Ramavtal Byggarbeten",
            description="desc",
            buyer="Nacka kommun",
        )
        t2 = RawTender(
            source="e-Avrop",
            publication_number="eavrop-55",
            title="Ramavtal byggarbeten",
            description="desc2",
            buyer="Nacka kommun",
        )
        unique = dedup.deduplicate_tenders([t1, t2])
        self.assertEqual(len(unique), 1)
        self.assertEqual(unique[0].source, "TED")


class TestAnalyzerAndExporter(unittest.TestCase):
    def _sample_raw_tender(self, *, source: str = "TED", url: str = "") -> RawTender:
        return RawTender(
            source=source,
            publication_number="827603-2026" if source == "TED" else "eavrop-75198",
            title="Boardingdiskar Pir F",
            description="Montering av diskar på Stockholm Arlanda Airport. ESPD frivilligt.",
            buyer="Swedavia AB",
            buyer_city="Stockholm Arlanda",
            location_hint="Stockholms län (SE110)",
            nuts_codes=["SE110"],
            estimated_value="6000000" if source == "TED" else "",
            currency="SEK" if source == "TED" else "",
            deadline="2027-01-07+01:00",
            publication_date="2026-11-27+01:00",
            cpv_codes=["45421150"],
            submission_languages=["SWE"],
            ted_url=url or "https://ted.europa.eu/en/notice/-/detail/827603-2026",
        )

    def test_mock_analyzer_preserves_source_and_portal_url(self) -> None:
        raw = self._sample_raw_tender(
            source="e-Avrop",
            url="https://www.e-avrop.com/sfab/visa/upphandling.aspx?id=75198",
        )
        result = analyzer.analyze_tender_mock(raw)
        self.assertEqual(result.source, "e-Avrop")
        self.assertEqual(result.small_firm_verdict, "GO")
        self.assertIn("Stockholm", result.location)
        self.assertTrue(result.plain_summary)
        self.assertTrue(result.risk_and_catch)
        self.assertTrue(result.recommended_action)
        self.assertTrue(result.entry_checklist)
        self.assertEqual(result.ted_url, "https://www.e-avrop.com/sfab/visa/upphandling.aspx?id=75198")

    def test_live_analyzer_uses_interactions_and_pins_canonical_url(self) -> None:
        payload = analyzer.TenderAnalysis(
            source="OTHER",
            publication_number="WRONG-ID",
            title_ru="Монтаж стоек регистрации, пирс F",
            buyer="Swedavia AB",
            location="Stockholm Arlanda [Stockholm / Stockholms län]",
            budget_sek="6 000 000 SEK",
            deadline="2027-01-07",
            plain_summary="Изготовление и монтаж стоек регистрации в терминале Arlanda.",
            risk_and_catch="Посильный бюджет 6 млн SEK, но нужны допуски аэропорта.",
            recommended_action="Подаваться напрямую или уточнить условия доступа в зону вылета.",
            entry_checklist="Проверить F-skatt, ID06 и опыт работы с Corian.",
            skallkrav_summary=["Язык: шведский", "Опыт монтажа Corian"],
            small_firm_verdict="GO",
            verdict_reason="Небольшой бюджет и локация в Стокгольме подходят для команды 5–20 человек.",
            ted_url="https://example.com/wrong",
        )
        mock_client = MagicMock()
        mock_client.interactions.create.return_value = SimpleNamespace(
            output_text=payload.model_dump_json()
        )

        result = analyzer.analyze_tender(
            self._sample_raw_tender(), client=mock_client, model="gemini-3.8-flash"
        )
        self.assertEqual(result.source, "TED")
        self.assertEqual(result.publication_number, "827603-2026")
        self.assertEqual(result.ted_url, "https://ted.europa.eu/en/notice/-/detail/827603-2026")
        mock_client.interactions.create.assert_called_once()

    def test_export_csv_markdown_and_json_cache(self) -> None:
        analysis = analyzer.analyze_tender_mock(self._sample_raw_tender())
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path, md_path, json_path = exporter.export_all(
                [analysis],
                output_dir=Path(tmpdir),
                report_date=date(2026, 11, 28),
                dry_run=True,
            )
            self.assertTrue(csv_path.exists())
            self.assertTrue(md_path.exists())
            self.assertTrue(json_path.exists())

            raw_bytes = csv_path.read_bytes()
            self.assertTrue(raw_bytes.startswith(b"\xef\xbb\xbf"))
            with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["source"], "TED")
            self.assertEqual(rows[0]["publication_number"], "827603-2026")
            self.assertIn("45421150", rows[0]["cpv_codes"])

            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("827603-2026", md_text)
            self.assertIn("🟢 GO", md_text)
            self.assertIn("DRY-RUN", md_text)

            cached = exporter.load_json_cache(json_path)
            self.assertEqual(cached.report_date, "2026-11-28")
            self.assertTrue(cached.dry_run)
            self.assertEqual(len(cached.analyses), 1)
            self.assertEqual(cached.analyses[0].publication_number, "827603-2026")
            self.assertEqual(cached.analyses[0].cpv_codes, ["45421150"])

    def test_main_multi_source_dry_run_and_auto_fallback(self) -> None:
        sample_ted = self._sample_raw_tender(source="TED")
        sample_eavrop = self._sample_raw_tender(
            source="e-Avrop",
            url="https://www.e-avrop.com/sfab/visa/upphandling.aspx?id=75198",
        )
        sample_eavrop.title = "Kylcentral Slagsta Strand"
        mock_ted = MagicMock()
        mock_ted.name = "TED"
        mock_ted.fetch.return_value = [sample_ted]
        mock_eavrop = MagicMock()
        mock_eavrop.name = "e-Avrop"
        mock_eavrop.fetch.return_value = [sample_eavrop]

        with tempfile.TemporaryDirectory() as tmpdir:
            with (
                patch("main.config.GEMINI_API_KEY", ""),
                patch("main._build_source_registry", return_value={"ted": mock_ted, "eavrop": mock_eavrop}),
            ):
                exit_code = main.main(["--sources", "ted,eavrop", "--limit", "1", "--output-dir", tmpdir])
            self.assertEqual(exit_code, 0)
            files = sorted(p.suffix for p in Path(tmpdir).iterdir())
            self.assertEqual(files, [".csv", ".json", ".md"])

    def test_dashboard_filters_and_table(self) -> None:
        item = analyzer.analyze_tender_mock(self._sample_raw_tender())
        self.assertTrue(
            app._matches_filters(
                item,
                sources={"TED"},
                verdicts={"GO"},
                stockholm_only=True,
                query="45421150",
            )
        )
        self.assertFalse(
            app._matches_filters(
                item,
                sources={"e-Avrop"},
                verdicts={"GO"},
                stockholm_only=True,
                query="",
            )
        )
        df = app._build_table_dataframe([item])
        self.assertEqual(len(df), 1)
        self.assertIn("45421150", df.iloc[0]["CPV"])

    def test_telegram_notifier_dedup_and_format(self) -> None:
        import telegram_notifier

        analysis = analyzer.analyze_tender_mock(self._sample_raw_tender())
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            csv_file = tmp / "report.csv"
            csv_file.write_text("col1\nval1\n", encoding="utf-8")
            state_file = tmp / "sent_ids.txt"

            mock_resp = MagicMock()
            mock_resp.raise_for_status.return_value = None
            with patch("telegram_notifier.requests.post", return_value=mock_resp) as mock_post:
                first_sent = telegram_notifier.send_telegram_digest(
                    [analysis],
                    bot_token="123:ABC",
                    chat_id="999",
                    csv_path=csv_file,
                    dry_run=True,
                    state_file=state_file,
                )
                second_sent = telegram_notifier.send_telegram_digest(
                    [analysis],
                    bot_token="123:ABC",
                    chat_id="999",
                    csv_path=csv_file,
                    dry_run=True,
                    state_file=state_file,
                )

            self.assertEqual(first_sent, 1)
            self.assertEqual(second_sent, 0)
            self.assertEqual(mock_post.call_count, 2)  # 1 sendMessage + 1 sendDocument


if __name__ == "__main__":
    unittest.main()
