"""Offline dispute lifecycle tests using only synthetic reviews and source records."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from early_winter import analyst_disputes as disputes
from early_winter.investment_research_notes import ResearchNotes

QUESTIONS = (
    "Microsoft 現時的估值是否過高？", "Microsoft 現時的股價是否存在估值泡沫？",
    "Is MSFT overvalued today?", "Is Microsoft in a valuation bubble?",
    "請問微軟目前的估值是否偏高？", "請 Microsoft 現時的估值是否過高？",
    "Please assess MSFT's current valuation.", "Is $MSFT fairly valued?",
)


def review(i, analyst, signal, question, ids, **overrides):
    return dict(dict(status="reviewed", analyst=analyst, scope="company", subject="MSFT", question=question,
                     signal=signal, review_id=f"R{i}", evidence_ids=ids, supplied_evidence_ids=ids,
                     reasoning="Funding test.", horizon_days=252), **overrides)


def source(i, *, value=None):
    data = {"cash": value if value is not None else i}
    body = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return dict(id=f"E{i}", data=data, sha256=sha256(body).hexdigest())


def pair(q1=QUESTIONS[0], q2=QUESTIONS[1]):
    return [review(1, "lynch", "bullish", q1, ["E1"]),
            review(2, "buffett", "bearish", q2, ["E2"], horizon_days=756)]


class IssueTests(unittest.TestCase):
    def test_same_issue_bilingual_and_persona_horizons(self):
        for q1 in QUESTIONS:
            for q2 in QUESTIONS:
                with self.subTest(q1=q1, q2=q2):
                    row, = disputes.evaluate(pair(q1, q2))
                    self.assertEqual((row["issue"], row["qualifier"], row["period"]), ("valuation", "", "current"))
                    self.assertEqual(row["opposing_review_ids"], ["R1", "R2"])
                    self.assertEqual([e["horizon_days"] for e in row["history"]], [252, 756])

    def test_synonyms_without_a_shared_word_threshold(self):
        for q1, q2 in (("Is operating income sufficient?", "Is operating income enough?"),
                       ("Did profits convert into cash?", "盈利是否轉化為現金？"),
                       ("Does MSFT have pricing power?", "微軟是否有定價權？"),
                       ("Is MSFT's moat durable?", "Please, is MSFT's moat durable?"),
                       ("研發支出將否回落？", "請問研發支出將否回落？")):
            with self.subTest(q1=q1):
                self.assertEqual(len(disputes.evaluate(pair(q1, q2))), 1)

    def test_no_merger_across_topics_qualifiers_entities_or_periods(self):
        for other in ("How quickly will Azure revenue grow?", "微軟的定價能力如何？", "MSFT 的盈利增長是否足夠？",
                      "Is Azure overvalued?", "Does MSFT have a durable moat?",
                      "Is MSFT overvalued relative to Nvidia?", "Is Microsoft overvalued in FY2025?",
                      "Is MSFT overvalued next year?", "微軟明年的估值是否過高？", "MSFT 長期估值是否過高？",
                      "MSFT 明年的毛利率是否過高？", "Is MSFT overvalued at $400?"):
            with self.subTest(question=other):
                self.assertEqual(disputes.evaluate(pair(q2=other)), [])
        for changes in (dict(subject="GOOG"), dict(scope="market"), dict(analyst="lynch"),
                        dict(status="failed"), dict(status="skipped"), dict(status="abstained"),
                        dict(signal="neutral"), dict(evidence_ids=[]), dict(as_of="2025-01-02")):
            reviews = pair()
            reviews[1].update(changes)
            with self.subTest(changes=changes):
                self.assertEqual(disputes.evaluate(reviews), [])

    def test_incomparable_periods_do_not_cancel_each_other(self):
        for t1, t2 in (("30 days", "90 days"), ("2025", "2026"), ("last year", "next year"),
                       ("12 months", "12 days"), ("30 trading days", "30 days")):
            with self.subTest(t1=t1, t2=t2):
                self.assertFalse(disputes.evaluate(pair("MSFT valuation " + t1, "MSFT valuation " + t2)))
        row, = disputes.evaluate(pair("MSFT valuation in 12 months", "MSFT valuation in 1 year"))
        self.assertEqual(row["period"], "12months")

    def test_stable_issue_numbers_and_multiple_sides(self):
        reviews = pair() + [review(3, "munger", "bearish", QUESTIONS[2], ["E1"]),
                            review(4, "lynch", "bearish", "營收增長", ["E3"]),
                            review(5, "buffett", "bullish", "Revenue growth", ["E1"])]
        original = deepcopy(reviews)
        first, second = disputes.evaluate(iter(reviews))
        self.assertEqual((first["dispute_id"], second["dispute_id"]), ("D1", "D2"))
        self.assertEqual(first["review_ids"], ["R1", "R2", "R3"])
        self.assertEqual(second["issue"], "revenue_growth")
        first["history"][0]["evidence_ids"].clear()
        self.assertEqual(original, reviews)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            disputes.evaluate([*reviews, reviews[-1]])


class DisputeLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.reviews = pair()
        self.evidence = {f"E{i}": source(i) for i in range(1, 6)}
        self.notes = ResearchNotes(self.evidence)
        self.rulings = []
        self.followup = review(3, "lynch", "bearish", QUESTIONS[0], ["E1","E3"],
                               reassessment_of="R1", new_evidence_ids=["E3"])
        self.args = dict(dispute_id="D1", review_ids=["R1","R2","R3"], adopt_review_id="R3",
                         evidence_ids=["E1","E2","E3"], rationale="現金增長低於原預期 [E3]。",
                         counterargument="銷售仍然增長 [E1]。", reconsider_if="營運現金恢復增長。")

    def rows(self):
        return disputes.evaluate(iter(self.reviews), self.rulings)

    def rule(self, **changes):
        return disputes.adjudicate(dict(self.args, **changes), iter(self.reviews), self.evidence,
                                   self.rulings, self.notes)

    def test_open_even_after_both_sides_agree_until_a1_rules(self):
        self.assertIsNone(disputes.definition(self.rows()))
        with self.assertRaisesRegex(ValueError, "reassessment"):
            self.rule()
        self.reviews.append(self.followup)
        row, = self.rows()
        self.assertTrue(row["material"])
        self.assertEqual(row["status"], "open")
        self.assertEqual(row["active_review_ids"], ["R2","R3"])
        self.assertEqual(row["new_evidence_ids"], ["E3"])
        tool = disputes.definition([row])
        self.assertTrue(tool["strict"])
        self.assertEqual(tool["name"], disputes.TOOL)
        self.assertEqual(set(tool["parameters"]["required"]), set(self.args))
        self.assertEqual(self.rule()["status"], "resolved")
        self.assertIsNone(disputes.definition(self.rows()))
        self.assertEqual(self.rows()[0]["resolution"]["adopt_review_id"], "R3")
        with self.assertRaises(ValueError):
            self.rule()
        self.assertEqual(len(self.rulings), 1)

    def test_invalid_reassessment_cannot_replace_an_opponent(self):
        for change in (dict(analyst="munger"), dict(reassessment_of="R2"),
                       dict(reassessment_of="R8"), dict(question="Revenue growth?"),
                       dict(subject="GOOG"), dict(status="failed"), dict(status="abstained"),
                       dict(new_evidence_ids=["E4"]), dict(evidence_ids=["E1"], new_evidence_ids=[]),
                       dict(evidence_ids=["E1","E2"], supplied_evidence_ids=["E1","E2"], new_evidence_ids=["E2"])):
            with self.subTest(change=change):
                self.reviews = pair() + [dict(self.followup, **change)]
                row, = self.rows()
                self.assertEqual(row["status"], "open")
                self.assertFalse(row["can_adjudicate"])

    def test_outside_neutral_reviewer_cannot_clear_a_dispute(self):
        self.reviews.extend([
            review(3, "munger", "neutral", QUESTIONS[1], ["E1"]),
            review(4, "munger", "neutral", QUESTIONS[1], ["E1","E4"],
                   reassessment_of="R3", new_evidence_ids=["E4"]),
        ])
        row, = self.rows()
        self.assertEqual(row["active_review_ids"], ["R1","R2"])
        self.assertFalse(row["can_adjudicate"])

    def test_additional_assessment_can_keep_the_opposing_view(self):
        self.reviews.append(dict(self.followup, signal="bullish"))
        self.assertEqual(self.rows()[0]["status"], "open")
        self.rule(adopt_review_id="R2")
        conflict, = self.rows()
        self.assertEqual(conflict["status"], "resolved")
        self.assertEqual(conflict["resolution"]["adopt_review_id"], "R2")
        self.assertEqual(conflict["history"][2]["signal"], "bullish")

    def test_later_unrelated_issue_does_not_reopen_the_ruling(self):
        self.reviews.append(self.followup)
        self.rule()
        self.reviews.append(review(4, "munger", "bullish", "MSFT cloud revenue growth?", ["E4"]))
        self.assertEqual(self.rows()[0]["status"], "resolved")
        self.reviews.append(review(5, "munger", "bullish", QUESTIONS[3], ["E4"]))
        reopened, = self.rows()
        self.assertEqual(reopened["status"], "open")
        self.assertFalse(reopened["can_adjudicate"])
        self.assertEqual(len(reopened["ruling_history"]), 1)

    def test_incomplete_cherry_picked_or_stale_decisions_are_rejected_atomically(self):
        self.reviews.append(self.followup)
        for change in (dict(dispute_id="D99"), dict(adopt_review_id="R1"), dict(adopt_review_id="R999"),
                       dict(review_ids=["R1","R3"]), dict(review_ids=["R2","R3","R1","R3"]),
                       dict(evidence_ids=["E1","E3"]), dict(evidence_ids=["E1","E2","E3","E4"]),
                       dict(rationale="使用過往現金流資料 [E1]。"), dict(rationale="[E3]"),
                       dict(counterargument="來自未知證據 [E99]。"), dict(counterargument=self.args["rationale"]),
                       dict(reconsider_if=" "), dict(status="resolved")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.rule(**change)
        self.assertEqual(self.rulings, [])
        self.assertEqual(self.notes.context()["notes"], [])

    def test_duplicate_payload_changed_receipt_and_missing_id_are_not_new_evidence(self):
        self.reviews.append(self.followup)
        for invalid in (source(3, value=1), dict(source(3), data={"cash": 9}), source(4), None):
            self.evidence["E3"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.rule()
        self.assertFalse(self.rulings)

    def test_history_replay_reopen_and_resolution_lineage(self):
        disputes.sync_notes(self.rows(), self.notes)
        disputes.sync_notes(self.rows(), self.notes)
        self.assertEqual(len(self.notes.context()["notes"]), 1)
        self.reviews.append(self.followup)
        outcome = self.rule()
        outcome["resolution"]["rationale"] = "edited"
        self.assertEqual(self.rows()[0]["status"], "resolved")
        self.reviews.append(review(4, "buffett", "bullish", QUESTIONS[1], ["E2","E4"],
                                   reassessment_of="R2", new_evidence_ids=["E4"]))
        row, = self.rows()
        self.assertEqual(row["status"], "open")
        self.assertEqual(len(row["ruling_history"]), 1)
        self.assertEqual(row["new_evidence_ids"], ["E4"])
        disputes.sync_notes([row], self.notes)
        gap1, resolved, gap2 = self.notes.context()["notes"]
        self.assertEqual(gap1["resolved_by"], [resolved["id"]])
        self.assertEqual(gap2["status"], "open")
        self.rule(review_ids=row["review_ids"], evidence_ids=row["evidence_ids"],
                  adopt_review_id="R4", rationale="營運現金再度增長 [E4]。")
        self.assertEqual(self.rows()[0]["status"], "resolved")
        replay = ResearchNotes(self.evidence)
        disputes.sync_notes(self.rows(), replay)
        self.assertEqual(replay.context(), self.notes.context())
        self.assertEqual(len(self.rows()[0]["ruling_history"]), 2)

    def test_modified_history_or_ruling_invalidates_decision(self):
        self.reviews.append(self.followup)
        self.rule()
        self.rulings[0]["counterargument"] += "edited"
        self.assertEqual(self.rows()[0]["status"], "open")
        self.rulings.clear()
        self.rule()
        self.reviews[1]["reasoning"] += "edited"
        self.assertEqual(self.rows()[0]["status"], "open")

    def test_resolving_the_note_alone_cannot_release_a_submission(self):
        disputes.sync_notes(self.rows(), self.notes)
        self.notes.record_note("resolution", "結案", evidence_ids=["E1"], status="resolved", supersedes=["N1"])
        for action in ("enter", "hold", "wait", "trim", "exit", "avoid"):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "unresolved"):
                disputes.validate_submission(dict(summary="D1 未決", recommendations=[dict(action=action)]), self.rows())

    def test_research_without_recommendation_states_each_limit(self):
        rows = self.rows() + [dict(self.rows()[0], dispute_id="D2")]
        for summary in ("", "D1 未決", "D1 resolved. D2 unresolved.", "D10 未決，D2 未決", "D1 D2 unresolved"):
            with self.subTest(summary=summary), self.assertRaisesRegex(ValueError, "explicit_limitation"):
                disputes.validate_submission(dict(summary=summary, recommendations=[]), rows)
        disputes.validate_submission(dict(summary="D1 未決，盈餘證據仍相反。", recommendations=[],
                                          no_opportunity_reason="D2 unresolved. Incompatible assumptions."), rows)
        self.reviews.append(self.followup)
        self.rule()
        disputes.validate_submission(dict(recommendations=[dict(action="wait")]), self.rows())

    def test_summary_reports_open_then_adopted_with_objection_and_invalidation(self):
        en = lambda zh, text: text
        self.assertFalse(disputes.summary([], en))
        self.assertIn("Unresolved", disputes.summary(self.rows(), en))
        self.reviews.append(self.followup)
        self.rule()
        text = disputes.summary(self.rows(), lambda zh, english: zh)
        for word in ("D1", "A1 採納 R3", "現金增長低於原預期", "銷售仍然增長", "營運現金恢復增長"):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()
