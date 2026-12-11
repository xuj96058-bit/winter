"""Causality, sizing and read-only evidence for the historical news workflow."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from winter_agents import news_signal_risk as module


class HistoricalNewsRiskTests(TestCase):
    cutoff = "2026-11-05T03:42:41Z"
    event = dict(symbol="COST", event_type="monthly_net_sales_yoy", direction="buy",
                 evidence_id="test-verified-issuer-release", observed_pct=12.6,
                 published_at="2026-11-04T21:15:00Z", available_at=cutoff)

    @classmethod
    def setUpClass(cls):
        cls.bars, cls.source = module.load_price_history("COST")

    def run_event(self, *, event=None, bars=None, as_of=None, **kwargs):
        return module.evaluate_event(
            self.event if event is None else event, as_of=self.cutoff if as_of is None else as_of,
            bars=self.bars if bars is None else bars, **kwargs)

    def test_real_archived_cost_bars_and_known_reference(self):
        self.assertTrue(self.source["historical_reconstruction"])
        self.assertEqual(self.source["sha256"], self.source["input_digests"]["1d"])
        self.assertEqual(self.source["end"], "2026-11-13")
        self.assertEqual(self.source["symbol"], "COST")
        risk = self.run_event()["risk"]
        self.assertEqual(risk["status"], "approved")
        self.assertEqual(risk["last_session"], "2026-11-04")
        self.assertEqual((risk["quantity"], risk["entry_price"]), (4, 1046.47))
        self.assertEqual((risk["stop_loss"], risk["take_profit"]), (1018.63, 1102.15))
        self.assertEqual(risk["estimated_cash_required"], 4190.07)
        self.assertEqual(risk["limit_reasons"], ["single_position"])

    def test_no_future_bar_needed_or_consulted(self):
        before = {d: row for d, row in self.bars.items() if d < "2026-11-05"}
        poisoned = dict(before, **{"2026-11-05": None, "2026-11-13": {"close": -100}})
        self.assertEqual(self.run_event(), self.run_event(bars=before))
        self.assertEqual(self.run_event(), self.run_event(bars=poisoned))
        self.assertEqual(module.reference_close("COST", poisoned, self.cutoff),
                         self.bars["2026-11-04"]["close"])
        with self.assertRaisesRegex(ValueError, "price_identity_mismatch"):
            module.reference_close("NVDA", before, self.cutoff)

    def test_evidence_must_be_observed_before_decision(self):
        for change, reason in [
            ({"available_at": "2026-11-05T04:00:00Z"}, "evidence_outside_cutoff"),
            ({"published_at": "2026-11-06T00:00:00Z"}, "evidence_outside_cutoff"),
            ({"published_at": "2026-10-01T00:00:00Z"}, "expired_evidence"),
            ({"available_at": "2026-11-05T03:00:00"}, "timezone_required"),
            ({"published_at": None}, "invalid_timestamp"),
            ({"direction": "sell"}, "signal_evidence_mismatch"),
            ({"evidence_id": " "}, "missing_evidence"),
        ]:
            with self.subTest(reason=reason):
                r = self.run_event(event=self.event | change)["risk"]
                self.assertEqual((r["quantity"], r["reason"]), (0, reason))

    def test_missing_or_stale_prices_block_approved_direction(self):
        for d in ("2026-11-04", "2026-10-27"):
            cut = dict(self.bars)
            del cut[d]
            result = self.run_event(bars=cut)
            self.assertEqual(result["strategy"]["action"], "buy")
            self.assertEqual(result["risk"]["reason"], "missing_session")
        date = "2026-12-05T10:00:00Z"
        future = self.event | dict(published_at=date, available_at=date)
        stale = self.run_event(event=future, as_of=date)["risk"]
        self.assertEqual(stale["reason"], "stale_price")
        tmp = dict(self.bars, **{"2026-11-04": self.bars["2026-11-04"] | {"symbol": "NVDA"}})
        self.assertEqual(self.run_event(bars=tmp)["risk"]["reason"], "price_identity_mismatch")

    def test_cash_exposure_and_existing_positions_limit_whole_shares(self):
        cases = [
            ({"cash": 1050, "other_exposure": 45000}, 1, "cash"),
            ({"cash": 50000, "other_exposure": 50000}, 0, "gross_exposure"),
            ({"cash": 100000, "held_shares": 3}, 1, "single_position"),
        ]
        for portfolio, expected, limit in cases:
            with self.subTest(limit=limit):
                # For an illiquid portfolio exercise the cash cap independently of gross.
                policy = {"gross_cap_fraction": 1} if limit == "cash" else {}
                r = self.run_event(portfolio=portfolio, policy=policy)["risk"]
                self.assertEqual(r["quantity"], expected)
                self.assertIn(limit, r["limit_reasons"])
                self.assertLessEqual(r["estimated_cash_required"], portfolio["cash"])
        r = self.run_event(policy={"risk_fraction": 0.0005})["risk"]
        self.assertEqual(r["quantity"], 1)
        self.assertIn("risk_budget", r["limit_reasons"])
        self.assertLessEqual(r["indicative_risk_usd"], r["risk_budget"])

    def test_official_rule_thresholds_and_disposal_never_short(self):
        sell = self.event | {"observed_pct": -10, "direction": "sell"}
        result = self.run_event(event=sell, portfolio={"cash": 0, "held_shares": 2})["risk"]
        self.assertEqual((result["reason"], result["quantity"]), ("reduce_existing_long", 2))
        self.assertIsNone(result["stop_loss"])
        self.assertIsNone(result["take_profit"])
        self.assertEqual(self.run_event(event=sell)["risk"]["reason"], "no_long_position")
        self.assertEqual(self.run_event(event=self.event | {"observed_pct": 9.9, "direction": "hold"})
                         ["risk"]["status"], "no_action")
        unresolved = self.event | dict(observed_pct=None, direction="hold", reason="no_qualified_event",
                                       symbol=None, event_type="unclassified")
        no_ticket = self.run_event(event=unresolved, bars={})["risk"]
        self.assertEqual((no_ticket["status"], no_ticket["reason"]), ("no_action", "no_qualified_event"))
        self.assertEqual(self.run_event(event=self.event | {"event_type": "quarterly_revenue_yoy"})
                         ["risk"]["reason"], "no_enabled_event_rule")
        for symbol in ("AAPL", "NVDA"):
            bars, _ = module.load_price_history(symbol)
            event = self.event | {"symbol": symbol, "event_type": "quarterly_revenue_yoy", "observed_pct": 10}
            self.assertEqual(self.run_event(event=event, bars=bars)["risk"]["status"], "approved")

    def test_archive_loaders_are_offline_and_identity_bound(self):
        with patch.object(module.pool, "_download", side_effect=AssertionError("network")):
            for symbol, asset in (("XLP", "etf"), ("QQQ", "etf"), ("COST", "stock")):
                bars, source = module.load_price_history(symbol)
                self.assertEqual((bars["2026-11-04"]["symbol"], source["asset_class"]), (symbol, asset))
            for symbol in ("../TSLA", "ZZZZZZ"):
                with self.assertRaises(ValueError):
                    module.load_price_history(symbol)

    def test_invalid_inputs_and_split_crossing_fail_closed(self):
        for kwargs in ({"as_of": "2026-11-05"}, {"portfolio": {"cash": -1}},
                       {"portfolio": {"cash": 0, "held_shares": True}},
                       {"policy": {"stock_cap_fraction": float("nan")}},
                       {"policy": {"gross_cap_fraction": 2}}):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.run_event(**kwargs)["risk"]["status"], "blocked")
        bad = deepcopy(self.bars)
        bad["2026-10-27"]["split_on_session"] = True
        self.assertEqual(self.run_event(bars=bad)["risk"]["reason"], "split_in_atr_window")

