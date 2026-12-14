"""Boundary tests for evidence actually entering daily research."""
import runtime
runtime.configure(preserve_test_env=True)

from datetime import datetime, timezone, timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, MagicMock, patch

from early_winter_news.feeds import FeedFetchError
from early_winter_news.news_store import NewsStore
from early_winter_news.public_research import CollectionBatch, parse_public_research
from early_winter_news.source_health import health_summary
from winter_agents import news_signal_channels as channels, publisher_documents as docs, vibe_news_versions


NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
SOURCES = {s.id: s for s in channels.catalog()}
BASE = "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1211/"


def filing(url):
    return dict(source_id="hkex_announcements", source_kind="official", source_name="HKEX",
                url=url, published_at="2026-12-11T10:12:01Z", title="Issuer filing",
                content="", summary="", content_scope="announcement_metadata")


class PublisherReliability(unittest.TestCase):
    def test_sample_reports_gaps_and_preserves_every_visible_notice(self):
        from scripts.check_publisher_coverage import inspect_sample

        def collect(source, when, *args, **kwargs):
            if source.id != "finra_notices":
                raise FeedFetchError("HTTP 403")
            return [dict(source_id=source.id, source_name=source.name, source_kind=source.kind,
                         title=f"Notice {i}", url=source.url + f"/26-{i:02}", summary="Official summary",
                         content="", content_scope="summary", published_at=when.isoformat())
                    for i in range(1, 12)], {}

        with patch.object(channels, "_fetch", side_effect=collect):
            result = inspect_sample()
        self.assertEqual(result["verification"], "gaps")
        self.assertEqual(result["immutable_versions"], 11)
        self.assertEqual(result["valid_readback"], 11)
        self.assertNotIn("Official summary", json.dumps(result))

    def test_finra_indexes_bind_dates_and_reject_untrusted_or_missing_links(self):
        for sid, row, path, key in (
            ("finra_notices", "tr", "/rules-guidance/notices/26-28", "views-field-field-notice-title-tx"),
            ("finra_news", "div", "/media-center/newsreleases/2026/test", "views-field-body")
        ):
            src = SOURCES[sid]
            html = (f'<{row} class="views-row"><a href="{path}">Notice</a>'
                    '<div class="views-field-field-core-official-dt"><time datetime="2026-12-07T12:00:00Z">'
                    f'Dec 07, 2026</time></div><div class="{key}">Effective date: 2027-01-01</div></{row}>')
            item, = parse_public_research(src, html.encode())
            self.assertEqual(item["published_at"], "2026-12-07T12:00:00+00:00")
            self.assertEqual(item["url"], "https://www.finra.org" + path)
            self.assertEqual(item["content_scope"], "summary")
            for broken in [html.replace(path, "https://wrong.example" + path), html.replace("datetime", "bad")]:
                with self.assertRaises(FeedFetchError):
                    parse_public_research(src, broken.encode())

    def test_sec_large_index_remains_bounded_and_issuer_checked(self):
        source = SOURCES["sec_jpm"]
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code, response.headers = 200, {}
        client = Mock()
        client.get.return_value = response
        data = {"cik": 19617, "tickers": ["JPM"], "filings": {"recent": {
            "form": ["8-K"], "accessionNumber": ["0000019617-26-000424"],
            "primaryDocument": ["jpm-20261207.htm"], "acceptanceDateTime": ["2026-12-07T12:00:00Z"]}}}
        with patch("early_winter.filing_financials._pace_request"):
            response.iter_content.return_value = [json.dumps(data).encode(), b" " * (4 * 1024**2)]
            rows, _ = channels._sec(source, client, NOW)
            self.assertEqual(rows[0]["content_scope"], "filing_notice")
            response.iter_content.return_value = [json.dumps(dict(data, cik=999)).encode()]
            with self.assertRaisesRegex(FeedFetchError, "identity"):
                channels._sec(source, client, NOW)
            response.headers["Content-Length"] = str(8 * 1024**2 + 1)
            with self.assertRaisesRegex(FeedFetchError, "byte limit"):
                channels._sec(source, client, NOW)
            response.headers = {}
            response.iter_content.return_value = [b"123", b"456"]
            with self.assertRaisesRegex(FeedFetchError, "byte limit"):
                channels._bounded_get(client, source.url, 5)
            self.assertFalse(client.get.call_args.kwargs["allow_redirects"])

    def test_costco_fallback_is_partial_and_does_not_create_issuer_timestamp(self):
        source = SOURCES["costco_ir"]
        with TemporaryDirectory() as tmp, patch.object(channels, "fetch_source", side_effect=FeedFetchError("HTTP 403")), \
             patch.object(channels, "_monthly_pdf", return_value=("2026-12-02", "Public net sales statement.", "b" * 64)):
            path = Path(tmp)/"news.sqlite3"
            info, = channels.refresh(path=path, sources=[source], now=NOW)["sources"]
            self.assertEqual((info["status"], info["fallback"], info["eligible"]), ("partial", "monthly_sales_pdf", 1))
            with NewsStore(path) as store:
                raw = json.loads(store.connection.execute(
                    "SELECT public_json FROM winter_vibe_public_news_versions").fetchone()[0])
                self.assertEqual(raw["published_at"], "2026-12-02")
                self.assertEqual(raw["url"], raw["supporting_url"])
                self.assertIn("November-Sales-Results-2026.pdf", raw["url"])
                self.assertIsNone(vibe_news_versions._project(dict(raw, supporting_url="")))
                self.assertIsNone(vibe_news_versions._project(dict(raw, url=raw["url"].replace("287523651", "99"))))
                health, = health_summary(store, now=NOW+timedelta(minutes=1))
                self.assertIsNone(health["last_success"])
                self.assertEqual(health["last_usable_text"], NOW.isoformat())
        with patch.object(channels, "_monthly_pdf", return_value=("2026-12-20", "Future", "b" * 64)):
            with self.assertRaises(FeedFetchError):
                channels._costco_fallback(source, None, NOW, FeedFetchError("HTTP 403"))

    def test_bls_rejects_ambiguous_period_and_labels_outdated_value(self):
        src = SOURCES["bls_employment"]
        data = [{"year": "2026", "period": "M08", "value": "1"}]
        def forecast(*_):
            return json.dumps(dict(status="REQUEST_SUCCEEDED", Results={
                "series": [{"seriesID": "CES0000000001", "data": data}]})).encode()
        with patch.object(channels, "_bounded_get", side_effect=forecast):
            ref = channels._bls_reference(src, None, NOW)
            self.assertTrue(ref["stale"])
            self.assertIsNone(ref["release_at"])
            data.append(dict(data[0], value="2"))
            with self.assertRaisesRegex(FeedFetchError, "Ambiguous"):
                channels._bls_reference(src, None, NOW)

    def test_hkex_enriches_only_selected_pdfs_and_preserves_metadata_on_failure(self):
        url = BASE + "2026121101835.pdf"
        link = BASE + "2026121101838.htm"
        exhibit = "12452251/2026121101839.pdf"
        html = f'<font type="uploadFile"><a href="{exhibit}">Exhibit A</a></font>'.encode()
        pdf = b"%PDF-fixture"
        batch = CollectionBatch([filing(url), filing(link), filing(BASE + "2026121101820.pdf")], upstream_limited=25)
        with patch.object(channels, "fetch_source", return_value=batch), \
             patch.object(channels, "_bounded_get", side_effect=lambda session, url, cap: html if url == link else pdf) as get, \
             patch.object(docs, "_extract", return_value=dict(text="Issuer statement", read_pages=1, pages=3, ocr=True)):
            rows, detail = channels._fetch(SOURCES["hkex_announcements"], NOW, 5, limit=2)
            self.assertEqual(detail["pdf_excerpts"], 2)
            self.assertEqual(detail["ocr_excerpts"], 2)
            self.assertEqual(detail["upstream_limited"], 25)
            self.assertEqual(get.call_count, 3)
            self.assertEqual(rows[-1]["content_scope"], "announcement_metadata")
            self.assertEqual(rows[1]["supporting_sha256"], sha256(pdf).hexdigest())
            self.assertEqual(vibe_news_versions._project(rows[1])["supporting_url"], BASE + exhibit)
            self.assertEqual(vibe_news_versions._project(rows[0])["supporting_url"], url)
            with self.assertRaises(ValueError):
                vibe_news_versions._project(dict(rows[0], supporting_url="https://wrong.example/notice.pdf"))
        broken = [filing(url), filing(url + "?ignored"), filing(url.replace("www1.", "bad."))]
        down = Mock(side_effect=FeedFetchError("HTTP 503"))
        self.assertEqual(docs.hkex_excerpts(broken, down)["metadata_only"], 3)
        self.assertEqual(down.call_count, 1)
        for href in ("../outside.pdf", "https://invalid.example/bad.pdf", "//invalid.example"):
            with self.assertRaises(FeedFetchError):
                docs._linked_attachment(link, html.replace(exhibit.encode(), href.encode()))

    def test_pdf_worker_does_not_execute_non_pdf_or_download_ocr(self):
        with patch("subprocess.run") as worker, patch("early_winter.document_parser.parser_revision",
                                                       return_value="winter-pdf-1:basic"):
            with self.assertRaises(FeedFetchError):
                docs._extract(b"<html>permission denied</html>")
            with self.assertRaises(FeedFetchError):
                docs._scan(b"%PDF-scan", 1)
            worker.assert_not_called()
