from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import a1, chat_ui
from winter_agents.department_workflow import DepartmentWorkflow


class CustomStrategyWorkbenchTests(unittest.TestCase):
    def test_disclosure_comparison_in_chat_keeps_sources_and_waits_for_a_reply(self):
        cid, jid = "chat-example", "job-comparison"
        sources = [{"id": symbol, "title": symbol + " filing", "url": f"https://example.org/{symbol}"}
                   for symbol in ("AAA", "BBB")]
        report = {"type": "report", "id": "report", "revision_id": "rev-2", "status": "completed",
                  "markdown": "AAA issued a target. BBB reported a completed investment.", "hypothesis": "test",
                  "evidence": sources}
        question = {"type": "comparison_question", "status": "clarify", "markdown": "Which quarter for BBB?",
                    "evidence_ids": ["AAA", "BBB"]}
        job = {"id": jid, "route": "a1", "status": "completed", "routing": {"intent": "disclosure_comparison"},
               "departments": ["news", "research"], "result": {"a1": report, "clarification": question}}
        def message(agent, artifact):
            return {"id": agent, "job_id": jid, "agent": agent, "role": "assistant",
                    "content": artifact["markdown"], "artifact": artifact}
        messages = [message("A1", report), message("A5", question)]
        def read(path):
            if path.endswith("/conversations"):
                return [{"id": cid, "title": "Compare filings"}]
            if path.endswith("/jobs"):
                return [job]
            if path.endswith("/messages"):
                return messages
            if path.endswith("/events"):
                return []
            self.fail(path)
        with (patch.object(chat_ui, "_api", side_effect=read), patch.object(a1, "list_editions", return_value=[]),
              patch.object(chat_ui, "_send", side_effect=lambda *_: chat_ui.st.session_state.pop("winter_pending", None)) as send):
            app = AppTest.from_string("from winter_agents.chat_ui import show_commander\nshow_commander()")
            app.query_params["conversation"] = cid
            app.run()
            self.assertFalse(app.exception)
            self.assertIn("Which quarter for BBB?", [m.value for m in app.markdown])
            self.assertTrue(any("等待你補充" in e.label for e in app.expander))
            self.assertTrue(any("rev-2" in c.value for c in app.caption))
            self.assertEqual({link.label for link in app.get("link_button")}, {"AAA filing", "BBB filing"})
            self.assertFalse(app.button)
            app.chat_input(key="winter_a5_prompt").set_value("Compare Q1.").run()
            self.assertEqual(send.call_args.args[0], cid)
            self.assertEqual(send.call_args.args[1]["question"], "Compare Q1.")

            job["departments"].append("strategy")
            job["result"].pop("clarification")
            draft = {"type": "strategy_draft", "status": "ready", "revision": 2,
                     "draft_job_id": "draft-2", "markdown": "Strategy draft v2"}
            job["result"]["strategy_draft"] = draft
            messages[1] = dict(message("A3", draft), can_confirm=True)
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual([b.key for b in app.button], ["library-draft-A3", "confirm-rule-draft-2"])
            self.assertTrue(any(all(label in e.label for label in ("新聞收集部", "投資分析部", "策略開發部", "草稿已備妥"))
                                for e in app.expander))
            app.button(key="library-draft-A3").click().run()
            self.assertEqual(app.session_state["department-strategy-section"], "strategies")
            self.assertEqual(app.session_state["dept-requested-strategy"], "draft-2")

    def test_source_panel_shows_conditions_for_selected_recommendation(self):
        source = {"title": "Research", "as_of": "2026-11-29", "revision_id": "rev-2",
                  "ideas": [{"instrument": "XLE", "entry": "energy entry"},
                            {"instrument": "NVDA", "entry": "chip entry", "exit": "chip invalidation"}]}
        messages = [{"id": "draft", "role": "assistant", "content": "Draft",
                     "artifact": {"type": "strategy_draft", "report_idea": 2, "report_context": source}}]
        with patch.object(chat_ui, "_api", side_effect=lambda url: [] if url.endswith("/jobs") else messages):
            app = AppTest.from_string("from winter_agents.chat_ui import _messages\n_messages('chat-A')").run()
            self.assertFalse(app.exception)
            panel = "\n".join(field.value for field in app.expander[0].text)
        self.assertIn("rev-2", panel)
        self.assertIn("chip entry", panel)
        self.assertIn("chip invalidation", panel)
        self.assertNotIn("energy entry", panel)

    def test_reader_can_select_older_report_card_to_start_a_draft(self):
        def message(i, status):
            return {"id": f"msg-{i}", "role": "assistant", "job_id": f"job-{i}", "content": "Report",
                    "artifact": {"type": "report", "id": f"r-{i}", "revision_id": f"rev-{i}",
                                 "status": status}}
        messages = [message(1, "partial_evidence"), message(2, "completed"), message(3, "incomplete")]
        with patch.object(chat_ui, "_api", side_effect=lambda url: [] if url.endswith("/jobs") else messages), \
                patch.object(chat_ui, "_send") as send:
            app = AppTest.from_string("from winter_agents.chat_ui import _messages\n_messages('chat-A', 0.45)").run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.button), 2)
            app.button(key="draft-report-msg-1").click().run()
            self.assertFalse(app.exception)
        cid, submission = send.call_args.args
        self.assertEqual(cid, "chat-A")
        self.assertEqual(submission["route"], "auto")
        self.assertIn("可以回測的策略", submission["question"])
        self.assertEqual(submission["options"]["report_job_id"], "job-1")
        self.assertEqual(submission["options"]["max_usd"], 0.45)

    def test_button_confirms_exact_draft_once_across_retries(self):
        with patch.object(chat_ui, "st", session_state={}), patch.object(chat_ui, "tr", side_effect=lambda zh, en: zh), \
                patch.object(chat_ui, "output_language", return_value="zh-Hant"), patch.object(chat_ui, "_send") as send:
            chat_ui._confirm_strategy("chat-A", "job-2")
            chat_ui._confirm_strategy("chat-A", "job-2")
        self.assertEqual(send.call_args_list[0], send.call_args_list[1])
        cid, request = send.call_args.args
        self.assertEqual(cid, "chat-A")
        self.assertEqual(request["options"]["confirm_draft_id"], "job-2")
        self.assertIs(request["options"]["allow_paid"], False)

    def test_archived_versions_distinguish_rules_even_if_no_trades(self):
        with TemporaryDirectory() as directory, patch("winter_agents.strategy_rules.available_symbols", return_value=["XLE", "SPY"]):
            workflow = DepartmentWorkflow(directory)
            def artifact(fast, draft):
                rule = {"kind": "sma_cross", "fast": fast, "slow": 20}
                spec = {"symbol": "XLE", "entry": dict(rule, direction="above"), "exit": dict(rule, direction="below"),
                        "target_pct": 20.0, "commission_bps": 5.0, "slippage_bps": 5.0, "frequency": "daily"}
                period = {"nav": [], "metrics": {"return_pct": 0, "max_drawdown_pct": 0},
                          "start": "2026-01-05", "end": "2026-03-05"}
                body = {key: spec[key] for key in ("symbol", "target_pct", "commission_bps", "slippage_bps")}
                body.update(type="backtest", strategy_version="custom_rules_v1", rule_spec=spec, rule_hash=a1._digest(spec),
                            draft_job_id=draft, rule_source="confirmed_draft", train=period, holdout=period, full=period)
                revision = a1._digest(body)
                return dict(body, revision_id=revision, id="A3-" + revision[:20])
            first = workflow.record_backtest("run-1", artifact(5, "draft-1"))
            self.assertEqual(workflow.record_backtest("run-2", artifact(5, "draft-2"))["id"], first["id"])
            second = workflow.record_backtest("run-3", artifact(10, "draft-3"))
            self.assertEqual(second["round_count"], 2)
            self.assertNotEqual(second["id"], first["id"])
            self.assertEqual((second["state"], second["review"], workflow.snapshot()["executors"]), ("tested", None, []))
