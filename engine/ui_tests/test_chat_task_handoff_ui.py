"""An archived conversation stays linked to its task, exact edition and cutoff across sessions."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
import os
import sys

from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]

from early_winter.weekly_archive import save_report
from early_winter.workbench import task_runner
from early_winter.workbench.task_store import TaskLedger
from early_winter.workbench.store import WorkbenchStore
from memory_training.knowledge_store import KnowledgeStore


class ChatTaskHandoff(TestCase):
    def test_experiment_handoff_limits_cases_and_revokes_changed_evidence(self):
        selection = {"id": "runs/chosen", "case_ids": ["comparison"]}
        with TemporaryDirectory() as temp:
            kb = KnowledgeStore(Path(temp) / "research.db")
            actions = [
                {"kind": "tool", "name": "read_source", "call_id": "read",
                 "arguments": {"evidence_id": "E1", "offset": 0, "max_chars": 4000, "fetch_original": False}},
                {"kind": "tool", "name": "save_research_result", "call_id": "save",
                 "arguments": {"title": "方案比較", "text": "檢查了指定實驗 [E1]。", "gaps": [], "citations": ["E1"]}},
            ]
            with patch("early_winter.workbench.data.build_context", return_value='{"label":"比較組","cases":[]}') as build:
                fresh = task_runner.start_task(kb, "比較選定的實驗方案", provider_id="deepseek",
                    model="deepseek-v4-pro", api_key="local-fixture-key", experiment_selection=selection,
                    background=False, model_step=lambda *args: actions.pop(0))
                self.assertEqual(fresh["status"], "completed")
                self.assertEqual(fresh["result"]["citations"], ["E1"])
                self.assertTrue(all(call.args[1:] == ("runs/chosen", ["comparison"]) for call in build.call_args_list))
                build.return_value = '{"label":"已重新計算","cases":[]}'
                stale = task_runner.get_task(kb, fresh["id"])
                self.assertEqual(stale["status"], "stale")
                self.assertIsNone(stale["result"])

    def test_old_week_rolls_into_real_research_and_reopens_with_original_chat(self):
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            env = {key: "" for key in ("OPENAI_API_KEY", "XAI_API_KEY", "OPENAI_BASE_URL",
                                       "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY")}
            env.update(LLM_PROVIDER="deepseek", DEEPSEEK_API_KEY="test-only-local-fixture",
                       EARLY_WINTER_WEEKLY_DB=str(directory / "weekly.db"),
                       EARLY_WINTER_WORKBENCH_DB=str(directory / "chats.db"),
                       EARLY_WINTER_KNOWLEDGE_DB=str(directory / "knowledge.db"),
                       NEWS_DATA_DIR=str(directory / "news"))
            real_start = task_runner.start_task
            captured = []

            def model(provider, model, key, messages, definitions):
                captured.append(messages)
                if len(captured) == 1:
                    return {"kind": "tool", "name": "read_source", "call_id": "call_read",
                            "arguments": {"evidence_id": "R1", "offset": 0, "max_chars": 4000,
                                          "fetch_original": False}}
                return {"kind": "tool", "name": "save_research_result", "call_id": "call_save",
                        "arguments": {"title": "封存研究", "text": "核對了封存資料 [R1]。",
                                      "citations": ["R1"], "gaps": []}}

            def start(*args, **kwargs):
                return real_start(*args, **kwargs, background=False, model_step=model)

            def open_chat(chat_id="new"):
                app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
                app.session_state["workspace"] = "Agent 對話"
                app.session_state["chat_selection"] = chat_id
                if chat_id == "new":
                    app.session_state["weekly_chat_report"] = older
                app.run()
                self.assertFalse(app.exception, [row.message for row in app.exception])
                return app

            with patch.dict(os.environ, env), patch("dotenv.load_dotenv", return_value=False), \
                    patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("Network forbidden")), \
                    patch("requests.sessions.Session.request", side_effect=AssertionError("Network forbidden")), \
                    patch.object(task_runner, "start_task", side_effect=start), \
                    patch("early_winter.workbench.data.list_experiments", return_value=[]):
                for day, headline in (("2025-11-07", "先前一期研究"), ("2025-11-14", "後來一期研究")):
                    report = {"title": headline, "week_end": day, "markdown": "# " + headline, "summary": headline,
                              "evidence": [{"id": "S1", "title": headline + "公告", "published_at": day,
                                            "summary": "合成市場觀測"}]}
                    identifier = save_report(report)
                    if day == "2025-11-07":
                        older = identifier
                app = open_chat()
                app.segmented_control(key="agent_conversation_mode").set_value("研究任務").run()
                self.assertFalse(app.exception, [row.message for row in app.exception])
                self.assertTrue(app.checkbox(key="research_task_search_enabled").disabled)
                app.text_area(key="research_task_objective").set_value("跟進這期公告的論點")
                app.form_submit_button[0].click().run()
                self.assertFalse(app.exception, [row.message for row in app.exception])
                rows = WorkbenchStore(directory / "chats.db").list_chats()
                self.assertEqual(len(rows), 1)
                chat_id = rows[0]["id"]
                kb = KnowledgeStore(directory / "knowledge.db")
                linked, = TaskLedger(kb).chat_tasks(chat_id)
                task = task_runner.get_task(kb, linked["id"])
                self.assertEqual(task["status"], "completed", task.get("error_code"))
                self.assertEqual(task["chat_id"], chat_id)
                self.assertEqual(task["as_of"], "2025-11-08T00:00:00+00:00")
                self.assertEqual(task["result"]["sources"][0]["revision"], older)
                self.assertIn("先前一期研究", captured[-1][-1]["content"])
                self.assertNotIn("後來一期研究", captured[-1][-1]["content"])
                app.button(key="research_task_back_to_chat").click().run()
                self.assertEqual(app.selectbox(key="chat_selection").value, chat_id)
                database = WorkbenchStore(directory / "chats.db")
                for question, scope in (("重查封存公告", "archived"), ("用後來公布的數字比較", "supplemented")):
                    database.add_message(chat_id, "user", question, context=json.dumps({"weekly_report_id": older}))
                    database.add_message(chat_id, "assistant", "合成回覆", "deepseek", "test",
                        context=json.dumps({"weekly_report_id": older, "weekly_scope": scope}))
                reopened = open_chat(chat_id)
                reopened.segmented_control(key="agent_conversation_mode").set_value("研究任務").run()
                self.assertEqual(reopened.text_area(key="research_task_objective").value, "重查封存公告")
                reopened.segmented_control(key="agent_conversation_mode").set_value("對話").run()
                reopened.button(key="chat-related-" + linked["id"]).click().run()
                self.assertFalse(reopened.exception, [row.message for row in reopened.exception])
                self.assertEqual(reopened.selectbox(key="research_task_selection").value, linked["id"])
                self.assertEqual(len(captured), 2)
