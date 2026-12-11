"""Book chat uses current managed evidence; all API and job work is synthetic."""
from copy import deepcopy
from datetime import date, time
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
from early_winter.workbench.store import WorkbenchStore
from ui_tests.workbench_navigation import open_page
from memory_training.knowledge_store import KnowledgeStore
from memory_training.knowledge_graph import KnowledgeGraph

HAS_UI = all(importlib.util.find_spec(name) is not None for name in ("streamlit", "plotly", "dotenv"))
if HAS_UI:
    import streamlit as st
    from streamlit.testing.v1 import AppTest

FAKE_KEY = "synthetic-book-chat-test-key-never-valid"
EXPERIMENT = "runs/stage4-diagnosed-20261025"
RAW_TEXT = "合成原文甲：蠟燭形態需要先檢查價格趨勢。"
UNDERSTANDING = "合成理解甲：把趨勢列為形態的前置條件。"
QUESTION = "請解釋甲書的趨勢條件。"
REPLY = "合成回答甲：趨勢是這條記憶的前置條件。"


@unittest.skipUnless(HAS_UI, "Optional workbench dependencies are not installed")
class BookChatUITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="book-chat-ui-", dir=ROOT / "tests")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.knowledge_db = self.directory / "knowledge.db"
        self.workbench_db = self.directory / "workbench.db"
        self.knowledge = KnowledgeStore(self.knowledge_db)
        self.workbench = WorkbenchStore(self.workbench_db)
        self.source = self.knowledge.import_source("fixture.txt", RAW_TEXT.encode(), "合成蠟燭書甲")
        self.memory = self.knowledge.source_detail(self.source["id"])["memories"][0]
        ticket = self.knowledge.begin_memory_learning(self.memory["id"])
        self.knowledge.complete_memory_learning(ticket, {
            "summary": UNDERSTANDING, "conditions": "前段有下跌趨勢",
            "limitations": "未經績效驗證", "research_use": "獨立測試", "source_quote": RAW_TEXT})
        summary = self.knowledge.begin_source_summary(self.source["id"])
        self.knowledge.complete_source_summary(summary, {"summary": "合成摘要甲：形態與趨勢合併研究。", "limitations": "仍需回測"})
        self.start_patch(patch.dict(os.environ, {
            "EARLY_WINTER_WORKBENCH_DB": str(self.workbench_db),
            "EARLY_WINTER_KNOWLEDGE_DB": str(self.knowledge_db), "LLM_PROVIDER": "deepseek",
            "OPENAI_API_KEY": "", "DEEPSEEK_API_KEY": "", "XAI_API_KEY": "", "ANTHROPIC_API_KEY": "",
            "GEMINI_API_KEY": "", "OPENROUTER_API_KEY": "", "OPENAI_BASE_URL": "",
        }))
        self.start_patch(patch("dotenv.load_dotenv", return_value=False))
        self.complete = self.start_patch(patch("early_winter.workbench.chat.complete_chat", side_effect=self.answer))
        self.job = None
        self.start_patch(patch("early_winter.workbench.book_learning.get_learning", side_effect=lambda *_: deepcopy(self.job)))
        self.start = self.start_patch(patch("early_winter.workbench.book_learning.start_learning", side_effect=self.start_job))
        self.resume = self.start_patch(patch("early_winter.workbench.book_learning.resume_learning", side_effect=self.resume_job))
        self.network_attempts = []
        original_connect = socket.socket.connect

        def local_only(sock, address):
            if isinstance(address, tuple) and address[0] in ("localhost", "127.0.0.1", "::1"):
                return original_connect(sock, address)
            self.network_attempts.append(address)
            raise AssertionError("Book UI tests must not access external services")

        self.start_patch(patch("socket.socket.connect", new=local_only))
        st.cache_data.clear()
        st.cache_resource.clear()
        self.addCleanup(st.cache_data.clear)
        self.addCleanup(st.cache_resource.clear)

    def start_patch(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def answer(self, provider, model, key, messages, context):
        evidence = json.loads(context).get("book_knowledge") if context else None
        citation = f" [記憶 #{evidence['memories'][0]['memory_id']}]" if evidence and evidence["memories"] else ""
        return {"text": REPLY + citation, "provider": provider, "model": model, "usage": {"total_tokens": 50}}

    def job_status(self, state="running"):
        return {"job_id": "synthetic-learning-job", "source_id": self.source["id"], "source_status": "ready",
                "status": state, "phase": "memories", "provider": "deepseek", "model": "deepseek-v4-pro",
                "include_derived": False, "total_count": 1, "ready_count": 0, "pending_count": 1,
                "initial_pending_count": 1, "completed_count": 0, "current_memory_id": self.memory["id"],
                "calls_reserved": 0, "calls_completed": 0, "calls_failed": 0, "remaining_calls": 17,
                "max_calls": 17, "usage": {}, "error": None, "can_resume": state == "paused", "can_stop": state == "running"}

    def start_job(self, *args, **kwargs):
        self.job = self.job_status()
        return deepcopy(self.job)

    def resume_job(self, *args, **kwargs):
        self.job = self.job_status()
        return deepcopy(self.job)

    def app(self, *, page="Agent 對話", book=True, experiments=False):
        if not experiments:
            self.start_patch(patch("early_winter.workbench.data.list_experiments", return_value=[]))
            self.start_patch(patch("memory_training.experiment_catalog.ExperimentCatalog.list_experiments", return_value=[]))
        app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
        app.session_state["workspace"] = page
        app.session_state["ai_api_key"] = FAKE_KEY
        if book:
            app.session_state["chat_book_id"] = self.source["id"]
            app.session_state["ew_memory_book_id"] = self.source["id"]
        app.run()
        self.clean(app)
        return app

    def clean(self, app):
        self.assertFalse(app.exception, [row.message for row in app.exception])
        self.assertFalse(app.error, [row.value for row in app.error])
        self.assertEqual(self.network_attempts, [])

    def text(self, app):
        return "\n".join(str(row.value) for group in (app.markdown, app.text, app.caption, app.info, app.success, app.warning) for row in group)

    def send(self, app, question=QUESTION):
        app.chat_input[0].set_value(question).run()
        self.clean(app)
        return self.complete.call_args

    def test_book_question_uses_current_evidence_managed_storage_and_citations_without_experiment(self):
        app = self.app()
        self.assertTrue(app.toggle(key="attach_context").disabled)
        self.assertFalse(app.chat_input[0].disabled)
        self.complete.assert_not_called()
        call = self.send(app)
        context = json.loads(call.args[4])
        self.assertNotIn("experiment_context", context)
        evidence = context["book_knowledge"]
        self.assertEqual(evidence["books"][0]["source_id"], self.source["id"])
        self.assertIn("合成摘要甲", evidence["books"][0]["summary"]["summary"])
        self.assertEqual(evidence["memories"][0]["text"], RAW_TEXT)
        self.assertEqual(evidence["memories"][0]["understanding"]["summary"], UNDERSTANDING)
        self.assertIn(REPLY, self.text(app))
        open_page(app, "AI 與研究")
        self.assertIn("此 Key 與模型最近請求成功", self.text(app))
        chat = self.workbench.list_chats()[0]
        messages = self.workbench.get_messages(chat["id"])
        self.assertEqual(chat["title"], "書籍對話")
        self.assertEqual([row["content"] for row in messages], ["[書籍對話內容由來源管理]"] * 2)
        for secret_text in (RAW_TEXT, UNDERSTANDING, QUESTION, REPLY, FAKE_KEY):
            self.assertNotIn(secret_text.encode(), self.workbench_db.read_bytes())
        self.assertNotIn(FAKE_KEY.encode(), self.knowledge_db.read_bytes())
        app.text_input(key="ai_api_key").set_value(FAKE_KEY + "-changed").run()
        self.clean(app)
        self.assertNotIn("此 Key 與模型最近請求成功", self.text(app))
        self.assertIn("已套用本次工作階段的 Key", self.text(app))
        open_page(app, "Agent 對話")
        app.button(key=f"chat-source-{messages[-1]['id']}-{self.memory['id']}").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["workspace"], "記憶追溯")
        self.assertEqual(app.session_state["ew_memory_id"], self.memory["id"])

    def test_news_tool_is_on_demand_and_dated_citations_survive_saved_book_chat(self):
        source = {"id": "fixture-yahoo", "title": "Synthetic Yahoo earnings news",
            "text": "Synthetic news: cash conversion weakened.", "provider": "yahoo",
            "url": "https://finance.yahoo.com/news/synthetic-ui-news.html",
            "published_at": "2026-11-14T10:00:00Z", "original_published_at": "2026-11-14T10:00:00Z",
            "available_at": "2026-11-15T01:00:00Z", "retrieved_at": "2026-11-15T01:00:00Z",
            "publication_status": "known"}
        broker = self.start_patch(patch("early_winter.news_evidence.search_research_news",
            return_value={"status": "ok", "sources": [source], "provider_status": {}}))
        planner = self.start_patch(patch("early_winter.workbench.chat._post_json", return_value={
            "choices": [{"finish_reason": "tool_calls", "message": {"content": None,
                "tool_calls": [{"id": "call_ui_news", "type": "function", "function": {
                    "name": "search_financial_news", "arguments": json.dumps({
                        "query": "NVDA cash flow news", "symbols": ["NVDA"], "limit": 3})}}]}}]}))
        contexts = []
        def answer(provider, model, key, messages, context):
            contexts.append(context)
            if isinstance(context, str):
                return self.answer(provider, model, key, messages, context)
            self.assertIn("book_knowledge", context)
            self.assertEqual(context["financial_news"]["sources"][0]["source_id"], "fixture-yahoo")
            memories = context["book_knowledge"].get("memories", [])
            citation = f"[記憶 #{memories[0]['memory_id']}]" if memories else ""
            return {"text": "現金流轉弱，建議追蹤現金轉換。[新聞1] 方法需要趨勢條件。"
                    + citation, "provider": provider, "model": model, "usage": {}}
        self.complete.side_effect = answer
        app = self.app()
        self.assertTrue(app.toggle(key="chat_financial_news_enabled").value)
        # Exercise the news and book response path independently of the optional
        # account-free market quote / structured investment tracking requests.
        self.assertTrue(app.toggle(key="chat_investment_tracking").value)
        app.toggle(key="chat_investment_tracking").set_value(False).run()
        broker.assert_not_called()
        planner.assert_not_called()
        app.text_input(key="chat_news_search_key").set_value("synthetic-ui-xai-search-secret").run()
        self.clean(app)
        broker.assert_not_called()
        planner.assert_not_called()
        self.send(app, "查一下 NVDA 最新新聞，並結合所選書籍提出投資建議")
        broker.assert_called_once()
        self.assertEqual(broker.call_args.kwargs["search_api_key"], "synthetic-ui-xai-search-secret")
        planner.assert_called_once()
        self.assertIn(source["url"], self.text(app))
        self.assertIn(source["published_at"], self.text(app))
        self.assertNotIn(RAW_TEXT, json.dumps(planner.call_args.args[1]))
        app.run()
        self.clean(app)
        broker.assert_called_once()
        app.toggle(key="chat_financial_news_enabled").set_value(False).run()
        self.send(app, "查今天的 NVDA 股票新聞")
        broker.assert_called_once()
        planner.assert_called_once()
        self.assertIsInstance(contexts[-1], str)
        self.assertNotIn(RAW_TEXT.encode(), self.workbench_db.read_bytes())
        self.assertNotIn(b"synthetic-ui-xai-search-secret", self.workbench_db.read_bytes())
        self.assertNotIn(b"synthetic-ui-xai-search-secret", self.knowledge_db.read_bytes())

    def test_edit_and_delete_hide_previous_reply_and_remove_it_from_next_request(self):
        app = self.app()
        self.send(app)
        updated = "合成更新乙：先測試成本與確認條件。"
        self.knowledge.update_memory(self.memory["id"], updated, expected_revision=1)
        app.run()
        self.clean(app)
        self.assertNotIn(REPLY, self.text(app))
        self.assertNotIn(QUESTION, self.text(app))
        self.assertIn("舊內容已失效", self.text(app))
        call = self.send(app, "請根據最新記憶解釋成本條件。")
        self.assertEqual(len(call.args[3]), 1)
        encoded = call.args[4]
        self.assertIn(updated, encoded)
        self.assertNotIn(RAW_TEXT, encoded)
        self.assertNotIn(UNDERSTANDING, encoded)
        self.assertEqual(json.loads(encoded)["book_knowledge"]["memories"][0]["understanding"], {})
        self.knowledge.delete_source(self.source["id"])
        app.run()
        self.clean(app)
        self.assertEqual(app.selectbox(key="chat_book_id").value, "")
        self.assertNotIn(REPLY, self.text(app))
        call = self.send(app, "說明一般研究步驟。")
        self.assertIsNone(call.args[4])
        self.assertEqual(call.args[3], [{"role": "user", "content": "說明一般研究步驟。"}])

    def test_switching_books_excludes_other_book_context_and_history(self):
        other = self.knowledge.import_source("other.txt", "乙書專屬內容：成交量研究。".encode(), "合成書乙")
        app = self.app()
        self.send(app)
        app.selectbox(key="chat_book_id").select(other["id"]).run()
        self.clean(app)
        call = self.send(app, "請解釋乙書的成交量。")
        self.assertEqual(len(call.args[3]), 1)
        self.assertNotIn(REPLY, json.dumps(call.args[3], ensure_ascii=False))
        evidence = json.loads(call.args[4])["book_knowledge"]
        self.assertEqual([book["source_id"] for book in evidence["books"]], [other["id"]])
        self.assertNotIn(RAW_TEXT, call.args[4])
        self.assertNotIn(UNDERSTANDING, call.args[4])

    def test_learning_prompt_infers_only_book_starts_once_and_explicitly_resumes(self):
        app = self.app(book=False)
        app.chat_input[0].set_value("請幫我學習整本書的全部記憶。").run()
        self.clean(app)
        self.start.assert_called_once()
        self.assertEqual(self.start.call_args.args[1], self.source["id"])
        self.assertEqual(app.selectbox(key="chat_book_id").value, self.source["id"])
        self.assertTrue(app.chat_input[0].disabled)
        self.assertIn("這則通知不代表已學完", self.text(app))
        app.run()
        self.start.assert_called_once()
        self.complete.assert_not_called()
        self.job = self.job_status("paused")
        app.run()
        self.clean(app)
        self.assertFalse(app.chat_input[0].disabled)
        app.chat_input[0].set_value("請繼續學習整本書。").run()
        self.clean(app)
        self.resume.assert_called_once()
        self.assertEqual(self.resume.call_args.args[1], "synthetic-learning-job")
        self.start.assert_called_once()
        self.complete.assert_not_called()
        self.assertTrue(app.chat_input[0].disabled)

    def test_learning_prompt_does_not_guess_between_multiple_books(self):
        self.knowledge.import_source("other.txt", b"Synthetic other book.", "合成書乙")
        app = self.app(book=False)
        app.chat_input[0].set_value("請幫我學習整本書。").run()
        self.clean(app)
        self.assertIn("請先在「對話書籍」選擇", self.text(app))
        self.start.assert_not_called()
        self.resume.assert_not_called()
        self.complete.assert_not_called()
        self.assertEqual(self.workbench.list_chats(), [])

    def test_book_page_button_opens_selected_book_chat(self):
        app = self.app(page="記憶追溯")
        app.button(key=f"ew_chat_book_{self.source['id']}").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["workspace"], "Agent 對話")
        self.assertEqual(app.selectbox(key="chat_book_id").value, self.source["id"])
        self.complete.assert_not_called()
        self.start.assert_not_called()

    def test_unselected_regular_question_preserves_original_experiment_chat(self):
        app = self.app(book=False, experiments=True)
        call = self.send(app, "比較原來兩個策略的回撤。")
        context = json.loads(call.args[4])
        self.assertEqual(context["experiment_id"], EXPERIMENT)
        self.assertNotIn("book_knowledge", context)
        self.assertNotIn(RAW_TEXT, call.args[4])
        chat = self.workbench.list_chats()[0]
        saved = self.workbench.get_messages(chat["id"])
        self.assertEqual(saved[0]["content"], "比較原來兩個策略的回撤。")
        self.assertEqual(saved[1]["content"], REPLY)
        call = self.send(app, "延續原本策略比較。")
        self.assertEqual([message["role"] for message in call.args[3]], ["user", "assistant", "user"])
        self.start.assert_not_called()

    def test_invalid_citation_does_not_save_assistant_and_keeps_retry(self):
        self.complete.side_effect = None
        self.complete.return_value = {"text": "引用不存在的記憶 [記憶 #999999]", "provider": "deepseek", "model": "deepseek-v4-pro"}
        app = self.app()
        app.chat_input[0].set_value(QUESTION).run()
        self.assertFalse(app.exception)
        self.assertEqual(self.network_attempts, [])
        self.assertTrue(any("未提供的記憶" in error.value for error in app.error))
        self.assertEqual(len(self.workbench.get_messages(self.workbench.list_chats()[0]["id"])), 1)
        self.assertFalse(app.button(key="retry_chat").disabled)
        self.assertNotIn("此 Key 與模型最近請求成功", self.text(app))

    def test_cross_book_relationship_requires_selected_scope_and_can_be_disabled(self):
        other = self.knowledge.import_source("counter.txt", "乙書獨有反例：極端環境下需要另外檢查。".encode(), "反例來源")
        target = self.knowledge.source_detail(other["id"])["memories"][0]
        relation = KnowledgeGraph(self.knowledge).add_relation(
            self.memory["id"], target["id"], "contradicts", "合成的反例關係，仍須核對證據。")
        app = self.app()
        only_a = json.loads(self.send(app).args[4])["book_knowledge"]
        self.assertEqual(only_a["relations"], [])
        self.assertNotIn("乙書獨有反例", json.dumps(only_a, ensure_ascii=False))
        app.multiselect(key=f"chat_related_sources_{self.source['id']}").set_value([other["id"]]).run()
        both = json.loads(self.send(app).args[4])["book_knowledge"]
        self.assertEqual({row["memory_id"] for row in both["memories"]}, {self.memory["id"], target["id"]})
        self.assertIn(relation["id"], [row["id"] for row in both["relations"]])
        self.assertIn("合成的反例關係", json.dumps(both, ensure_ascii=False))
        app.toggle(key="chat_include_relations").set_value(False).run()
        direct = json.loads(self.send(app).args[4])["book_knowledge"]
        self.assertEqual(direct["relations"], [])
        self.assertNotIn(target["id"], [row["memory_id"] for row in direct["memories"]])

    def test_cutoff_excludes_later_links_conversation_and_experiment_context(self):
        with patch("memory_training.memory_agent.utc_now", return_value="2026-01-01T00:00:00+00:00"):
            first = self.knowledge.import_source("old-a.txt", "量子星圖是甲書的獨特概念。".encode(), "早期來源甲")
            second = self.knowledge.import_source("old-b.txt", "乙書獨有反例：某種例外。".encode(), "早期來源乙")
        left = self.knowledge.source_detail(first["id"])["memories"][0]
        right = self.knowledge.source_detail(second["id"])["memories"][0]
        with patch("memory_training.memory_agent.utc_now", return_value="2026-03-01T00:00:00+00:00"):
            KnowledgeGraph(self.knowledge).add_relation(left["id"], right["id"], "contradicts", "三月才形成的新連結")
        app = self.app(experiments=True)
        app.selectbox(key="chat_book_id").select(first["id"]).run()
        app.multiselect(key=f"chat_related_sources_{first['id']}").set_value([second["id"]]).run()
        current = json.loads(self.send(app, "說明量子星圖").args[4])
        self.assertIn("experiment_context", current)
        self.assertTrue(current["book_knowledge"]["relations"])
        app.toggle(key="chat_limit_knowledge_time").set_value(True).run()
        app.date_input(key="chat_knowledge_date").set_value(date(2026, 2, 1))
        app.time_input(key="chat_knowledge_time").set_value(time(12, 0)).run()
        self.assertTrue(app.toggle(key="attach_context").disabled)
        call = self.send(app, "量子星圖當時有哪些內容？")
        context = json.loads(call.args[4])
        self.assertNotIn("experiment_context", context)
        self.assertEqual(call.args[3], [{"role": "user", "content": "量子星圖當時有哪些內容？"}])
        self.assertEqual(context["book_knowledge"]["relations"], [])
        self.assertNotIn("三月才形成", call.args[4])
        self.assertNotIn(right["id"], [row["memory_id"] for row in context["book_knowledge"]["memories"]])

    def test_empty_historical_context_can_save_reply_and_retry_without_current_history(self):
        app = self.app()
        app.toggle(key="chat_limit_knowledge_time").set_value(True).run()
        app.date_input(key="chat_knowledge_date").set_value(date(2000, 1, 1)).run()
        call = self.send(app)
        evidence = json.loads(call.args[4])["book_knowledge"]
        self.assertEqual(evidence["books"], [])
        self.assertEqual(evidence["memories"], [])
        self.assertNotIn(RAW_TEXT, call.args[4])
        self.complete.side_effect = None
        self.complete.return_value = {"text": "錯誤引用 [記憶 #999999]", "provider": "deepseek", "model": "deepseek-v4-pro"}
        app.chat_input[0].set_value("只看當時的資料").run()
        self.assertFalse(app.exception)
        self.assertTrue(app.error)
        self.complete.side_effect = self.answer
        app.button(key="retry_chat").click().run()
        self.clean(app)
        self.assertEqual(self.complete.call_args.args[3], [{"role": "user", "content": "只看當時的資料"}])
        messages = self.workbench.get_messages(self.workbench.list_chats()[0]["id"])
        self.assertEqual([row["role"] for row in messages], ["user", "assistant", "user", "assistant"])

    def test_historical_mode_does_not_start_new_learning(self):
        app = self.app()
        app.toggle(key="chat_limit_knowledge_time").set_value(True).run()
        self.assertTrue(app.button(key=f"chat-learning-{self.source['id']}-start").disabled)
        app.chat_input[0].set_value("請幫我學習整本書").run()
        self.assertFalse(app.exception)
        self.assertTrue(any("請先關閉知識時間限制" in row.value for row in app.warning))
        self.start.assert_not_called()
        self.complete.assert_not_called()

    def test_historical_learning_panel_blocks_resume_and_extend_but_keeps_stop_and_refresh(self):
        self.job = self.job_status("paused")
        self.job["remaining_calls"] = 0
        app = self.app()
        prefix = f"chat-learning-{self.source['id']}"
        self.assertFalse(app.button(key=f"{prefix}-resume").disabled)
        self.assertFalse(app.button(key=f"{prefix}-extend").disabled)
        app.toggle(key="chat_limit_knowledge_time").set_value(True).run()
        self.clean(app)
        self.assertTrue(app.button(key=f"{prefix}-resume").disabled)
        self.assertTrue(app.button(key=f"{prefix}-extend").disabled)
        self.assertFalse(app.button(key=f"{prefix}-refresh").disabled)
        self.assertIn("請先關閉知識時間限制", self.text(app))
        self.job = self.job_status("running")
        app.run()
        self.clean(app)
        self.assertFalse(app.button(key=f"{prefix}-stop").disabled)
        self.assertFalse(app.button(key=f"{prefix}-refresh").disabled)
        self.start.assert_not_called()
        self.resume.assert_not_called()
        self.complete.assert_not_called()


if __name__ == "__main__":
    unittest.main()
