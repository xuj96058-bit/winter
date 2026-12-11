import runtime as _winter_runtime
_winter_runtime.configure(preserve_test_env=True)

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from early_winter_news.news_store import NewsStore
from winter_agents import daily_news_events_extract as extraction, macro_news as macro, vibe_news_versions


class MacroNewsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "news.sqlite3"
        self.now = datetime.now(timezone.utc)
        self.published = (self.now - timedelta(hours=4)).isoformat()
        self.investat = dict(source_id="investat", source_name="Investat / Market Desk", source_kind="research",
                             title="US credit conditions", summary="Spreads widened by 12 basis points.",
                             content="", content_scope="summary", url="", external_id="r22", published_at=self.published)

    @staticmethod
    def labels(messages, instruction, options):
        return dict(status="completed", choices={m["ref"]: "macro" if m["ref"] == "kind" else "event" for m in messages})

    def seed(self, article):
        with NewsStore(self.db) as store:
            store.ingest([article], queue_notifications=False)

    def refresh(self):
        with patch.object(extraction.qwen, "choose_fields", side_effect=self.labels), \
             patch.object(macro, "_investat", return_value=({"status":"not_configured","added":0}, 120)), \
             patch.object(macro, "_yahoo", return_value=({"status":"empty","added":0}, 1800)):
            return macro.refresh(self.db)

    def advance(self):
        with NewsStore(self.db) as store, store.connection:
            store.connection.execute("UPDATE macro_news_tasks SET next_at='' WHERE task='qwen'")

    def test_all_channels_use_verifiable_local_qwen_evidence(self):
        official = dict(source_id="fed_monetary", source_name="Federal Reserve", source_kind="official",
                        title="Federal Reserve policy statement", summary="The committee held its target rate.",
                        content="", url="https://www.federalreserve.gov/newsevents/f1.htm", published_at=self.published)
        yahoo = dict(source_id=macro.YAHOO, source_name="Public wire", source_kind="media", title="Energy update",
                     summary="Crude stocks rose.", url="https://finance.yahoo.com/news/crude", published_at=self.published,
                     content_scope="attributed_summary")
        with NewsStore(self.db) as store:
            vibe_news_versions.capture(store.connection, [official], self.now.isoformat())
            store.ingest([official,self.investat,yahoo],queue_notifications=False)
        before = datetime.now(timezone.utc)
        for _ in range(3):
            self.refresh()
            self.advance()
        self.assertEqual(macro.evidence(self.db, as_of=before), [])
        records = macro.evidence(self.db)
        self.assertEqual({r["provider"] for r in records}, {"investat", "yahoo", "winter"})
        self.assertEqual({r["quote"] for r in records}, {item["summary"] for item in (official,self.investat,yahoo)})
        self.assertEqual(next(r["url"] for r in records if r["provider"]=="investat"), "investat:r22")
        self.assertEqual(records, macro.evidence(self.db))
        self.assertEqual(len(macro.evidence(self.db, limit=2)),2)

        # A pending writer permits an existing reader to finish but blocks new readers.
        with closing(sqlite3.connect(self.db, timeout=0)) as writer:
            writer.execute("PRAGMA journal_mode=DELETE")
            writer.execute("CREATE TABLE writer_probe(value INTEGER)")
            verify = macro.daily.read_source_version
            def verify_while_commit_pending(*args, **kwargs):
                if not writer.in_transaction:
                    writer.execute("INSERT INTO writer_probe VALUES(1)")
                    with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                        writer.commit()
                return verify(*args, **kwargs)
            with patch.object(macro.daily, "read_source_version", side_effect=verify_while_commit_pending) as check:
                self.assertEqual(macro.evidence(self.db), records)
                self.assertTrue(check.called)
            writer.commit()

    def test_revisions_retention_and_missing_gpu(self):
        self.seed(self.investat)
        self.refresh()
        original, = macro.evidence(self.db)
        self.seed(dict(self.investat, summary="Spreads narrowed by 5 basis points."))
        self.assertFalse(macro.evidence(self.db))  # a known correction invalidates the old excerpt
        self.advance()
        with patch.object(extraction.qwen, "choose_fields", return_value={"status":"failed","reason":"busy"}):
            self.assertEqual(macro.refresh(self.db)["qwen"]["status"], "busy")
        self.assertFalse(macro.evidence(self.db))
        self.advance()
        self.refresh()
        corrected, = macro.evidence(self.db)
        self.assertEqual(corrected["quote"],"Spreads narrowed by 5 basis points.")
        self.assertNotEqual(corrected["id"],original["id"])
        with NewsStore(self.db) as store, store.connection:
            store.connection.execute("DELETE FROM article_sources WHERE source_id='investat'")
            self.assertEqual(store.connection.execute("SELECT count(*) FROM macro_news_reviews").fetchone()[0],0)
        self.assertFalse(macro.evidence(self.db))

    def test_yahoo_adapter_rate_limits_dedupes_and_rejects_undated_items(self):
        fresh = dict(title="Economic release", text="Economic release\nCore output grew.", publisher="Wire",
                     url="https://finance.yahoo.com/news/economy", available_at=self.now.isoformat(),
                     original_published_at=self.published)
        with patch("early_winter.yahoo_mcp.fetch_yahoo_news",
                   return_value={"status":"ok","sources":[fresh,fresh,dict(fresh,original_published_at=None)]}) as yf, \
             patch.object(macro,"_investat",return_value=({"status":"not_configured","added":0}, 120)), \
             patch.object(extraction.qwen, "choose_fields", side_effect=self.labels):
            receipt = macro.refresh(self.db)
            self.assertEqual(receipt["yahoo"]["added"],1)
            macro.refresh(self.db)
            self.assertEqual(yf.call_count,1)
            row, = macro.evidence(self.db)
            self.assertEqual((row["provider"],row["quote"],row["symbols"]),("yahoo","Core output grew.",[]))
            self.assertFalse(macro.evidence(self.db, as_of=self.now+timedelta(days=8)))
        with NewsStore(self.db) as store:
            self.assertEqual(store.connection.execute("SELECT count(*) FROM notification_outbox").fetchone()[0],0)

    def test_investat_respects_existing_schedule_and_retry_after(self):
        with NewsStore(self.db) as store, patch("early_winter_news.investat_pipeline.collect_investat") as collect:
            with patch("early_winter_news.investat.get_token",return_value="synthetic"):
                collect.return_value = {"sources":[{"status":"error","retry_after":3600,"provider_status_code":429}],
                                        "added":0,"updated":0}
                receipt, delay = macro._investat(store,None)
                self.assertEqual(delay,3600)
                self.assertEqual(receipt["provider_status"],429)
                self.assertFalse(collect.call_args.kwargs["queue_notifications"])
            store.connection.execute("CREATE TABLE collection_schedules(source_id TEXT,enabled INTEGER,last_status TEXT)")
            store.connection.execute("INSERT INTO collection_schedules VALUES('investat',1,'ok')")
            result, _ = macro._investat(store,None)
            self.assertEqual(result["status"],"shared_schedule")
            self.assertEqual(collect.call_count,1)

    def test_readonly_and_historical_calls_create_nothing(self):
        self.assertFalse(macro.evidence(self.db))
        self.assertEqual(macro.refresh(self.db, as_of=self.now-timedelta(days=2))["yahoo"]["status"], "historical")
        self.assertFalse(self.db.exists())
