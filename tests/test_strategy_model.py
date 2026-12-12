import json
from datetime import date, timedelta
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents.coordinator import Coordinator
from winter_agents import chat_ui
from winter_agents.strategy_model import assist_draft
from winter_agents.strategy_rules import draft_strategy


IDEA = "回測 NVDA，把當天高低價之間想成一把尺，收市落在上方區域就買入，連跌兩天後賣出。"
ANSWER = "收市要在這把尺的最高四分之一，也就是至少 75%。"
QUESTION = "收市要位於當日高低區間的最高多少百分比？"
PROPOSE = {"status": "ready", "question": "", "entry": "(close - low) / (high - low) >= 0.75", "exit": "KEEP",
           "coverage": [{"turn": 1, "quote": IDEA.split("，連跌")[0], "applies_to": "entry"},
                        {"turn": 1, "quote": "連跌兩天後賣出。", "applies_to": "exit"},
                        {"turn": 2, "quote": ANSWER, "applies_to": "entry"}]}


def response(answer):
    return {"status": "completed", "usage": {"input_tokens": 80, "output_tokens": 40}, "output": [
        {"type": "function_call", "name": "propose_strategy_rules", "call_id": "call_test",
         "arguments": json.dumps(answer, ensure_ascii=False)}]}


class ModelDraftTests(unittest.TestCase):
    def setUp(self):
        symbols = patch("winter_agents.strategy_rules.available_symbols", return_value=["NVDA", "SPY"])
        symbols.start()
        self.addCleanup(symbols.stop)

    def test_model_question_grounded_formula_exact_confirmation_and_execution(self):
        first = date(2026, 6, 1)
        days = [(first + timedelta(days=i)).isoformat() for i in range(24) if (first + timedelta(days=i)).weekday() < 5]
        def history(symbol, cutoff, language, *, extra_fields=()):
            rows = {}
            for i, day in enumerate(days):
                price = 100 + (0, 2, 4, 3, 1)[i % 5] if symbol == "NVDA" else 100
                rows[day] = {"date": day, "open": price, "close": price, "dividend": 0,
                             "high": price + 1, "low": price - (5 if i % 5 == 2 else 1)}
            return rows, {"symbol": symbol, "sha256": "unit-test"}
        prices = patch("winter_agents.a3._history", side_effect=history)
        prices.start()
        self.addCleanup(prices.stop)
        with TemporaryDirectory() as tmp:
            c = Coordinator(tmp, start_worker=False)
            self.addCleanup(c.close)
            cid = c.create_conversation()["id"]
            def send(text, **kwargs):
                job = c.submit(cid, text, as_of="2026-11-13", **kwargs)
                c.run_once()
                result = c.get_job(job["id"])
                self.assertEqual(result["status"], "completed", result.get("error"))
                return result["result"]
            ask = {"status": "clarify", "question": QUESTION, "entry": "", "exit": "", "coverage": []}
            with patch("early_winter.workbench.chat._post_json", side_effect=[response(ask), response(PROPOSE)]) as post:
                draft = send(IDEA, strategy_api_key="test-session-credential", options={"allow_paid": True})["strategy_draft"]
                self.assertEqual((draft["status"], draft["message"]), ("clarify", QUESTION))
                self.assertFalse(any(m.get("can_confirm") for m in c.list_messages(cid)))
                reviewed = send(ANSWER, strategy_api_key="test-session-credential", options={"allow_paid": True})["strategy_draft"]
                self.assertEqual((reviewed["status"], reviewed["draft_source"]), ("ready", "model"), reviewed["message"])
                self.assertIn("high - low", reviewed["spec"]["entry"]["expr"])
                self.assertEqual(reviewed["spec"]["exit"]["expr"], "all_true(close < lag(close, 1), 2)")
                self.assertEqual(reviewed["model_usage"]["input_tokens"], 80)
                self.assertEqual(c.workflow.snapshot()["versions"], [])
                transcript = json.loads(post.call_args.args[1]["input"])
                self.assertEqual(transcript["reader_turns"], [IDEA, ANSWER])
                self.assertEqual(transcript["previous_question"], QUESTION)
                self.assertNotIn("test-session-credential", post.call_args.args[1]["input"])
                self.assertNotIn("test-session-credential", json.dumps(c.list_messages(cid)))
                result = send("確認回測", options={"confirm_draft_id": reviewed["draft_job_id"], "allow_paid": False})["a3"]
                self.assertEqual(result["rule_spec"], reviewed["spec"])
                self.assertTrue(result["full"]["fills"])
                self.assertEqual(post.call_count, 2)

    def test_malformed_or_uncovered_conditions_and_low_budget_cannot_be_confirmed(self):
        draft = draft_strategy(IDEA)
        draft["source_turns"] = [IDEA, ANSWER]
        self.assertEqual(draft["status"], "clarify")
        previous = {"draft_source": "model"}
        for invalid in [dict(PROPOSE, coverage=PROPOSE["coverage"][1:]),
                        dict(PROPOSE, entry="lag(close, -1) > close"),
                        dict(PROPOSE, entry="portfolio.cash > 0")]:
            with self.subTest(invalid=invalid), patch("early_winter.workbench.chat._post_json", return_value=response(invalid)):
                result = assist_draft(ANSWER, previous, draft, api_key="test-session-credential", output_language="en")
                self.assertEqual((result["spec"], result["status"]), (None, "clarify"))
        with patch("early_winter.workbench.chat._post_json") as transport:
            result = assist_draft(ANSWER, previous, dict(draft, _draft_budget_usd=0.001),
                                  api_key="test-session-credential", output_language="en")
            self.assertEqual(result["status"], "clarify")
            transport.assert_not_called()

    def test_desktop_forwards_only_reader_entered_openai_key_for_strategy_drafting(self):
        for provider, entered, options, expected in (
                ("openai", "reader-test", {"allow_paid": True}, "reader-test"),
                ("openai", "reader-test", {}, None),
                ("openai", "", {"allow_paid": True}, None),
                ("anthropic", "other-provider-test", {"allow_paid": True}, None),
                ("openai", "reader-test", {"allow_paid": False}, None),
                ("openai", "reader-test", {"allow_paid": True, "confirm_draft_id": "job-1"}, None)):
            state = {"ai_provider": provider, "ai_api_key": entered}
            with self.subTest(provider=provider, options=options), patch.object(chat_ui, "st", session_state=state), \
                    patch.object(chat_ui, "_api") as api:
                chat_ui._send("chat-test", {"question": "draft", "route": "a3", "options": options}, research_key="ambient-test")
                self.assertEqual(api.call_args.kwargs.get("strategy_key"), expected)
                self.assertNotIn("reader-test", json.dumps(api.call_args.args))
