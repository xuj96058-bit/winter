"""Independent-market routing and calendar separation, no downloads."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from winter_agents import lab_cross as lab, lab_data_sources as src


def prices():
    lines = ["symbol,date,open,high,low,close,volume"]
    for symbol, days in (("QQQ",[16,17,21,22]),("0700.HK",[16,17,20,21,22])):
        for i, d in enumerate(days):
            price = 100+i
            lines.append(f"{symbol},2025-01-{d},{price},{price},{price},{price},10000")
    return "\n".join(lines)


TEXT = "跨市場比較 QQQ 0700.HK，因子公式=roc(close,1)，2025-01-16 至 2025-01-22，初始資金 10000"


class CrossAccountTests(unittest.TestCase):
    def setUp(self):
        cache = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(src,"cache",return_value=Path(cache)))
        self.enterContext(patch("requests.Session.get",side_effect=AssertionError("network disabled")))

    def test_requested_grammar(self):
        text = "跨市場比較 QQQ 0700.HK，因子公式=roc(close,20)，2025-02-03 至 2025-11-28，補免費行情"
        self.assertTrue(lab.requested(text))
        self.assertFalse(lab.requested("回測 配對交易 AAPL MSFT"))
        spec,request,rules = lab.parse(text)
        self.assertEqual(spec["kind"],"cross")
        self.assertEqual(spec["symbols"],["QQQ","0700.HK"])
        self.assertEqual(request["warmup"],20)
        self.assertTrue(request["allow_download"])
        self.assertEqual(rules["formula"],"roc(close,20)")
        self.assertEqual(request["interval"],"1d")

    def test_independent_markets_with_mixed_csv(self):
        audit = {}
        s,req,rules = lab.parse(TEXT+"，補免費行情")
        report = lab.run(s,req,rules,"2025-01-22",audit,{"csv_text":prices()})
        self.assertEqual(report["type"],"lab_cross")
        self.assertFalse(report["execution_authorized"])
        self.assertNotIn("nav",report)
        self.assertNotIn("metrics",report)
        us,hk = report["legs"]
        self.assertEqual(us["spec"]["currency"],"USD")
        self.assertEqual(hk["spec"]["currency"],"HKD")
        self.assertEqual(us["metrics"]["initial_cash"],10000)
        self.assertEqual(hk["metrics"]["initial_cash"],10000)
        self.assertEqual(len(us["nav"]),4)
        self.assertEqual(len(hk["nav"]),5)
        self.assertEqual(us["fills"][0]["signal_date"],"2025-01-17")
        self.assertEqual(hk["fills"][0]["signal_date"],"2025-01-17")
        self.assertEqual(us["fills"][0]["date"],"2025-01-21")
        self.assertEqual(hk["fills"][0]["date"],"2025-01-20")
        self.assertEqual(audit["dataset"]["legs"],[us["dataset"],hk["dataset"]])
        self.assertNotEqual(us["dataset"]["dataset_id"],hk["dataset"]["dataset_id"])
        self.assertIn("HKD",report["markdown"])
        self.assertIn("USD",report["markdown"])
        json.dumps(report,allow_nan=False)

    def test_isolation_and_signal_thresholds(self):
        args = lab.parse(TEXT+"，買入門檻 0.005，賣出門檻 0")
        base = lab.run(*args,"2025-01-22",{},files={"csv_text":prices()})
        modified = prices().replace("0700.HK,2025-01-22,104,104,104,104","0700.HK,2025-01-22,130,130,130,130")
        newer = lab.run(*args,"2025-01-22",{},files={"csv_text":modified})
        self.assertEqual(base["legs"][0]["metrics"],newer["legs"][0]["metrics"])
        self.assertNotEqual(base["legs"][1]["metrics"],newer["legs"][1]["metrics"])

    def test_department_handoff_and_independent_review(self):
        from winter_agents import lab_research

        job = dict(question=TEXT, options={}, as_of="2025-01-22", conversation_id="fixture")
        def progress(*args):
            pass
        with patch.object(lab_research, "_attachments", return_value={"csv_text": prices()}):
            plan = lab_research.run(job, None, None, progress, stage="a1")
            self.assertEqual(plan["type"], "lab_mandate")
            report = lab_research.run(job, None, None, progress, plan=plan)
        self.assertEqual(report["type"], "lab_cross")
        review = lab_research.review(report)
        self.assertEqual(review["checks"], [])
        self.assertEqual(len(review["legs"]), 2)
        self.assertFalse(review["execution_authorized"])

    def test_refuse_ambiguous_or_unavailable_inputs(self):
        for text in (TEXT.replace("0700.HK","MSFT"),TEXT.replace("QQQ","0388.HK"),
                     TEXT.replace("0700.HK","0700.HK NVDA"),TEXT+" 美元",TEXT+"，自主研究",
                     TEXT.replace("因子公式=roc(close,1)","固定權重")):
            with self.subTest(text=text),self.assertRaises(ValueError):
                lab.parse(text)
        for files in ({"membership_csv":""},{"contracts":b"x"},
                      {"csv_text":prices().replace("0700.HK","AAPL")}):
            with self.subTest(files=files),self.assertRaises(ValueError):
                lab.run(*lab.parse(TEXT),"2025-01-22",{},files)
        with self.assertRaises(ValueError):
            lab.run(*lab.parse(TEXT),"2025-01-21",{},{"csv_text":prices()})
