"""Step 1 regression tests: single early_winter_news package, config, DB parity & dedup."""
from __future__ import annotations

from contextlib import closing
import inspect
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import runtime

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_PKG_DIR = (ROOT / "engine/modules/news/early_winter_news").resolve()
EXPECTED_CFG_DIR = (ROOT / "engine/modules/news/config").resolve()


def capture_db_and_config_fingerprint(news_db: Path, events_db: Path, sources_json: Path) -> dict:
    article_ids, attributions, news_events, revisions = [], [], [], []
    if news_db.is_file() and news_db.stat().st_size > 0:
        with closing(sqlite3.connect(news_db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            article_ids = [r[0] for r in con.execute("SELECT id FROM articles ORDER BY id")]
            attributions = [
                list(r)
                for r in con.execute(
                    "SELECT source_id, canonical_url, article_id FROM article_sources "
                    "ORDER BY article_id, source_id, canonical_url"
                )
            ]
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='news_events'").fetchone():
                news_events = [list(r) for r in con.execute("SELECT id, title FROM news_events ORDER BY id")]
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_revisions'").fetchone():
                revisions = [
                    list(r)
                    for r in con.execute(
                        "SELECT id, event_id, version, input_hash FROM event_revisions ORDER BY event_id, version, id"
                    )
                ]

    events_rows = []
    if events_db.is_file() and events_db.stat().st_size > 0:
        with closing(sqlite3.connect(events_db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            events_rows = [list(r) for r in con.execute(
                "SELECT e.id,e.lead,e.revision,r.revision,r.data FROM journal_events e "
                "JOIN journal_revisions r ON r.event=e.id ORDER BY e.id,r.revision"
            )]

    raw_sources = json.loads(sources_json.read_text(encoding="utf-8"))
    source_states = sorted(
        [(s["id"], bool(s.get("enabled", True))) for s in raw_sources],
        key=lambda x: x[0],
    )
    return {
        "article_ids": article_ids,
        "article_sources": attributions,
        "news_events": news_events,
        "event_revisions": revisions,
        "desktop_events": events_rows,
        "sources": source_states,
    }


class TestStep1NewsMergeRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runtime.configure(preserve_test_env=True)

    def test_01_single_package_and_config_resolution(self):
        import early_winter_news
        from early_winter_news import event_analysis, feeds, journal, sec_universe

        pkg_path = Path(early_winter_news.__file__).resolve().parent
        self.assertEqual(pkg_path, EXPECTED_PKG_DIR)
        self.assertEqual(Path(journal.__file__).resolve().parent, EXPECTED_PKG_DIR)
        self.assertEqual(feeds.DEFAULT_SOURCES.resolve(), EXPECTED_CFG_DIR / "news_sources.json")
        self.assertEqual(sec_universe.BUNDLED_UNIVERSE.resolve(), EXPECTED_CFG_DIR / "sec_universe.json")
        self.assertTrue(feeds.DEFAULT_SOURCES.is_file())
        self.assertEqual(event_analysis.WORKFLOW_VERSION, 5)
        self.assertFalse((ROOT / "early_winter_news").exists())
        self.assertFalse((ROOT / "config/news_sources.json").exists())

    def test_02_investat_queue_notifications_signature_preserved(self):
        from early_winter_news.investat_pipeline import collect_investat

        sig = inspect.signature(collect_investat)
        self.assertIn("queue_notifications", sig.parameters)
        self.assertIs(sig.parameters["queue_notifications"].default, True)

    def test_03_caller_equity_and_announcement_issuers_load(self):
        from winter_agents import announcement_comparison, equity

        announcement_comparison._issuers.cache_clear()
        equity._catalogue.cache_clear()
        issuers = announcement_comparison._issuers()
        by_symbol, _, _ = equity._catalogue()
        self.assertIn("NVDA", issuers)
        self.assertIn("NVDA", by_symbol)

    def test_04_ingest_visible_across_store_and_department_and_dedup_after_restart(self):
        from early_winter_news.news_store import NewsStore
        from winter_agents.department_sources import WorkbenchSources

        with tempfile.TemporaryDirectory(prefix="winter-step1-copy-") as tmp:
            tmp_dir = Path(tmp)
            news_copy = tmp_dir / "news.sqlite3"
            research_copy = tmp_dir / "research.sqlite3"
            kb_copy = tmp_dir / "knowledge.db"
            sample_article = {
                "source_id": "rthk_finance",
                "source_name": "香港電台 — 財經新聞",
                "source_kind": "media",
                "region": "hong_kong",
                "title": "Step1 合併驗證範例新聞",
                "url": "https://example.invalid/winter-step1-sample?utm_source=test",
                "published_at": "2026-12-11T08:00:00+08:00",
                "summary": "用於驗證合併前後 ID 一致與重啟去重。",
                "content": "完整範例正文內容：驗證工作台新聞頁與部門頁查到同一個文章 ID。",
                "content_scope": "full_text",
            }

            with NewsStore(news_copy) as store:
                res1 = store.ingest([sample_article], queue_notifications=False)
                self.assertEqual(res1["added"], 1)
                found_store = store.search_articles(query="Step1 合併驗證範例新聞", limit=5)["items"]
                self.assertEqual(len(found_store), 1)
                article_id = found_store[0]["id"]

            # Simulate restart + duplicate ingest
            with NewsStore(news_copy) as store2:
                res2 = store2.ingest([sample_article], queue_notifications=False)
                self.assertEqual(res2["added"], 0)
                found_again = store2.search_articles(query="Step1 合併驗證範例新聞", limit=5)["items"]
                self.assertEqual(len(found_again), 1)
                self.assertEqual(found_again[0]["id"], article_id)

            sources = WorkbenchSources(news_copy, research_copy, knowledge_db=kb_copy)
            dept_hits = sources.search("Step1 合併驗證範例新聞", "2026-12-12")
            self.assertEqual([hit["event_id"] for hit in dept_hits], ["article:" + article_id])
            self.assertEqual(dept_hits[0]["url"], "https://example.invalid/winter-step1-sample")

            fp = capture_db_and_config_fingerprint(
                news_copy, tmp_dir / "events.sqlite3", EXPECTED_CFG_DIR / "news_sources.json"
            )
            self.assertEqual(fp["article_ids"], [article_id])
            self.assertEqual(len(fp["article_sources"]), 1)

    def test_05_desktop_journal_publish_and_idempotency(self):
        from early_winter_news.journal import Journal

        with tempfile.TemporaryDirectory(prefix="winter-step1-journal-") as tmp:
            jpath = Path(tmp) / "events.sqlite3"
            item = {
                "event_key": "step1-sample-event",
                "kind": "primary",
                "ticker": "NVDA",
                "topic": "公司業績",
                "publisher": "Test Issuer",
                "url": "https://example.invalid/step1-event?utm_medium=email",
                "published_at": "2026-12-11T08:00:00+08:00",
                "title": "Step1 桌面事件日誌驗證",
                "summary": "驗證搬移 journal.py 後桌面新聞 API 行為不變。",
                "body": "正文內容。",
            }
            ev1 = Journal(jpath).publish(item)
            ev2 = Journal(jpath).publish(item)
            self.assertEqual(ev1["id"], ev2["id"])
            fetched = Journal(jpath).get(ev1["id"])
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched["id"], ev1["id"])

    def test_06_migrate_legacy_copy_then_collect_public_feed_twice(self):
        from unittest.mock import patch
        from early_winter_news.event_store import EventStore
        from early_winter_news.feeds import Article
        from early_winter_news.journal import Journal
        from early_winter_news.news_store import NewsStore
        from feeds_bridge import collect
        from winter_agents.department_sources import WorkbenchSources

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            news_db, journal_db = root / "news.sqlite3", root / "events.sqlite3"
            def fingerprint():
                return capture_db_and_config_fingerprint(news_db, journal_db, EXPECTED_CFG_DIR / "news_sources.json")

            old = Article("rthk_finance", "RTHK", "media", "hong_kong", "Archived story",
                          "https://example.invalid/old", "2026-12-10T08:00:00+08:00",
                          "Old summary", "Old body text", "full_text", "old")
            # Simulate a database created by the code before claim columns existed.
            with patch.object(NewsStore, "_migrate_analysis_tracking", return_value=None), NewsStore(news_db) as db:
                db.ingest([old.to_dict()], queue_notifications=False)
                old_id = db.export_articles()[0]["id"]
            with EventStore(news_db) as db:
                event = db.create_event(old.title)
                db.create_revision(event["id"], article_ids=[old_id], sources=[old.to_dict()],
                                   brief={"summary": old.summary}, metadata={}, input_hash="legacy")
            Journal(journal_db).publish(dict(title=old.title, body=old.content, summary=old.summary,
                                            url=old.url, publisher=old.source_name, kind="report",
                                            published_at=old.published_at))
            before = fingerprint()
            self.assertTrue(all(before.values()))
            with NewsStore(news_db) as db:
                self.assertEqual(db.pending()[0]["id"], old_id)
            self.assertEqual(before, fingerprint())

            fresh = Article("rthk_finance", "RTHK", "media", "hong_kong", "New feed article",
                            "https://example.invalid/fresh", "2026-12-11T08:00:00+08:00",
                            "New summary", "Fresh report body.", "full_text", "fresh")
            for iteration in range(2):
                journal = Journal(journal_db)
                result = collect(journal, root, ["rthk_finance"], lambda *_a, **_kw: [fresh], news_db=news_db)
                self.assertEqual(result["processed"], 1)
                self.assertEqual(len(journal.events(fresh.title)), 1)
                rows = WorkbenchSources(news_db, root / "research.sqlite3").search(fresh.title, "2026-12-12")
                self.assertEqual([r["url"] for r in rows], [fresh.url])
                after = fingerprint()
                self.assertEqual(len(after["article_ids"]), 2)
                self.assertEqual(len(after["desktop_events"]), 2)
                self.assertEqual(set(after["article_ids"]), {old_id, rows[0]["event_id"].removeprefix("article:")})
                for key, values in before.items():
                    for value in values:
                        self.assertIn(value, after[key], key)
                if iteration == 0:
                    first = after
                else:
                    self.assertEqual(after, first)


if __name__ == "__main__":
    unittest.main()
