import runtime as _winter_runtime
_winter_runtime.configure(preserve_test_env=True)

from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from early_winter_news.news_store import NewsStore
from winter_agents import daily_news_events as daily, daily_news_events_extract as extract, vibe_news_versions


class DailyNewsEventsTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "news.sqlite3"
        self.cut = datetime.now(timezone.utc) - timedelta(days=4)

    def put(self, title, body, *, source="nvidia", slug="release", when=None, scope="full_text", private=False):
        hosts = {"nvidia":"nvidianews.nvidia.com", "cnbc_earnings":"www.cnbc.com", "apple":"www.apple.com"}
        stamp = (when or self.cut).isoformat()
        item = dict(source_id=source, source_name=source, source_kind="media" if source.startswith("cnbc") else "company",
                    title=title, url=f"https://{hosts[source]}/{slug}", published_at=self.cut.isoformat(),
                    summary="", content=body, content_scope=scope, private=private)
        with NewsStore(self.path) as store:
            vibe_news_versions.capture(store.connection,[item],stamp)
            store.ingest([item])

    def run_batch(self, **kwargs):
        return daily.process_batch(db_path=self.path, **kwargs)

    def test_exact_bilingual_source_spans_no_inference_or_duplicate_boilerplate(self):
        quote = "營收達 HK$1,234.50 億，按年上升 8.5%。"
        body = f"訂閱本報。\n{quote}\n{quote}\n現金流下跌 7%。\nSubscribe for more."
        self.put("NVIDIA 公布第三季業績", body)
        self.assertEqual(self.run_batch()["inference_calls"], 0)
        item, = self.rows()
        self.assertEqual(item["event_type"], "earnings")
        self.assertEqual([f["label"] for f in item["facts"]], ["earnings", "revenue", "cash_flow"])
        fact = item["facts"][1]
        self.assertEqual((fact["quote"], fact["offset"]), (quote, body.index(quote)))
        self.assertEqual(fact["values"], ["HK$1,234.50 億", "8.5%"])

    def rows(self, **kwargs):
        return list(daily.iter_event_versions(datetime.now(timezone.utc), db_path=self.path, **kwargs))

    def test_chunks_are_resumable_and_every_quote_is_source_bound(self):
        title = "NVIDIA financial results FY2026 Q3"
        body = "\n".join(f"Paragraph {i}, revenue was $101.50 billion." for i in range(24))
        self.put(title,body)
        first = self.run_batch(max_chunks=1)
        self.assertEqual(first["processed_chunks"],1)
        self.assertEqual(first["pending_versions"],1)
        self.assertEqual(self.rows(),[])
        with patch.object(extract,"extract_chunk",return_value={"status":"failed","reason":"busy"}):
            self.assertEqual(daily.process_batch(db_path=self.path)["status"],"busy")
        # Simulate a later scheduler tick after a temporary interruption.
        with NewsStore(self.path) as store, store.connection:
            store.connection.execute("UPDATE daily_news_versions SET retry_at=NULL")
        finished = self.run_batch(max_chunks=20)
        self.assertEqual(finished["status"],"complete")
        row, = self.rows(symbols=["NVDA"])
        self.assertEqual(row["content_scope"],"full_text")
        self.assertEqual(row["period"],"FY2026-Q3")
        self.assertEqual(len(row["facts"]),25)
        for fact in row["facts"]:
            value = {"title":title,"content":body}[fact["field"]]
            start = fact["offset"]
            self.assertEqual(value[start:start+len(fact["quote"])],fact["quote"])
        fact = row["facts"][-1]
        located = daily.read_source_version(row["version_id"],datetime.now(timezone.utc),db_path=self.path,
                                            field=fact["field"],offset=fact["offset"],length=len(fact["quote"]))
        self.assertEqual(located["text"],fact["quote"])
        self.assertEqual(located["source_sha256"],row["source_sha256"])
        self.assertIn("$101.50 billion",row["facts"][1]["values"])
        self.assertEqual(self.run_batch()["processed_chunks"],0)

    def test_updates_reprints_point_in_time_and_distinct_paging(self):
        self.put("NVIDIA reports Q3 FY2026 results","Revenue was $103 billion.")
        self.run_batch()
        before = datetime.now(timezone.utc)
        self.put("NVIDIA reports Q3 FY2026 results","Revenue was $102 billion.", when=before)
        self.put("NVIDIA Q3 FY2026 results: revenue growth","Revenue was $102 billion.",
                 source="cnbc_earnings",when=before)
        self.put("Apple reports Q3 FY2026 results","Revenue was $87 billion.",source="apple",when=before)
        self.run_batch(max_chunks=8)
        all_rows = self.rows(latest_only=False)
        self.assertEqual(len(all_rows),4)
        current = self.rows(symbols=["NVDA"])
        self.assertEqual(len(current),2)
        self.assertEqual(len({r["event_id"] for r in current}),1)
        self.assertEqual(len(self.rows(event_id=current[0]["event_id"],latest_only=False)),3)
        self.assertEqual(len(self.rows(distinct_events=True)),2)
        self.assertEqual(len(self.rows(distinct_events=True,limit=1,offset=1)),1)
        then, = daily.iter_event_versions(before - timedelta(microseconds=1),db_path=self.path)
        self.assertIn("$103 billion",then["excerpt"])
        self.assertFalse(list(daily.iter_event_versions(self.cut,db_path=self.path)))
        self.assertEqual(self.run_batch()["status"],"complete")

    def test_separate_private_sources_and_fair_order(self):
        self.put("NVIDIA Q3 financial results","Public revenue was $100 billion.",private=True)
        for i in range(5):
            self.put(f"NVIDIA Q3 guidance update {i}",f"Reported change {i}.",slug=f"a{i}")
        self.put("Apple profit warning","Revenue fell.",source="apple")
        first = self.run_batch(max_chunks=3,tracked_symbols=["NVDA"])
        self.assertEqual(first["finished_in_batch"],3)
        self.assertEqual(self.rows(symbols=["AAPL"]),[])
        self.run_batch(max_chunks=1,tracked_symbols=["NVDA"])
        self.assertEqual(len(self.rows(symbols=["AAPL"])),1)
        self.assertEqual(daily.status(self.path)["pending_versions"],2)

    def test_missing_store_readonly(self):
        self.assertEqual(self.rows(),[])
        self.assertEqual(daily.status(self.path)["pending_versions"],0)
        self.assertEqual(daily.process_batch(db_path=self.path)["status"],"empty")
        self.assertFalse(self.path.exists())

    def test_generically_ingested_issuer_and_rephrased_guidance_coverage(self):
        one = "NVIDIA raises guidance from $10 billion to $12 billion."
        two = "NVIDIA lifts its revenue forecast to $12 billion, previously $10 billion."
        with NewsStore(self.path) as store:
            store.ingest([dict(source_id="nvidia", source_kind="company", source_name="Issuer",title=one,
                               url="https://nvidianews.nvidia.com/outlook",published_at=self.cut.isoformat(),
                               content_scope="summary",summary=one)])
        self.put(two,two,source="cnbc_earnings")
        stats = daily.process_batch(db_path=self.path)
        self.assertEqual(stats["finished_in_batch"],2)
        rows = self.rows()
        self.assertEqual(len({s["url"] for s in rows}),2)
        self.assertEqual(len({s["event_id"] for s in rows}),1)
        self.assertEqual(len(self.rows(distinct_events=True)),1)
        official = next(r for r in rows if r["source_id"]=="nvidia")
        media = next(r for r in rows if r["source_id"]=="cnbc_earnings")
        self.assertTrue(any("guidance_change" in fact for fact in official["facts"]))
        self.assertFalse(any("guidance_change" in fact for fact in media["facts"]))

    def test_sec_notice_exact_form_and_date_without_inference(self):
        title = "AMZN · SEC 8-K · 0001104659-26-134848"
        raw = dict(source_id="sec_amzn",source_name="SEC EDGAR · AMZN",source_kind="official",title=title,
                   published_at=self.cut.isoformat(),summary="",content="",content_scope="filing_notice",
                   url="https://www.sec.gov/Archives/edgar/data/1018724/000110465926134848/file.htm")
        with NewsStore(self.path) as store:
            store.ingest([raw])
        with patch.object(extract,"extract_chunk",side_effect=AssertionError("metadata called text extraction")):
            saved = daily.process_batch(db_path=self.path)
        self.assertEqual((saved["inference_calls"],saved["metadata_versions"]),(0,1))
        event, = self.rows()
        self.assertEqual(event["event_type"],"filing_notice")
        for fact in event["facts"]:
            saved_source = daily.read_source_version(event["version_id"],datetime.now(timezone.utc),db_path=self.path,
                            field=fact["field"],offset=fact["offset"],length=len(fact["quote"]))
            self.assertEqual(fact["quote"],saved_source["text"])
        for changes in ({"url":raw["url"].replace("1018724","100")},{"summary":"Profit fell 8%."},
                        {"source_id":"sec_cost"}, {"title":title.replace("134848","111111")}):
            self.assertIsNone(extract.notice_metadata(dict(raw,**changes)))

    def test_point_in_time_existing_analyst_title_correction(self):
        title = "We're cutting our Salesforce price target after good, but not perfect guidance"
        self.put(title,"Earnings rose.",source="cnbc_earnings")
        with patch.object(extract,"analyst_price_target",return_value=False):
            self.run_batch(max_chunks=1)
        before = datetime.now(timezone.utc)
        self.run_batch()
        today, = self.rows()
        self.assertEqual(today["event_type"],"analyst_target")
        self.assertEqual(today["facts"][0]["label"],"analyst_target")
        past, = daily.iter_event_versions(before,db_path=self.path)
        self.assertEqual(past["event_type"],"guidance")
        self.assertNotIn("corrected_at",past)

    def test_timed_out_item_yields_to_another_and_uses_durable_backoff(self):
        self.put("NVIDIA big earnings","Revenue rose.",slug="a")
        self.put("NVIDIA prior earnings","Revenue rose last year.",slug="b")
        seq = iter([True,False])
        original = extract.extract_chunk
        def interrupted(title, parts):
            return dict(status="failed",reason="timeout") if next(seq) else original(title, parts)
        with patch.object(extract,"extract_chunk",side_effect=interrupted):
            result = daily.process_batch(db_path=self.path,max_chunks=2)
        self.assertEqual((result["failed_items"],result["completed_versions"],result["inference_calls"]),(1,1,0))
        with NewsStore(self.path) as store:
            fail = store.connection.execute("SELECT retry_at FROM daily_news_versions WHERE last_error='timeout'").fetchone()
            self.assertGreater(datetime.fromisoformat(fail[0]),datetime.now(timezone.utc)+timedelta(minutes=9))

