import runtime as _winter_runtime
_winter_runtime.configure(preserve_test_env=True)

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from early_winter_news.feeds import FeedFetchError
from early_winter_news.news_store import NewsStore
from early_winter_news.scheduler import configure_schedule
from winter_agents import news_signal_channels as channels, news_signal_events as events, vibe_news, vibe_news_versions

NOW = datetime(2026, 12, 5, 11, tzinfo=timezone.utc)
COST_URL = "https://investor.costco.com/news/news-details/2026/Costco-Wholesale-Corporation-Reports-November-Sales-Results/default.aspx"
TITLE = "Costco Wholesale Corporation Reports November Sales Results"


def row(source, url, stamp="2026-12-04T01:00:00Z"):
    return dict(source_id=source.id, source_name=source.name, source_kind=source.kind, region=source.region,
                url=url, title="Publication " + source.id, summary="A public article from a verified issuer.",
                published_at=stamp, content="", content_scope="summary", external_id=url)


class SourceCollection(unittest.TestCase):
    def test_structured_edgar_flows_from_issuer_filings_to_timed_stock_hypothesis(self):
        # Full submissions/facts API shapes, fed through the collector, immutable feed and normal event reader.
        now = datetime.fromisoformat("2025-04-30T22:15:00+00:00")
        master = next(s for s in channels.catalog() if s.id == "sec_msft")
        end_dates = ["2023-12-31", "2024-03-31", "2024-12-31", "2025-03-31", "2025-03-31"]
        filed_dates = ["2024-01-30", "2024-04-30", "2025-01-30", "2025-04-30", "2025-05-01"]
        accession = [f"0000789019-25-{i:06d}" for i in range(1, 6)]
        forms = ["10-Q", "10-Q", "10-Q", "10-Q", "10-Q/A"]
        filings = dict(reportDate=end_dates, filingDate=filed_dates, accessionNumber=accession, form=forms,
                       acceptanceDateTime=[d + "T21:00:00Z" for d in filed_dates],
                       primaryDocument=[f"msft-quarter-{i}.htm" for i in range(5)])
        # The final amendment (which would reverse the sign) was accepted the next day.
        def fact(i, raw):
            return dict(start=end_dates[i][:4] + "-01-01", end=end_dates[i], val=raw,
                        fy=int(end_dates[i][:4]), fp="Q3", accn=accession[i], form=forms[i], filed=filed_dates[i])
        source_rows = [fact(1, 50_000_000_000), fact(3, 60_000_000_000), fact(4, 30_000_000_000)]
        reports = [(source_rows, "buy"), (source_rows[1:], "hold"),
                   ([source_rows[0], source_rows[2]], "hold")]
        for usable, expected in reports:
            def get(session, url, limit):
                if url == master.url:
                    doc = dict(cik=789019, tickers=["MSFT"], filings=dict(recent=filings))
                elif url == "https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json":
                    doc = {"cik": 789019, "facts": {"us-gaap": {"Revenues": {"units": {"USD": usable}}}}}
                else:
                    self.fail(f"Unexpected external source {url}")
                return json.dumps(doc).encode()
            with self.subTest(expected=expected, rows=len(usable)), TemporaryDirectory() as tmp:
                path = Path(tmp) / "news.sqlite3"
                with patch.object(channels, "_bounded_get", side_effect=get), patch("early_winter.filing_financials._pace_request"):
                    summary = channels.refresh(sources=[master], path=path, now=now)
                with patch.object(vibe_news, "_paths", return_value=(path, Path(tmp)/"missing", False)):
                    records = events.collect_events("2025-04-30", "2025-04-30", managed=True)
                self.assertEqual((summary["sources"][0]["status"], len(records)), ("ok", 1))
                event = records[0]
                self.assertEqual((event["direction"], event["symbol"]), (expected, "MSFT"))
                self.assertEqual(event["available_at"], now.isoformat())
                if expected == "buy":
                    self.assertEqual((event["period"], event["observed_pct"]), ("FY2025-Q3", 20))
                    self.assertEqual(event["reported_metric"]["prior_usd_billion"], 50)
                    self.assertIn(accession[3].replace("-", ""), event["url"])
                    self.assertEqual(event["reference"], "sec_msft")

    def test_actual_catalog_is_projectable(self):
        catalog = channels.catalog()
        self.assertEqual(len(catalog), len({s.id for s in catalog}))
        self.assertEqual({s.id for s in catalog}, set(vibe_news_versions.HOSTS))
        self.assertGreaterEqual(len(catalog),35)

    def test_public_coverage_disable_dedup_and_observation(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"news.sqlite3"
            catalog = {s.id:s for s in channels.catalog()}
            selected = [catalog[x] for x in ("bbc_business", "costco_ir", "sec_nvda", "ecb", "ubs_cio")]
            with NewsStore(path) as db:
                configure_schedule(db, "ubs_cio", 120, enabled=False, owner_managed=True)
            def fetch(source, now, timeout):
                if source.id == "bbc_business":
                    return [row(source, "https://www.bbc.com/news/business1"),
                            row(source, "https://hostile.example/unrelated"),
                            row(source, "https://www.bbc.com/news/also", None)], {}
                if source.id == "costco_ir":
                    item = row(source,COST_URL,"2026-12-02T21:15:00Z")
                    item.update(title=TITLE,summary="Costco today reported net sales of $26.45 billion for the retail month of November, the four weeks ended November 29, 2026, an increase of 11.9 percent from $23.64 billion last year.",
                                supporting_url=channels.ATTACHMENTS+"issuer.pdf",supporting_sha256="a"*64)
                    return [item], {}
                if source.id == "sec_nvda":
                    raise FeedFetchError("HTTP 503")
                if source.id == "ubs_cio":
                    self.fail("Disabled source fetched")
                return [row(source, "https://www.ecb.europa.eu/old", "2020-01-01T12:00:00Z")], {}
            with patch("early_winter_news.news_store.enqueue_notification", side_effect=AssertionError("external route")):
                report = channels.refresh(path=path,sources=selected,fetch=fetch,now=NOW)
            self.assertEqual(report["unique_urls"], 2)
            info = {s["id"]:s for s in report["sources"]}
            self.assertEqual([(info[k]["status"], info[k]["added"]) for k in info],
                             [("ok",1),("ok",1),("unavailable",0),("empty",0),("disabled",0)])
            self.assertEqual(info["bbc_business"]["undated"], 1)
            self.assertEqual(info["bbc_business"]["unattributed"], 1)
            self.assertEqual(info["sec_nvda"]["reason"], "HTTP 503")
            self.assertEqual(channels.refresh(path=path,sources=selected,fetch=fetch,now=NOW)["duplicates"],2)
            with patch.object(vibe_news,"_paths",return_value=(path,Path(tmp)/"no.sqlite",False)):
                decisions = events.collect_events("2026-12-05","2026-12-05")
            self.assertEqual(len(decisions),2)
            cost = next(r for r in decisions if r["symbol"]=="COST")
            self.assertEqual((cost["direction"],cost["observed_pct"],cost["period"]),("buy",11.9,"2026-11"))
            self.assertEqual(vibe_news._stamp(cost["available_at"]), NOW)
            with NewsStore(path) as db:
                self.assertEqual(db.connection.execute(
                    "SELECT COUNT(*) FROM winter_vibe_public_news_versions").fetchone()[0],2)
                self.assertEqual(db.connection.execute(
                    "SELECT COUNT(*) FROM collection_runs").fetchone()[0],8)

    def test_costco_pdf_identity_and_date(self):
        item = dict(title=TITLE,url=COST_URL,published_at="2026-12-02T21:15:00Z")
        sentence = "today reported net sales of $26.45 billion for the retail month of November, the four weeks ended November 29, 2026, an increase of 11.9 percent from $23.64 billion last year."
        with patch.object(channels,"_bounded_get",return_value=b"%PDF-pretend"), patch("pypdf.PdfReader") as parser:
            page = parser.return_value.pages.__getitem__.return_value
            page.extract_text.return_value = "NEWS RELEASE "+TITLE+" 2026-12-01 "+sentence
            with self.assertRaises(FeedFetchError):
                channels._costco_detail(item,None,NOW)
            self.assertNotIn("summary",item)
            page.extract_text.return_value = "NEWS RELEASE "+TITLE+" 2026-12-02 "+sentence
            channels._costco_detail(item,None,NOW)
            self.assertIn("11.9 percent",item["summary"])
            self.assertEqual(item["supporting_sha256"],sha256(b"%PDF-pretend").hexdigest())

    def test_release_blocked_bls_series_stays_out_of_tradeable_news(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"news.sqlite3"
            source = next(s for s in channels.catalog() if s.id=="bls_cpi")
            raw = b'{"status":"REQUEST_SUCCEEDED","Results":{"series":[{"seriesID":"CUUR0000SA0","data":[{"year":"2026","period":"M10","value":"337.511"}]}]}}'
            with patch.object(channels, "fetch_source", side_effect=FeedFetchError("HTTP 403")), patch.object(channels,"_bounded_get",return_value=raw):
                info = channels.refresh(path=path, sources=[source], now=NOW)["sources"][0]
                self.assertEqual(info["status"], "reference_only")
                self.assertEqual(info["reference"]["period"], "2026-10")
                self.assertIsNone(info["reference"]["release_at"])
                later = datetime(2026,12,6,11,tzinfo=timezone.utc)
                next_info = channels.refresh(path=path,sources=[source],now=later)["sources"][0]
                self.assertEqual(next_info["reference"]["first_observed_at"], NOW.isoformat())
                self.assertEqual(next_info["reference"]["observed_at"], later.isoformat())
            with NewsStore(path) as db:
                self.assertEqual(db.connection.execute("SELECT count(*) FROM winter_auto_macro_observations").fetchone()[0], 1)
                self.assertEqual(db.connection.execute("SELECT count(*) FROM articles").fetchone()[0], 0)
