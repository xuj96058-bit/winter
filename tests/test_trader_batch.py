"""Exercise the actual local roster, activation and mandate checks in a temporary ledger."""
from datetime import timedelta
from unittest import TestCase
from unittest.mock import patch

from winter_agents import macro_paper, ndxbots_paper_desk as native, paper_mandates
from winter_agents import trader_batch as batch, vibe_paper_desk as desk

if __package__:
    from . import test_vibe_paper_desk as vibe
else:
    import test_vibe_paper_desk as vibe


class TraderBatchTests(TestCase):
    def setUp(self):
        self.env = vibe.DeskPaperOnly()
        self.addCleanup(self.env.doCleanups)
        self.env.setUp()

    def start(self, **options):
        return batch.start_all(batch.preview(), confirmed=True, **options)

    def test_no_accounts_created_implicitly(self):
        self.assertEqual(self.start(grant=True), [])
        desk.prepare_proposal(self.env.report)
        self.assertEqual(self.start(grant=True), [])

    def test_three_distinct_traders_one_request_with_no_refunding_or_grant_replacement(self):
        ndx = desk.create_ndxbots_agent("eren")
        macro = macro_paper.create()
        vibe_row = desk.prepare_realtime(self.env.report)
        rows = batch.preview()
        self.assertEqual({r["agent_id"] for r in rows}, {ndx["agent_id"], macro["agent_id"], vibe_row["agent_id"]})
        self.assertEqual([row["action"] for row in rows], ["start"] * 3)
        self.assertEqual(sum(row["needs_grant"] for row in rows), 2)
        result = batch.start_all(rows, confirmed=True, grant=True, max_usd=800, days=5, allow_short=True)
        self.assertEqual([r["status"] for r in result], ["started"] * 3)
        opened = {r["id"]: desk.get(r["id"]) for r in rows}
        for key, record in opened.items():
            self.assertEqual(record["mode"], "forward_paper")
            self.assertEqual(record["state"], "active")
            self.assertEqual(record["journal"], [])
            self.assertEqual(record["account"]["strategy_id"], record["candidate"]["id"])
            if key == macro["id"]:
                self.assertNotIn("local_mandate", record)
            else:
                m = paper_mandates.eligible(record, self.env.at)
                self.assertEqual(m["max_usd"], 800)
                self.assertEqual(m["allow_short"], key == ndx["id"])
        repeated = self.start(grant=True, max_usd=24000, days=45)
        self.assertEqual([r["status"] for r in repeated], ["unchanged"] * 3)
        self.assertEqual(opened, {k: desk.get(k) for k in opened})
        replay = batch.start_all(rows, confirmed=True, grant=True)
        self.assertEqual([r["status"] for r in replay], ["stale"] * 3)

    def test_no_grant_without_explicit_consent_and_validate_before_first_write(self):
        row = desk.create_ndxbots_agent()
        rows = batch.preview()
        with self.assertRaises(ValueError):
            batch.start_all(rows, grant=True)
        for terms in [dict(max_usd=True), dict(max_usd=float("nan")), dict(days=91), dict(allow_short=1)]:
            with self.subTest(terms=terms), self.assertRaises(ValueError):
                self.start(grant=True, **terms)
        self.assertEqual(desk.get(row["id"]), row)
        self.assertEqual(self.start()[0]["status"], "started")
        self.assertEqual(self.start()[0]["status"], "unchanged")
        self.assertNotIn("local_mandate", desk.get(row["id"]))
        self.assertEqual(self.start(grant=True)[0]["status"], "granted")
        self.assertFalse(batch.preview()[0]["allow_short"])

    def test_expiry_does_not_renew_on_plain_start_or_replay(self):
        desk.create_ndxbots_agent()
        self.start(grant=True, max_usd=300, days=1)
        rows = batch.preview()
        self.env.at += timedelta(days=1)
        self.assertEqual(batch.start_all(rows, confirmed=True, grant=True)[0]["status"], "stale")
        self.assertEqual(self.start()[0]["status"], "unchanged")
        self.assertFalse(batch.preview()[0]["authorized"])
        self.assertEqual(self.start(grant=True, max_usd=900, days=20, allow_short=True)[0]["status"], "granted")
        row, = batch.preview()
        self.assertEqual(row["max_usd"], 300)
        self.assertFalse(row["allow_short"])
        self.assertEqual(row["expires"], (self.env.at + timedelta(days=1)).isoformat())

    def test_paused_reuses_account_and_requires_new_consent(self):
        eren = desk.create_ndxbots_agent()
        macro = macro_paper.create()
        self.start(grant=True)
        for item, service in [(eren, native), (macro, macro_paper)]:
            current = desk.get(item["id"])
            service.pause(current["id"], current["revision"])
        self.env.at += timedelta(hours=1)
        self.assertEqual([row["status"] for row in self.start()], ["resumed", "resumed"])
        self.assertEqual({row["id"] for row in batch.preview()}, {eren["id"], macro["id"]})
        self.assertFalse(any(row["authorized"] for row in batch.preview()))

    def test_repeated_clock_cannot_reactivate_paused_mandate(self):
        agent = desk.create_ndxbots_agent()
        self.start(grant=True)
        funded = desk.get(agent["id"])
        paused = native.pause(agent["id"], funded["revision"])
        self.assertEqual(self.start()[0]["status"], "blocked")
        self.assertEqual(desk.get(agent["id"]), paused)
        self.env.at += timedelta(seconds=1)
        self.assertEqual(self.start()[0]["status"], "resumed")
        self.assertFalse(batch.preview()[0]["authorized"])

    def test_two_accounts_preserve_cash_and_report_plan_above_limit_without_placing_orders(self):
        eren = desk.create_ndxbots_agent()
        macro_paper.create()
        self.start(grant=True, max_usd=1000, allow_short=True)
        old = desk.get(eren["id"])
        def plan(record, _):
            record["pending"] = {"orders": [], "plan": {"legs": [{"notional": 7000.}] * 2}}
        prepared = desk._commit(eren["id"], old["revision"], {"active"}, plan)
        rows = batch.preview()
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(r["capital"] for r in rows), 40000)
        trend = next(r for r in rows if r["strategy_kind"] == "ndxbots")
        self.assertEqual((trend["largest_leg"], trend["max_usd"], trend["pending"]), (7000, 1000, 0))
        self.assertTrue(trend["allow_short"])
        result = self.start(grant=True, max_usd=7000)
        self.assertEqual([r["status"] for r in result], ["unchanged", "unchanged"])
        self.assertEqual(desk.get(eren["id"]), prepared)

    def test_mixed_blockers_and_eligible_account(self):
        native_row = desk.create_ndxbots_agent()
        macro = macro_paper.create()
        macro = macro_paper.start(macro["id"], macro["revision"], confirmed=True)
        macro_paper.set_entry_pause(macro["id"], macro["revision"], True)
        desk.prepare_realtime(self.env.report, risk_supervision=False)
        result = {r["id"]: r for r in self.start(grant=True)}
        self.assertEqual(result[native_row["id"]]["status"], "started")
        self.assertEqual({r["reason"] for r in result.values()}, {"entry_paused", "risk_off", ""})
        self.assertTrue(desk.get(macro["id"])["entry_paused"])

    def test_refuse_settling_locked_stopped_and_unreviewed(self):
        row = desk.create_ndxbots_agent()
        for changes, reason in [(dict(safety_lock=True), "safety_lock"), (dict(end_after_fill="paused"), "settling"),
                                (dict(state="stopped"), "stopped"), (dict(state="completed"), "completed"),
                                (dict(supervision_block_reason="blocked"), "safety_lock")]:
            with self.subTest(reason=reason):
                with desk._conn(True) as c:
                    c.execute("UPDATE desks SET body=?, digest=? WHERE id=?",
                              (*desk._pack(dict(row, **changes)), row["id"]))
                result, = self.start(grant=True)
                self.assertEqual((result["status"], result["reason"]), ("blocked", reason))
                self.assertIsNone(desk.get(row["id"])["account"])
        desk._propose_realtime(self.env.report)
        self.assertIn("review", {r["reason"] for r in self.start(grant=True)})

    def test_new_or_changed_agent_is_not_included(self):
        eren = desk.create_ndxbots_agent()
        rows = batch.preview()
        desk.name_agent(eren["id"], eren["revision"], "changed")
        macro = macro_paper.create()
        self.assertEqual(batch.start_all(rows, confirmed=True, grant=True)[0]["status"], "stale")
        self.assertEqual(desk.get(macro["id"]), macro)
        self.assertIsNone(desk.get(eren["id"])["account"])

    def test_failed_grant_leaves_manual_mode_and_retry_preserves_original_cash(self):
        eren = desk.create_ndxbots_agent()
        with patch.object(paper_mandates, "configure", side_effect=desk.StaleRevisionError()):
            result, = self.start(grant=True)
        self.assertEqual((result["status"], result["reason"]), ("failed", "grant_failed"))
        opened = desk.get(eren["id"])
        self.assertEqual(opened["state"], "active")
        self.assertNotIn("local_mandate", opened)
        self.assertEqual(self.start(grant=True)[0]["status"], "granted")
        self.assertEqual(desk.get(eren["id"])["account"], opened["account"])

    def test_pending_orders_stay_manual_and_recheck_risk_before_grant(self):
        account = self.env.pending(approve=False)
        pending = account["pending"]
        row, = batch.preview()
        self.assertEqual(row["awaiting_confirmation"], len(pending["orders"]))
        self.assertGreater(row["largest_leg"], 0)
        with patch.object(desk, "forward_risk_notice", return_value="blocked"):
            self.assertEqual(self.start(grant=True)[0]["status"], "failed")
        self.assertEqual(desk.get(row["id"]), account)
        self.assertEqual(self.start(grant=True)[0]["status"], "granted")
        self.assertEqual(desk.get(row["id"])["pending"], pending)
