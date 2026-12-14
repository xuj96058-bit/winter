"""No provider requests. The native callback runs on fresh synthetic research packets."""
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from early_winter import analyst_finance as finance
from early_winter.analyst_sector import MODELS, CASES
from early_winter.analyst_sector_projection import project
from winter_agents import evidence_analyst_auto as auto, evidence_analyst as book, native_research
from winter_agents.analyst_finance_report import section


def policy(sector):
    common=dict(years=3,exit_multiple=12.,cost_of_equity=.1)
    return common if sector=="bank" else common|dict(expense_rate=.15,tax=.2,payout=.2)


class Projection(TestCase):
    def model(self,k,overrides=None):
        return project(k,100.,10.,MODELS[k][2],"2024-12-31",policy(k)|(overrides or {}))

    def test_all_paths(self):
        for k in MODELS:
            with self.subTest(k=k):
                scenarios=self.model(k)["cases"]
                self.assertEqual(tuple(scenarios),CASES)
                for item in scenarios.values():
                    self.assertEqual(len(item["years"]),3)
                    self.assertEqual(item["years"][-1]["period"],"2027-12-31")
                    for row in item["years"]:
                        self.assertAlmostEqual(row["eps"]*10,row["net_income"])
                    if item["status"]=="conditional":
                        self.assertAlmostEqual(item["per_share"],item["pv_dividends"]+item["pv_exit"])
                    else:
                        self.assertIsNone(item["per_share"])

    def test_bank_reit_and_no_double_counting(self):
        bank=self.model("bank")["cases"]["base"]["years"]
        self.assertAlmostEqual(bank[-1]["book_value"],9+sum(v["net_income"]-v["dividend"] for v in bank))
        reit=self.model("reit")["cases"]["base"]["years"]
        self.assertAlmostEqual(reit[-1]["revenue"],100*1.02**3)
        self.assertAlmostEqual(reit[-1]["affo_proxy"],100*1.02**3*(.65-.08)-400*.05)
        pharma=self.model("pharma")["cases"]["base"]["years"]
        self.assertEqual(pharma[1]["pipeline"],0)
        self.assertAlmostEqual(pharma[1]["revenue"],pharma[0]["revenue"]*1.05)

    def test_discount_and_earnings(self):
        semis=self.model("semis")["cases"]["base"]
        cf=[100*1.08**n*(.5-.15)*.8/10 for n in range(1,4)]
        self.assertAlmostEqual(semis["per_share"],sum(.2*v/1.1**n for n,v in enumerate(cf,1))+cf[-1]*12/1.1**3)
        self.assertIsNone(self.model("semis",{"expense_rate":1.})["cases"]["base"]["per_share"])
        self.assertRaises(ValueError,self.model,"semis",{"cost_of_equity":0})
        self.assertRaises(ValueError,self.model,"bank",{"years":100})


class Native(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.run_dir=self.root/"engine/memory_training/private/investment_agent_runs"/("winter-"+"c"*64)
        (self.run_dir/"evidence").mkdir(parents=True)
        self.clock=self.enterContext(patch.object(book,"_now",return_value=datetime(2025,2,16,tzinfo=timezone.utc)))
        self.stamp="2025-02-15T23:59:55Z"
        self.docs={}
        self.ledger={}
        self.add("E1","get_company_info",dict(symbol="AAA",currency="USD",financialCurrency="USD",
                                               quoteType="EQUITY",industry="Semiconductors"))
        self.add("E2","get_financials",dict(symbol="AAA",statement="income",freq="annual",
                    rows=[dict(item=k,**{"2024-12-31":n,"2023-12-31":p}) for k,n,p in (
                        ("Total Revenue",100.,80.),("Gross Profit",50.,36.),("Diluted EPS",2.,1.),
                        ("Diluted Average Shares",10.,10.))]))
        self.base=dict(symbol="AAA",currency="USD",profile="E1",income="E2",period="2024-12-31")
        self.raw=dict(status="completed",completed_at=self.stamp,as_of=self.stamp,
                      knowledge_receipts=[],sources=[],answer=None)

    def add(self,eid,tool,data,**meta):
        self.docs[eid]=dict(id=eid,tool=tool,arguments={k:v for k,v in data.items() if k in ("symbol","freq","statement")},
                            available_at=self.stamp,sha256=finance._digest(data),data=data,**meta)

    def write(self):
        for key,doc in self.docs.items():
            (self.run_dir/"evidence"/(key+".json")).write_text(json.dumps(doc),encoding="utf8")
        self.raw["sources"]=[{k:v for k,v in doc.items() if k!="data"} for doc in self.docs.values()]
        self.raw["finance_records"]=list(self.ledger.values())
        (self.run_dir/"result.json").write_text(json.dumps(self.raw),encoding="utf8")

    def calculate(self,kind="forecast",actor="A1",extra=None):
        spec=self.base|(extra or dict(predictions=dict(eps=2.8,revenue=117.,gross_margin_pct=52.)))
        args=dict(kind=kind,spec_json=json.dumps(spec))
        result=finance.run(args,self.docs,self.stamp,actor,self.ledger,subject="AAA")
        self.assertIn("calculation_id",result,result)
        return result["calculation_id"]

    def register(self):
        self.write()
        return auto.register_completed(self.root,self.run_dir)

    def test_actual_native_completion_callback_separates_and_locks(self):
        self.calculate()
        self.calculate("sector",extra=dict(drivers=MODELS["semis"][2],sector="semis",projection=policy("semis")))
        self.write()
        messages=[]
        with patch.object(native_research,"RUNS",self.run_dir.parent):
            for _ in range(2):
                native_research._register_reviews(self.run_dir,messages.append,lambda zh,en:zh)
        report=book.report(self.root)
        self.assertEqual(len(report["records"]),9,messages)
        self.assertEqual(len(report["reviews"]),1)
        self.assertEqual(report["reviews"][0]["origins"],dict(mechanical=3,scenario=3,explicit=3))
        self.assertTrue(all(r["period_end"]=="2025-12-31" and r["status"]=="pending" for r in report["records"]))
        self.assertEqual(next(r["prediction"] for r in report["records"] if r["metric"]=="eps" and r["origin"]=="mechanical"),2.5)
        with self.assertRaises(ValueError):
            book.resolve(self.root,forecast_id=report["records"][0]["id"],actual=42,
                         published_at=self.stamp,evidence="release")
        self.assertIn("明確申報",section(list(self.ledger.values()),lambda zh,en:zh))
        self.assertIn("每年 EPS",section(list(self.ledger.values()),lambda zh,en:zh))

    def test_analyst_review_link(self):
        cid=self.calculate(actor="damodaran")
        self.raw["company_reviews"]=[dict(status="reviewed",analyst="damodaran",scope="company",subject="AAA",
                 ticker="AAA",signal="neutral",evidence_ids=["E1","E2"],calculation_ids=[cid],review_id="R1")]
        self.assertEqual(self.register()["origins"]["explicit"],3)
        self.assertEqual({r["analyst"] for r in book.report(self.root)["records"]},{"Winter","damodaran"})

    def test_long_live_work_is_distinct_from_fixed_replay(self):
        self.calculate()
        self.raw["research_clock"]=dict(mode="as_of",started_at="2025-02-15T23:36:00Z",timeout_seconds=1800)
        self.assertEqual(self.register()["reasons"],{"expired":1})
        self.raw["research_clock"]["mode"]="live"
        self.assertEqual(self.register()["origins"],{"mechanical":3,"explicit":3})
        for row in book.report(self.root)["records"]:
            self.assertEqual(row["research_started_at"],"2025-02-15T23:36:00Z")
            self.assertEqual(row["report_cutoff"],row["completed_at"])

    def test_live_report_outside_window(self):
        self.raw["research_clock"]=dict(mode="live",started_at="2025-02-15T23:25:00Z",timeout_seconds=1800)
        self.assertEqual(self.register()["reasons"],{"expired":1})
        self.raw["research_clock"]["started_at"]="2025-02-15T23:58:00Z"
        self.raw["as_of"]="2025-02-15T23:58:00Z"
        self.assertEqual(self.register()["reasons"],{"expired":1})

    def test_forecast_instructions_and_requested_horizon(self):
        self.assertIn("kind=forecast",finance.GUIDE)
        self.assertEqual(finance.requirements("請預測下一財年的營收及 EPS"),["forecast"])
        self.assertEqual(finance.requirements("Forecast next fiscal year revenue"),["forecast"])
        self.assertNotIn("forecast",finance.requirements("預測下季營收"))

    def test_missing_review_does_not_create_author_opinion(self):
        self.calculate(actor="damodaran")
        summary=self.register()
        self.assertEqual(summary["origins"],{"mechanical":3})
        self.assertEqual(summary["reasons"]["uncited"],1)

    def test_expired_future_or_incomplete(self):
        self.raw.update(status="incomplete")
        self.assertFalse(self.register()["locked"])
        self.raw.update(status="completed",completed_at="2025-01-01T00:00:00Z")
        self.assertFalse(self.register()["locked"])
        self.raw.update(completed_at=self.stamp)
        self.docs["E2"]["available_at"]="2026-01-01T00:00:00Z"
        self.assertFalse(self.register()["locked"])
        self.assertIn("unverified",book.report(self.root)["reviews"][-1]["reasons"])

    def test_modified_no_registration(self):
        self.calculate()
        self.docs["E2"]["data"]["rows"][0]["2024-12-31"]=90
        self.assertEqual(self.register()["locked"],0)

    def test_invalid_units_and_wrong_model_horizon(self):
        cid=self.calculate("sector",extra=dict(drivers=MODELS["semis"][2],sector="semis",projection=policy("semis")))
        self.assertFalse(finance.satisfies("sector","請建立五年行業模型",self.ledger[cid]))
        self.assertTrue(finance.satisfies("sector","請建立三年行業模型",self.ledger[cid]))
        self.docs["E2"]["data"]["rows"][1].update(unit="HKD")
        self.docs["E2"]["sha256"]=finance._digest(self.docs["E2"]["data"])
        self.assertFalse(self.register()["locked"])

    def test_no_financials(self):
        self.docs.pop("E2")
        self.assertIn("missing",self.register()["reasons"])

    def test_knowledge_revocation(self):
        self.raw["knowledge_receipts"]=[{"kind":"test"}]
        with patch("early_winter.investment_agent._receipts_valid",return_value=True):
            self.assertEqual(self.register()["locked"],3)
            self.assertEqual(len(book.report(self.root)["records"]),3)
        with patch("early_winter.investment_agent._receipts_valid",return_value=False):
            self.assertFalse(book.report(self.root)["records"])

    def test_sec_quarter_and_not_ytd(self):
        self.docs.clear()
        def q(year,value):
            return dict(start=f"{year}-10-01",end=f"{year}-12-31",value=value,
                        sources=[dict(accession="example",form="10-Q",accepted_at=f"{year+1}-01-31T00:00:00Z")])
        self.add("E1","research_filing_financials",dict(symbol="AAA",metric="revenue",unit="USD",
              report_end="2024-12-31",periods=dict(quarter=q(2024,100),prior_year_quarter=q(2023,60),
              fiscal_ytd=q(2024,100),prior_year_ytd=q(2023,60))),content_scope="official_filing_financials")
        self.assertEqual(self.register()["locked"],1)
        r=book.report(self.root)["records"][0]
        self.assertEqual((r["frequency"],r["prediction"]),("quarter",120))

    def test_offline_auto_page(self):
        from streamlit.testing.v1 import AppTest
        self.calculate()
        self.register()
        script=("import streamlit as st\nfrom pathlib import Path\nfrom winter_agents.evidence_analyst_ui import render\n"
                "render(st,Path("+repr(str(self.root))+"))")
        app=AppTest.from_string(script,default_timeout=40).run()
        app.segmented_control(key="ea-view").set_value("自動登記").run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertEqual(len(app.dataframe[1].value),6)
