import runtime as _winter_runtime
_winter_runtime.configure(preserve_test_env=True)

import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from early_winter_news.news_store import NewsStore
from winter_agents import vibe_bridge, vibe_news as n, vibe_news_versions as versions


class DailyArchiveNews(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.articles, self.research = self.home/"feed.sqlite3", self.home/"research.sqlite3"
        self.store = NewsStore(self.articles)
        self.addCleanup(self.store.close)
        self.kw = dict(articles_db=self.articles, research_db=self.research, weekly_cache=False)
        self.fake = self.enterContext(patch.object(n, "playbook", return_value={"verified":False}))

    def article(self, title, url="https://www.apple.com/newsroom/test", **kw):
        return dict(dict(source_id="apple", source_kind="company", source_name="Apple Newsroom",
                         title=title,url=url,published_at="2026-10-02T09:15:00Z",
                         summary="",content="",content_scope="summary"),**kw)

    def ingest(self, raw, stamp, *, ledger=True):
        with self.store.connection, patch("early_winter_news.news_store._now", return_value=stamp):
            if ledger:
                versions.capture(self.store.connection, [raw], stamp)
            self.store.ingest([raw])

    def title_asof(self, cutoff, *, mode="point_in_time"):
        return [r["title"] for r in n.scan(cutoff,mode=mode,**self.kw)["evidence"]]

    def test_cutoff_evidence_only_candidates_and_public_host(self):
        raw=self.article("Apple Music Replay and NVIDIA","https://www.apple.com/newsroom/test?utm_source=t",
                         summary="Costs vary. META analysis. ($COST) and XLK.", tickers=["TSLA"])
        seen="2026-10-04T10:20:00Z"
        self.ingest(raw, seen)
        self.assertEqual(self.title_asof("2026-10-03T09:00:00Z"),[])
        retrospective=n.scan("2026-10-03T09:00:00Z",mode="retrospective",**self.kw)
        self.assertTrue(retrospective["evidence"][0]["captured_after_cutoff"])
        r=n.scan(seen,**self.kw)
        self.assertEqual(set(x["symbol"] for x in r["candidates"]),{"AAPL","NVDA","COST","XLK"})
        self.assertEqual(r["evidence"][0]["url"],"https://www.apple.com/newsroom/test")
        self.assertEqual({m["kind"] for m in r["evidence"][0]["matches"]},{"etf","company"})
        self.assertTrue(all(c["evidence_ids"]==[r["evidence"][0]["id"]] for c in r["candidates"]))
        self.assertFalse(r["evidence"][0]["captured_after_cutoff"])

    def test_first_seed_repeat_revision_reversion_and_future(self):
        a=self.article("Apple version A")
        b=self.article("Apple version B")
        s1="2026-10-02T10:00:00+00:00"
        s2="2026-10-02T11:00:00+00:00"
        s3="2026-10-03T11:00:00+00:00"
        s4="2026-10-04T11:00:00+00:00"
        self.ingest(a,s1,ledger=False)
        before = n.scan(s1, **self.kw)
        self.ingest(a,s2)
        self.ingest(b,s3)
        self.ingest(a,s4)
        self.assertEqual(n.scan(s1,**self.kw),before)
        self.assertEqual(self.title_asof(s2),["Apple version A"])
        self.assertEqual(self.title_asof(s3),["Apple version B"])
        self.assertEqual(self.title_asof(s4),["Apple version A"])
        self.assertEqual(self.store.connection.execute(f"select count(*) from {versions.TABLE}").fetchone()[0],3)
        self.assertEqual(self.title_asof("2026-10-02T09:30:00Z",mode="retrospective"),["Apple version A"])
        # Same URL, corrected publication is outside the requested window.
        self.ingest(dict(a,published_at="2026-09-01T09:00:00Z"),"2026-10-04T12:00:00Z")
        self.assertEqual(self.title_asof("2026-10-04T12:01:00Z"),[])

    def test_declines_private_or_unconfigured_sources_and_no_ambiguous_tickers(self):
        seen="2026-10-04T10:00:00Z"
        self.ingest(self.article("Private note",visibility="private"),seen)
        self.ingest(self.article("Unapproved origin","https://example.com/foreign"),seen)
        self.ingest(self.article("Private channel","https://example.com/chat",source_id="telegram"),seen)
        self.ingest(self.article("Input COST is unchanged; META matters","https://www.apple.com/newsroom/clean"),seen)
        r=n.scan(seen,**self.kw)
        self.assertEqual([x["title"] for x in r["evidence"]],["Input COST is unchanged; META matters"])
        self.assertEqual(r["candidates"],[])
        self.assertGreaterEqual(r["coverage"]["counts"]["nonpublic_source"],3)

    def test_research_uses_stored_source_hash_and_actual_ingestion(self):
        b=dict(id="cost",sector="retail",title="Costco news",text="Costco issued a report.",url="https://investor.costco.com/news/demo",
               published_at="2026-10-02T23:59:59Z",available_at="2026-10-02T23:59:59Z",
               captured_at="2026-10-04T09:00:00Z", ingested_at="2026-10-05T09:00:00Z",
               original_publication_date="2026-10-02",content_scope="source_attributed_paraphrase_and_short_quote")
        b["sha256"]=hashlib.sha256(b["text"].encode()).hexdigest()
        b["content_hash"]=n._digest({k:v for k,v in b.items() if k not in ("id","captured_at","ingested_at")})
        conn=sqlite3.connect(self.research)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE research_sources(id,available_at,published_at,content_hash,body_json)")
        conn.execute("INSERT INTO research_sources VALUES(?,?,?,?,?)",
                     (b["id"],b["available_at"],b["published_at"],b["content_hash"],json.dumps(b)))
        conn.commit()
        self.assertEqual(self.title_asof("2026-10-04T10:00:00Z"),[])
        r=n.scan("2026-10-05T09:00:00Z",**self.kw)
        self.assertEqual(r["candidates"][0]["symbol"],"COST")
        self.assertEqual(r["evidence"][0]["publication_precision"],"date")
        conn.execute("UPDATE research_sources SET body_json=?",(json.dumps(dict(b,text="Altered")),));conn.commit()
        self.assertFalse(n.scan("2026-10-05T10:00:00Z",**self.kw)["evidence"])

    def test_invalid_parameters_and_readonly_empty(self):
        with self.assertRaises(ValueError):n.scan("2026-10-02",**self.kw)
        with self.assertRaises(ValueError):n.scan("2026-10-02T09:15:00Z",days=True,**self.kw)
        self.assertIsNone(n.catalog(**self.kw)["latest_available_at"])
        for bad in ("file:///private","https://127.0.0.1/a","https://user:secret@apple.com/a",
                    "https://example.com/file?api_key=secret"):
            with self.assertRaises(ValueError):n._public(bad)
        self.assertFalse(self.research.exists())

    def test_eastern_local_date_and_utc_previous_day(self):
        raw=self.article("Apple release",published_at="2026-10-02T02:00:00+08:00")
        self.ingest(raw,"2026-10-01T19:00:00Z")
        row=n.scan("2026-10-01T19:00:01Z",**self.kw)["evidence"][0]
        self.assertEqual(row["publication_date"],"2026-10-02")
        self.assertEqual(row["published_at"],"2026-10-01T18:00:00+00:00")


class InstalledVibeNewsPlaybook(unittest.TestCase):
    @unittest.skipUnless(vibe_bridge.PY.is_file(), "optional Vibe environment unavailable")
    def test_real_pinned_upstream_parser(self):
        b=n.playbook()
        self.assertTrue(b["verified"])
        self.assertEqual(b["verdict_contract"],"no_calls")
        self.assertEqual(len(b["omitted_capabilities"]),4)
        self.assertFalse(b["scheduler_started"])
