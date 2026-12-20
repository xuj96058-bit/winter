"""All examples are synthetic public records. Never open a production store."""

from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from winter_agents.market_hub import local_disclosures as local


STAMP = "2025-03-04T17:00:00+00:00"
LATER = "2025-03-04T17:00:01+00:00"
HK_URL = "https://www1.hkexnews.hk/listedco/listconews/sehk/2025/0305/2025030500012.pdf"


class LocalDisclosureTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / "engine/modules/news/data/news.sqlite3"
        self.receipts = self.root / "engine/memory_training/private/yahoo_mcp_cache/receipts"

    def article(self, *, seen=STAMP, **fields):
        self.db.parent.mkdir(parents=True, exist_ok=True)
        item = dict(source_id="public", source_kind="official", source_name="Publisher",
                    title="Test", published_at=STAMP, tickers=[], url="https://example.com/news",
                    content_scope="summary", summary="Short public passage")
        item.update(fields)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS article_sources(source_id,metadata_json,last_seen)")
            db.execute("INSERT INTO article_sources VALUES (?,?,?)",
                       (item["source_id"], json.dumps(item), seen))

    def receipt(self, tool, data, symbol="NVDA", **fields):
        item = dict(tool=tool, status="ok", arguments={"symbol": symbol}, captured_at=STAMP,
                    source_url=f"https://finance.yahoo.com/quote/{symbol}/",
                    diagnostics={"mcp_handshake_verified": True}, data={"symbol": symbol, **data})
        item.update(fields)
        raw = json.dumps(item).encode()
        path = self.receipts / (sha256(raw).hexdigest() + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path

    def fetch(self, key, symbol="", limit=25):
        rows = local.fetch(self.root, key, symbol, datetime.fromisoformat(STAMP), limit)
        json.dumps(rows, allow_nan=False)
        for row in rows:
            self.assertTrue({"symbol", "provider", "day", "received_at", "basis", "url"} <= row.keys())
            self.assertFalse(any(isinstance(v, (dict, list)) for v in row.values()))
        return rows

    def test_empty_root_no_files_created(self):
        rows = local.inventory(self.root)
        self.assertEqual(set(local.KEYS), {r["key"] for r in rows})
        for r in rows:
            self.assertEqual(set(r), set("key label provider rows symbols start end note as_of".split()))
            self.assertEqual(r["rows"], 0)
            self.assertEqual(self.fetch(r["key"]), [])
        self.assertFalse(list(self.root.iterdir()))
        with self.assertRaises(ValueError):
            local.fetch(self.root, "news", "NVDA", datetime(2025, 3, 4), 5)
        with self.assertRaises(ValueError):
            self.fetch("news", "NVDA%")

    def test_hk_multiple_codes_metadata_and_gem_issuer_excerpt(self):
        self.article(source_id="hkex_announcements", title="00700 80700 Example — 2025 news",
                     url=HK_URL, content_scope="announcement_metadata", content="not a transcript")
        self.article(source_id="hkex_announcements", title="00700 Example",
                     url=HK_URL.replace("/sehk/", "/gem/"), tickers=["0700.HK"],
                     content_scope="issuer_pdf_excerpt", content="p.2 " + "e" * 1000)
        self.article(source_id="hkex_announcements", title="00388 Other", tickers=["0700.HK"], url=HK_URL)
        self.article(source_id="hkex_announcements", title="00700 Example",
                     url=HK_URL.replace(".hk/", ".hk.evil.com/"))
        rows = self.fetch("hk_announcements", "HK.00700")
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["day"] for r in rows}, {"2025-03-05"})
        self.assertEqual({r["symbol"] for r in rows}, {"0700.HK"})
        self.assertEqual(sorted(len(r["excerpt"]) for r in rows), [0, 600])
        self.assertEqual(len(self.fetch("hk_announcements", "80700.HK")), 1)
        self.assertEqual(self.fetch("hk_announcements", "2025.HK"), [])
        self.assertEqual(self.fetch("news"), [])

    def test_news_cutoffs_public_links_scope_and_specific_symbols(self):
        self.article(title="NVDA and IT are not explicit tags")
        self.article(title="NASDAQ:NVDA and $AAPL", content_scope="title_only")
        self.article(title="NVDA · SEC 10-Q", source_id="sec_nvda", url="https://www.sec.gov/x")
        for fields in (dict(private=True), dict(is_private=True), dict(visibility="private"),
                       dict(access="owner"), dict(url="http://127.0.0.1/a"),
                       dict(url="https://user@example.com"), dict(url="https://example.com/?access_token=x"),
                       dict(seen=LATER), dict(published_at=LATER), dict(published_at="2025-03-04"),
                       dict(seen="2025-03-04"), dict(title="")):
            self.article(tickers=["NVDA"], **fields)
        before = self.db.stat().st_mtime_ns
        self.assertEqual(len(self.fetch("news")), 3)
        self.assertEqual(len(self.fetch("news", "US.NVDA")), 2)
        self.assertEqual(self.fetch("news", "IT"), [])
        self.assertEqual(self.fetch("news", "NV"), [])
        self.assertEqual(self.fetch("news", "AAPL")[0]["excerpt"], "")
        self.assertEqual(self.db.stat().st_mtime_ns, before)
        self.assertEqual(list(self.db.parent.iterdir()), [self.db])

    def test_no_stale_reads_from_non_checkpointed_sidecar(self):
        self.article()
        sidecar = self.db.with_name("news.sqlite3-wal")
        sidecar.write_bytes(b"busy")
        with self.assertRaises(sqlite3.OperationalError):
            self.fetch("news")
        row = next(r for r in local.inventory(self.root) if r["key"] == "news")
        self.assertEqual(row["rows"], 0)
        self.assertIn("暫不可讀", row["note"])
        self.assertEqual(sidecar.read_bytes(), b"busy")

    def test_yahoo_receipt_verification_and_relative_periods(self):
        data = dict(earnings_estimate=[dict(avg=5, period="+1q", currency="USD", methodology="gaap"),
                                       dict(avg=9, period="0q", private=True)],
                    eps_revisions=[dict(period="0q", upLast30days=4, downLast30days=0)])
        self.receipt("get_estimates", data)
        for fields in (dict(private=True), dict(status="error"), dict(captured_at=LATER),
                       dict(diagnostics={}), dict(arguments={"symbol": "OTHER"}),
                       dict(source_url="https://example.com/")):
            self.receipt("get_estimates", data, **fields)
        bad = self.receipt("get_estimates", data, captured_at="2025-03-01T00:00:00Z")
        bad.write_bytes(bad.read_bytes() + b" ")
        rows = self.fetch("yahoo_estimates", "NVDA")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["period"], "+1q")
        self.assertEqual(rows[1]["down_30d"], 0)
        self.assertEqual(len(self.fetch("yahoo_estimates", limit=1)), 1)
        self.assertEqual(self.fetch("yahoo_estimates", "AAPL"), [])

    def test_ratings_and_fund_holdings_remain_separate(self):
        self.receipt("get_recommendations", dict(price_targets={"mean": 101},
                                                recommendation_trend=[{"period": "0m", "buy": 7}]))
        self.receipt("get_upgrades_downgrades", dict(changes=[
            dict(date="2025-03-03T12:15:00", Firm="Example", FromGrade="Hold", ToGrade="Buy"),
            dict(date=LATER, Firm="Future", ToGrade="Hold")]))
        self.receipt("get_fund_data", {"top_holdings": [
            {"symbol": "NVDA", "Name": "Issuer", "Holding Percent": 0.10}]}, "QQQ")
        rows = self.fetch("analyst_ratings", "NVDA")
        self.assertEqual(len(rows), 3)
        self.assertEqual({r["firm"] for r in rows if "firm" in r}, {"Example"})
        self.assertEqual(self.fetch("fund_data", "NVDA"), [])
        self.assertEqual(self.fetch("fund_data", "QQQ")[0]["weight"], 0.10)

    def issuer_file(self, *, change_receipt=False):
        codes = ["NVDA"] + ["X" + chr(65 + i // 26) + chr(65 + i % 26) for i in range(94)]
        weights = {s: "1" for s in codes}
        weights["NVDA"] = "4.5"
        assets = [dict(ticker=s, securityTypeName="Common Stock", issuerName=s, currency="USD",
                       units=10, percentageOfTotalNetAssets=float(weights[s])) for s in codes]
        assets.append(dict(ticker="USD", securityTypeName="Currency", percentageOfTotalNetAssets=1.5))
        raw = json.dumps(dict(holdings=assets, cusip="QQQ", totalNumberOfHoldings=len(assets),
                              effectiveBusinessDate="2025-03-01")).encode()
        digest = sha256(raw).hexdigest()
        path = self.root / "data/qqq_holdings" / (digest + ".json")
        path.parent.mkdir(parents=True)
        path.write_bytes(raw)
        if change_receipt:
            weights["NVDA"] = "4"
        receipt = json.dumps(dict(origin="issuer_qqq", fund="QQQ", source=local.qqq_holdings.URL,
                                  holdings_date="2025-03-01", available="2025-03-04", weights=weights,
                                  source_sha256=digest)).encode()
        store = self.root / "engine/memory_training/private/vibe_exposure_research.sqlite3"
        store.parent.mkdir(parents=True)
        with closing(sqlite3.connect(store)) as db, db:
            db.execute("CREATE TABLE evidence(id,kind,created,body)")
            db.execute("INSERT INTO evidence VALUES (?,?,?,?)",
                       ("ETF-" + sha256(receipt).hexdigest(), "ETF", STAMP, receipt))
            db.execute("INSERT INTO evidence VALUES ('manual','ETF',?,?)",
                       (STAMP, b'{"origin":"manual_csv","fund":"QQQ"}'))
        return path

    def test_issuer_qqq_gated_by_receipt_not_holdings_day(self):
        source = self.issuer_file()
        early = datetime.fromisoformat("2025-03-04T16:59:59+00:00")
        self.assertEqual(local.fetch(self.root, "qqq_holdings", "QQQ", early, 100), [])
        rows = self.fetch("qqq_holdings", "QQQ", 110)
        self.assertEqual(len(rows), 95)
        self.assertEqual(rows[0]["holding"], "NVDA")
        self.assertEqual(rows[0]["weight"], 0.045)
        self.assertEqual(rows[0]["day"], "2025-03-01")
        self.assertEqual(rows[0]["received_at"], STAMP)
        self.assertEqual(self.fetch("qqq_holdings", "USD"), [])
        self.assertEqual(self.fetch("qqq_holdings", "NVDA")[0]["weight_pct"], 4.5)
        self.assertEqual(self.fetch("fund_data", "QQQ"), [])
        source.write_bytes(source.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            self.fetch("qqq_holdings", "QQQ")

    def test_issuer_qqq_mismatched_weights_fail_closed(self):
        self.issuer_file(change_receipt=True)
        with self.assertRaises(ValueError):
            self.fetch("qqq_holdings", "NVDA")
        current = next(r for r in local.inventory(self.root) if r["key"] == "qqq_holdings")
        self.assertEqual(current["rows"], 0)
        self.assertIn("不可讀", current["note"])


if __name__ == "__main__":
    unittest.main()
