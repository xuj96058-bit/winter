import unittest
from copy import deepcopy
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from early_winter.analyst_roster import ANALYST_PROFILES, review_with_analyst
from early_winter.hedge_analyst import supported_abstention


PACKET = {
    "ticker": "ACME", "topic": "Has the company's earnings quality improved?",
    "as_of": "2026-02-05T12:00:00Z",
    "sources": [
        {"id": "E1", "available_at": "2026-02-04", "content": "Quarterly earnings rose 12%."},
        {"id": "E2", "available_at": "2026-02-05T09:00:00Z", "content": "Revenue rose 6%."},
        {"id": "E3", "available_at": "2026-02-06", "content": "Cash conversion will be updated."},
    ],
}
REQUEST = {
    "question": "How did operating cash flow compare with profit growth?",
    "reconsider_if": "A cash shortfall persisting over two fiscal periods would weaken my assessment.",
    "evidence_ids": ["E1"],
}
REPLY = {
    "signal": "neutral", "confidence": 47, "reasoning": "Earnings rose, but cash collection is unclear [E1].",
    "evidence_ids": ["E1"],
}


class PersonaFollowUpTests(unittest.TestCase):
    def review(self, analyst, reply):
        def completion(system, user, *, stage):
            self.assertIn("follow_up", system)
            self.assertIn("reconsider_if", system)
            self.assertNotIn("E3", user)
            return reply

        return review_with_analyst(analyst, PACKET, completion=completion)

    def test_the_same_request_is_available_from_every_persona_route(self):
        for analyst in ANALYST_PROFILES:
            with self.subTest(analyst=analyst):
                reviewed = self.review(analyst, {**REPLY, "follow_up": deepcopy(REQUEST)})
                self.assertEqual(reviewed["status"], "reviewed")
                self.assertEqual(reviewed["follow_up"], REQUEST)

                # Abstention is usable even when the model supplied no numeric signal.
                result = self.review(analyst, {"abstained": True, "reasoning": REPLY["reasoning"],
                                               "evidence_ids": ["E1"], "follow_up": REQUEST})
                self.assertTrue(supported_abstention(result))
                self.assertEqual(result["follow_up"], REQUEST)

    def test_malformed_questions_do_not_invalidate_the_review_or_get_forwarded(self):
        for request in (None, {}, {"question": "Check cash"},
                        {**REQUEST, "evidence_ids": []}, {**REQUEST, "evidence_ids": ["E2"]},
                        {**REQUEST, "evidence_ids": ["E3"]}, {**REQUEST, "evidence_ids": [{}]},
                        {**REQUEST, "question": "Check cash [E2]"},
                        {**REQUEST, "reconsider_if": " "}, {**REQUEST, "reconsider_if": "E1"},
                        {**REQUEST, "question": "x" * 421}):
            with self.subTest(request=request):
                result = self.review("lynch", {**REPLY, "follow_up": request})
                self.assertNotIn("follow_up", result)
                self.assertEqual(result["status"], "reviewed")

    def test_an_invalid_parent_review_cannot_request_more_research(self):
        result = self.review("lynch", {**REPLY, "evidence_ids": ["E3"], "follow_up": REQUEST})
        self.assertNotIn("follow_up", result)
        self.assertEqual(result["reason"], "missing_or_invalid_evidence_ids")

    def test_an_existing_reply_without_a_request_remains_valid(self):
        result = self.review("buffett", REPLY)
        self.assertNotIn("follow_up", result)
        self.assertEqual(result["status"], "reviewed")


if __name__ == "__main__":
    unittest.main()
