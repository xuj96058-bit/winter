"""Offline Firecrawl safety tests. Uses disposable stores and simulated API replies only."""

import os
import unittest
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from winter_agents.market_hub import supplement as sup


FAKE_KEY = "fc-" + "offline_test_only_" * 2
BALANCE = dict(planCredits=1000, remainingCredits=995, billingPeriodStart=None, billingPeriodEnd=None)
FINRA = dict(provider="finra-org", capability="bond-quotes/short_interest")


def response(provider, capability, cost, data):
    row = dict(provider=provider, capability=capability, creditsCost=cost, data=data)
    return dict(creditsCost=cost, alexandria=[row])


def discovery(**changes):
    item = dict(**FINRA, creditsCost=5, perRecord=False, options=[dict(name="symbol", type="string")])
    item.update(changes)
    return response("firecrawl", "find-tools", 0, {"level": "tools", "items": [item]})


def position():
    return response(**FINRA, cost=5, data=[{"symbol": "NVDA", "short_shares": 15}])


class SupplementTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, WINTER_ISOLATED_TEST="1", WINTER_TEST_ROOT=str(self.root)))
        self.request = self.enterContext(patch.object(sup, "_request", autospec=True))

    def acquire(self, **changes):
        params = dict(secret=FAKE_KEY, confirmed=True, allow_storage=True)
        params.update(changes)
        return sup.acquire(self.root, "short_interest", "NVDA", {}, **params)

    def receive(self):
        self.request.side_effect = [BALANCE, discovery(), BALANCE, position()]
        return self.acquire()

    def test_local_plan_and_empty_catalogue_do_not_contact_or_create_storage(self):
        plan = sup.plan(self.root, "short_interest", "NVDA", {})
        self.assertEqual(plan["cost"], 5)
        self.assertIsNone(plan["cached"])
        self.assertEqual(sup.budget(self.root)["remaining"], 1000)
        self.assertFalse(any(item["rows"] for item in sup.inventory(self.root)))
        self.assertEqual(sup.fetch(self.root, "short_interest", "NVDA", datetime.now(UTC), 3), [])
        self.assertFalse(sup._path(self.root).exists())
        self.request.assert_not_called()

    def test_key_and_confirmations_required_even_for_preflight(self):
        for params in (dict(secret=""), dict(secret="invalid"), dict(secret=FAKE_KEY + "\r\nx"),
                       dict(confirmed=False), dict(confirmed=1), dict(allow_storage=False)):
            with self.subTest(field=list(params)), self.assertRaises(ValueError) as err:
                self.acquire(**params)
            self.assertNotIn(FAKE_KEY, str(err.exception))
        self.request.assert_not_called()

    def test_paid_or_ambiguous_team_fails_before_discovery(self):
        for override in (
            dict(planCredits=5000), dict(planCredits=None), dict(remainingCredits=1001),
            dict(remainingCredits=True), dict(remainingCredits=-1), dict(remainingCredits="995"),
            dict(remainingCredits=4), dict(remainingCredits=float("nan")), dict(remainingCredits=None),
            dict(plan="Hobby"), dict(planName="paid"), dict(tier="Pro"), dict(autoRecharge=True),
            dict(autoTopUp=True), dict(payAsYouGo=True), dict(overageEnabled=True), dict(isPaid=True),
        ):
            self.request.reset_mock()
            self.request.side_effect = [dict(BALANCE, **override)]
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.acquire()
            self.assertEqual(self.request.call_count, 1)
        self.assertEqual(sup.budget(self.root)["reserved"], 0)

    def test_contract_change_blocks_before_charging(self):
        for override in (
            dict(capability="other"), dict(provider="other"), dict(creditsCost=6), dict(creditsCost="5"),
            dict(perRecord=True), dict(perRecord=None), dict(paidPlanRequired=True),
            dict(requiresPaidPlan=True), dict(options=[]), dict(options=[{"name": "url"}]),
        ):
            self.request.reset_mock()
            self.request.side_effect = [BALANCE, discovery(**override)]
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.acquire()
            self.assertEqual(self.request.call_count, 2)
        self.assertEqual(sup.budget(self.root)["reserved"], 0)

    def test_balance_rechecked_after_discovery(self):
        self.request.side_effect = [BALANCE, discovery(), dict(BALANCE, remainingCredits=0)]
        with self.assertRaises(ValueError):
            self.acquire()
        self.assertEqual(self.request.call_count, 3)
        self.assertEqual(sup.budget(self.root)["reserved"], 0)

    def test_idempotent_cache_and_free_read_without_key(self):
        record = self.receive()
        self.assertEqual(self.request.call_count, 4)
        check = self.request.call_args_list[1].args[1]
        self.assertEqual((check["provider"], check["capability"]), ("firecrawl", "find-tools"))
        self.assertEqual(check["options"]["capabilities"], [FINRA["capability"]])
        self.assertEqual(check["options"]["providers"], [FINRA["provider"]])
        self.assertIn("options", check["options"]["expand"])
        self.assertEqual(self.request.call_args.args[1], dict(**FINRA, options={"symbol": "NVDA"}))
        self.assertEqual(self.request.call_args.args[2], record["request_id"])
        self.assertFalse(record["execution_approved"])
        self.assertFalse(record["point_in_time_verified"])
        self.assertEqual(sup.load(self.root, record["id"]), record)
        self.assertEqual(sup.budget(self.root), dict(reserved=5, remaining=995, unresolved=0))
        self.assertNotIn(FAKE_KEY.encode(), sup._path(self.root).read_bytes())
        self.request.reset_mock()
        self.assertEqual(sup.plan(self.root, "short_interest", "NVDA", {})["cost"], 0)
        self.assertEqual(self.acquire(secret="", confirmed=False, allow_storage=False), record)
        for args in (("short_interest", "AAPL"), ("ats_weekly", "NVDA")):
            self.assertIsNone(sup.plan(self.root, *args, {})["cached"])
        self.request.assert_not_called()

    def test_local_snapshot_cutoff_ticker_and_timezones(self):
        record = self.receive()
        at = datetime.fromisoformat(record["received_at"]).astimezone(timezone(timedelta(hours=8)))
        query = (self.root, "short_interest", "NVDA")
        self.assertEqual(sup.fetch(*query, at - timedelta(microseconds=1), 1), [])
        self.assertEqual(sup.fetch(self.root, "short_interest", "AAPL", at, 1), [])
        rows = sup.fetch(*query, at, 1)
        self.assertEqual([r["evidence_id"] for r in rows], [record["id"]])
        self.assertFalse(rows[0]["execution_approved"])
        self.assertFalse(rows[0]["point_in_time_verified"])
        with self.assertRaises(ValueError):
            sup.fetch(*query, at.replace(tzinfo=None), 1)
        self.assertEqual(sum(item["rows"] for item in sup.inventory(self.root)), 1)

    def test_transcript_cache_is_scoped_to_exchange_and_company_quarter(self):
        api = dict(provider="fiscal-ai", capability="events/transcript")
        item = dict(**api, creditsCost=30, perRecord=False, options=[
            dict(name=k, type="string", required=(k == "eventKey")) for k in ("ticker", "exchange", "eventKey")
        ])
        self.request.side_effect = [
            BALANCE, response("firecrawl", "find-tools", 0, {"level": "tools", "items": [item]}),
            BALANCE, response(**api, cost=30, data={"transcript": {"remarks": ["test"]}}),
        ]
        fields = dict(exchange="NASDAQ", quarter="q3-2026")
        record = sup.acquire(self.root, "transcript", "NVDA", fields,
                             secret=FAKE_KEY, confirmed=True, allow_storage=True)
        self.assertEqual(record["options"]["eventKey"], "q3-2026")
        self.assertEqual(sup.budget(self.root)["remaining"], 970)
        self.assertEqual(sup.plan(self.root, "transcript", "US.NVDA", fields)["cost"], 0)
        for change in (dict(exchange="NYSE"), dict(quarter="q2-2026")):
            changed = sup.plan(self.root, "transcript", "NVDA", dict(fields, **change))
            self.assertEqual(changed["cost"], 30)
            self.assertIsNone(changed["cached"])

    def test_expiration_does_not_overwrite_local_history(self):
        record = self.receive()
        received = datetime.fromisoformat(record["received_at"])

        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return (received + timedelta(days=8)).astimezone(tz)

        with patch.object(sup, "datetime", Later):
            self.assertIsNone(sup.plan(self.root, "short_interest", "NVDA", {})["cached"])
            self.assertEqual(sup.load(self.root, record["id"]), record)

    def test_tampered_body_rejected_on_all_read_paths(self):
        record = self.receive()
        with sup._db(self.root, write=True) as db, db:
            db.execute("UPDATE snapshots SET body='{}'")
        for func, args in (
            (sup.load, (record["id"],)),
            (sup.plan, ("short_interest", "NVDA", {})),
            (sup.fetch, ("short_interest", "NVDA", datetime.now(UTC), 1)),
        ):
            with self.subTest(reader=func.__name__), self.assertRaises(ValueError):
                func(self.root, *args)

    def test_timeout_keeps_reservation_and_never_retries_priced_request(self):
        self.request.side_effect = [BALANCE, discovery(), BALANCE, ValueError("offline timeout")]
        with self.assertRaises(ValueError):
            self.acquire()
        self.assertEqual(self.request.call_count, 4)
        self.request.reset_mock()
        self.request.side_effect = [BALANCE, discovery(), BALANCE]
        with self.assertRaises(ValueError):
            self.acquire()
        self.assertLessEqual(self.request.call_count, 3)
        self.assertEqual(sup.budget(self.root), dict(reserved=5, remaining=995, unresolved=1))
        self.assertFalse(any(item["rows"] for item in sup.inventory(self.root)))

    def test_bad_upstream_response_does_not_become_evidence(self):
        self.request.side_effect = [BALANCE, discovery(), BALANCE, response(**FINRA, cost=6, data=[1])]
        with self.assertRaises(ValueError):
            self.acquire()
        self.assertEqual(sup.budget(self.root)["unresolved"], 1)
        self.assertIsNone(sup.plan(self.root, "short_interest", "NVDA", {})["cached"])
        self.assertFalse(any(item["rows"] for item in sup.inventory(self.root)))

    def test_rolling_installation_cap_blocks_even_another_key(self):
        now = datetime.now(UTC)
        with sup._db(self.root, write=True) as db, db:
            db.executemany(
                "INSERT INTO reservations(request_id, stamp, fingerprint, tool, credits, status) VALUES(?,?,?,?,?,?)",
                [
                    (str(i), (now-timedelta(days=days)).isoformat(), str(i), "short_interest", credits, status)
                    for i, (days, credits, status) in enumerate(
                        [(32, 95, "received"), (30, 995, "received"), (1, 5, "pending")]
                    )
                ],
            )
        self.assertEqual(sup.budget(self.root), dict(reserved=1000, remaining=0, unresolved=1))
        with self.assertRaises(ValueError):
            self.acquire(secret=FAKE_KEY + "second")
        self.request.assert_not_called()

    def test_rejected_provider_and_terms_errors_are_sanitized(self):
        for status, code in (
            (403, "THIRD_PARTY_DATA_TERMS_REQUIRED"), (403, "paid_plan_required"),
            (402, "CREDITS_EXHAUSTED"), (500, "unknown"),
        ):
            with self.subTest(status=status, code=code), self.assertRaises(ValueError) as err:
                sup._check_failure({"success": False, "code": code, "error": FAKE_KEY}, status)
            self.assertNotIn(FAKE_KEY, str(err.exception))
        bad = position()
        bad["alexandria"][0]["error"] = "paid_plan_required"
        for value in (bad, dict(creditsCost=0), dict(position(), alexandria=[{}, {}])):
            with self.assertRaises(ValueError):
                sup._single(value, **FINRA, cost=5)


class OfflineGuardTests(unittest.TestCase):
    def test_isolated_mode_stops_before_https(self):
        with patch.dict(os.environ, WINTER_ISOLATED_TEST="1"), patch.object(sup.http.client, "HTTPSConnection") as net:
            with self.assertRaises(ValueError):
                sup._request(FAKE_KEY)
            net.assert_not_called()
