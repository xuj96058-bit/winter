"""News tools through the actual model parser/runner; all remote I/O is fake."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]
from early_winter.workbench import chat, chat_news, task_runner
from early_winter.workbench.task_tools import ResearchTools
from memory_training.knowledge_store import KnowledgeStore

KEY = "synthetic-not-real-financial-news-key"
ARGS = {"query": "semiconductor earnings", "symbols": ["NVDA"], "limit": 3}
SOURCE = {"source_id": "fixture-news-1", "title": "Synthetic chip earnings update",
    "text": "Synthetic evidence: revenue grew, but cash conversion weakened.",
    "url": "https://finance.yahoo.com/news/synthetic-chip-update-1.html", "provider": "yahoo",
    "published_at": "2026-11-14T10:00:00Z", "available_at": "2026-11-15T01:00:00Z",
    "retrieved_at": "2026-11-15T01:00:00Z", "content_scope": "summary"}
RESULT = {"status": "ok", "sources": [SOURCE], "provider_status": {"yahoo": {"status": "ok"}},
          "effective_as_of": "2026-11-15T01:00:00Z"}


def tool_response(name="search_financial_news", arguments=None, call="call_news"):
    return {"status": "completed", "output": [{"type": "function_call", "id": "fc_" + call,
        "call_id": call, "name": name, "arguments": json.dumps(arguments or ARGS), "status": "completed"}]}


class AgentNewsTests(unittest.TestCase):
    def setUp(self):
        self.network = patch("socket.socket.connect", side_effect=AssertionError("No external I/O"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def test_plain_translation_and_old_book_questions_have_zero_news_calls(self):
        planner, searcher = Mock(), Mock()
        final = Mock(return_value={"text": "普通回答"})
        for question in ("解釋現金流量表", "翻譯這段最新股票新聞", "請解釋甲書的趨勢條件", "今天股票如何，不要上網搜尋"):
            chat_news.complete_chat_with_news("openai", "gpt-6.1-sol", KEY,
                [{"role": "user", "content": question}], model_step=planner,
                news_searcher=searcher, finalizer=final)
        planner.assert_not_called()
        searcher.assert_not_called()
        self.assertEqual(final.call_count, 4)

    def test_shared_search_key_precedence_and_legacy_migration_never_use_openai_key(self):
        from early_winter.workbench import news_controls
        state = {}
        with patch.object(news_controls.st, "session_state", state):
            self.assertEqual(news_controls.effective_news_search_key("openai", KEY, environment_key=lambda _: ""), "")
            self.assertEqual(news_controls.effective_news_search_key("openai", KEY, environment_key=lambda _: "env-xai"), "env-xai")
            self.assertEqual(news_controls.effective_news_search_key("xai", "selected-xai", environment_key=lambda _: "env-xai"), "selected-xai")
            state[news_controls.SESSION_KEY] = "manual-xai"
            self.assertEqual(news_controls.effective_news_search_key("openai", KEY, environment_key=lambda _: "env-xai"), "manual-xai")
        state = {"research_task_search_key": "legacy-xai"}
        with patch.object(news_controls.st, "session_state", state):
            self.assertEqual(news_controls.effective_news_search_key("openai", KEY, environment_key=lambda _: ""), "legacy-xai")
            del state["research_task_search_key"]
            self.assertEqual(news_controls.effective_news_search_key("openai", KEY, environment_key=lambda _: ""), "legacy-xai")

    def test_native_tool_selection_then_real_chat_final_preserves_context_and_dates(self):
        requests = []
        def post(endpoint, payload, headers):
            requests.append(deepcopy(payload))
            self.assertEqual(payload["model"], "gpt-6.1-sol")
            if len(requests) == 1:
                self.assertTrue(endpoint.endswith("/responses"))
                self.assertEqual(payload["tools"][0]["name"], "search_financial_news")
                self.assertNotIn("private-experiment", json.dumps(payload))
                return tool_response()
            self.assertTrue(endpoint.endswith("/chat/completions"))
            system = payload["messages"][0]["content"]
            self.assertIn("private-experiment", system)
            self.assertIn(SOURCE["text"], system)
            self.assertIn(SOURCE["published_at"], system)
            self.assertIn("相鄰句子", system)
            return {"choices": [{"finish_reason": "stop", "message": {"content": "營收增長，但現金轉換轉弱。[新聞1] 建議先小幅配置並追蹤現金流。"}}]}
        broker = Mock(return_value=deepcopy(RESULT))
        with patch.object(chat, "_post_json", side_effect=post):
            reply = chat_news.complete_chat_with_news("openai", "gpt-6.1-sol", KEY,
                [{"role": "user", "content": "查一下 NVDA 最新新聞並提出投資建議"}],
                {"experiment_context": "private-experiment"}, news_searcher=broker, search_api_key="")
        self.assertEqual(len(requests), 2)
        broker.assert_called_once()
        self.assertEqual(broker.call_args.kwargs["symbols"], ["NVDA"])
        self.assertEqual(reply["news_lookup_count"], 1)
        self.assertIn(SOURCE["url"], reply["text"])
        self.assertIn(SOURCE["published_at"], reply["text"])
        self.assertNotIn(KEY, json.dumps(reply))

    def test_bound_and_failed_lookup_do_not_retry_or_invent_sources(self):
        planner = Mock(return_value={"kind": "tool", "name": "search_financial_news",
            "arguments": {**ARGS, "symbols": ["NVDA", "AMD", "INTC"]}})
        broker, final = Mock(), Mock()
        with self.assertRaises(chat.ChatError):
            chat_news.complete_chat_with_news("openai", "gpt-6.1-sol", KEY,
                [{"role": "user", "content": "查最新股票新聞"}], model_step=planner,
                news_searcher=broker, finalizer=final)
        broker.assert_not_called()
        planner.return_value["arguments"] = ARGS
        broker.side_effect = RuntimeError("synthetic-secret-provider-body")
        final.return_value = {"text": "本次未取得新證據，先按已有方法評估。"}
        reply = chat_news.complete_chat_with_news("openai", "gpt-6.1-sol", KEY,
            [{"role": "user", "content": "查最新股票新聞"}], model_step=planner,
            news_searcher=broker, finalizer=final)
        broker.assert_called_once()
        self.assertEqual(reply["news_sources"], [])
        self.assertEqual(reply["news_status"], "unavailable")
        self.assertNotIn("synthetic-secret", json.dumps(final.call_args.args))

    def test_unknown_news_citation_is_rejected(self):
        with self.assertRaises(chat.ChatError):
            chat_news._attach_receipts("假的引用。[新聞99]", chat_news._source_rows(RESULT))

    def test_model_can_decline_news_lookup_after_routing(self):
        broker = Mock()
        final = Mock(return_value={"text": "這是方法解釋，不需要最新新聞。"})
        chat_news.complete_chat_with_news("openai", "gpt-6.1-sol", KEY,
            [{"role": "user", "content": "最近讀到股票估值方法，請解釋方法"}],
            model_step=Mock(return_value={"kind": "final", "text": "不需要搜尋"}),
            news_searcher=broker, finalizer=final)
        broker.assert_not_called()
        final.assert_called_once()

    def test_investment_judgement_routes_but_financial_education_does_not(self):
        for question in ("半導體板塊怎麼看", "半導體你怎麽看？", "你推薦哪些板塊？", "半導體未來三個月值得買嗎", "What is the stock sector outlook?"):
            self.assertTrue(chat_news.needs_financial_news(question), question)
        self.assertFalse(chat_news.needs_financial_news("解釋股票本益比的計算方式"))

    def test_unknown_publication_is_not_displayed_as_article_date(self):
        raw = {**SOURCE, "id": "broker-stable-id", "publication_status": "unknown",
            "publication_basis": "summary_created_at_acquisition", "original_published_at": None}
        raw.pop("source_id")
        rows = chat_news._source_rows({"sources": [raw]})
        self.assertEqual(rows[0]["source_id"], "broker-stable-id")
        reply = chat_news._attach_receipts("搜尋摘要。[新聞1]", rows)
        self.assertIn("原文發布時間未確認，摘要取得", reply)
        self.assertNotIn(SOURCE["published_at"], reply)

    def test_full_context_reports_that_no_news_was_attached(self):
        final = Mock(return_value={"text": "附上資料已滿，本次未使用新聞。"})
        reply = chat_news.complete_chat_with_news("openai", "gpt-6.1-sol", KEY,
            [{"role": "user", "content": "查最新股票新聞"}], {"experiment_context": "x" * 29950},
            model_step=Mock(return_value={"kind": "tool", "name": "search_financial_news", "arguments": ARGS}),
            news_searcher=Mock(return_value=deepcopy(RESULT)), finalizer=final)
        self.assertEqual(reply["news_sources"], [])
        self.assertEqual(reply["news_status"], "context_limit")
        self.assertEqual(final.call_args.args[4]["financial_news"]["status"], "context_limit")

    def test_research_runner_native_tool_to_cited_draft_and_read_is_inert(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as temporary:
            knowledge = KnowledgeStore(Path(temporary) / "knowledge.db")
            broker = Mock(return_value=deepcopy(RESULT))
            requests = []
            def post(endpoint, payload, headers):
                requests.append(deepcopy(payload))
                if len(requests) == 1:
                    return tool_response()
                receipt = next(item for item in payload["input"] if item.get("type") == "function_call_output")
                evidence = json.loads(receipt["output"])["evidence"][0]
                self.assertEqual(evidence["published_at"], SOURCE["published_at"])
                identifier = evidence["id"]
                return tool_response("save_research_result", {"title": "Synthetic recommendation",
                    "text": f"營收改善但須追蹤現金轉換，建議條件式配置。[{identifier}]",
                    "citations": [identifier], "gaps": ["未核對完整財報。"]}, "save_news")
            def factory(*args, **kwargs):
                return ResearchTools(*args, **kwargs, financial_news_searcher=broker)
            with patch.object(chat, "_post_json", side_effect=post):
                task = task_runner.start_task(knowledge, "查 NVDA 最新新聞並提出投資建議",
                    provider_id="openai", model="gpt-6.1-sol", api_key=KEY,
                    financial_news_enabled=True, search_api_key="synthetic-news-search-secret",
                    background=False, tools_factory=factory)
                self.assertEqual(task["status"], "completed", task)
                self.assertEqual(task["search_calls"], 1)
                self.assertEqual(task["steps_used"], 3)
                source = task["result"]["sources"][0]
                self.assertEqual(source["url"], SOURCE["url"])
                self.assertEqual(source["published_at"], SOURCE["published_at"])
                for _ in range(2):
                    task_runner.get_task(knowledge, task["id"])
                    task_runner.list_tasks(knowledge)
            self.assertEqual(len(requests), 2)
            broker.assert_called_once()
            self.assertIsNone(broker.call_args.kwargs["as_of"])
            self.assertEqual(broker.call_args.kwargs["search_api_key"], "synthetic-news-search-secret")
            self.assertNotIn("synthetic-news-search-secret", json.dumps(task))
            self.assertNotIn(b"synthetic-news-search-secret", knowledge.path.read_bytes())

    def test_historical_task_retains_cutoff_and_shared_search_budget(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as temporary:
            tools = ResearchTools(KnowledgeStore(Path(temporary) / "knowledge.db"), source_ids=[],
                as_of="2020-01-01T00:00:00Z", financial_news_enabled=True,
                financial_news_searcher=Mock(return_value={"sources": [], "status": "empty"}))
            tools.execute("search_financial_news", ARGS)
            self.assertEqual(tools._financial_news_searcher.call_args.kwargs["as_of"], "2020-01-01T00:00:00+00:00")
            tools.execute("search_financial_news", {**ARGS, "query": "second public query"})
            last = tools.execute("search_financial_news", {**ARGS, "query": "third public query"})
            self.assertEqual(last["status"], "unavailable")
            self.assertEqual(tools._financial_news_searcher.call_count, 2)


if __name__ == "__main__":
    unittest.main()
