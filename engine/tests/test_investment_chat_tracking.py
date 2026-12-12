"""Native structured chat -> immutable enrollment -> genuine condition recheck.

Provider transports are fixtures; all ledger and condition-engine code is real.
"""
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]
from early_winter.workbench import chat, chat_news, investment_tracking as tracking
from early_winter.investment_data import eligible_instruments
from early_winter.sector_opportunities import OpportunityStore, _sources
from early_winter.sector_conditions import collect_due_reviews


class InvestmentChatTrackingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "ledger.db"
        self.t0 = datetime.now(timezone.utc) - timedelta(minutes=30)
        self.as_of = self.t0.isoformat()
        instrument = next(i for i in eligible_instruments(_now()) if i["symbol"] == "NVDA")
        # This fixture's public universe is known before its synthetic decision.
        # The real catalogue is dated today and must not be backdated in production.
        instrument.update(available_at=self.as_of, verified_at=self.as_of)
        self.instrument = instrument
        raw = {"id": "S1", "text": "Synthetic public source, price100, observation pending.", "title": "Public fixture",
            "published_at": self.as_of, "available_at": self.as_of, "url": "https://example.com/public",
            "kind": "news", "provenance_status": "primary", "entities": ["NVDA"],
            "provenance": {"provider": "yahoo", "acquisition": "live_news_broker", "fixture": True}}
        sources, _ = _sources([raw], self.as_of)
        self.condition = {"id": "fund_arrival", "role": "catalyst", "kind": "event", "metric": "fundamental_snapshot_available",
            "subject": "NVDA", "comparator": "eq", "threshold": None, "expected": "available", "unit": "status",
            "expires_at": (self.t0 + timedelta(days=30)).isoformat(), "max_age_days": 7,
            "description": "Reassess when real fundamental snapshot is available", "on_trigger": "reconsider"}
        self.case = {"case_id": None, "topic_key": "nvda-demand", "title": "NVDA investment view", "proxy": "NVDA",
            **{k: instrument[k] for k in ("asset_type", "sector", "scope", "theme")},
            "hypothesis": "Demand may support profitability; check new estimates", "investment_view": "bullish",
            "action": "wait", "action_reason": "Wait for connected observations", "comparison": "Prefer this stock conditionally",
            "thesis_status": "supported", "horizon_days": 90, "review_at": (self.t0 + timedelta(days=2)).isoformat(),
            "invalidation": "Deteriorating earnings", "source_ids": ["S1"], "conditions": [self.condition],
            "condition_logic": deepcopy(tracking.LOGIC), "unmonitorable_conditions": []}
        self.context = {"as_of": self.as_of, "instruments": [instrument], "sources": list(sources.values()),
            "observations": [], "metric_catalog": [{"metric": "fundamental_snapshot_available", "unit": "status", "kind": "event", "subjects": ["NVDA"]}], "previous_cases": []}
        self.response = {"text": "Conditional investment view", "tracking_payload": {"recommendations": [self.case], "context": self.context}}
        self.network = patch("socket.socket.connect", side_effect=AssertionError("No network in tracking tests"))
        self.network.start(); self.addCleanup(self.network.stop)

    def register(self, response=None, message_id=2):
        return tracking.register_chat_investment(self.path, response or self.response, chat_id="actual-chat", message_id=message_id)

    def test_native_responses_final_and_registration_exact_structured_conditions(self):
        native = {"status": "completed", "output": [{"type": "function_call", "id": "fc_1", "call_id": "call_1",
            "name": "submit_investment_response", "arguments": json.dumps({"text": "首選NVDA，等候真實資料。", "recommendations": [self.case]})}]}
        with patch.object(chat, "_post_json", return_value=native) as post, patch.object(tracking, "prepare_tracking_context", return_value=self.context):
            result = chat_news.complete_chat_with_news("openai", "gpt-6.1-sol", "fixture-only-key",
                [{"role": "user", "content": "推薦NVDA並追蹤條件"}], enabled=False,
                investment_tracking=True, include_fundamentals=False)
        self.assertTrue(post.call_args.args[0].endswith("/responses"))
        self.assertEqual(post.call_args.args[1]["tools"][0]["name"], "submit_investment_response")
        self.assertEqual(result["news_lookup_count"], 0)
        receipt = self.register(result)
        self.assertEqual(receipt["status"], "registered", receipt)
        self.assertEqual(receipt["cases"][0]["conditions"], [self.condition])
        again = self.register(result)
        self.assertTrue(again["reused"])
        with OpportunityStore(self.path) as store:
            record = store.get_case(receipt["cases"][0]["case_id"])
            self.assertEqual(len(store.history(record["case_id"])), 1)
            self.assertEqual(record["origin"]["message_id"], "2")
            with self.assertRaises(Exception):
                store.connection.execute("UPDATE sector_revisions SET version=99")

    def test_investment_gate_and_exact_symbols_do_not_route_generic_recommendations(self):
        for question in ("推薦一本書", "推薦一本投資書", "你怎麼看這段程式", "recommend a laptop", "翻譯 NVDA 投資建議"):
            self.assertFalse(tracking.investment_question(question), question)
        for question in ("半導體你怎麽看？", "你推薦哪些板塊？", "NVDA 值得買嗎", "AAPL 值得買嗎", "你推薦 $AAPL 嗎", "未來三個月 ^GSPC 和 CL=F 怎麼看"):
            self.assertTrue(tracking.investment_question(question), question)
        self.assertEqual(tracking.mentioned_symbols("NVDA versus NVDAA", [self.instrument]), ["NVDA"])
        with patch.object(tracking, "prepare_tracking_context", return_value=self.context) as prepare:
            chat_news.complete_chat_with_news("openai", "gpt-6.1-sol", "fixture-only-key",
                [{"role": "user", "content": "NVDA 值得買嗎"}], enabled=False,
                investment_tracking=True, include_fundamentals=False,
                finalizer=Mock(return_value={"text": "A fixture answer"}))
        self.assertIn("NVDA", prepare.call_args.kwargs["symbols"])

    def test_verified_dynamic_symbol_collects_data_and_retains_true_capture_time(self):
        from early_winter import investment_data, investment_fundamentals
        dynamic = {**self.instrument, "symbol": "AAPL", "name": "Public Apple fixture", "theme": "Apple stock"}
        captured = {}
        def acquire(*args, **kwargs):
            captured["at"] = _now()
            return {}, {}
        def packet(series, cutoff, catalog):
            self.assertGreaterEqual(tracking._time(cutoff), tracking._time(captured["at"]))
            return {"AAPL": {"id": "P-AAPL-fixture", "proxy": "AAPL", "as_of": captured["at"],
                "measured_at": self.as_of, "sector": dynamic["sector"], "instrument": dynamic,
                "price_context": {"close": 123.45, "quote_unit": "USD", "prior_calendar_day_price_returns_pct": {"30": None}},
                "provenance": {"provider": "Yahoo Finance fixture"}, "url": "https://finance.yahoo.com/quote/AAPL/"}}
        with patch.object(investment_fundamentals, "resolve_public_instruments", return_value={"instruments": [dynamic], "gaps": [], "effective_as_of": _now()}) as resolver, \
             patch.object(investment_data, "fetch_investment_prices", side_effect=acquire), \
             patch.object(investment_data, "instrument_price_context", side_effect=packet), \
             patch.object(investment_fundamentals, "fetch_fundamental_evidence", return_value={"sources": [], "observations": [], "effective_as_of": _now()}) as fundamentals:
            result = tracking.prepare_tracking_context({"instruments": [self.instrument]}, symbols=["AAPL"])
        resolver.assert_called_once()
        self.assertIn("AAPL", [r["symbol"] for r in result["instruments"]])
        self.assertIn("AAPL", [r["symbol"] for r in fundamentals.call_args.kwargs["catalog"]])
        price = next(o for o in result["observations"] if o["metric"] == "close")
        self.assertEqual(price["as_of"], self.as_of)
        self.assertEqual(price["available_at"], captured["at"])
        self.assertNotIn(None, [o["value"] for o in result["observations"]])
        self.assertEqual(tracking.requested_market_symbols("WHAT stock should I BUY? AAPL versus $MSFT"), ["MSFT", "AAPL"])
        self.assertEqual(tracking.requested_market_symbols("AI 股票估值用 PE EPS EV/EBITDA FCF ROE，AAPL 值得買嗎"), ["AAPL"])

    def test_historical_context_does_not_resolve_or_fetch_unknown_symbol(self):
        from early_winter import investment_data, investment_fundamentals
        with patch.object(investment_fundamentals, "resolve_public_instruments") as resolver, \
             patch.object(investment_data, "fetch_investment_prices") as prices, \
             patch.object(investment_fundamentals, "fetch_fundamental_evidence") as fundamentals:
            tracking.prepare_tracking_context({"instruments": [self.instrument]}, symbols=["AAPL"], as_of=self.as_of)
        resolver.assert_not_called(); prices.assert_not_called(); fundamentals.assert_not_called()

    def test_compact_context_keeps_all_observations_and_source_identity(self):
        context = deepcopy(self.context)
        context["sources"][0]["provenance"]["nested_acquisition"] = "x" * 70000
        context["observations"] = [{"metric": "close", "subject": "NVDA", "value": 123.45, "unit": "USD", "source_id": "S1"}]
        compact = tracking.model_tracking_context(context)
        self.assertLess(len(json.dumps(compact)), 65000)
        self.assertEqual(compact["observations"], context["observations"])
        self.assertEqual(compact["metric_catalog"], context["metric_catalog"])
        self.assertEqual(compact["sources"][0]["id"], "S1")
        self.assertEqual(compact["sources"][0]["published_at"], self.as_of)
        self.assertEqual(len(context["sources"][0]["provenance"]["nested_acquisition"]), 70000)

    def test_direct_public_reassessment_rejects_nonpublic_snapshot_before_model(self):
        response = deepcopy(self.response)
        response["tracking_payload"]["context"]["sources"][0]["provenance"] = {"kind": "private_book"}
        self.assertEqual(self.register(response)["status"], "not_registered")
        receipt = self.register()
        model = Mock()
        due = [{"case_id": receipt["cases"][0]["case_id"], "version": 1}]
        with OpportunityStore(self.path) as store:
            legacy_case = store.get_case(due[0]["case_id"])
            legacy_case["source_snapshots"]["S1"]["provenance"] = {"kind": "private_book"}
            with patch.object(store, "get_case", return_value=legacy_case):
                result = tracking.refresh_due_chat_recommendations(store, due, sources=[], observations=[],
                    as_of=self.as_of, model=model, metric_catalog=self.context["metric_catalog"], instrument_catalog=[self.instrument])
        self.assertEqual(result["status"], "blocked_nonpublic_source")
        model.assert_not_called()

    def test_real_new_observation_triggers_saved_reassessment_and_stale_repeat_is_inert(self):
        registered = self.register()
        identifier = registered["cases"][0]["case_id"]
        t1 = (self.t0 + timedelta(minutes=5)).isoformat()
        source = {**self.context["sources"][0], "id": "S2", "text": "Actual fixture snapshot now available", "published_at": t1, "available_at": t1}
        observation = {"metric": "fundamental_snapshot_available", "subject": "NVDA", "value": "available", "unit": "status", "source_id": "S2", "as_of": t1, "available_at": t1}
        with OpportunityStore(self.path) as store:
            due = collect_due_reviews(store, [observation], t1, source_ids={"S2"})
            self.assertTrue(due)
            revised = {**deepcopy(self.case), "case_id": identifier, "source_ids": ["S1", "S2"], "action_reason": "New observations received; reassessed, still conditional"}
            model = Mock(return_value={"text": "New public data changed the reason", "recommendations": [revised]})
            result = tracking.refresh_due_chat_recommendations(store, due, sources=[source], observations=[observation], as_of=t1,
                model=model, metric_catalog=self.context["metric_catalog"], instrument_catalog=[self.instrument])
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(store.get_case(identifier)["version"], 2)
            self.assertEqual(store.history(identifier)[0]["action_reason"], self.case["action_reason"])
            self.assertNotIn("source_snapshots", model.call_args.kwargs["payload"]["previous_cases"][0])
            second = tracking.refresh_due_chat_recommendations(store, due, sources=[source], observations=[observation], as_of=t1,
                model=model, metric_catalog=self.context["metric_catalog"], instrument_catalog=[self.instrument])
            self.assertEqual(second["model_calls"], 0)
            model.assert_called_once()

    def test_unknown_sources_expired_review_and_symbol_mapping_do_not_register(self):
        for field, value in (("source_ids", ["invented"]), ("review_at", self.as_of), ("asset_type", "future")):
            response = deepcopy(self.response); response["tracking_payload"]["recommendations"][0][field] = value
            receipt = self.register(response)
            self.assertEqual(receipt["status"], "not_registered", (field, receipt))
        with OpportunityStore(self.path) as store:
            self.assertEqual(store.latest(), [])

    def test_unsupported_catalyst_is_visible_without_blanket_entry_veto(self):
        response = deepcopy(self.response); candidate = response["tracking_payload"]["recommendations"][0]
        candidate["action"] = "enter_probe"
        candidate["conditions"][0]["metric"] = "unconnected_optional_metric"
        receipt = self.register(response)
        self.assertEqual(receipt["status"], "registered", receipt)
        self.assertEqual(receipt["cases"][0]["action"], "enter_probe")
        self.assertEqual(len(receipt["cases"][0]["unmonitorable_conditions"]), 1)
        self.assertEqual(receipt["cases"][0]["conditions"], [])

    def test_met_invalidation_blocks_positive_action_and_receipt_explains_change(self):
        response = deepcopy(self.response); candidate = response["tracking_payload"]["recommendations"][0]
        candidate["action"] = "enter"
        candidate["conditions"][0]["role"] = "invalidation"
        response["tracking_payload"]["context"]["observations"] = [{"metric": "fundamental_snapshot_available", "subject": "NVDA", "value": "available", "unit": "status", "source_id": "S1", "as_of": self.as_of, "available_at": self.as_of}]
        receipt = self.register(response)
        self.assertEqual(receipt["cases"][0]["action"], "wait", receipt)
        self.assertIn("invalidation_triggered", tracking.registration_text(receipt))

    def test_failed_reassessment_does_not_retry_on_new_poll_timestamp(self):
        receipt = self.register(); identifier = receipt["cases"][0]["case_id"]
        due = [{"case_id": identifier, "version": 1, "pending_check_ids": ["same-check"], "checked_at": self.as_of}]
        model = Mock(side_effect=RuntimeError("fixture failure"))
        kwargs = dict(sources=self.context["sources"], observations=[], as_of=self.as_of, model=model,
            metric_catalog=self.context["metric_catalog"], instrument_catalog=[self.instrument])
        first = tracking.refresh_due_chat_recommendations(self.path, due, **kwargs)
        self.assertEqual(first["status"], "failed")
        due[0]["checked_at"] = _now()
        second = tracking.refresh_due_chat_recommendations(self.path, due, **kwargs)
        self.assertEqual(second["model_calls"], 0)
        model.assert_called_once()

    def test_proven_budget_deferral_waits_for_new_scope_without_blocking_future_period(self):
        from early_winter.workbench.research_api import BudgetExceeded
        receipt = self.register(); identifier = receipt["cases"][0]["case_id"]
        due = [{"case_id": identifier, "version": 1, "pending_check_ids": ["actual-check"]}]
        deferred = BudgetExceeded("No request sent")
        deferred.request_submitted = False
        deferred.budget_scope = "day-one-budget"
        first_model = Mock(side_effect=deferred)
        first_model.budget = SimpleNamespace(path="day-one-budget")
        options = dict(sources=self.context["sources"], observations=[], as_of=self.as_of,
            metric_catalog=self.context["metric_catalog"], instrument_catalog=[self.instrument])
        first = tracking.refresh_due_chat_recommendations(self.path, due, model=first_model, **options)
        self.assertEqual(first["status"], "deferred_budget", first)
        self.assertEqual(first["model_calls"], 0)
        due[0]["pending_check_ids"].append("new-check-same-budget")
        second = tracking.refresh_due_chat_recommendations(self.path, due, model=first_model, **options)
        self.assertEqual(second["status"], "deferred_budget")
        first_model.assert_called_once()
        revised = {**deepcopy(self.case), "case_id": identifier, "action_reason": "New period review performed"}
        next_model = Mock(return_value={"text": "Reassessment completed", "recommendations": [revised]})
        next_model.budget = SimpleNamespace(path="day-two-budget")
        third = tracking.refresh_due_chat_recommendations(self.path, due, model=next_model, **options)
        self.assertEqual(third["status"], "completed", third)
        next_model.assert_called_once()
        with OpportunityStore(self.path) as store:
            self.assertEqual(store.get_case(identifier)["version"], 2)
            self.assertEqual(store.get_cycle(first["cycle_id"])["status"], "deferred_budget")

    def test_unproven_budget_error_remains_failed_across_periods(self):
        from early_winter.workbench.research_api import BudgetExceeded
        receipt = self.register(); identifier = receipt["cases"][0]["case_id"]
        due = [{"case_id": identifier, "version": 1, "pending_check_ids": ["same-check"]}]
        model = Mock(side_effect=BudgetExceeded("Outcome not proven to be pre-request"))
        options = dict(sources=self.context["sources"], observations=[], as_of=self.as_of,
            metric_catalog=self.context["metric_catalog"], instrument_catalog=[self.instrument])
        first = tracking.refresh_due_chat_recommendations(self.path, due, model=model,budget_scope="day-one", **options)
        self.assertEqual(first["status"], "failed")
        second = tracking.refresh_due_chat_recommendations(self.path, due, model=model,budget_scope="day-two", **options)
        self.assertEqual(second["status"], "blocked_previous_failure")
        model.assert_called_once()

    def test_native_budget_channel_defers_without_http_then_next_period_completes(self):
        from early_winter.workbench.research_api import Budget
        from early_winter.sector_service import SectorModel
        receipt = self.register(); identifier = receipt["cases"][0]["case_id"]
        due = [{"case_id": identifier, "version": 1, "pending_check_ids": ["actual-check"]}]
        revised = {**deepcopy(self.case), "case_id": identifier, "action_reason": "New budget period permitted the actual review"}
        native = {"status": "completed", "output": [{"type": "function_call", "name": "submit_sector_research",
            "arguments": json.dumps({"text": "Reassessed with same real observations", "recommendations": [revised]})}],
            "usage": {"input_tokens": 100, "output_tokens": 100}}
        transport = Mock(return_value=native)
        folder = Path(self.temp.name)
        records = folder / "native-receipts"
        first_budget = Budget(folder/"day-one.json", max_usd=0.000001, max_requests=2)
        first_model = SectorModel("fixture-only-key", first_budget, records, profile="investment_v2", transport=transport)
        options = dict(sources=self.context["sources"], observations=[], as_of=self.as_of,
            metric_catalog=self.context["metric_catalog"], instrument_catalog=[self.instrument])
        first = tracking.refresh_due_chat_recommendations(self.path, due, model=first_model, **options)
        self.assertEqual(first["status"], "deferred_budget", first)
        self.assertEqual(first_budget.summary()["requests"], 0)
        transport.assert_not_called()
        old_path = next(records.glob("*.json")); frozen_receipt = old_path.read_bytes()
        old = json.loads(frozen_receipt)
        self.assertEqual(old["status"], "not_submitted")
        self.assertFalse(old["request_submitted"])
        second_budget = Budget(folder/"day-two.json", max_usd=2, max_requests=2)
        second_model = SectorModel("fixture-only-key", second_budget, records, profile="investment_v2", transport=transport)
        second = tracking.refresh_due_chat_recommendations(self.path, due, model=second_model, **options)
        self.assertEqual(second["status"], "completed", second)
        self.assertEqual(second_budget.summary()["requests"], 1)
        transport.assert_called_once()
        self.assertEqual(old_path.read_bytes(), frozen_receipt)
        self.assertEqual(len(list(records.glob("*.json"))), 2)
        repeated = tracking.refresh_due_chat_recommendations(self.path, due, model=second_model, **options)
        self.assertEqual(repeated["model_calls"], 0)
        transport.assert_called_once()

    def test_safe_schema_error_diagnostics_do_not_change_user_error_or_expose_key(self):
        error_body = {"error": {"code": "invalid_json_schema", "param": "tools[0].parameters",
            "message": "Invalid schema: fixture-secret-key is invalid"}}
        error = HTTPError("https://api.openai.com/v1/responses", 400, "Bad", {}, io.BytesIO(json.dumps(error_body).encode()))
        with patch.object(chat, "build_opener") as opener:
            opener.return_value.open.side_effect = error
            with self.assertRaises(chat.ChatError) as raised:
                chat._post_json("https://api.openai.com/v1/responses", {"model": "gpt-test", "max_output_tokens": 100},
                                {"Authorization": "Bearer fixture-secret-key"})
        self.assertEqual(raised.exception.http_status, 400)
        self.assertEqual(raised.exception.provider_error_code, "invalid_json_schema")
        self.assertNotIn("fixture-secret-key", str(raised.exception))
        self.assertNotIn("fixture-secret-key", raised.exception.schema_error_detail)

    def test_scoped_chat_review_preserves_raw_answer_and_excludes_other_case(self):
        first=self.register(); identifier=first['cases'][0]['case_id']
        another=deepcopy(self.response)
        another['tracking_payload']['recommendations'][0].update(topic_key='unrelated-private-case',title='Unrelated private case title')
        other=self.register(another,message_id=3)['cases'][0]
        due=[{'case_id':identifier,'version':1,'pending_check_ids':['explicit-scope-review']}]
        revised={**deepcopy(self.case),'case_id':identifier,'action_reason':'This case remains conditional.'}
        raw_text='This exact model answer is preserved separately from the scope notice.'
        model=Mock(return_value={'text':raw_text,'recommendations':[revised]})
        with OpportunityStore(self.path) as store:
            original=deepcopy(store.get_case(identifier,1))
            result=tracking.refresh_due_chat_recommendations(store,due,sources=self.context['sources'],
                observations=[],as_of=self.as_of,model=model,metric_catalog=self.context['metric_catalog'],
                instrument_catalog=[self.instrument])
            self.assertEqual(result['status'],'completed',result)
            payload=model.call_args.kwargs['payload']
            self.assertTrue(payload['tracking_only'])
            self.assertEqual(payload['evaluation_scope']['case_ids'],[identifier])
            self.assertEqual(payload['evaluation_scope']['symbols'],['NVDA'])
            self.assertTrue(payload['evaluation_scope']['other_cases_not_reassessed'])
            self.assertFalse(payload['evaluation_scope']['omitted_data_implies_system_absence'])
            self.assertNotIn(other['case_id'],json.dumps(payload))
            self.assertNotIn('Unrelated private',json.dumps(payload))
            self.assertIn('not evidence that the system lacks it',payload['instructions'])
            self.assertEqual(result['summary'],raw_text)
            self.assertEqual(result['evaluation_scope'],payload['evaluation_scope'])
            self.assertIn('其他案例本輪未重評',result['scope_notice'])
            current=store.get_case(identifier)
            self.assertEqual(current['scope_notice'],result['scope_notice'])
            self.assertEqual(current['conditions'],self.case['conditions'])
            self.assertEqual(store.get_case(identifier,1),original)
            self.assertEqual(store.get_case(other['case_id'])['version'],1)


def _now():
    return datetime.now(timezone.utc).isoformat()


if __name__ == "__main__":
    unittest.main()
