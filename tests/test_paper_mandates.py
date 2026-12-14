"""Local-only mandate integration with real desks, fake prices, clocks and temporary ledgers."""
from datetime import datetime
from unittest import TestCase
from unittest.mock import patch

from winter_agents import ndxbots_agent_scan as scans, ndxbots_intraday_quotes as quotes
from winter_agents import ndxbots_paper_desk as native, paper_mandates as mandates, vibe_paper_desk as desk

if __package__:
    from . import test_ndxbots_paper_desk as eren, test_vibe_paper_desk as vibe
else:
    import test_ndxbots_paper_desk as eren
    import test_vibe_paper_desk as vibe


def enable(record, **options):
    return mandates.configure(record["id"], record["revision"], enabled=True, confirmed=True, **options)


def revoke(record):
    return mandates.configure(record["id"], record["revision"], enabled=False)


class NativeMandates(TestCase):
    def setUp(self):
        self.env = eren.LocalNativeAccount()
        self.addCleanup(self.env.doCleanups)
        self.env.setUp()

    def propose(self, *, short=False):
        def plan(*args, **kwargs):
            result = self.env.preview(*args, **kwargs)
            if short:
                result["result"]["plan"]["legs"][0]["side"] = -1
            return result
        with patch.object(scans, "make_preview", side_effect=plan):
            native.update(self.env.key)
        self.env.clock(eren.MON, "10:00:05")
        return native.update(self.env.key)

    def settle(self):
        self.env.clock(eren.MON, "10:02:10")
        return native.update(self.env.key)

    def test_auto_entry_requires_next_completed_minute_and_is_idempotent(self):
        enable(self.env.r, max_usd=1000)
        r = self.propose()
        [order] = r["pending"]["orders"]
        self.assertEqual(order["status"], "approved")
        self.assertEqual(order["approved_at"], order["created_at"])
        self.assertEqual(order["paper_authority"], desk._hash(r["local_mandate"]))
        self.env.clock(eren.MON, "10:01:59")
        self.assertFalse(native.update(self.env.key)["journal"])
        self.assertEqual(self.settle()["account"]["positions"], {"US.A": 10})
        self.assertEqual(len(self.settle()["journal"]), 1)

    def test_no_auto_short_by_default(self):
        enable(self.env.r)
        [order] = self.propose(short=True)["pending"]["orders"]
        self.assertEqual(order["side"], "SELL")
        self.assertEqual(order["status"], "awaiting_confirmation")
        self.assertFalse(self.settle()["journal"])

    def test_short_requires_explicit_scope(self):
        enable(self.env.r, allow_short=True)
        [order] = self.propose(short=True)["pending"]["orders"]
        self.assertEqual(order["status"], "approved")
        self.assertEqual(self.settle()["account"]["positions"], {"US.A": -10})

    def test_size_limit_and_no_retroactive_grant(self):
        enable(self.env.r, max_usd=999)
        r = self.propose()
        [order] = r["pending"]["orders"]
        self.assertEqual(order["status"], "awaiting_confirmation")
        r = enable(r, max_usd=5000)
        self.assertEqual(r["pending"]["orders"], [order])
        self.assertFalse(self.settle()["journal"])

    def test_fill_rechecks_opening_price_against_limit(self):
        enable(self.env.r, max_usd=1000)
        self.propose()

        def gap(*args, **kwargs):
            series = self.env.bars(*args, **kwargs)
            series["US.A"][-1].update(high=101., open=101.)
            return series
        with patch.object(quotes, "fetch_bars", side_effect=gap):
            r = self.settle()
        self.assertFalse(r["journal"])
        self.assertEqual(r["pending"]["orders"][0]["status"], "blocked")

    def test_revoke_and_stale_revision(self):
        enabled = enable(self.env.r)
        r = self.propose()
        with self.assertRaises(ValueError):
            revoke(enabled)
        r = revoke(r)
        self.assertNotIn("local_mandate", r)
        self.assertEqual(r["pending"]["orders"][0]["status"], "expired")
        self.assertFalse(self.settle()["journal"])

    def test_old_manual_order_stays_manual_and_survives_revocation(self):
        r = self.propose()
        [order] = r["pending"]["orders"]
        r = enable(r)
        self.assertEqual(r["pending"]["orders"], [order])
        r = native.confirm_order(self.env.key, r["revision"], order["id"], confirmed=True)
        revoke(r)
        self.assertEqual(self.settle()["account"]["positions"], {"US.A": 10})

    def test_paused_or_resumed_account_requires_new_approval(self):
        r = enable(self.env.r)
        self.env.clock("2026-12-06", "14:00:05")
        r = native.pause(self.env.key, r["revision"])
        self.assertIsNone(mandates.eligible(r, self.env.at))
        r = native.resume(self.env.key, r["revision"], confirmed=True)
        self.assertIsNone(mandates.eligible(r, self.env.at))
        self.assertEqual(self.propose()["pending"]["orders"][0]["status"], "awaiting_confirmation")

    def test_confirmation_expiry_and_binding(self):
        r = self.env.r
        with self.assertRaises(ValueError):
            mandates.configure(r["id"], r["revision"], enabled=True)
        for options in [dict(max_usd=float("nan")), dict(max_usd=True), dict(max_usd=0),
                        dict(days=91), dict(days=1.5), dict(allow_short=1)]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                enable(r, **options)
        r = enable(r, days=1)
        self.assertIsNone(mandates.eligible(r, datetime.fromisoformat(r["local_mandate"]["expires"])))
        for change in [dict(id="different"), dict(candidate={"id":"other"}), dict(safety_lock=True),
                       dict(risk_supervision=False), dict(mode="historical_replay")]:
            with self.subTest(change=change):
                self.assertIsNone(mandates.eligible(dict(r, **change), self.env.at))


class VibeMandates(TestCase):
    def setUp(self):
        self.env = vibe.DeskPaperOnly()
        self.addCleanup(self.env.doCleanups)
        self.env.setUp()
        self.record = self.env.open_account()

    def settle(self, record):
        self.env.time(vibe.MON, 22)
        return self.env.update(record)["journal"][-1]

    def test_legacy_record_and_post_open_revoke(self):
        self.assertNotIn("strategy_kind", self.record)
        r = self.env.update(enable(self.record, max_usd=40000))
        self.assertTrue(all(order["approved_at"] for order in r["pending"]["orders"]))
        self.env.time(vibe.MON, 16)
        r = revoke(r)
        self.assertNotIn("local_mandate", r)
        self.assertEqual(len(self.settle(r)["fills"]), 3)

    def test_expiry_before_open_no_retroactive_authorization(self):
        r = self.env.update(enable(self.record, max_usd=40000, days=1))
        r = enable(r, max_usd=40000, days=7)
        self.assertFalse(any(o["approved_at"] for o in r["pending"]["orders"]))
        self.assertEqual(self.settle(r)["fills"], [])

    def test_supervision_toggle_invalidates_auto_and_restores_manual_path(self):
        r = self.env.update(enable(self.record, max_usd=40000))
        r = desk.set_risk_supervision(r["id"], r["revision"], False)
        self.assertNotIn("local_mandate", r)
        self.assertFalse(any(o["approved_at"] for o in r["pending"]["orders"]))
        with self.assertRaises(ValueError):
            enable(r, max_usd=40000)
        r = desk.set_risk_supervision(r["id"], r["revision"], True)
        self.assertNotIn("local_mandate", r)
        first = r["pending"]["orders"][0]
        r = desk.confirm_order(r["id"], r["revision"], first["id"], confirmed=True)
        [fill] = self.settle(r)["fills"]
        self.assertEqual(fill["order_id"], first["id"])

    def test_size_and_long_only_and_risk_recheck(self):
        with self.assertRaises(ValueError):
            enable(self.record, allow_short=True)
        with patch.object(desk, "forward_risk_notice", return_value="blocked"), self.assertRaises(ValueError):
            enable(self.record)
        r = self.env.update(enable(self.record, max_usd=100))
        self.assertFalse(any(o["approved_at"] for o in r["pending"]["orders"]))
        self.assertEqual(self.settle(r)["fills"], [])

    def test_open_gap_caps_and_frozen_order_terms(self):
        r = self.env.update(enable(self.record, max_usd=33500))
        order = r["pending"]["orders"][0]
        self.assertTrue(mandates.fill_allowed(r, order, 100., self.env.at))
        self.assertFalse(mandates.fill_allowed(r, order, 101., self.env.at))
        order["paper_max_usd"] = 50000
        with self.assertRaises(ValueError):
            desk._check_pending_orders(r, r["pending"])
