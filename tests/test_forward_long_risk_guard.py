"""The gate is tested without a live or simulated account, writes, or quotes."""
import sqlite3
import unittest
from unittest.mock import patch
from winter_agents import vibe_paper_desk as desk


class ForwardLongRiskGuardTests(unittest.TestCase):
    def prepare(self):
        self.record = dict(candidate={"factor_id":"academic_high52w"}, state="passed", revision=1, review={"limits":{}})
        self.enterContext(patch.object(desk, "get", return_value=self.record))
        self.enterContext(patch.object(desk, "_verified"))
        self.assess=self.enterContext(patch.object(desk.risk,"assess",return_value=self.record["review"]))
        self.quotes=self.enterContext(patch.object(desk.quotes,"latest",side_effect=AssertionError("no quotes")))
        self.account=self.enterContext(patch.object(desk.book,"initial_forward",side_effect=AssertionError("no account")))

    def test_saved_long_failure_prevents_new_forward_account(self):
        self.prepare()
        with patch.object(desk,"forward_risk_notice",return_value="long review exceeded") as gate, patch.object(desk,"_commit") as commit:
            with self.assertRaisesRegex(ValueError,"long review exceeded"):
                desk.authorize("fixture","forward_paper",1,confirmed=True)
        gate.assert_called_once_with(self.record["candidate"])
        commit.assert_not_called()
        self.assess.assert_not_called()
        self.account.assert_not_called()

    def test_unreadable_evidence_blocks_before_any_state_change(self):
        self.prepare()
        with patch("winter_agents.long_risk_review.forward_block_reason",side_effect=sqlite3.DatabaseError("invalid")),patch.object(desk,"_commit") as commit:
            with self.assertRaisesRegex(ValueError,"Cannot verify long-history"):
                desk.authorize("fixture","forward_paper",1,confirmed=True)
        commit.assert_not_called()
        self.quotes.assert_not_called()

    def test_rechecks_after_assessing_the_old_short_report(self):
        self.prepare()
        with patch.object(desk,"forward_risk_notice",side_effect=["","updated long review exceeded"]),patch.object(desk,"_commit",side_effect=lambda k,r,s,fn:fn(self.record,None)):
            with self.assertRaisesRegex(ValueError,"updated long review exceeded"):
                desk.authorize("fixture","forward_paper",1,confirmed=True)
        self.quotes.assert_not_called()
        self.account.assert_not_called()
