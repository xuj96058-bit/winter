from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents import portfolio_draft, qlib_portfolio_data, qlib_ranking, qlib_scenarios
from winter_agents.coordinator import Coordinator


class ComparisonChatTests(unittest.TestCase):
    def setUp(self):
        from tests.strategy_prices import strategy_prices
        self.enterContext(strategy_prices())
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Coordinator(directory.name, start_worker=False)
        self.addCleanup(self.app.close)
        self.cid = self.app.create_conversation()["id"]

    def turn(self, text, cid=None, **kwargs):
        kwargs.setdefault("options", {"allow_paid": False})
        job = self.app.submit(cid or self.cid, text, **kwargs)
        self.assertTrue(self.app.run_once())
        done = self.app.get_job(job["id"])
        self.assertEqual(done["status"], "completed", done.get("error"))
        return done["result"][done["route"]]

    def test_edited_strategy_runs_shared_engine_once_and_read_back_is_durable(self):
        try:
            qlib_portfolio_data.worker_python()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        request = "用 Qlib 回測 11 隻板塊 ETF，每週選最強 3 隻，2026-03-01 到 2026-07-31，佣金 7 基點，滑價 2 基點"
        with patch.object(self.app.workflow, "compare_scenarios", wraps=self.app.workflow.compare_scenarios) as run:
            v1 = self.turn(request, as_of="2026-08-01")
            self.assertEqual(v1["status"], "ready", v1["message"])
            v2 = self.turn("改成每月選最弱 2 隻，按過去 10 個交易日升幅排名")
            self.assertEqual(v2["status"], "ready", v2["message"])
            self.assertEqual(v2["previous_draft_id"], v1["draft_job_id"])
            row, = v2["spec"]["scenarios"]
            self.assertEqual(row["strategy"], dict(top_k=2, lookback_sessions=10, rank_direction="weakest", rebalance="monthly"))
            self.assertEqual((row["start_date"], row["end_date"], row["commission_bps"], row["slippage_bps"]),
                             ("2026-03-01", "2026-07-31", 7, 2))
            self.assertEqual(self.app.workflow.list_scenario_comparisons(), [])
            with self.assertRaises(ValueError):
                self.app.submit(self.cid, "確認並回測", options={"confirm_draft_id": v1["draft_job_id"]})
            run.assert_not_called()
            self.assertIn("還沒有回測結果", self.turn("哪組比較好？"))
            view = self.turn("確認並回測")
            self.assertEqual(view["draft_job_id"], v2["draft_job_id"])
            run.assert_called_once_with([row], as_of="2026-08-01")
            saved = self.app.workflow.get_scenario_comparison(view["comparison_id"])
            self.assertEqual(saved["scenarios"][0]["strategy"], row["strategy"])
            self.assertEqual(set(saved["scenarios"][0]["strategies"]), set(qlib_ranking.book_keys(row["strategy"])))
            self.assertEqual(saved["as_of"], "2026-08-01")
            self.assertNotIn("nav", view)
            repeated = self.app.submit(self.cid, "確認並回測", options={"confirm_draft_id": v2["draft_job_id"]})
            self.assertEqual(repeated["result"]["a3"]["comparison_id"], saved["id"])
            followup = self.turn("哪組比較好？")
            self.assertEqual(followup["comparison_id"], saved["id"])
            self.assertIn("最弱 2", followup["markdown"])
            new_chat = self.app.create_conversation()["id"]
            read = self.turn("查看最新的 Qlib 比較結果", cid=new_chat)
            self.assertEqual(read["comparison_id"], saved["id"])
            self.assertEqual(len(self.app.workflow.list_scenario_comparisons()), 1)
            self.assertEqual(run.call_count, 1)

    def test_cross_chat_name_search_resolves_older_ui_record_and_handles_collisions(self):
        def save(label, gain):
            row = dict(name=label, start_date="2026-03-01", end_date="2026-07-31",
                       commission_bps=5, slippage_bps=5, start="2026-03-02", end="2026-07-31")
            row["strategies"] = {k: {"metrics": dict(return_pct=gain + i, max_drawdown_pct=-2, total_cost=10)}
                                 for i, k in enumerate(portfolio_draft.STRATEGIES)}
            with patch.object(qlib_scenarios, "run_scenarios", return_value={"scenarios": [row]}):
                return self.app.workflow.compare_scenarios([row])["id"]

        older = save("能源回顧", 1)
        save("零成本", 3)
        asked = self.turn("查看策略開發部已儲存的 Qlib 情境「能源回顧」的結果")
        self.assertEqual(asked["comparison_id"], older)
        other = save("能源回顧", 9)
        self.assertNotEqual(older, other)
        fresh = self.app.create_conversation()["id"]
        ambiguous = self.turn("查看已存 Qlib 情境「能源回顧」結果", cid=fresh)
        self.assertIn(other, ambiguous)
        self.assertIn(older, ambiguous)
        specific = self.turn(older, cid=fresh)
        self.assertEqual(specific["comparison_id"], older)
        self.assertEqual(self.turn("哪組比較好？", cid=fresh)["comparison_id"], older)
        absent = self.turn("查看已存 Qlib 情境「不存在」的結果", cid=fresh)
        self.assertIsInstance(absent, str)
        self.assertIn("找不到", absent)
        unknown = self.turn("查看已存 Qlib 結果 QC-bad", cid=fresh)
        self.assertIn("有效的 QC", unknown)
        revision = self.turn(f"沿用 {older}，把佣金改成 8 基點", cid=fresh)
        self.assertEqual(revision["status"], "ready", revision["message"])
        inherited, = revision["spec"]["scenarios"]
        self.assertEqual((inherited["name"], inherited["start_date"], inherited["commission_bps"]),
                         ("能源回顧", "2026-03-01", 8))
        self.assertEqual(len(self.app.workflow.list_scenario_comparisons()), 3)

    def test_legacy_portfolio_revisions_and_unrelated_stock_rule(self):
        v1 = self.turn(portfolio_draft.PRESET[0])
        self.assertEqual(v1["spec"]["kind"], portfolio_draft.METHOD)
        v2 = self.turn("換成每週選最強 2 隻")
        self.assertEqual(v2["status"], "ready", v2["message"])
        self.assertEqual(v2["spec"]["scenarios"][0]["strategy"]["top_k"], 2)
        unresolved = self.turn("換成每週按新聞情緒選最強 2 隻")
        self.assertEqual(unresolved["status"], "clarify")
        with self.assertRaises(ValueError):
            self.app.submit(self.cid, "確認並回測")
        other = self.turn("改成回測 NVDA，收市價升穿 20 日均線時買入，跌穿 20 日均線時賣出。")
        self.assertEqual(other["previous_draft_id"], None)
        self.assertNotEqual(other.get("draft_source"), "qlib_scenarios")
        self.assertFalse(self.app.workflow.list_scenario_comparisons())

    def test_last_two_reads_only_confirmed_chat_results_and_checks_comparability(self):
        def result(scenarios, *, as_of):
            row, = scenarios
            rule = qlib_ranking.normalize_strategy(row.get("strategy"))
            books = {key: {"metrics": dict(return_pct=rule["top_k"] + i, total_cost=11, max_drawdown_pct=5)}
                     for i, key in enumerate(qlib_ranking.book_keys(rule))}
            return dict(scenarios=[dict(row, start="2026-03-02", end="2026-06-30", strategies=books)], as_of=as_of)

        with patch.object(qlib_scenarios, "run_scenarios", side_effect=result) as run:
            a = self.turn("用 Qlib 回測 11 隻板塊 ETF，每週選最強 2 隻，2026-03-01 到 2026-06-30")
            self.assertEqual(a["status"], "ready", a["message"])
            first = self.turn("確認並回測")
            b = self.turn("改成每週選最強 4 隻")
            self.assertEqual(b["status"], "ready", b["message"])
            second = self.turn("確認並回測")
            pair = self.turn("剛才兩個策略，哪一個扣成本回報高？")
            self.assertEqual(pair["comparison_ids"], [first["comparison_id"], second["comparison_id"]])
            self.assertIn("+2.00 個百分點", pair["markdown"])
            self.assertEqual(self.turn("哪一個表現好？")["comparison_ids"], pair["comparison_ids"])
            read = self.turn("查看最新的 Qlib 比較結果")
            self.assertEqual(read["comparison_id"], second["comparison_id"])
            edit = self.turn("把佣金改成 10 基點")
            self.assertEqual(edit["status"], "ready", edit["message"])
            third = self.turn("確認並回測")
            mixed = self.turn("compare the last two strategies", options={"output_language":"en", "allow_paid":False})
            self.assertEqual(mixed["comparison_ids"], [second["comparison_id"], third["comparison_id"]])
            self.assertIn("different requested dates", mixed["markdown"])
            self.assertNotIn("percentage points", mixed["markdown"])
            foreign = self.app.create_conversation()["id"]
            self.turn("查看最新的 Qlib 比較結果", cid=foreign)
            self.assertIn("未有兩次", self.turn("比較最近兩次 Qlib 回測", cid=foreign))
            self.assertEqual(run.call_count, 3)
