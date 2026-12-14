from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from winter_agents import evidence_data as d
from winter_agents import evidence_data_ndx as ndx
from winter_agents.evidence_data_audit import reconcile, audit_legacy


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        self.t = datetime(2025, 6, 2, 21, tzinfo=UTC)
        self.now = self.t
        timer = patch.object(d, "_now", side_effect=lambda: self.now)
        timer.start()
        self.addCleanup(timer.stop)
        self.base = dict(source="A", security_id="id1", published_at=self.t)
        self.price = dict(self.base, kind="price", session="2025-06-02", open=100, high=104, low=99, close=101)
        self.ann = dict(self.base, kind="announcement", event_id="a", level="title", title="x", text="")
        self.listed = self.act("list", symbol="ABC")

    def act(self, name, **fields):
        return dict(self.base, kind="action", event_id=name, action=name, effective_at=self.t, **fields)

    def test_no_disk_writes_for_read(self):
        self.assertEqual(d.history(self.root), [])
        self.assertFalse(d.quality_report(self.root)["complete"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_append_and_idempotence(self):
        result = d.ingest(self.root, [self.price, self.price, self.ann])
        self.assertEqual((result["inserted"],result["duplicates"]), (2,1))
        self.assertEqual(d.ingest(self.root,[self.price])["inserted"],0)
        with sqlite3.connect(d._path(self.root)) as conn:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM evidence")
        conn.close()

    def test_invalid_batches_rollback(self):
        for change in (dict(low=105), dict(volume=-1), dict(high=float("nan")), dict(open=True),
                       dict(published_at=self.t+timedelta(seconds=1)), dict(published_at="2025-06-02"),
                       dict(private_data="rejected"), dict(session="2025-06-03")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                d.ingest(self.root, [self.ann, dict(self.price,**change)])
            self.assertEqual(d.history(self.root), [])

    def test_title_only_and_redaction(self):
        d.ingest(self.root, [dict(self.ann, url="https://example.org/news?q=abc#test")])
        row = d.history(self.root)[0]
        self.assertEqual(row["url"],"https://example.org/news")
        self.assertNotIn("text",row)
        with self.assertRaises(ValueError):
            d.ingest(self.root, [dict(self.ann, text="x", level="full")])
        with self.assertRaises(ValueError):
            d.ingest(self.root, [dict(self.ann, text="doc", level="full", full_sha256="bad")])

    def test_corrections_do_not_leak(self):
        row=dict(self.base,kind="financial",unit="USD",period_end="2025-03-31",metric="sales",
                 accession="a",value=4)
        d.ingest(self.root,[row])
        self.now+=timedelta(days=3)
        d.ingest(self.root,[dict(row,published_at=self.now-timedelta(days=2),accession="b",value=5)])
        self.assertEqual(d.fundamentals(self.root,"id1",self.t+timedelta(days=2))[0]["value"],4)
        self.assertEqual(d.fundamentals(self.root,"id1",self.now)[0]["value"],5)
        self.assertEqual(len(d.history(self.root)),2)

    def test_sec_document_and_current_estimate(self):
        doc = dict(content_scope="official_filing_financials",available_at=self.t,data=dict(
            metric="sales",unit="USD",periods={"quarter":dict(start="2025-01-01",end="2025-03-31",
            value=2,sources=[dict(accession="acc",accepted_at=self.t,url="https://www.sec.gov/x")])}))
        snapshot=dict(available_at=self.t,captured_at=self.t,status="available",
                      tables={"earnings_estimate":{"+1q":{"avg":1}},"eps_trend":{"+1q":{"avg":2}}})
        rows=d.estimate_rows(snapshot,"id1",{"+1q":{"period_end":"2025-09-30","eps_unit":"USD/share"}})
        self.assertEqual(len(rows),1)
        d.ingest(self.root,rows+d.sec_financials(doc,"id1"))
        self.assertEqual(len(d.fundamentals(self.root,"id1",self.t)),2)
        self.assertEqual(d.fundamentals(self.root,"id1",self.t-timedelta(seconds=1)),[])

    def test_effective_dates_members_and_suspension(self):
        future=self.t+timedelta(days=1)
        d.ingest(self.root,[self.listed,dict(self.act("index_add",index="NDX"),effective_at=future),
                            self.act("halt"),dict(self.act("resume"),effective_at=future),
                            dict(self.act("rename",symbol="XYZ"),effective_at=future)])
        self.now=future
        old=d.universe(self.root,self.t,index="NDX")["id1"]
        self.assertTrue(old["halted"])
        self.assertFalse(old["member"])
        current=d.universe(self.root,future,index="NDX")["id1"]
        self.assertEqual((current["symbol"],current["eligible"]),("XYZ",True))

    def test_terminal_consideration_split(self):
        d.ingest(self.root,[self.listed,self.act("split",ratio=2),
                     self.act("merger",cash=1.5,currency="USD",ratio=0.25,successor_id="id2")])
        row=d.universe(self.root,self.t)["id1"]
        self.assertEqual(row["payouts"][0]["shares_per_initial_share"],2)
        self.assertTrue(row["retired"])
        self.assertFalse(row["eligible"])
        self.assertEqual(row["payouts"][0]["successor_id"],"id2")

    def test_unknown_delisting_is_blocked(self):
        d.ingest(self.root,[self.listed,self.act("delist")])
        row=d.universe(self.root,self.t)["id1"]
        self.assertIn("unknown_terminal_consideration",row["gaps"])
        self.assertNotIn("cash",row["payouts"][0])

    def test_symbol_reuse(self):
        d.ingest(self.root,[self.listed,dict(self.listed,security_id="id2")])
        self.assertFalse(any(r["eligible"] for r in d.universe(self.root,self.t).values()))

    def test_gate_rejects_missing_adjusted_stale_and_conflicts(self):
        def check():
            return d.price_gate(self.root,"id1","2025-06-02",self.now)
        d.ingest(self.root,[self.listed,dict(self.price,basis="adjusted")])
        self.assertIn("missing",check()["gaps"])
        d.ingest(self.root,[self.price])
        self.assertIn("single_source",check()["gaps"])
        d.ingest(self.root,[dict(self.price,source="B")])
        self.assertTrue(check()["eligible"])
        d.ingest(self.root,[dict(self.price,source="C",high=111)])
        self.assertIn("ohlc_conflict",check()["gaps"])
        self.now+=timedelta(days=5)
        self.assertIn("stale_session",check()["gaps"])

    def test_locked_denominators_and_late_full_text(self):
        start,end=self.t+timedelta(hours=1),self.t+timedelta(hours=5)
        base=dict(self.base,kind="expectation",window_start=start,due_at=end)
        item=dict(base,target="announcement",event_id="a")
        d.ingest(self.root,[item,dict(item,event_id="b"),dict(base,target="price",session="2025-06-02")])
        self.assertEqual(d.quality_report(self.root)["pending"],3)
        with self.assertRaises(ValueError):
            d.ingest(self.root,[dict(item,due_at=end+timedelta(days=1))])
        self.now=start
        full=dict(self.ann,text="document",level="full",url="https://example.org",full_sha256=d._sha("document"))
        d.ingest(self.root,[self.price,self.ann,dict(full,event_id="b")])
        self.now=end
        d.ingest(self.root,[full])
        report=d.quality_report(self.root)
        self.assertEqual(report["metrics"]["announcement"]["pct"],50)
        self.assertTrue(report["metrics"]["price"]["passed"])
        with self.assertRaises(ValueError):
            d.ingest(self.root,[dict(item,event_id="c")])

    def test_source_receipts(self):
        d.register_source_windows(self.root,["A","B","C","D"],days=1)
        self.now+=timedelta(days=2)
        path=self.root/"engine/modules/news/data/news.sqlite3"
        path.parent.mkdir(parents=True)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE collection_runs(id INTEGER PRIMARY KEY,source_id,run_at,status,gap,limited)")
            db.executemany("INSERT INTO collection_runs VALUES(NULL,?,'2025-06-03T07:00:00Z',?,?,0)",
                           [("A","ok",0),("B","empty",0),("C","ok",1),("D","partial",0)])
        db.close()
        self.assertEqual(d.quality_report(self.root)["metrics"]["source"]["pct"],50)
        statuses = d.source_status(self.root)["sources"]
        self.assertEqual([r["complete"] for r in statuses], [1, 1, 0, 0])
        self.assertIsNone(statuses[-1]["last_success"])

    def test_ndx_candidate_conversion(self):
        event=dict(candidate_id="tri", episode="TRI.2024", action="split", effective_date="2025-05-02",
                   ratio=0.75)
        case=dict(candidate_events=[event])
        proof=dict(candidate_id="tri", security_id="issue-a", source="Nasdaq", published_at=self.t,
                   effective_at="2025-05-02T13:30:00Z", ratio=0.75,
                   url="https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2025-123")
        rows=ndx.confirmed_events(case,[proof])
        d.ingest(self.root,rows)
        self.assertEqual(d.history(self.root)[0]["url"],proof["url"])
        self.assertEqual(d.history(self.root,proof["effective_at"]),[])
        self.assertFalse(d.universe(self.root,self.now)["issue-a"]["eligible"])
        for invalid in (dict(proof,ratio=1),dict(proof,effective_at="2025-05-02T00:01:00Z"),
                        dict(proof,candidate_id="unknown"),dict(proof,url="http://example.org")):
            with self.assertRaises(ValueError):
                ndx.confirmed_events(case,[invalid])
        with self.assertRaises(ValueError):
            ndx.confirmed_events(case,[proof,proof])
        with self.assertRaises(ValueError):
            ndx.confirmed_events(dict(candidate_events=[dict(event,action="last_trade")]),[proof])

    def test_ndx_empty_or_corrupt(self):
        self.assertIsNone(ndx.load_reference(self.root))
        path=self.root/"data/evidence_data/ndx-reference.json"
        path.parent.mkdir(parents=True)
        path.write_text("{}",encoding="utf-8")
        with self.assertRaises(ValueError):
            ndx.load_reference(self.root)

    def test_ndx_case_calendar(self):
        case=dict(sessions=["2025-06-02","2025-06-03"], review=[], candidate_events=[],
                  episodes=[dict(code="US.A",name="Issue",episode="a",first_included="2025-01-01",
                                 last_included="2025-06-02",identity_hold="check")])
        self.assertEqual(ndx.snapshot(case,"2025-06-02")["isolated"],1)
        self.assertEqual(ndx.snapshot(case,"2025-06-03")["total"],0)
        with self.assertRaises(ValueError):
            ndx.snapshot(case,"2025-06-04")

    def test_reconcile_disagreements_fail_closed(self):
        daily=dict(date="2025-01-02",code="US.T",eligible="True",has_price="True",halted="False")
        day=dict(start=daily["date"],end=daily["date"])
        row=dict(daily,new_bps="2",low_bps="-5",high_bps="10.1",status="within_10bps",all_ohlc="False")
        self.assertEqual(reconcile([daily],[row],**day)["statuses"],{"not_matched":1})
        with self.assertRaises(ValueError):
            reconcile([daily],[dict(row,all_ohlc="True")],**day)

    def test_no_false_duplicate_corporate_action(self):
        event=self.act("split",ratio=2)
        d.ingest(self.root,[self.listed,event,dict(event,source="second")])
        self.assertEqual(d.universe(self.root,self.t)["id1"]["split_factor"],2)
        d.ingest(self.root,[dict(event,source="third",ratio=3)])
        self.assertIn("conflicting_action",d.universe(self.root,self.t)["id1"]["gaps"])

    def test_prevent_ledger_clock_rollback(self):
        d.ingest(self.root,[self.listed])
        self.now-=timedelta(seconds=3)
        with self.assertRaises(ValueError):
            d.ingest(self.root,[dict(self.listed,published_at=self.now)])

    def test_legacy_incomplete(self):
        with self.assertRaises(ValueError):
            audit_legacy(b"bad",b"bad")
        row=dict(code="A",date="2025-01-02",eligible="True",has_price="True",halted="False")
        result=reconcile([row],[],start="2025-01-01",end="2025-01-03")
        self.assertEqual(result["statuses"]["missing_intraday"],1)
        self.assertFalse(result["point_in_time_verified"])
        with self.assertRaises(ValueError):
            reconcile([row,row],[],start="2025-01-01",end="2025-01-03")
