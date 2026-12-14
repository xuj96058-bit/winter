"""Offline synthetic cases for sector tools, paired scoring and analyst UI."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from early_winter import analyst_finance as finance
from early_winter.analyst_sector import MODELS, CASES, LABELS, scenarios
from winter_agents import evidence_analyst as a, evidence_data
from winter_agents.analyst_finance_report import section


class SectorTests(unittest.TestCase):
    def test_all_models_have_three_cases_no_hidden_defaults(self):
        self.assertEqual(len(MODELS),8)
        for sector,(_,_,drivers) in MODELS.items():
            with self.subTest(sector=sector):
                values = scenarios(sector,100,drivers)
                self.assertEqual(tuple(values),CASES)
                self.assertFalse(set(drivers)-set(LABELS))
                self.assertFalse(set(values["base"])-set(LABELS))
                self.assertNotEqual(values["bear"],values["bull"])
                partial = drivers.copy()
                partial.pop(next(iter(drivers)))
                self.assertRaises(ValueError,scenarios,sector,100,partial)

    def test_independent_models(self):
        b = {k:scenarios(k,100,v[2])["base"] for k,v in MODELS.items()}
        self.assertAlmostEqual(b["semis"]["inventory"],54*90/365)
        self.assertAlmostEqual(b["saas"]["closing_arr"],118)
        self.assertAlmostEqual(b["saas"]["revenue"],113)
        self.assertAlmostEqual(b["bank"]["net_interest"],101.5*.87*.025)
        self.assertAlmostEqual(b["reit"]["nav_proxy"],102*.65/.06-400)
        self.assertAlmostEqual(b["insurance"]["underwriting"],94.5*.07)
        self.assertAlmostEqual(b["retail"]["revenue"],103*1.01*1.03)
        self.assertAlmostEqual(b["energy"]["margin_after_capex"],102*.30)
        self.assertAlmostEqual(b["pharma"]["revenue"],10+75*1.05+8)

    def test_constraints(self):
        for sector,driver,value in [("bank","rwa_share",0),("bank","loan_share",1),
                                     ("reit","cap_rate",0),("semis","gross_margin",float("nan")),
                                     ("saas","nrr",True),("pharma","approval_probability",1.01)]:
            inputs = deepcopy(MODELS[sector][2])
            inputs[driver][0]=value
            self.assertRaises(ValueError,scenarios,sector,100,inputs)

    def _tool(self,sector,industry):
        ledger = {}
        period = "2024-12-31"
        field,role = ("Total Assets","balance") if sector=="bank" else ("Total Revenue","income")
        docs = [dict(symbol="AAA",currency="USD",industry=industry),
                dict(symbol="AAA",statement=role,currency="USD",freq="annual",rows=[dict(item=field,**{period:100})])]
        sources = {key:dict(id=key,available_at="2025-02-14T00:00:00Z",data=doc,sha256=finance._digest(doc),
                            arguments={k:v for k,v in doc.items() if k in ("symbol","statement","freq")},
                            tool="get_company_info" if key=="E1" else "get_financials")
                   for key,doc in zip(("E1","E2"),docs)}
        request = dict(symbol="AAA",currency="USD",sector=sector,drivers=MODELS[sector][2],
                       profile="E1",period=period,**{role:"E2"})
        args = dict(kind="sector",spec_json=json.dumps(request))
        self.assertIn("sector",finance.eligible(list(sources.values()),"請進行行業模型"))
        self.assertEqual(finance.requirements("請建立行業模型"),["sector"])
        def run():
            return finance.run(args,sources,"2025-02-15T00:00:00Z","A1",ledger,subject="AAA")
        first = run()
        self.assertEqual(first["status"],"limited")
        self.assertTrue(run()["cached"])
        rows = finance.public_rows(list(ledger.values()),list(sources.values()))
        self.assertIn("AAA",section(rows,lambda zh,en:zh))
        sources["E2"]["available_at"]="2025-03-15T00:00:00Z"
        self.assertEqual(run()["status"],"tool_error")
        sources["E2"]["available_at"]="2025-02-14T00:00:00Z"
        docs[0]["industry"]="Oil & Gas"
        sources["E1"]["sha256"]=finance._digest(docs[0])
        self.assertEqual(run()["status"],"tool_error")
        self.assertEqual(len(ledger),1)

    def test_a1_and_reviewer_annual_anchor(self):
        self._tool("semis","Semiconductors")

    def test_bank_assets_anchor(self):
        self._tool("bank","Banks - Diversified")


class ForecastTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.clock = self.enterContext(patch.object(a,"_now",return_value=datetime(2025,1,3,tzinfo=timezone.utc)))
        self.input = dict(analyst="analyst-1",ticker="AAA",sector="semis",period_end="2025-03-31",
                          currency="USD",prediction=100,baseline=90,evidence="case-01",
                          metric="revenue",frequency="quarter",security_id="issuer-01")

    def add(self,**kw):
        return a.register(self.root,**(self.input|kw))

    def advance(self):
        self.clock.return_value=datetime(2025,6,30,tzinfo=timezone.utc)

    def settle(self,f,actual):
        return a.resolve(self.root,forecast_id=f["id"],actual=actual,published_at="2025-04-15T00:00:00Z",evidence="release-02")

    def test_lock_and_no_backfill(self):
        f=self.add()
        self.assertRaises(ValueError,self.add,version="v2",prediction=200)
        self.assertRaises(ValueError,self.settle,f,120)
        self.assertRaises(ValueError,self.add,period_end="2024-12-31")
        self.assertEqual(a.report(self.root)["matrix"][0]["pending"],1)
        self.advance()
        self.assertEqual(a.report(self.root)["matrix"][0]["awaiting_release"],1)
        self.settle(f,120)
        self.assertRaises(ValueError,self.settle,f,110)
        row = a.report(self.root)["matrix"][0]
        self.assertEqual(row["mae"],20)
        self.assertAlmostEqual(row["wape_pct"],100/6)
        self.assertEqual(row["mae_improvement"],10)

    def test_no_hindsight_or_mixed_metrics(self):
        f=self.add(metric="eps",prediction=-1,baseline=-2)
        g=self.add(metric="event",prediction=.8,baseline=.5,condition="Product X approved by cutoff",frequency="event")
        self.assertRaises(ValueError,self.add,metric="event",prediction=80,baseline=.5,condition="test event",frequency="event")
        self.advance()
        self.assertRaises(ValueError,self.settle,g,.7)
        self.settle(g,1)
        self.settle(f,0)
        x,y = a.report(self.root)["matrix"]
        self.assertIsNone(x["wape_pct"])
        self.assertAlmostEqual(y["brier"],.04)
        self.assertAlmostEqual(y["brier_improvement"],.21)

    def test_corruption(self):
        self.add()
        db=sqlite3.connect(a._db(self.root))
        try:
            with db:
                db.execute("UPDATE analyst_events SET payload='{}' WHERE seq=2")
        finally:
            db.close()
        self.assertRaises(ValueError,a.report,self.root)

    def test_local_filing_period_and_revision(self):
        f=self.add()
        self.advance()
        original = dict(kind="financial",source="SEC",security_id="issuer-01",metric="revenue",unit="USD",
                        value=110,published_at="2025-04-15T00:00:00Z",accession="filing-A",
                        period_start="2025-01-01",period_end="2025-03-31")
        evidence_data.ingest(self.root,[original|dict(period_start="2024-04-01",value=500)])
        self.assertIsNone(a.sec_match(self.root,f))
        evidence_data.ingest(self.root,[original,original|dict(published_at="2025-05-01T00:00:00Z",value=120,accession="revision-B")])
        match=a.sec_match(self.root,f)
        self.assertEqual(match["value"],110)
        self.assertRaises(ValueError,a.resolve_sec,self.root,f["id"],"old")
        a.resolve_sec(self.root,f["id"],match["sha256"])
        self.assertEqual(a.report(self.root)["matrix"][0]["mae"],10)

    def test_native_overlap(self):
        row = dict(origin="prospective",analyst="x",signal="bullish",status="scored",version_sha256="xyz",
                   horizon_days=63,entry_date="2025-01-01",due_date="2025-04-01",hit=True,relative_hit=True,
                   reason="direction_hit")
        with patch.object(a.analyst_track,"analyst_track_report",return_value=dict(records=[
                row,row|dict(entry_date="2025-02-01"),row|dict(origin="archive"),row|dict(reason="duplicate_window")])):
            summary = a.direction_matrix(self.root)[0]
        self.assertEqual(summary["nonoverlap_windows"],1)
        self.assertEqual(summary["total"],2)
        self.assertIsNone(summary["hit_rate_pct"])

    def test_local_investat_only_time_subject_source_and_scope(self):
        source=dict(kind="announcement",source="investat",security_id="US.NVDA",event_id="research-1",
                    title="Synthetic note",level="summary",text="Example",published_at="2025-01-01T00:00:00Z")
        with patch.object(evidence_data,"_now",return_value=self.clock.return_value):
            evidence_data.ingest(self.root,[source,source|dict(source="other"),source|dict(security_id="US.AMD"),
                                            source|dict(event_id="research-2",level="title",text="ignore me")])
            self.assertFalse(a.local_research(self.root,"NVDA","2025-01-02T00:00:00Z"))
            records=a.local_research(self.root,"us.nvda")
        self.assertEqual(len(records),2)
        self.assertEqual({r["text"] for r in records},{"Example",""})
        self.assertTrue(all(r["source"]=="Investat" and r["age_days"]==2 for r in records))
        self.assertRaises(ValueError,a.local_research,self.root,"NVDA","2025-01-04T00:00:00Z")
        self.assertRaises(ValueError,a.local_research,self.root,"https://example.org/")

    def test_offline_ui(self):
        from streamlit.testing.v1 import AppTest
        with patch.object(evidence_data,"_now",return_value=self.clock.return_value):
            evidence_data.ingest(self.root,[dict(kind="announcement",source="investat",security_id="US.NVDA",
                      title="Synthetic note",event_id="research-3",level="excerpt",text="Example",
                      published_at="2025-01-01T00:00:00Z")])
        script = ("import streamlit as st\nfrom pathlib import Path\n"
                  "from winter_agents.evidence_analyst_ui import render\nrender(st,Path("+repr(str(self.root))+"))")
        app = AppTest.from_string(script,default_timeout=40).run()
        self.assertFalse(app.exception)
        self.assertTrue(any(v.value=="Example" for v in app.text))
        app.text_input(key="ea-research-semis").set_value("AMD").run()
        self.assertFalse(any(v.value=="Example" for v in app.text))
        for sector in MODELS:
            app.selectbox(key="ea-model").set_value(sector).run()
            self.assertFalse(app.exception)
            self.assertFalse(app.warning)
            self.assertGreaterEqual(len(app.dataframe),2)
        for page in ("登記預測","到期核對","分析師矩陣"):
            app.segmented_control(key="ea-view").set_value(page).run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
