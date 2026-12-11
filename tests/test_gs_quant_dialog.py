from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from winter_agents import gs_quant_dialog, portfolio_draft, qlib_scenarios
from winter_agents.coordinator import Coordinator


class GSQuantChatTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Coordinator(directory.name, start_worker=False)
        self.addCleanup(self.app.close)
        self.cid = self.app.create_conversation()["id"]
        patcher = patch("winter_agents.gs_quant_risk", create=True)
        self.risk = patcher.start()
        self.addCleanup(patcher.stop)
        self.risk.prepare.return_value = {"decisions": [
            {"signal_date": "2026-10-23", "selected": ["XLK", "XLB"]},
            {"signal_date": "2026-10-30", "selected": ["XLK", "XLB"]}]}
        self.risk.analyze.side_effect = lambda _, date, window: dict(
            version="test", selected=["XLK", "XLB"], signal_date=date, start="2026-08-05",
            trade_date="2026-11-02", mean_corr=.5, vol_pct=18, universe_vol_pct=13,
            window=window, all_down_days=8, assets=[])

    def save(self, *names):
        rows = [dict(name=n, start_date="2026-03-01", end_date="2026-11-02", commission_bps=5, slippage_bps=5,
                     start="2026-03-02", end="2026-11-02",
                     strategies={k: {"metrics": dict(return_pct=5, max_drawdown_pct=-2, total_cost=0)}
                                 for k in portfolio_draft.STRATEGIES}) for n in names]
        with patch.object(qlib_scenarios, "run_scenarios", return_value={"scenarios": rows}):
            return self.app.workflow.compare_scenarios(rows)["id"]

    def turn(self, question, lang="zh-Hant"):
        job = self.app.submit(self.cid, question, options={"output_language": lang, "allow_paid": False})
        self.assertEqual(job["route"], "chat")
        self.assertTrue(self.app.run_once())
        result = self.app.get_job(job["id"])
        self.assertEqual(result["status"], "completed", result.get("error"))
        return result["result"]["chat"]

    def test_same_chat_no_rerun_or_paid_research_and_context_preserved(self):
        older = self.save("甲")
        self.save("乙")
        with patch.object(self.app.workflow, "compare_scenarios", side_effect=AssertionError):
            self.turn(older)
            result = self.turn("剛才選出的 ETF 過去 60 個交易日有多少天一起跌？")
            self.assertEqual(result["comparison_id"], older)
            self.assertIn("60 個交易日中有 8 天", result["markdown"])
            self.assertEqual(result["gs_quant"]["signal_date"], "2026-10-30")
            self.assertIn("gs_quant", self.turn("剛才選出的 2 隻 ETF 過去 60 個交易日有多少天一起跌？"))
            self.assertIn("共選出 2 隻", self.turn("剛才選出的三隻 ETF 過去 60 個交易日有多少天一起跌？")["markdown"])
            self.assertEqual(self.turn("哪組比較好？")["comparison_id"], older)
            english = self.turn("Use gs-quant for 2026-10-23, 20 trading days", "en")
            self.assertIn("8 of 20", english["markdown"])
            self.assertEqual(english["gs_quant"]["signal_date"], "2026-10-23")
        self.assertEqual(len(self.app.workflow.list_scenario_comparisons()), 2)

    def test_ambiguous_scenario_or_bad_window_never_silently_default(self):
        code = self.save("全期", "全期雙倍成本")
        self.assertIn("QC", self.turn("用 gs-quant 看一起跌"))
        self.assertIn("指定一個情境", self.turn(f"用 gs-quant 看 {code}")["markdown"])
        self.assertIn("20 或 60", self.turn("gs-quant「全期」90 天")["markdown"])
        self.risk.analyze.assert_not_called()
        self.assertIn("gs_quant", self.turn("gs-quant「全期雙倍成本」"))
        self.assertEqual(self.risk.prepare.call_args.args[1]["name"], "全期雙倍成本")
        self.risk.prepare.side_effect = ValueError("行情版本不符")
        self.assertEqual(self.turn("gs-quant「全期」")["markdown"], "行情版本不符")

    def test_strategy_change_and_unrelated_asset_questions_are_not_risk_lookups(self):
        self.turn(self.save("甲"))
        with self.app._db() as db:
            for q in ("改成按波動率排名", "NVDA 的波動率多少？", "重跑 Qlib"):
                self.assertIsNone(gs_quant_dialog.dispatch(db, self.app.workflow, self.cid, q, "auto", {}))

    def test_legacy_lookup_and_followup(self):
        previous = dict(id="old", conversation_id=self.cid, result={"a3": {"strategy_version": portfolio_draft.METHOD}})
        db = Mock()
        db.execute.return_value.fetchone.return_value = dict(
            id="old", status="completed", method=portfolio_draft.METHOD, qc=None, pair=None)
        q = "用 gs-quant 分析選出的 ETF"
        route = gs_quant_dialog.dispatch(db, self.app.workflow, self.cid, q, "auto", {})
        with patch.object(self.app, "get_job", return_value=previous):
            result = gs_quant_dialog.reply(self.app, {"question":q, "routing":route, "conversation_id":self.cid}, "zh-Hant")
        self.risk.prepare.assert_called_once_with(previous["result"]["a3"], None)
        self.assertEqual(result["gs_quant_job"], "old")
