"""Synthetic, isolated historical studies. No user authorizations or market requests."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from winter_agents import blend_backtest as b, custom_pool_data as data, factor_idea_drafts as drafts
from winter_agents import vibe_factors as factors
from tests.test_blend_backtest import daybars, D, P


class StockPoolEngineTests(TestCase):
    def fixture(self, symbols):
        import pandas as pd
        original, _, _, _ = daybars()
        prices = {symbol:original[ref] for symbol,ref in zip(symbols,b.SYMBOLS)}
        dates = [*pd.bdate_range(end=P,periods=21).strftime("%Y-%m-%d"),D]
        daily = {s:{d:dict(close=99+i*j,open=100,high=150,low=90,volume=1000)
                    for j,d in enumerate(dates)} for i,s in enumerate(symbols)}
        manifest = dict(id="a"*64, symbols=symbols,start=D,end=D,sessions=1,
                        session_last={D:"13:00"},warmup_sessions=21)
        meta = next(r for r in factors.catalog() if r["id"]=="qlib158_roc20")
        fs = [dict(id=meta["id"],source_sha256=meta["source_sha256"],
                   weight_pct=100,direction="weakest")]
        spec=dict(paper=False,live=False,currency="USD",capital=100000,costs=b.COSTS,top_k=1,
                  scoring="directional_cross_sectional_average_rank_then_weighted_sum",
                  allocation="equal_weight_long_only_fractional",ties="ascending_ticker",
                  mode="day_trade",signal="prior_session_close",frequency="daily",
                  entry="open_plus_5m",exit="close_minus_5m",sources=dict(market=manifest["id"]),
                  pool_kind="custom",universe=symbols,periods=[dict(start=D,end=D)],factors=fs)
        return spec,daily,prices,manifest

    def run_fixture(self, symbols):
        spec, daily, prices, manifest = self.fixture(symbols)
        self.enterContext(patch.object(drafts,"require_confirmed",
            return_value=dict(spec=spec,id="FD-developer")))
        self.enterContext(patch.object(drafts,"confirmation",return_value=dict(
            id="DC-developer", permission="historical_backtest_only")))
        self.enterContext(patch.object(data,"load_verified",return_value=(daily,prices,manifest)))
        self.enterContext(patch.object(b,"_db",return_value=
            Path(self.enterContext(TemporaryDirectory()))/"developer.db"))
        summary = b.run("FD-developer")
        with patch.object(b,"_scores",side_effect=AssertionError("replayed a cached study")):
            self.assertEqual(summary,b.run("FD-developer"))
        return b.load(summary['id'])

    def test_matched_controls_across_custom_pool_with_real_factor(self):
        result = self.run_fixture(["AAPL","MSFT","TSLA"])
        self.assertTrue(result['protocol']['selection_effect_possible'])
        period=result["periods"][0]
        self.assertEqual(period["rankings"][0]["selected"],["TSLA"])
        self.assertEqual(period["first_signal"],P)
        for case in period["scenarios"].values():
            books=case["books"]
            self.assertEqual(books["blend"],books["momentum"])
            self.assertEqual(books["equal"]["rebalances"][0]["selected"],["AAPL","MSFT","TSLA"])
            for book in books.values():
                self.assertEqual(set(row["time"] for row in book["fills"]),{"09:35","12:55"})
                self.assertEqual(book["nav"][0]["holdings"],{})
        self.assertNotIn("AAPL",b.SYMBOLS)

    def test_singleton_neutral_and_identical_books(self):
        result=self.run_fixture(["QQQ"])
        self.assertFalse(result["protocol"]["selection_effect_possible"])
        period=result["periods"][0]
        self.assertEqual(period["rankings"][0]["ranking"][0]["score"],.5)
        for case in period["scenarios"].values():
            books=case["books"]
            self.assertEqual(books["blend"],books["momentum"])
            self.assertEqual(books["blend"],books["equal"])

    def test_wrong_source_symbols_coverage_or_count_fail_closed(self):
        spec,daily,intra,man=self.fixture(["AAPL","AMD"])
        b._check_spec(spec)
        for diff in (dict(top_k=0),dict(top_k=3),dict(mode="rotation"),dict(universe=[]),
                     dict(universe=["AMD","AAPL"]),dict(universe=["AMD","AMD"])):
            with self.assertRaises(ValueError): b._check_spec(dict(spec,**diff))
        for diff in (dict(id="b"*64),dict(symbols=["AMD"]),dict(start=P)):
            with patch.object(data,"load_verified",return_value=(daily,intra,dict(man,**diff))):
                with self.assertRaisesRegex(ValueError,"pool differs"): b._inputs(spec)
        daily["AMD"].pop(P)
        with self.assertRaisesRegex(ValueError,"calendar"): b._pool_days(spec["universe"],daily,man)

    def test_valuation_gaps_require_disclosure_and_omit_same_marks_in_all_books(self):
        _,_,intra,man=self.fixture(["AMD","MSFT"])
        symbols=man["symbols"]
        intra["AMD"][D].pop("10:05")
        with self.assertRaisesRegex(ValueError,"Missing regular"): b._intraday_calendar(intra,man,[D],symbols)
        man.update(missing_intraday=[["AMD",D,"10:05"]],missing_count=1)
        b._intraday_calendar(intra,man,[D],symbols)
        rank=[dict(selected=["MSFT"],signal_date=P,trade_date=D)]
        for equal in (False,True):
            book=b._day_book(intra,man,[D],rank,"open_plus_5m","close_minus_5m",5,equal,symbols)
            # A 10:05 bar closes at 10:10. The shared mark is skipped even if
            # the selected basket does not contain the stock missing that bar.
            self.assertNotIn("10:10",{m["time"] for m in book["intraday_nav"]})
        intra["AMD"][D].pop("09:35")
        with self.assertRaisesRegex(ValueError,"Execution bar missing"):
            b._day_book(intra,man,[D],rank,"open_plus_5m","close_minus_5m",5,True,symbols)

    def test_ten_oclock_entry_ignores_an_earlier_gap_but_skips_untraded_marks(self):
        spec,_,intra,man=self.fixture(["AMD","MSFT"])
        b._check_spec(dict(spec,entry="open_plus_30m"))
        intra["AMD"][D].pop("09:35")
        intra["AMD"][D]["10:30"]["volume"]=0
        with self.assertRaisesRegex(ValueError,"Missing execution volume"):
            b._unpriced_intervals(intra,man,"open_plus_5m","close_minus_5m")
        omitted=b._unpriced_intervals(intra,man,"open_plus_30m","close_minus_5m")
        self.assertEqual(omitted,{(D,"10:30")})
        rank=[dict(selected=["MSFT"],signal_date=P,trade_date=D)]
        book=b._day_book(intra,man,[D],rank,"open_plus_30m","close_minus_5m",5,
                         symbols=man["symbols"],omit=omitted)
        self.assertEqual(book['fills'][0]['time'],"10:00")
        self.assertNotIn("10:35",{m["time"] for m in book["intraday_nav"]})

    def test_entire_150_symbol_pool_reaches_cross_sectional_formula(self):
        import pandas as pd
        import numpy as np
        dates=pd.bdate_range("2025-01-03",periods=252)
        c=pd.DataFrame(100-np.outer(np.arange(252)/252,np.linspace(1,30,150)),
                       columns=[f"s{i}" for i in range(150)],index=dates)
        x=factors.compute("academic_high52w",dict(close=c),signal_dates=dates[-1:])
        ratio=c.iloc[-1]/c.max()
        # Would differ if symbols were split into separate 32-stock calls.
        np.testing.assert_allclose(x.iloc[-1],(ratio-ratio.mean())/ratio.std(ddof=1),atol=1e-12)
        c["x"]=98.
        with self.assertRaisesRegex(ValueError,"panel size"):
            factors.compute("academic_high52w",dict(close=c),signal_dates=dates[-1:])
