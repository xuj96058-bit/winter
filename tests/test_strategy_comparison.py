from contextlib import closing
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import math

from winter_agents import strategy_comparison as m


def fixture():
    # Deliberately synthetic calendar and prices; no source or model access.
    first = date(2023, 1, 2)
    days = [(first+timedelta(days=i)).isoformat() for i in range(400) if (first+timedelta(days=i)).weekday()<5]
    bars = {s:{d:dict(date=d,open=100.,close=100.,volume=1000,dividend=0.) for d in days} for s in m.SYMBOLS}
    return days,bars,dict(label="unit fixture",sha256="a"*64,start=days[0],end=days[-1])


class StrategyComparisonTests(unittest.TestCase):
    def test_fail_closed_calendar_source_bad_bar(self):
        days, bars, source = fixture()
        self.assertEqual(m._calendar(bars,source),days)
        with self.assertRaises(ValueError):
            m._calendar(bars,dict(source,sha256="missing"))
        bars["XLY"][days[-2]]["dividend"]=float("nan")
        with self.assertRaises(ValueError):
            m._calendar(bars,source)
        del bars["XLY"][days[-2]]
        with self.assertRaisesRegex(ValueError,"calendar"):
            m._calendar(bars,source)

    def test_periods_fail_on_early_start_and_warmup(self):
        days,_,_=fixture()
        with self.assertRaisesRegex(ValueError,"warm-up"):
            m._window(days,days[6],days[-1])
        with self.assertRaisesRegex(ValueError,"outside"):
            m._window(days,days[-7],"2099-12-31")

    def test_first_scheduled_open_holiday_end_and_independent_windows(self):
        days,_,_=fixture()
        # Model the Monday US holiday on 2024-01-15, with Friday's signal filling Tuesday.
        days.remove("2024-01-15")
        weekly, trading=m._window(days,"2024-01-10","2024-01-21")
        self.assertEqual(weekly,[(days.index("2024-01-12"),"2024-01-12","2024-01-16")])
        self.assertEqual((trading[0],trading[-1],len(trading)),("2024-01-16","2024-01-19",4))

    def test_actual_factor_ids_directions_and_ties(self):
        import pandas as pd
        days,bars,_=fixture()
        points=days[-2:]
        def ranks(fid,panel,signal_dates):
            self.assertEqual(signal_dates,points)
            self.assertEqual(list(panel["close"].columns),list(m.SYMBOLS))
            self.assertEqual(len(panel["close"]),len(days))
            vals=[2.,1.,1.,0.,3.,4.,5.,6.,7.,8.,9.]
            return pd.DataFrame([vals,vals], index=pd.to_datetime(points),columns=m.SYMBOLS)
        with patch("winter_agents.vibe_factors.compute",side_effect=ranks) as compute:
            scores=m._score(bars,days,points)
        self.assertEqual([call.args[0] for call in compute.call_args_list],["academic_high52w","qlib158_roc20"])
        self.assertEqual([r["symbol"] for r in scores["momentum20"][points[0]][:3]],["XLF","XLC","XLE"])
        self.assertEqual([r["symbol"] for r in scores["high52w"][points[0]][:3]],["XLY","XLV","XLU"])

    def test_research_archive_readonly_and_digest(self):
        with TemporaryDirectory() as tmp,patch.object(m.a1,"PRIVATE",Path(tmp)):
            report=dict(schema_version=1,research_only=True,label="test",protocol={"policy_version":m.VERSION},
                        start="2024-01-16",end="2024-01-19",requested_start="2024-01-10",
                        requested_end="2024-01-21",sessions=4)
            self.assertEqual(m.history(),[])
            with self.assertRaises(ValueError):
                m.load("absent")
            self.assertEqual(list(Path(tmp).iterdir()),[])
            saved=m.store(report)
            self.assertEqual(m.store(saved),saved)
            self.assertEqual(len(m.history()),1)
            self.assertEqual(m.load(saved["id"]),saved)
            with self.assertRaises(ValueError):
                m.store(dict(saved,label="changed"))
            with closing(sqlite3.connect(m._db())) as conn,conn:
                conn.execute("UPDATE comparisons SET summary=?",(json.dumps(dict(m.history()[0],label="bad")),))
            with self.assertRaisesRegex(ValueError,"summary mismatch"):
                m.load(saved["id"])

    def test_qlib_replay_costs_dividends_and_first_allocation(self):
        from winter_agents import qlib_portfolio_data
        from winter_agents.qlib_worker_io import run_worker
        try:
            qlib_portfolio_data.worker_python()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        days,bars,_=fixture()
        weekly,trading=m._window(days,"2024-01-10","2024-01-26")
        for s in m.SYMBOLS:
            bars[s][trading[0]]["dividend"]=8. # cash-only at prior close; must earn zero
            bars[s][trading[1]]["dividend"]=1.
        ranks={key:[dict(signal_date=signal,trade_date=trade,selected=list(m.SYMBOLS[:3])) for _,signal,trade in weekly]
               for key in m.FACTORS}
        out=run_worker(Path(m.__file__).with_name("strategy_comparison_worker.py"),
                       dict(bars=bars, start=trading[0],end=trading[-1],decisions=ranks),isolated=True)
        for case,cost in (("base",.0005),("double",.001)):
            for name,book in out["scenarios"][case]["books"].items():
                k=11 if name=="equal_hold" else 3
                self.assertEqual(len(book["rebalances"]),1 if k==11 else len(weekly))
                self.assertEqual(len(book["fills"]),k)
                self.assertEqual([(x["date"],x["symbol"]) for x in book["dividends"]],
                                 [(trading[1],s) for s in m.SYMBOLS[:k]])
                marked=100000/(1+cost)**2
                self.assertTrue(math.isclose(book["nav"][0]["nav"],marked,rel_tol=1e-11))
                # Flat prices and one USD dividend for every prior-close share, held as cash receivable.
                self.assertTrue(math.isclose(book["metrics"]["ending_nav"],marked*1.01,rel_tol=1e-11))
                self.assertTrue(math.isclose(book["metrics"]["total_cost"],100000-marked,rel_tol=1e-9))
                self.assertTrue(math.isclose(book["nav"][-1]["dividend_receivable"],marked/100,rel_tol=1e-11))


if __name__ == "__main__":
    unittest.main()
