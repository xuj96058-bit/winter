"""Synthetic clock, synthetic provenance and no network or local personal data."""
from copy import deepcopy
from datetime import datetime,timedelta,timezone
import json
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from winter_agents import evidence_filings as jobs


def sample(sym="NVDA",secondary=True):
    accepted="2025-04-12T00:00:00Z"
    start,end="2025-01-01","2025-03-31"
    accession="0000123456-25-000123"
    url=f"https://www.sec.gov/Archives/edgar/data/{jobs.CIKS[sym]}/{accession.replace('-','')}/issuer-20250331.htm"
    src=dict(form="10-Q",accession=accession,url=url,accepted_at=accepted,start=start,end=end,value=100,
             tag="PtData.revenue" if secondary else "Revenues",unit="USD")
    period=dict(start=start,end=end,value=100,basis="filed",sources=[src])
    doc=dict(content_scope="official_filing_financials",available_at=accepted,
             provider=jobs.relay.PROVIDER if secondary else jobs.primary.SOURCE,
             data=dict(symbol=sym,metric="revenue",unit="USD",report_end=end,periods={"quarter":period}))
    return dict(status="ok",documents=[doc])


class FilingJob(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.now=datetime(2025,5,1,tzinfo=timezone.utc)
        self.timer=self.enterContext(patch.object(jobs,"_now",return_value=self.now))
        self.enterContext(patch.object(jobs.primary,"sec_user_agent",side_effect=ValueError("absent")))
        self.query=self.enterContext(patch.object(jobs,"_query",return_value=dict(status="unavailable",documents=[])))

    def test_provenance_and_identity(self):
        for sym in jobs.SYMBOLS:
            for secondary in (True,False):
                rows=jobs.rows_for(sym,sample(sym,secondary),self.now)
                if sym=="XOM":
                    self.assertEqual(rows,[])  # predecessor
                else:
                    self.assertEqual(rows[0]["source"],"PtData_SEC" if secondary else "SEC")
                    self.assertEqual(rows[0]["security_id"],"US."+sym)
        self.assertRaises(ValueError,jobs.rows_for,"AMD",sample(),self.now)
        self.assertRaises(ValueError,jobs.rows_for,"INTC",sample(),self.now)

    def test_reject_spoofed_relay_future_and_unreconciled(self):
        for change in (dict(tag="Revenues"),dict(url="https://example.org/x.htm"),dict(value=15),
                       dict(accepted_at="2025-04-13T00:00:00Z"),dict(accession="0000123999-25-000123")):
            response=sample()
            response["documents"][0]["data"]["periods"]["quarter"]["sources"][0].update(change)
            with self.subTest(change=change):
                self.assertRaises(ValueError,jobs.rows_for,"NVDA",response,self.now)
        self.assertRaises(ValueError,jobs.rows_for,"NVDA",sample(),self.now-timedelta(days=40))

    def test_conflicting_revisions(self):
        response=sample()
        extra=deepcopy(response["documents"][0])
        entry=extra["data"]["periods"]["quarter"]
        entry["value"]=entry["sources"][0]["value"]=901
        response["documents"].append(extra)
        self.assertRaises(ValueError,jobs.rows_for,"NVDA",response,self.now)

    def test_rotation_backoff_and_restart(self):
        self.assertFalse(jobs._file(self.root).exists())
        self.assertEqual(len(jobs.status(self.root)),10)
        a=jobs.refresh(self.root,3)
        b=jobs.refresh(self.root,7)
        self.assertEqual([v["symbol"] for v in a["items"]+b["items"]],list(jobs.SYMBOLS))
        self.assertTrue(all("no_sec_contact" in v["reason"] for v in a["items"]))
        self.assertEqual(jobs.refresh(self.root)["attempted"],0)
        self.assertEqual(self.query.call_count,10)
        self.timer.return_value=self.now+timedelta(minutes=31)
        self.assertEqual(jobs.refresh(self.root)["items"][0]["symbol"],"NVDA")
        self.assertEqual(jobs.status(self.root)[0]["attempts"],2)
        self.assertEqual(self.query.call_count,12)
        self.assertRaises(ValueError,jobs.refresh,self.root,11)
        self.assertRaises(ValueError,jobs.refresh,self.root,True)

    def test_storage_replay_and_per_company_failure(self):
        self.query.side_effect=[sample(),OSError("test only")]
        r=jobs.refresh(self.root,2)
        self.assertEqual([r[k] for k in ("inserted","ptdata","sec","partial","unavailable")],[1,1,0,1,1])
        self.assertIn("secondary_source",r["items"][0]["reason"])
        self.query.side_effect=None
        self.query.return_value=sample()
        r=jobs._attempt(self.root,"NVDA",2)
        self.assertEqual((r["duplicates"],r["inserted"]),(1,0))
        self.assertFalse(jobs.status(self.root)[0]["running"])

    def test_fallback_uses_historical_cutoff(self):
        self.timer.return_value=self.now+timedelta(days=96)
        self.query.side_effect=[{"documents":[],"status":"unavailable"},sample()]
        result=jobs._attempt(self.root,"NVDA",2)
        self.assertIn("historical_only",result["reason"])
        self.assertEqual(result["latest_period"],"2025-03-31")
        self.query.side_effect=[{"documents":[],"status":"unavailable"},sample()]
        self.timer.return_value=self.now
        self.assertEqual(jobs._attempt(self.root,"NVDA",2)["state"],"unavailable")

    def test_checkpoint_after_interruption(self):
        with patch.object(jobs,"_attempt",side_effect=KeyboardInterrupt):
            self.assertRaises(KeyboardInterrupt,jobs.refresh,self.root)
        self.assertTrue(jobs.status(self.root)[0]["running"])
        self.assertEqual(jobs.refresh(self.root,9)["attempted"],9)
        self.timer.return_value=self.now+timedelta(minutes=11)
        self.assertEqual(jobs.refresh(self.root)["items"][0]["symbol"],"NVDA")

    def test_archived_revenue_requires_raw_hash(self):
        path=self.root/"engine/modules/news/data/news.sqlite3"
        path.parent.mkdir(parents=True)
        source=sample()["documents"][0]["data"]["periods"]["quarter"]["sources"][0]
        doc=dict(source_id="sec_nvda",title="NVDA FY2025 Q1 results · SEC 10-Q · "+source["accession"],
                 url=source["url"],published_at=source["accepted_at"],
                 summary="Quarterly revenue was $3 billion, up 50% year over year, versus $2 billion a year earlier. "
                         "The quarters ended 2025-03-31 and 2024-03-31.")
        raw=json.dumps(doc)
        sig=sha256(raw.encode()).hexdigest()
        db=sqlite3.connect(path)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE daily_news_versions(source_sha256,url,published_at,source_id,content_scope,raw_row)")
        db.execute("CREATE TABLE winter_vibe_public_news_versions(version_sha256,public_json)")
        db.execute("INSERT INTO winter_vibe_public_news_versions VALUES(?,?)",(sig,raw))
        db.execute("INSERT INTO daily_news_versions VALUES(?,?,?,?,?,1)",
                (sig,source["url"],source["accepted_at"],"sec_nvda","sec_filing_financials"))
        db.commit()
        rows=jobs.archived_revenue(self.root,"NVDA")
        self.assertEqual((rows[0]["source"],rows[0]["value"]),("SEC_Winter_excerpt",3e9))
        self.assertNotIn("period_start",rows[0])
        db.execute("UPDATE winter_vibe_public_news_versions SET public_json=public_json||' '")
        db.commit()
        self.assertFalse(jobs.archived_revenue(self.root,"NVDA"))
