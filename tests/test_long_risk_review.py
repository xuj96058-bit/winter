"""Research-only re-review, archive and forward-veto semantics. No desk is opened."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch

from winter_agents import long_risk_review as risk


def candidate(k="high52w"):
    return dict(risk._rule(k),id="PS-"+"0"*64,report_id="VF-"+"1"*64,
        rule={"lookback_sessions":20,"top_k":3,"rank_direction":"strongest","rebalance":"weekly"},
        mode="local_paper_only",version="vibe_paper_rule_v1",commission_bps=5,slippage_bps=5)


class LongHistoryReviewTests(unittest.TestCase):
    def setUp(self):
        folder=self.enterContext(TemporaryDirectory())
        self.db=Path(folder)/"new_risk.sqlite3"
        self.enterContext(patch.object(risk,"_db",return_value=self.db))

    def test_no_report_does_not_create_a_file_and_never_grants_authorization(self):
        self.assertEqual(risk.history(),[])
        with patch.object(risk.sc,"history",return_value=[{"id":"SC-new"}]):
            self.assertIn("required",risk.forward_block_reason(candidate()))
            self.assertEqual(risk.forward_block_reason(dict(candidate(),factor_id="different")),"")
            self.assertEqual(risk.forward_block_reason(dict(candidate(),rebalance="monthly")),"")
        with patch.object(risk.sc,"history",return_value=[]):
            self.assertEqual(risk.forward_block_reason(candidate()),"")
        self.assertFalse(self.db.exists())

    def test_initial_peak_and_trough_rederived(self):
        dd,day,trough,at_initial=risk._peak([
            {"date":"2020-01-06","nav":95.,"drawdown_pct":5.},
            {"date":"2020-01-07","nav":89.,"drawdown_pct":11.},
            {"date":"2020-01-08","nav":117.,"drawdown_pct":0.}],100.)
        self.assertAlmostEqual(dd,11)
        self.assertEqual((day,trough,at_initial),("2020-01-06","2020-01-07",True))
        with self.assertRaises(ValueError):
            risk._peak([{"date":"2020-01-06","nav":89.,"drawdown_pct":0.}],100.)

    def _installed(self):
        # Reuse the six independent comparisons from the verified sector
        # replay when this suite runs in the isolated market-data profile.
        import os
        if (os.environ.get("WINTER_ISOLATED_TEST") == "1" and os.environ.get("WINTER_TEST_MARKET_DATA") == "1"
                and os.environ.get("WINTER_QLIB_PYTHON") and os.environ.get("WINTER_VIBE_PYTHON")):
            from tests.market_fixtures import factor_archive
            self.enterContext(factor_archive())
            data = risk.sc.history()
            self.assertEqual(len(data), 6)
            return data
        data=risk.sc.history()
        if not data:
            self.skipTest("Requires the installed six historical comparisons")
        return data

    def test_short_only_or_missing_cost_never_writes_result(self):
        data=self._installed()
        sid=data[-1]["id"]
        with patch.object(risk.sc,"history",return_value=[data[-1]]),self.assertRaises(ValueError):
            risk.review(sid,"high52w")
        r=risk.sc.load(sid)
        r["scenarios"].pop("double")
        bars,_=risk.archive.load_verified()
        with self.assertRaises(ValueError):
            risk._rows(r,"high52w",risk._rule("high52w"),bars,sorted(bars[risk.sc.SYMBOLS[0]]),
                       risk._independent_scores(bars,"high52w"))
        self.assertFalse(self.db.exists())

    def test_input_identity_rank_and_ledger_errors_fail_closed(self):
        data=self._installed()
        r=risk.sc.load(data[-1]["id"])
        with self.assertRaises(ValueError):
            risk._validate_protocol(dict(r["protocol"],initial_cash=110000.))
        with self.assertRaises(ValueError):
            risk._rule("equal_hold")
        bars,_=risk.archive.load_verified()
        days=sorted(bars[risk.sc.SYMBOLS[0]])
        args=("momentum20",risk._rule("momentum20"),bars,days,risk._independent_scores(bars,"momentum20"))
        old=r["rankings"]["momentum20"][0]["selected"]
        r["rankings"]["momentum20"][0]["selected"]=old[::-1]
        with self.assertRaises(ValueError):
            risk._rows(r,*args)
        r["rankings"]["momentum20"][0]["selected"]=old
        r["scenarios"]["double"]["books"]["momentum20"]["nav"][1]["nav"]+=1000
        with self.assertRaises(ValueError):
            risk._rows(r,*args)
        self.assertFalse(self.db.exists())

    def test_both_real_candidates_complete_and_original_rules_are_bound(self):
        data=self._installed()
        real=risk.vibe_reports.history()
        if not any(x["factor_id"]=="academic_high52w" for x in real):
            self.skipTest("No historical Vibe reports installed")
        for k,dd,old_dd,old_days in (("high52w",35.13105,3.81057,20),("momentum20",36.57947,7.08930,213)):
            a=risk.review(data[-1]["id"],k)
            self.assertEqual(a["id"],risk.review(data[0]["id"],k)["id"])
            self.assertEqual(a["status"],"exceeded")
            self.assertFalse(a["trading_authorization"])
            self.assertEqual(a["full_base_drawdown_pct"],a["rows"][0]["drawdown_pct"])
            self.assertAlmostEqual(a["full_base_drawdown_pct"],dd,places=4)
            self.assertEqual(len(a["rows"]),12)
            self.assertEqual({r["case"] for r in a["rows"]},{"base","double"})
            self.assertEqual(a["rows"][0]["trough_date"],"2020-03-23")
            self.assertTrue(a["rows"][0]["exceeds"])
            self.assertFalse(a["rows"][-1]["exceeds"])
            original=next(x for x in a["legacy"] if x["sessions"]==old_days)
            self.assertAlmostEqual(original["drawdown_pct"],old_dd,places=4)
            self.assertEqual(risk.load(a["id"]),a)
            c=risk.old_risk.candidate(original["report_id"])
            self.assertIn(a["id"],risk.forward_block_reason(c))
            self.assertIn(a["id"],risk.forward_block_reason(dict(c,id="new-date",report_id="new-window")))
            self.assertEqual(risk.forward_block_reason(dict(c,factor_sha256="different",id="new",report_id="new")),"")
        self.assertEqual(len(risk.history()),2)
        with closing(sqlite3.connect(self.db)) as con,con:
            con.execute("UPDATE reviews SET created='tampered' WHERE id=?",(a["id"],))
        with self.assertRaises(ValueError):
            risk.forward_block_reason(candidate())
        with self.assertRaises(ValueError):
            risk.history()
        self.assertEqual(risk.forward_block_reason(dict(candidate(),factor_id="unrelated")),"")


if __name__=="__main__":
    unittest.main()
