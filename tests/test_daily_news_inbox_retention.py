import runtime as _winter_runtime
_winter_runtime.configure(preserve_test_env=True)

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from early_winter_news import news_store
from early_winter_news.event_store import EventStore
from winter_agents import daily_news_inbox_retention as retention, daily_news_retention, vibe_news_versions


class InboxRetentionTests(unittest.TestCase):
    old = "2026-08-06T15:59:59.999999+00:00"
    cutoff = "2026-08-06T16:00:00.000000+00:00"
    fresh = "2026-12-03T00:00:00.000000+00:00"
    now = "2026-12-07T10:00:00.000000+00:00"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "news.sqlite3"
        self.store = self.enterContext(news_store.NewsStore(self.path))
        self.db = self.store.connection
        self.db.create_function("winter_retention_before", 2, daily_news_retention._before)
        self.article = dict(source_id="apple",source_name="original",source_kind="company",
            url="https://apple.com/notice",title="Announcement",content="A common syndicated news body. " * 8,
            summary="expiredsentinel", published_at="1999-01-01T00:00:00Z",content_scope="full_text")

    def ingest(self, item, stamp):
        with patch.object(news_store, "_now", return_value=stamp):
            return self.store.ingest([item])

    def run_batch(self, limit=8):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return retention.prune_inbox(self.db, cutoff_utc=self.cutoff,now_utc=self.now,limit=limit)

    def test_boundary_repoll_and_user_records(self):
        self.ingest(self.article, self.old)
        kept = dict(self.article, title="Retained", url="https://apple.com/retained")
        self.ingest(kept,self.cutoff)
        self.ingest(self.article,self.fresh)
        self.store.save_search("Apple", {"ticker":"AAPL"})
        with EventStore(self.path) as events:
            saved = events.create_event("User research")
            events.create_revision(saved["id"], article_ids=["old-reference"], sources=[{"content":"authored research source"}],
                                   brief={"thesis":"saved"},metadata={},input_hash="research-v1")
        counts = self.run_batch()
        self.assertEqual(counts["inbox_sources"],1)
        self.assertEqual(counts["inbox_articles"],1)
        self.assertEqual(self.ingest(self.article,self.now)["duplicates"],1)
        partial = dict(self.article,summary="",content="",content_scope="headline")
        self.assertEqual(self.ingest(partial,self.now)["duplicates"],1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM articles").fetchone()[0],1)
        self.assertEqual(len(self.store.list_saved_searches()),1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM event_revisions").fetchone()[0],1)
        self.assertFalse(self.run_batch()["more_pending"])

    def test_surviving_syndicated_copy_reindexed_and_original_correction_can_return(self):
        self.ingest(self.article,self.old)
        newer = dict(self.article, source_id="secondary", source_name="Secondary bulletin",
                     summary="freshsentinel",url="https://example.com/reprint")
        self.ingest(newer,self.fresh)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM articles").fetchone()[0],1)
        self.run_batch()
        for table in ("article_search", "article_fts"):
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                text = self.db.execute(f"SELECT search_text FROM {table}").fetchone()[0]
                self.assertIn("freshsentinel", text)
                self.assertNotIn("expiredsentinel", text)
        self.assertEqual(self.db.execute("SELECT canonical_url FROM articles").fetchone()[0],newer["url"])
        corrected = dict(self.article,title="New notice",content="Material update",summary="New terms")
        self.ingest(corrected,self.now)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM article_sources").fetchone()[0],2)
        self.assertIn("Material update",self.db.execute("SELECT metadata_json FROM articles").fetchone()[0])

    def test_legacy_correction_missing_date_and_optional_index(self):
        self.ingest(self.article,self.old)
        correction = dict(self.article,summary="fresh guidance")
        self.ingest(correction,self.fresh)
        missing = dict(self.article,title="No publication time",url="https://apple.com/no-date",published_at=None)
        self.ingest(missing,self.old)
        with self.db:
            self.db.execute(vibe_news_versions._SCHEMA)
            self.db.execute("DELETE FROM inbox_source_ages")
            self.db.execute("DROP TABLE article_facets")
        self.run_batch()
        rows = list(self.db.execute("SELECT raw_metadata_json FROM article_sources"))
        self.assertEqual(len(rows),1)
        self.assertEqual(json.loads(rows[0][0])["summary"],"fresh guidance")

    def test_expired_feed_outbox_preserves_routes_and_unrelated_channels(self):
        self.ingest(self.article,self.old)
        with self.db:
            for source in ("feed:apple","telegram"):
                self.db.execute("""INSERT INTO notification_outbox
                    (source,source_key,bot_id,destination_chat_id,payload_json,payload_hash,created_at,updated_at)
                    VALUES(?, 'old',1,2,'{"text":"old feed"}','a',1,1)""", (source,))
        self.assertEqual(self.run_batch()["inbox_outbox"],1)
        self.assertEqual([r[0] for r in self.db.execute("SELECT source FROM notification_outbox")],["telegram"])
