from datetime import date, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch

from winter_agents import news_model_context as context, news_risk_manager as manager, news_signal_risk as risk


class ManagedSizingTests(TestCase):
    cutoff = "2026-11-05T03:42:41Z"
    event = dict(symbol="COST", event_type="monthly_net_sales_yoy", direction="buy", observed_pct=12.6,
                 sector_etf="XLP", evidence_id="verified", published_at="2026-11-04T21:15:00Z", available_at=cutoff)
    report = dict(actionability="candidate", evidence_grade="issuer_primary", thesis="Reported monthly net sales growth",
                  evidence=[dict(evidence_id="verified", publisher="Costco", excerpt="Verified monthly sales")],
                  related_etf="XLP", risks=["Single release"], invalidation="Revised sales figures")

    @classmethod
    def setUpClass(cls):
        # A pinned $1,000 close and $20 true range exercise the real ATR and
        # fee calculations without relying on a personal market-data archive.
        days = [date(2026, 11, 4) - timedelta(days=i) for i in range(22)]
        closes = {d.isoformat(): d.isoformat() + "T21:00:00Z" for d in days if d.weekday() < 5}
        cls.bars = risk.market.SessionPrices(
            {d: dict(low=990, high=1010, close=1000, symbol="COST") for d in closes},
            dict(start=min(closes), through=max(closes), closes=closes))

    def setUp(self):
        self.report_builder = self.enterContext(patch("winter_agents.investment_research.build_report",
                                                     return_value=self.report))
        self.provider = Mock(MODEL_NAME="test-provider", MODEL_SHA=None, last_receipt={"estimated_usd": .001})
        self.enterContext(context.using(self.provider))
        self.ready = self.provider.status
        self.ready.return_value = {"available": True}
        self.inference = self.provider._constrained

    def decide(self, allocation, stop="1.5", *, event=None, **kwargs):
        self.inference.return_value = {"capacity_pct": allocation, "stop_atr_multiple": stop, "main_reason": "limited_evidence"}
        return risk.evaluate_event(event or self.event, as_of=self.cutoff, bars=self.bars, manager=True,
                                   **kwargs)["risk"]

    def test_manager_decision_drives_both_sides_of_five_percent(self):
        smaller = self.decide("20")
        larger = self.decide("80")
        self.assertEqual((smaller["quantity"], larger["quantity"]), (3, 12))
        self.assertLess(smaller["manager"]["final_weight_pct"], 5)
        self.assertGreater(larger["manager"]["final_weight_pct"], 5)
        self.assertEqual(larger["manager"]["capacity_pct"], 80)
        self.assertIn("manager_target", larger["limit_reasons"])
        self.assertEqual(larger["manager"]["evidence_ids"], ["verified"])
        self.assertEqual(larger["manager"]["provider_receipt"], self.provider.last_receipt)
        self.assertNotIn("policy_atr_multiple", larger["manager"]["inputs"])

    def test_stop_choice_changes_loss_and_quantity_but_the_strategy_owns_profit_target(self):
        tight = self.decide("100", "1.0")
        wide = self.decide("100", "3.0")
        self.assertGreater(tight["stop_loss"], wide["stop_loss"])
        self.assertGreater(tight["quantity"], wide["quantity"])
        self.assertEqual(tight["take_profit"], wide["take_profit"])
        self.assertEqual(wide["manager"]["inputs"]["strategy_take_profit"], wide["take_profit"])
        self.assertEqual(wide["manager"]["stop_loss"], wide["stop_loss"])
        self.assertEqual(wide["manager"]["stop_applies_to"], "resulting_long")
        feasible = wide["manager"]["inputs"]["feasible_stops"]
        self.assertTrue(all(0 < r["capacity_shares"] and r["stop_price"] < wide["entry_price"] for r in feasible))
        self.assertLessEqual(wide["indicative_risk_usd"], wide["risk_budget"])

    def test_minimum_size_cannot_round_an_eligible_buy_into_abstention(self):
        one = self.decide("1")
        self.assertEqual((one["quantity"], one["status"]), (1, "approved"))
        self.assertIn("minimum_one_share", one["limit_reasons"])
        held = self.decide("1", portfolio={"cash": 96000, "held_shares": 4})
        self.assertEqual(held["quantity"], 1)
        self.assertGreater(held["manager"]["final_weight_pct"], held["manager"]["inputs"]["current_weight_pct"])

    def test_only_offer_stops_that_still_allow_at_least_one_share(self):
        near_limit = self.decide("1", "0.5", portfolio={"cash": 75000, "held_shares": 24})
        self.assertEqual(near_limit["quantity"], 1)
        self.assertNotIn("3.0", {r["atr_multiple"] for r in near_limit["manager"]["inputs"]["feasible_stops"]})

    def test_absolute_loss_exposure_and_explicit_mandate_bound_the_model(self):
        aggressive = self.decide("100")
        self.assertIn("risk_budget", aggressive["limit_reasons"])
        self.assertLessEqual(aggressive["indicative_risk_usd"], 500)
        clamped = self.decide("100", policy={"stock_cap_fraction": .035})
        self.assertLessEqual(clamped["manager"]["final_weight_pct"], 3.5)
        self.assertIn("single_position", clamped["limit_reasons"])
        full = self.decide("100", portfolio={"cash": 50000, "other_exposure": 50000})
        self.assertEqual((full["quantity"], full["reason"]), (0, "zero_risk_capacity"))

    def test_context_uses_actual_cash_reservations_and_linked_exposure(self):
        record = self.decide("8", portfolio={"cash": 82000, "other_exposure": 18000, "related_exposure": 13000})
        context = record["manager"]["inputs"]
        self.assertEqual((context["nav_usd"], context["related_exposure_pct"], context["gross_exposure_pct"]),
                         (100000, 13, 18))
        self.assertEqual(context["sector_etf"], "XLP")
        self.assertEqual(self.inference.call_args.args[0][0]["account_and_risk"], context)
        invalid = self.decide("8", portfolio={"cash": 90000, "other_exposure": 10, "related_exposure": 20})
        self.assertEqual(invalid["reason"], "invalid_portfolio")

    def test_managed_thematic_and_sector_proposals_share_equity_etf_limits(self):
        weekly = self.event | dict(event_type="weekly_sector_news", rule_id="weekly-fixture", reason="verified")
        with patch("winter_agents.news_sector_strategy.valid_event", return_value=True), patch.object(
            risk, "_close_window", return_value=("2026-11-04", Decimal("100"), Decimal("1"))
        ):
            for ticker in ("SMH", "IGV", "XLK"):
                proposal = weekly | {"symbol": ticker, "sector_etf": ticker}
                self.report_builder.return_value = self.report | {"related_etf": ticker, "evidence_grade": "corroborated_sector"}
                result = self.decide("100", event=proposal, policy={"etf_cap_fraction": .08, "stock_cap_fraction": .03})
                self.assertEqual((result["asset_class"], result["quantity"]), ("etf", 80))
                self.assertEqual(result["manager"]["inputs"]["exposure_group"], "XLK")
                self.assertIn("single_position", result["limit_reasons"])

    def test_sell_target_can_trim_or_close_but_never_goes_short(self):
        sell = self.event | {"direction": "sell", "observed_pct": -12.6}
        portfolio = {"cash": 80000, "held_shares": 20}
        trim = self.decide("55", event=sell, portfolio=portfolio)
        self.assertEqual(trim["quantity"], 11)
        self.assertLess(trim["stop_loss"], trim["entry_price"])
        self.assertIsNone(trim["take_profit"])
        self.assertEqual(self.decide("1", event=sell, portfolio=portfolio)["quantity"], 1)
        close = self.decide("100", event=sell, portfolio=portfolio)
        self.assertEqual(close["quantity"], 20)
        self.assertEqual(close["manager"]["final_weight_pct"], 0)
        self.assertIsNone(close["stop_loss"])
        self.assertEqual(close["manager"]["stop_applies_to"], "closed_position")

    def test_manager_has_no_abstention_or_signal_filter_and_technical_failure_is_pending(self):
        self.report_builder.return_value = {"actionability": "watch", "evidence": []}
        self.assertEqual(self.decide("1")["quantity"], 1)
        fields = self.inference.call_args.kwargs["field_choices"]
        self.assertEqual(set(fields), {"capacity_pct", "stop_atr_multiple", "main_reason"})
        self.assertFalse(set(fields["capacity_pct"]) & {"hold", "0", "sell", "buy"})
        for answer in ("hold", "0", "110"):
            result = self.decide(answer)
            self.assertEqual((result["quantity"], result["status"], result["reason"]), (0, "pending", "risk_manager_unavailable"))
        self.assertEqual(self.decide("50", "1e7")["status"], "pending")
        self.ready.return_value = {"available": False, "reason": "provider_unavailable"}
        self.inference.reset_mock()
        self.assertEqual(self.decide("12")["reason"], "risk_manager_unavailable")
        self.inference.assert_not_called()

    def test_fixed_sizing_reuses_existing_limits_and_stricter_overrides(self):
        with context.using(None):
            reference = risk.evaluate_event(self.event, as_of=self.cutoff, bars=self.bars)["risk"]
            fixed = self.decide("1", policy=risk.MANAGED_POLICY)
            for key in ("quantity", "stop_loss", "take_profit", "indicative_risk_usd", "estimated_cash_required"):
                self.assertEqual(fixed[key], reference[key])
            self.assertEqual(fixed["manager"]["model"], manager.model.MODEL_NAME)
            self.assertNotIn("provider_receipt", fixed["manager"])
            self.assertEqual(fixed["manager"]["cloud_usd"], 0)
            stricter = self.decide("1", policy={"stock_cap_fraction": .02, "atr_multiple": 2.0})
            self.assertEqual(stricter["quantity"], 2)
            self.assertEqual(stricter["stop_loss"], 960)
            sold = self.decide("1", event=self.event | dict(direction="sell", observed_pct=-12.6),
                               portfolio=dict(cash=70000, held_shares=10))
            self.assertEqual(sold["quantity"], 10)
            self.assertEqual(sold["manager"]["final_weight_pct"], 0)
            blocked = self.decide("1", portfolio=dict(cash=94000, held_shares=6))
            self.assertEqual((blocked["quantity"], blocked["reason"]), (0, "zero_risk_capacity"))
        self.inference.assert_not_called()

    def test_provider_failure_or_missing_receipt_cannot_trigger_fixed_sizing(self):
        self.provider.last_receipt = {}
        self.assertEqual(self.decide("50")["status"], "pending")
        self.inference.side_effect = RuntimeError("private diagnostic")
        answer = self.decide("50")
        self.assertEqual((answer["quantity"], answer["status"]), (0, "pending"))
        self.assertNotIn("private diagnostic", str(answer))

    def test_rules_cannot_pick_an_arbitrary_stop_or_use_invalid_capacity(self):
        fixed = dict(side="buy", policy_atr_multiple="1.5")
        with context.using(None):
            for bad in ([], [dict(atr_multiple="1.0", capacity_shares=3)],
                        [dict(atr_multiple="1.5", capacity_shares=0)], [dict(atr_multiple="1.5", capacity_shares=True)]):
                result = manager.review(self.report, dict(fixed, feasible_stops=bad))
                self.assertEqual(result["status"], "unavailable")
                self.assertNotIn("capacity_pct", result)
