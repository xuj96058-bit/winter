import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import chat_ui
from winter_agents.qlib_scenario_ui import API


class ArchivedScenarioUiTests(unittest.TestCase):
    def test_chat_comparison_round_trip_keeps_the_exact_archived_rule(self):
        from winter_agents.qlib_ranking import book_keys
        saved_id = "QC-" + "a" * 64
        rule = {"rebalance": "monthly", "lookback_sessions": 35, "top_k": 5, "rank_direction": "weakest"}
        book = {"metrics": {"return_pct": 1, "ending_nav": 101000, "max_drawdown_pct": 2,
                            "total_cost": 100, "trade_count": 3},
                "nav": [{"date": "2026-02-27", "nav": 101000}]}
        row = {"name": "月度規則", "start_date": "2026-02-01", "end_date": "2026-02-27",
               "start": "2026-02-02", "end": "2026-02-27", "commission_bps": 3, "slippage_bps": 7,
               "sessions": 19, "decisions": 1, "spread_vs_hold_pp": 0, "strategy": rule,
               "strategies": dict.fromkeys(book_keys(rule), book)}
        record = {"id": saved_id, "scenarios": [row]}
        meta = {"history_start": "2025-10-01", "first_trade_date": "2025-11-03", "last_date": "2026-02-27",
                "split_second_start": None, "rebalance_dates": ["2026-02-02"]}
        index = [{"id": key, "created_at": "2026-03-01T00:00:00Z", "scenario_names": [key]}
                 for key in ("newer-result", saved_id)]
        sent = []

        def api(path, payload=None):
            if payload is None:
                return {API: index, API + "/metadata": meta, API + "/" + saved_id: record}[path]
            sent.append((path, payload))
            if path == "/api/v1/conversations":
                return {"id": "chat-test"}
            if path == "/api/v1/jobs":
                return {"id": "job-test"}
            raise AssertionError(path)

        with patch.object(chat_ui, "_api", side_effect=api):
            app = AppTest.from_string("from winter_agents.qlib_scenario_ui import show_scenarios\nshow_scenarios()")
            app.query_params.update(view="qlib-scenarios", comparison=saved_id)
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual(app.number_input(key="qlib_cmp_1_slippage_bps").value, 7)
            rules = [d.value.iloc[0]["排名規則"] for d in app.dataframe if "排名規則" in d.value.columns]
            self.assertEqual(len(rules), 2)
            for label in rules:
                self.assertIn("每月", label)
                self.assertIn("35", label)
                self.assertIn("最弱 5", label)
            app.button(key="discuss-qlib-comparison").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.query_params["conversation"], "chat-test")
            self.assertNotIn("view", app.query_params)
            self.assertIn(saved_id, sent[-1][1]["question"])
            self.assertFalse(sent[-1][1]["options"]["allow_paid"])

    def test_chat_links_to_both_archived_strategy_records(self):
        ids = ["QC-" + digit * 64 for digit in "ab"]
        artifact = {"type": "qlib_comparison_pair", "comparison_ids": ids, "markdown": "比較結果"}
        message = {"id": 5, "role": "assistant", "artifact": artifact, "content": "比較結果"}
        responses = {"/api/v1/conversations/test/jobs": [], "/api/v1/conversations/test/messages": [message]}
        with patch.object(chat_ui, "_api", side_effect=responses.__getitem__):
            app = AppTest.from_string("from winter_agents.chat_ui import _messages\n_messages('test')").run()
            self.assertFalse(app.exception)
            links = [b.proto.url for b in app.get("link_button")]
            self.assertEqual(links, [f"{chat_ui.BASE}/?view=qlib-scenarios&comparison={i}" for i in ids])

    def test_archived_window_survives_new_coverage_and_same_stamp_history(self):
        metadata = {"first_trade_date": "2026-01-12", "last_date": "2026-02-27",
                    "split_second_start": None, "split_first_end": None, "rebalance_dates": ["2026-01-12"]}
        book = {"metrics": {"return_pct": 1, "ending_nav": 101000, "max_drawdown_pct": 2,
                            "total_cost": 100, "trade_count": 3},
                "nav": [{"date": "2025-12-31", "nav": 101000}]}
        scenario = {"name": "Earlier archive", "start_date": "2025-12-01", "end_date": "2025-12-31",
                    "start": "2025-12-01", "end": "2025-12-31", "commission_bps": 5, "slippage_bps": 5,
                    "sessions": 21, "decisions": 4, "spread_vs_hold_pp": 0,
                    "strategies": dict.fromkeys(("ranked_top3", "equal_hold", "equal_weekly"), book)}
        saved = [{"id": key, "created_at": "2026-02-28T12:00:00+00:00", "scenario_names": ["Earlier archive"]}
                 for key in ("old-1", "old-2")]
        responses = {API: saved, API + "/metadata": metadata, API + "/old-1": {"scenarios": [scenario]}}
        with patch.object(chat_ui, "_api", side_effect=responses.__getitem__):
            app = AppTest.from_string("from winter_agents.qlib_scenario_ui import show_scenarios\nshow_scenarios()").run()
            self.assertFalse(app.exception)
            self.assertTrue(app.button(key="qlib_cmp_run").disabled)
            self.assertTrue(app.warning)
            self.assertEqual(len(set(app.selectbox(key="qlib_cmp_history").options)), 2)
            self.assertEqual(app.date_input(key="qlib_cmp_1_start_date").value.isoformat(), "2025-12-01")
            self.assertTrue(any(h.value == "扣成本回報比較" for h in app.subheader))
