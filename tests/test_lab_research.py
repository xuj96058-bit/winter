"""End-to-end research invariants using isolated synthetic market data."""
from datetime import date,timedelta
from contextlib import closing
import math
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch,Mock

from winter_agents import lab_worker,lab_formula,lab_research,lab_developer,lab_loop,lab_request,lab_data
from winter_agents.coordinator import Coordinator


def quotes(size=120):
    return {symbol:[dict(date=str(date(2024,1,1)+timedelta(days=i)),open=100+i/10,
                         high=106+i/10,low=94+i/10,close=100+i/10+4*math.sin((i+offset)/4),
                         volume=12345,eligible=True) for i in range(size)]
            for symbol,offset in (("SPY",0),("QQQ",11))}


def metadata():
    return dict(interval="1d",currency="USD",warnings=[],dataset_id="fixture-0123456")


class FactorTests(TestCase):
    def test_numerical(self):
        import pandas as pd
        data=quotes()["SPY"]
        p=pd.Series([r["close"] for r in data])
        for expression,reference in (("P_t/P_{t-4}-1",p.pct_change(4)),
                ("sma(close,5)",p.rolling(5).mean()),("ema(close,8)",p.ewm(span=8,adjust=False).mean()),
                ("std(close,9)",p.rolling(9).std(ddof=0)),("corr(close,lag(close,1),6)",p.rolling(6).corr(p.shift())),
                ("sqrt(abs(delta(close,2)))",p.diff(2).abs().pow(.5))):
            with self.subTest(expr=expression):
                result=lab_formula.calculate(lab_formula.compile_formula(expression),{"SPY":data})["SPY"]
                for a,b in zip(result,reference):
                    if math.isnan(b):
                        self.assertIsNone(a)
                    else:
                        self.assertAlmostEqual(a,b,places=6)

    def test_forbidden(self):
        for expression in ("close[-1]", "open('x')","close.__class__","y=lambda:0","lag(close,-1)","std(close,0)",
                           "lag(close,99999)","lambda:close","__import__('os')","1e309+open","(i for i in close)",
                           "close # will be ignored\nimport os","f'{close}'","1","close"+"+1"*100):
            with self.subTest(expr=expression), self.assertRaises(ValueError):
                lab_formula.compile_formula(expression)

    def test_worker_foreign_instruction_and_undefined_number(self):
        with self.assertRaises(ValueError):
            lab_worker.compute([["danger",[],0]],{"close":[1]})
        with self.assertRaises(ValueError):
            lab_formula.calculate(lab_formula.compile_formula("close/0"),quotes())

    def test_feedback_and_repair(self):
        note={"warnings":[]}
        cloud=Mock()
        cloud.receipt.return_value={"model":"mock"}
        with patch.object(lab_developer,"_generate",side_effect=["lag(close,-1)","close-close","roc(close,10)"]) as gen:
            q=lab_developer.propose("自主研究 SPY，研究想法「十天動量」",note,lambda *a:None,cloud)
        self.assertEqual(3,gen.call_count)
        self.assertEqual("roc(close,10)",lab_request.parse(q)[2]["formula"])
        self.assertTrue(note["generation"]["attempts"][-1]["probe"]["prefix_test"])

    def test_model_failure_never_executes_source(self):
        cloud=Mock()
        cloud.receipt.return_value={"model":"mock"}
        with patch.object(lab_developer,"_generate",return_value="open('foo')") as gen,self.assertRaises(ValueError):
            lab_developer.propose("研究想法「量價變化」",{},lambda *a:None,cloud)
        self.assertEqual(3,gen.call_count)

    def test_printed_factor_with_headings(self):
        doc=dict(formulas=[dict(lhs="score",normalized="roc(close,20)")],requires_review=False,
                 text="FACTOR NOTE | / | 01\n價格動能\nQQQ\n01 | / | FACTOR\nscore = roc(close,20)\n"
                      "Buy when score > 0\nExit when score < 0\n分數等於零時維持原狀")
        spec,_,rules=lab_request.parse("請根據這份 PDF 生成策略並回測",doc)
        self.assertEqual(spec["symbols"],["QQQ"])
        self.assertTrue(rules["strict_exit"])
        doc["text"]+="\n止蝕 5%"
        with self.assertRaises(ValueError):
            lab_request.parse("請根據這份 PDF 生成策略並回測",doc)


class ResearchTests(TestCase):
    query="自主研究 SPY QQQ，因子公式=roc(close,5)，最多 3 輪，每週"

    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.c=Coordinator(self.root,start_worker=False)
        self.addCleanup(self.c.close)
        self.cid=self.c.create_conversation()["id"]
        self.enterContext(patch("winter_agents.coordinator._environment_connection",side_effect=AssertionError("no paid connection")))

    def run_job(self,q,bars=None):
        with patch.object(lab_data,"load",return_value=(bars or quotes(),metadata())):
            job=self.c.submit(self.cid,q,options={"allow_paid":False,"autonomous_research":True},as_of="2025-01-01")
            self.assertTrue(self.c.run_once())
            end=self.c.get_job(job["id"])
        self.assertEqual(end["status"],"completed",end.get("error"))
        self.assertFalse(end["options"]["allow_paid"])
        return end["result"]

    def test_causal_selection_repeat_and_risk(self):
        observed=[]
        original=lab_formula.calculate
        def verify(compiled,bars,**kwargs):
            observed.append(len(bars["SPY"]))
            if len(bars["SPY"])==120:
                with closing(sqlite3.connect(self.root/"winter_lab.sqlite3")) as db:
                    self.assertEqual(1,db.execute("SELECT count(*) FROM locks").fetchone()[0])
            return original(compiled,bars,**kwargs)
        with patch.object(lab_formula,"calculate",side_effect=verify):
            report=self.run_job(self.query)
        self.assertEqual([96,96,96,120],observed)
        a=report["a3"]
        self.assertEqual(report["risk"]["checks"],[])
        self.assertFalse(a["execution_authorized"])
        self.assertEqual(24,len(a["nav"]))
        self.assertEqual("lab_report",a["type"])
        self.assertTrue(a["lab"]["lock"]["first_exposure"])
        altered=quotes()
        for row in altered["SPY"][96:]:
            row.update(close=130.,open=130.,high=140.)
        b=self.run_job(self.query,altered)["a3"]
        self.assertEqual(a["lab"]["trials"],b["lab"]["trials"])
        self.assertFalse(b["lab"]["lock"]["first_exposure"])
        self.assertNotEqual(a["metrics"]["ending_nav"],b["metrics"]["ending_nav"])
        a["lab"]["trials"][0]["score"]=999999
        self.assertIn("鎖定版本、候選表或測試期不符",lab_research.review(a)["checks"])
        self.assertGreater(len(a["lab"]["handoffs"]),8)

    def test_time_split_and_no_fresh_claim(self):
        q=self.query+"，驗證起 2024-02-20，測試起 2024-03-14"
        a=self.run_job(q)["a3"]
        self.assertEqual(a["start"],"2024-03-14")
        self.assertEqual(a["lab"]["periods"][1][0],"2024-02-20")

    def test_partials_no_execution(self):
        for q in ("自主研究 SPY QQQ，動能，最多 99 輪","回測 SPY，因子公式=lag(close,-5)",
                  "回測 期權 SPY 買入 CALL 1 張","回測 SPY，因子公式=close/0","自主研究 SPY QQQ，因子公式=close/0，最多 2 輪"):
            result=self.run_job(q)
            self.assertNotIn("risk",result)
            failed=result.get("a3",result["a1"])
            self.assertEqual(failed["type"],"historical_data_gap")
            self.assertFalse(failed["execution_authorized"])

    def test_trade_and_attachment_rejected(self):
        for q,opts in (("自主研究 SPY 並下單",{}),("研究實驗室",{"lab_files":["../a.csv"]})):
            with self.assertRaises(ValueError):
                self.c.submit(self.cid,q,options=opts)
        self.assertIsNone(lab_request.dispatch("只要草稿，因子公式=close","auto",{}))

    def test_download_scope(self):
        q="回測 QQQ，因子公式=roc(close,20)"
        self.assertFalse(lab_request.parse(q)[1]["allow_download"])
        self.assertFalse(lab_request.parse(q+"，不要補免費行情")[1]["allow_download"])
        self.assertTrue(lab_request.parse(q+"，補免費行情")[1]["allow_download"])
        self.assertEqual("5m",lab_request.parse(q+"，5m")[1]["interval"])

    def test_no_data_fail_open(self):
        with patch.object(lab_data,"load",side_effect=ValueError("資料缺口")):
            job=self.c.submit(self.cid,self.query)
            self.c.run_once()
            result=self.c.get_job(job["id"])["result"]
            self.assertEqual(result["a3"]["type"],"historical_data_gap")
            self.assertNotIn("risk",result)
