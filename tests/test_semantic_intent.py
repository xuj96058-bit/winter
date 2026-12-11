"""Exercise the actual Responses request and parser with a synthetic, local transport."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from winter_agents import intent


class SemanticIntentTests(unittest.TestCase):
    def setUp(self):
        engine = Path(intent.__file__).resolve().parents[1] / "engine"
        self.enterContext(patch.object(sys, "path", [str(engine / "src"), str(engine),
                                                    str(engine / "vendor/ndxbots/src"), *sys.path]))
        self.key = "test-only-credential"
        self.decision = dict(intent="research", reason="詢問按月投入的時機。",
                             question="", reference_job_id="", followup=False, answer="")

    def response(self, decision, usage=None):
        return {"status": "completed", "output": [
            {"type": "function_call", "call_id": "call_classify", "name": "classify_winter_request",
             "arguments": json.dumps(decision, ensure_ascii=False)}], "usage": usage}

    def classify(self, history=(), **kwargs):
        return intent.classify_intent("每次出糧留少少擺落去，依家開始點睇？", history, self.key,
                                      max_usd=kwargs.get("max_usd", intent.ROUTER_RESERVE_USD))

    def test_context_includes_only_selected_recent_metadata_and_cleaned_user_text(self):
        secret = self.key
        history = [
            {"job_id": "oldest", "question": "irrelevant"},
            {"job_id": "prev", "question": "早前問的是美股", "has_report": True, "body": "private report"},
            {"job_id": "clarify", "question": secret, "clarification": "想看哪個市場？",
             "intent": "clarify", "options": {"api_key": secret}},
        ]
        data = self.response(self.decision, {"input_tokens": 500, "output_tokens": 90})
        with patch.object(intent, "_post", return_value=data) as send:
            result = self.classify(history)
        self.assertEqual(result["intent"], "research")
        self.assertAlmostEqual(result["cost_usd"], 0.00215)
        body, key = send.call_args.args
        self.assertEqual(key, secret)
        self.assertNotIn(secret.encode(), body)
        self.assertNotIn(b"private report", body)
        payload = json.loads(body)
        self.assertFalse(payload["store"])
        self.assertEqual(payload["tools"][0]["name"], "classify_winter_request")
        self.assertTrue(payload["tools"][0]["strict"])
        context = json.loads(payload["input"])
        self.assertEqual([r["job_id"] for r in context["recent_turns"]], ["prev", "clarify"])
        self.assertIn("出糧", context["current_request"])
        self.assertEqual(context["recent_turns"][1]["clarification"], "想看哪個市場？")
        self.assertTrue(context["recent_turns"][0]["has_report"])

    def test_reference_to_earlier_turn_and_bounded_unknown_usage(self):
        decision = dict(self.decision, intent="sources", reason="查看先前研報的來源。",
                        reference_job_id="prev", followup=True)
        with patch.object(intent, "_post", return_value=self.response(decision)):
            result = self.classify([{"job_id": "prev", "has_report": True}])
        self.assertEqual(result["reference_job_id"], "prev")
        self.assertGreater(result["cost_usd"], 0)
        self.assertLessEqual(result["cost_usd"], intent.ROUTER_RESERVE_USD)

    def test_invalid_response_is_never_retried_or_accepted_as_authority(self):
        for decision in (dict(self.decision, reference_job_id="other-chat", followup=True),
                         dict(self.decision, intent="order_executed"),
                         dict(self.decision, intent="clarify"),
                         dict(self.decision, question="額外問句"),
                         dict(self.decision, followup="true")):
            with self.subTest(decision=decision):
                with patch.object(intent, "_post", return_value=self.response(decision)) as send:
                    with self.assertRaises(intent.IntentUnavailable) as caught:
                        self.classify()
                send.assert_called_once()
                self.assertGreater(caught.exception.cost_usd, 0)

    def test_small_budget_prevents_submission_timeout_remains_reserved(self):
        with patch.object(intent, "_post", side_effect=TimeoutError(self.key)) as send:
            with self.assertRaises(intent.IntentUnavailable) as skipped:
                self.classify(max_usd=0.001)
            self.assertEqual(skipped.exception.cost_usd, 0)
            send.assert_not_called()
            with self.assertRaises(intent.IntentUnavailable) as timeout:
                self.classify()
            self.assertNotIn(self.key, str(timeout.exception))
            self.assertGreater(timeout.exception.cost_usd, 0)
            self.assertLessEqual(timeout.exception.cost_usd, intent.ROUTER_RESERVE_USD)
            send.assert_called_once()
