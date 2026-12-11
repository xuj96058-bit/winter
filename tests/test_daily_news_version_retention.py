import runtime as _winter_runtime
_winter_runtime.configure(preserve_test_env=True)

from contextlib import closing
from datetime import datetime,timedelta,timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from early_winter_news.news_store import NewsStore
from winter_agents import daily_news_events as daily, daily_news_retention as retention, news_signal_channels, vibe_news_versions as ver


NOW = datetime.fromisoformat("2026-12-07T08:00:00+08:00")
BOUND = datetime.fromisoformat("2026-08-07T00:00:00+08:00")
BEFORE = BOUND-timedelta(microseconds=1)


class VersionRetentionTests(unittest.TestCase):
    def setUp(self):
        self.t = TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.path = Path(self.t.name)/"news.sqlite3"
        with NewsStore(self.path) as store:
            store.connection.executescript(daily._SCHEMA)
            store.connection.execute(ver._SCHEMA)

    def raw(self, slug, when, title=None):
        return dict(source_id="nvidia",source_name="Nvidia Press",source_kind="company",
                    url="https://nvidianews.nvidia.com/"+slug, title=title or slug,content="",summary="Some source text",
                    published_at=when.isoformat())

    def add(self, item, stamp):
        with closing(daily._open(self.path,write=True)) as db, db:
            ver._put(db,ver._project(item),stamp)
        with closing(daily._open(self.path,write=True)) as db:
            daily._sync(db)

    def count(self, table):
        with closing(daily._open(self.path)) as db:
            return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def prune(self, **kwargs):
        return retention.prune_batch(self.path,now=NOW,**kwargs)

    def test_calendar_months_including_leap_and_midnight(self):
        for day, expected in [("2024-06-30","2024-02-29"),("2025-06-30","2025-02-28"),
                              ("2026-01-31","2025-09-30"),("2026-03-30","2025-11-30")]:
            result = retention.cutoff_for(day+"T08:00:00+08:00").astimezone(retention.HK)
            self.assertEqual(str(result.date()),expected)
            self.assertEqual(result.hour,0)
        self.assertEqual(retention.cutoff_for("2026-12-06T16:00:00Z"),BOUND)
        for slug,stamp in (("same-day",BOUND),("before",BEFORE),("later",NOW)):
            self.add(self.raw(slug,stamp),stamp)
        preview = retention.preview_versions(self.path,now=NOW)
        self.assertEqual(preview["counts"]["public_versions"],1)
        returned = self.prune()
        self.assertEqual(returned["counts"]["public_versions"],1)
        self.assertEqual(returned["counts"]["daily_versions"],1)
        self.assertFalse(returned["more_pending"])
        self.assertEqual(self.count(ver.TABLE),2)

    def test_children_cascades_counts_and_cursor_remains_reusable(self):
        retained = self.raw("kept",BOUND)
        self.add(retained,BOUND)
        expired = self.raw("old",BEFORE)
        self.add(expired,BEFORE)
        with closing(daily._open(self.path,write=True)) as db, db:
            vid, = db.execute("SELECT version_id FROM daily_news_versions WHERE url=?",(expired["url"],)).fetchone()
            db.execute("INSERT INTO daily_news_facts VALUES(?,0,'[]')",(vid,))
            db.execute("INSERT INTO daily_news_item_retries VALUES(?,2)",(vid,))
            db.execute("INSERT INTO daily_news_corrections VALUES(?,?,?,?,?)",(vid,BEFORE.isoformat(),"E1","other","[]"))
        info = self.prune(limit=1)
        for name in ("daily_versions","daily_symbols","daily_facts","daily_item_retries","daily_corrections"):
            self.assertEqual(info["last_batch"][name],1)
        self.assertEqual(info["counts"],self.prune(limit=1)["counts"])
        self.add(self.raw("new",NOW),NOW)
        with closing(daily._open(self.path)) as db:
            self.assertEqual({r[0] for r in db.execute("SELECT raw_row FROM daily_news_versions")},{1,2})

    def test_identical_repoll_blocked_new_revision_allowed_after_deleting_all(self):
        old = self.raw("same",BEFORE)
        self.add(old,BEFORE)
        self.prune()
        self.assertEqual(self.count(ver.TABLE),0)
        with closing(daily._open(self.path,write=True)) as db, db:
            self.assertEqual(ver.capture(db,[old],NOW),0)
        self.assertEqual(self.count(ver.TABLE),0)
        changed = dict(old,summary="Revised by issuer")
        self.add(changed,NOW)
        self.add(old,NOW+timedelta(seconds=1))
        self.assertEqual(self.count("daily_news_versions"),2)
        self.assertEqual(self.count("daily_news_expired_versions"),0)

    def test_retiring_last_seen_bridge_and_generic_only_source(self):
        raw = self.raw("legacy",BEFORE)
        never_bridged = self.raw("unbridged",BEFORE)
        with NewsStore(self.path) as store:
            with patch("early_winter_news.news_store._now",return_value=BEFORE.isoformat()):
                store.ingest([raw,never_bridged])
            with patch("early_winter_news.news_store._now",return_value=NOW.isoformat()):
                store.ingest([raw,never_bridged])
        self.add(raw,NOW)
        info = self.prune()
        self.assertEqual(info["counts"]["public_versions"],1)
        self.assertEqual(info["counts"]["inbox_sources"],2)
        with NewsStore(self.path) as store:
            self.assertEqual(ver.capture(store.connection,[raw,never_bridged],NOW+timedelta(seconds=3)),0)
            store.ingest([raw,never_bridged])
        self.assertEqual(self.count(ver.TABLE),0)
        self.assertEqual(self.count("article_sources"),0)

    def test_repeated_backlog_batches_and_active_lease(self):
        for i in range(4):
            self.add(self.raw(str(i),BEFORE),BEFORE)
        with closing(daily._open(self.path,write=True)) as db, db:
            db.execute("UPDATE daily_news_versions SET lease='running',retry_at=? WHERE raw_row=1",
                       ((NOW+timedelta(minutes=2)).astimezone(timezone.utc).isoformat(timespec="microseconds"),))
        result = self.prune(limit=2)
        self.assertTrue(result["more_pending"])
        result = self.prune(limit=2)
        self.assertEqual(result["counts"]["public_versions"],3)
        self.assertTrue(result["more_pending"])
        self.assertTrue(result["deferred_until"])
        later = retention.prune_batch(self.path,now=NOW+timedelta(minutes=3),scheduled_for=NOW)
        self.assertFalse(later["more_pending"])
        self.assertEqual(later["counts"]["public_versions"],4)

    def test_macro_uses_first_observed_and_same_period_value_cannot_resurrect(self):
        reference = dict(series_id="x",period="2026-06",value="3.14",url="https://example.com/x")
        with NewsStore(self.path) as store:
            news_signal_channels._save_reference(store,reference,BEFORE.isoformat())
            news_signal_channels._save_reference(store,reference,NOW.isoformat())
        got = self.prune()
        self.assertEqual(got["last_batch"]["macro_observations"],1)
        with NewsStore(self.path) as store:
            self.assertEqual(news_signal_channels._save_reference(store,reference,NOW.isoformat())["status"],"expired_observation")
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM winter_auto_macro_observations").fetchone()[0],0)
            news_signal_channels._save_reference(store,dict(reference,value="3.15"),NOW.isoformat())
        self.assertEqual(self.count("winter_auto_macro_observations"),1)

    def test_rollback_cross_store_and_unknown_schema(self):
        self.add(self.raw("old",BEFORE),BEFORE)
        def mutate_inbox(db, **kwargs):
            db.execute("UPDATE daily_news_progress SET steps=915")
            return {"more_pending":False}
        with closing(daily._open(self.path,write=True)) as db,db:
            db.execute(f"CREATE TRIGGER fail_remove BEFORE DELETE ON {ver.TABLE} BEGIN SELECT RAISE(ABORT,'test'); END")
        with patch("winter_agents.daily_news_inbox_retention.prune_inbox",side_effect=mutate_inbox):
            with self.assertRaises(sqlite3.IntegrityError):
                self.prune()
        with closing(daily._open(self.path)) as db:
            self.assertEqual(db.execute("SELECT steps FROM daily_news_progress").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM daily_news_versions").fetchone()[0],1)
        bare = self.path.with_name("old.sqlite3")
        with closing(sqlite3.connect(bare)) as db,db:
            db.execute(f"CREATE TABLE {ver.TABLE}(unrelated TEXT)")
        with self.assertRaisesRegex(ValueError,"schema"):
            retention.prune_batch(bare,now=NOW)
        missing = self.path.with_name("missing.sqlite3")
        self.assertFalse(retention.prune_batch(missing,now=NOW)["more_pending"])
        self.assertFalse(missing.exists())

