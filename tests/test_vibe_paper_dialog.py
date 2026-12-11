"""The Assistant paper commands can only read a ledger and display department links."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from winter_agents import chat_ui, vibe_paper_desk as desk, vibe_paper_dialog as dialog
from winter_agents.coordinator import Coordinator


class PaperChatTests(unittest.TestCase):
    def test_commands_are_whitelisted(self):
        self.assertIsNone(dialog.dispatch("查看模擬帳本並授權交易","auto",{}))
        self.assertIsNone(dialog.dispatch("show paper ledger then buy 5 shares","auto",{}))
        self.assertIsNone(dialog.dispatch("查看模擬帳本","a3",{}))
        self.assertIsNone(dialog.dispatch("查看模擬帳本","auto",{"report_id":"VF-any"}))
        self.assertIsNone(dialog.dispatch("查看模擬帳本","auto",{"confirm_draft_id":"any"}))
        self.assertEqual(dialog.dispatch("Please SHOW paper ledger?","auto",{})["vibe_paper_view"],"ledger")
        self.assertEqual(dialog.dispatch("請查看模擬交易流程！","chat",{})["vibe_paper_view"],"workflow")

    def test_processor_without_data_models_broker_or_mutations(self):
        def forbidden(*args, **kwargs):
            raise AssertionError("Paper chat must never execute or mutate a desk")
        records = Mock(return_value=[])
        account = dict(id="PA-x",mode="historical_replay",state="completed",factor_id="academic_high52w",
                       account=dict(capital=100000.,cash=1000.,nav=101500.,cursor=20,last_day="2026-11-13"))
        get = Mock(return_value=account)
        with tempfile.TemporaryDirectory() as folder, patch.object(desk,"get",get), patch.object(desk,"records",records):
            for name in ("propose","review","authorize","advance","forward_update","resume","pause","stop","historical_demo"):
                self.enterContext(patch.object(desk,name,side_effect=forbidden))
            coordinator=Coordinator(Path(folder),a1_runner=forbidden,a3_runner=forbidden,intent_classifier=forbidden,start_worker=False)
            try:
                cid=coordinator.create_conversation()["id"]
                def run(q, language):
                    job=coordinator.submit(cid,q,options={"allow_paid":False,"output_language":language})
                    coordinator.run_once()
                    result=coordinator.get_job(job["id"])
                    self.assertEqual(result["status"],"completed")
                    return result["result"]["chat"]
                flow=run("查看模擬交易流程","zh-Hant")
                self.assertEqual(flow["type"],"vibe_paper_navigation")
                self.assertIn("風控部",flow["markdown"])
                records.assert_not_called()
                empty=run("show the paper ledger","en")
                self.assertIn("no paper proposals",empty["markdown"])
                self.assertIsNone(empty["candidate_id"])
                get.assert_not_called()
                records.return_value=[{"id":"PA-x"}]
                item=run("查看模擬帳本","zh-Hant")
                self.assertEqual(item["candidate_id"],"PA-x")
                self.assertIn("101,500.00",item["markdown"])
                self.assertIn("2026-11-13",item["markdown"])
                get.assert_called_once_with("PA-x")
            finally:
                coordinator.close()

    def test_pinned_proposal_routes_only_to_its_own_opening_prompt(self):
        report_id = "VF-" + "a" * 64
        route = dialog.dispatch("請為 " + report_id + " 開模擬盤", "auto", {})
        self.assertEqual(route["paper_report_id"], report_id)
        with patch.object(desk, "prepare_proposal", return_value=dict(id="PA-pinned", state="passed")) as prepare, \
                patch.object(desk, "authorize", side_effect=AssertionError), \
                patch.object(desk, "confirm_order", side_effect=AssertionError):
            card = dialog.reply(route["vibe_paper_view"], "zh-Hant", route["paper_report_id"])
        prepare.assert_called_once_with(report_id)
        self.assertEqual((card["paper_action"], card["report_id"], card["candidate_id"]),
                         ("authorization", report_id, "PA-pinned"))

    def test_card_navigation_never_activates_an_account(self):
        item=dict(id=8,role="assistant",agent="A5",content="Read only",artifact={
                  "type":"vibe_paper_navigation","candidate_id":"PA-x","markdown":"Open a paper desk."})
        def api(url, *args):
            if url.endswith("/messages"): return [item]
            if url.endswith("/jobs"): return []
            raise AssertionError(url)
        with patch.object(chat_ui,"_api",side_effect=api), patch.object(desk,"authorize",side_effect=AssertionError):
            app=AppTest.from_string("from winter_agents.chat_ui import _messages\n_messages('test')").run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.button),4)
            app.button(key="vp_chat_8_execution").click().run()
            self.assertEqual(app.session_state["workspace"],"本機模擬帳本")
            self.assertEqual(app.session_state["vp_target_candidate"],"PA-x")
            app.button(key="vp_chat_8_demo").click().run()
            self.assertEqual(app.session_state["workspace"],"歷史示範")

