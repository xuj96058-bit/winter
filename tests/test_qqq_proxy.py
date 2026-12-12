import json
import math
import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory, gettempdir
from pathlib import Path
from winter_agents import qqq_proxy as P,qqq_study as S,blend_backtest as B, factor_idea_drafts as drafts
from tests.market_fixtures import qqq_archive


class TestProxy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(qqq_archive())
        cls.original=B.load(S.RESULT)
        cls.r=P.load_for(cls.original)

    def test_no_fallthrough_no_authorization(self):
        self.assertIsNone(P.load_for({"id":"BR-"+"0"*64}))
        with self.assertRaises(ValueError): P.load_for(dict(self.original,confirmation_id="different"))
        self.assertFalse(self.r["proxy_risk"]["trading_authorization"])
        self.assertFalse(self.r["trading_authorization"])
        self.assertNotEqual(self.r["proxy_risk"]["id"],self.original["id"])

    def test_tampered_file_rejected(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp)/(P.SHA+".json.gz")).write_bytes(b"changed")
            with patch.object(P,"ROOT",Path(tmp)),self.assertRaises(ValueError): P.load_for(self.original)

    def test_replay_fixtures_keep_independent_databases_and_restore_parent(self):
        outer = B._db()
        original_reader = drafts.load
        with qqq_archive() as nested:
            local = B._db()
            self.assertNotEqual(local, outer)
            self.assertTrue(local.resolve().is_relative_to(Path(gettempdir()).resolve()))
            self.assertEqual(local.name, "blend.sqlite3")
            self.assertEqual(nested["id"], S.RESULT)
            local.write_bytes(b"damaged test copy")
            draft = drafts.load(S.DRAFT)
            draft["spec"]["top_k"] = 99
            self.assertEqual(drafts.load(S.DRAFT)["spec"]["top_k"], 3)
        self.assertFalse(local.exists())
        self.assertIs(drafts.load, original_reader)
        self.assertEqual(B._db(), outer)
        self.assertEqual(B.load(S.RESULT), self.original)
        with qqq_archive() as fresh:
            self.assertEqual(fresh, self.original)

    def test_reconstruct_baskets_and_performance(self):
        r=self.r; v=100000.; peak=v; maxdd=0
        for x in r["days"]:
            self.assertLess(x["signal_date"],x["date"])
            for s in x["symbols"]:
                for key in ("signal_date","date"):
                    self.assertIn(s,r["roster_source"]["by_date"][x[key]])
                self.assertFalse(s=="WBD" and x["date"]>="2026-10-06")
            if x["status"]!="verified":
                self.assertIsNone(x["base"]); self.assertTrue(x["missing"] or x["missing_daily"]); continue
            v*=sum(f["exit"][0]/f["entry"][0] for f in x["fills"])/3*((1-.0005)/(1+.0005))**2
            peak=max(v,peak);maxdd=max(maxdd,1-v/peak)
        self.assertAlmostEqual(r["summary"]["base_pct"],v/1000-100)
        self.assertAlmostEqual(r["summary"]["eod_dd_pct"],100*maxdd)
        self.assertEqual(r["coverage"]["expected"],len(r["days"]))
        self.assertEqual(r["coverage"]["verified"],sum(x["base"] is not None for x in r["days"]))

    def test_chronological_selection(self):
        r=self.r; rows=r["earlier_days"];lab=r["earlier"]
        self.assertEqual([len(rows[:42]),len(rows[42:])],[42,41]);self.assertEqual(len(lab["folds"]),1)
        f=lab["folds"][0];limit=lab["final_lock"]["threshold"]
        self.assertLessEqual(f["train_end"],rows[41]["date"]);self.assertGreaterEqual(f["test_start"],rows[42]["date"])
        a=[x for x in rows[:42] if x["base"] is not None]
        grid=(0,.8,.85,.90)
        self.assertEqual(limit,max(grid,key=lambda t:math.prod(1+x["base"] for x in a if x["score"]>=t)))
        for x in lab["decisions"]:self.assertEqual(x["trade"],x["mean_score"]>=limit)
        self.assertFalse(lab["independent_oos"])

