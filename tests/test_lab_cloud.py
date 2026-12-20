"""Offline transport and SQLite accounting tests, using only synthetic data."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from winter_agents import research_budget as ledger
from winter_agents.lab_cloud import Cloud, CloudError

TEST_KEY = "synthetic-session-value"
MODEL = "gpt-6.2-sol"
SCHEMA = dict(type="object", properties={"choice": dict(type="string", enum=["smooth", "shorter"])},
              required=["choice"], additionalProperties=False)
MESSAGE = "synthetic private prompt"
PACKET = {"question": "synthetic evidence"}


def response(**changes):
    reply = dict(model=MODEL, service_tier="default", status="completed",
                 usage={"input_tokens": 100, "output_tokens": 20},
                 output=[dict(type="reasoning"), dict(type="message", role="assistant",
                         content=[dict(type="output_text", text='{"choice":"smooth"}')])])
    return dict(reply, **changes)


def job(name="one", **changes):
    options = dict(research_provider="openai", research_model=MODEL, lab_cloud=True, allow_paid=True,
                   max_usd=1., task_budget_usd=1.)
    options.update(changes)
    return dict(id=name, options=options, routing={"intent":"lab_research"})


def ask(cloud, stage="review"):
    return cloud.ask(stage, MESSAGE, PACKET, SCHEMA)


class CloudTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.db = Path(root.name) / "commander.sqlite3"
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY, options TEXT NOT NULL)")
            db.executemany("INSERT INTO jobs VALUES (?,?)", [(n,json.dumps(job(n)["options"])) for n in ("one","two")])
            db.execute(ledger.STAGE_SCHEMA)
            ledger.ensure_daily_schema(db)
        self.send = self.enterContext(patch("early_winter.workbench.chat._send_json", return_value=response()))

    def cloud(self, name="one", day=5., **extra):
        return Cloud(job(name, **extra), TEST_KEY, self.db, day)

    def rows(self, sql):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(sql).fetchall()

    def test_unconfirmed_missing_key_wrong_provider_and_invalid_limits_never_send(self):
        for opts in [dict(allow_paid=False), dict(allow_paid=1), dict(lab_cloud=False),
                     dict(research_provider="local_qwen"), dict(research_model="unpriced-model"),
                     dict(max_usd=-1.), dict(max_usd=0.), dict(task_budget_usd=float("nan"))]:
            with self.subTest(opts), self.assertRaises(CloudError):
                ask(self.cloud(**opts))
        for secret in ("", None, "invalid\nheader"):
            with self.assertRaises(CloudError):
                Cloud(job(), secret, self.db, 5.)
        with self.assertRaises(CloudError):
            ask(self.cloud("nonexistent"))
        self.assertFalse(self.rows("SELECT * FROM research_stage_budget"))
        self.send.assert_not_called()

    def test_reject_transport_input_errors_and_external_refs_before_spending(self):
        c = self.cloud()
        for schema in (dict(SCHEMA,additionalProperties=True), dict(SCHEMA, required=[]),
                       dict(SCHEMA, properties={"choice":{"$ref":"https://invalid.example"}})):
            with self.assertRaises(CloudError):
                c.ask("review", MESSAGE, PACKET, schema)
        for packet in (dict(secret=TEST_KEY), dict(invalid=float("nan")), dict(text="x"*130000),
                       dict(api_key="synthetic"), dict(text="BearER credential-fixture")):
            with self.assertRaises(CloudError) as error:
                c.ask("review", MESSAGE, packet, SCHEMA)
            self.assertNotIn(TEST_KEY, str(error.exception))
        with self.assertRaises(CloudError):
            ask(c, "../fail")
        self.assertEqual(c.receipt()["calls"], [])
        self.send.assert_not_called()

    def test_saved_consent_must_still_match_before_each_call(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE jobs SET options=?", (json.dumps(job()["options"]),))
        cloud = self.cloud()
        ask(cloud)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE jobs SET options=?", (json.dumps(job(allow_paid=False)["options"]),))
        with self.assertRaises(CloudError):
            ask(cloud, "second")
        self.send.assert_called_once()

    def test_developer_and_reviewer_share_job(self):
        from winter_agents import lab_developer, lab_expert

        cloud = self.cloud()
        self.send.return_value = response(output=[dict(role="assistant", content=[
            dict(type="output_text", text='{"status":"formula","expression":"roc(close,10)"}')])])
        formula = lab_developer._generate(cloud, {"idea":"risk-adjusted momentum"}, 1)
        self.assertEqual(formula,"roc(close,10)")
        self.send.return_value = response(output=[dict(role="assistant", content=[
            dict(type="output_text", text='{"decision":"consistent","focus":"turnover"}')])])
        result = lab_expert.design(cloud, {"symbols":["QQQ"],"kind":"targets"}, {"formula":formula}, None)
        self.assertEqual(result["decision"],"consistent")
        self.assertEqual([c["stage"] for c in cloud.receipt()["calls"]],["formula_1","design"])

    def test_send_is_once_at_fixed_endpoint_and_job_receipt_is_durable(self):
        c = self.cloud()
        self.assertEqual(ask(c), {"choice":"smooth"})
        endpoint, payload, headers = self.send.call_args.args
        self.assertEqual(endpoint, "https://api.openai.com/v1/responses")
        self.assertEqual(headers["Authorization"], "Bearer "+TEST_KEY)
        self.assertEqual(payload["model"], MODEL)
        self.assertEqual(payload["service_tier"], "default")
        self.assertEqual(payload["max_output_tokens"], 1200)
        self.assertTrue(payload["text"]["format"]["strict"])
        self.assertFalse(payload["store"])
        self.assertNotIn(TEST_KEY,json.dumps(payload))
        self.assertEqual(c.receipt()["cost_usd"], .0007)
        self.assertEqual(self.rows("SELECT stage,charged FROM research_stage_budget"), [("lab_review", .0007)])
        self.assertEqual(self.rows("SELECT state,charged_usd FROM daily_budget_ledger"), [("settled",.0007)])
        with self.assertRaises(CloudError):
            ask(self.cloud())
        self.send.assert_called_once()
        ask(self.cloud(),"critic")
        self.assertEqual(c.receipt()["cost_usd"], .0014)
        self.assertEqual([x["stage"] for x in c.receipt()["calls"]], ["review","critic"])
        self.assertFalse(self.cloud("two").receipt()["calls"])
        stored = str(c.receipt())+str(self.rows("SELECT * FROM research_stage_budget"))+str(self.rows("SELECT * FROM daily_budget_ledger"))
        for text in (TEST_KEY,MESSAGE,PACKET["question"],"smooth"):
            self.assertNotIn(text, stored)

    def test_setting_selects_model_and_dated_response(self):
        model = "gpt-6.1-sol"
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("UPDATE jobs SET options=?",(json.dumps(job(research_model=model)["options"]),))
        self.send.return_value = response(model=model+"-2026-01-01")
        c = self.cloud(research_model=model)
        self.assertEqual(ask(c), {"choice":"smooth"})
        self.assertEqual(self.send.call_args.args[1]["model"], model)
        self.assertEqual(c.receipt()["cost_usd"], .00045)

    def test_shared_daily_and_job_limits_and_lower_setting(self):
        with self.assertRaises(CloudError):
            ask(self.cloud(max_usd=.001))
        with self.assertRaises(CloudError):
            ask(self.cloud(task_budget_usd=.001))
        with self.assertRaises(CloudError):
            ask(self.cloud(day=.001))
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT OR REPLACE INTO research_settings VALUES(1,0.01)")
        with self.assertRaises(CloudError):
            ask(self.cloud("two"))
        self.assertEqual(self.rows("SELECT charged FROM research_stage_budget"), [(0.,)])
        self.assertFalse(self.rows("SELECT * FROM daily_budget_ledger"))
        self.send.assert_not_called()

    def test_other_departments_share_the_same_ledger(self):
        r=ledger.reserve_paid_call(self.db,job_id="two",stage="a1",requested_usd=.999,job_limit_usd=1.)
        self.assertIsNotNone(r)
        with self.assertRaises(CloudError):
            ask(self.cloud(day=1.))
        with self.assertRaises(CloudError):
            ask(self.cloud("two",day=5.))
        self.send.assert_not_called()

    def test_timeout_keeps_reservation_and_no_retry_or_raw_diagnostic(self):
        self.send.side_effect = TimeoutError(TEST_KEY+" "+MESSAGE)
        c = self.cloud()
        with self.assertRaises(CloudError) as error:
            ask(c)
        self.assertNotIn(TEST_KEY,str(error.exception))
        receipt = c.receipt()
        self.assertTrue(receipt["calls"][0]["conservative_estimate"])
        self.assertGreater(receipt["cost_usd"], 0)
        self.assertEqual(self.rows("SELECT ceiling,charged FROM research_stage_budget"),[(receipt["cost_usd"],)*2])
        with self.assertRaises(CloudError):
            ask(self.cloud())
        self.send.assert_called_once()

    def test_known_rejection_releases_funds_without_resend(self):
        exc = RuntimeError(TEST_KEY)
        exc.http_status = 401
        self.send.side_effect = exc
        c = self.cloud()
        with self.assertRaises(CloudError):
            ask(c)
        self.assertEqual(c.receipt()["cost_usd"], 0.)
        self.assertEqual(self.rows("SELECT state,charged_usd FROM daily_budget_ledger"),[("released",0.)])
        with self.assertRaises(CloudError):
            ask(self.cloud())
        self.send.assert_called_once()

    def test_identity_and_unknown_usage_fail_conservatively(self):
        c = self.cloud()
        for i, bad in enumerate([dict(usage=None),dict(usage={"input_tokens": -3, "output_tokens":1}),
                                  dict(model=None),dict(model="unrequested-model"),dict(service_tier="priority")]):
            self.send.return_value = response(**bad)
            with self.assertRaises(CloudError):
                ask(c,f"choice_{i}")
        self.assertTrue(all(x["cost_usd"] == x["reserved_usd"] and x["conservative_estimate"] for x in c.receipt()["calls"]))

    def test_invalid_or_unsafe_answers_are_not_used_even_with_valid_usage(self):
        c = self.cloud()
        replies = [response(status="incomplete"),response(output=[])]
        for raw in ('{"choice":"unknown"}','{"choice":"smooth","extra":4}', '{"choice":"smooth","choice":"shorter"}',
                    '{"choice":"'+TEST_KEY+'"}', 'invalid'):
            replies.append(response(output=[dict(role="assistant",content=[dict(type="output_text",text=raw)])]))
        for i, reply in enumerate(replies):
            self.send.return_value = reply
            with self.assertRaises(CloudError) as error:
                ask(c, f"variant{i}")
            self.assertNotIn(TEST_KEY, str(error.exception))
        self.assertEqual(c.receipt()["cost_usd"], round(.0007*len(replies),6))

    def test_concurrent_duplicate_claim_only_sends_once(self):
        def call(_):
            try:
                ask(self.cloud())
                return 1
            except CloudError:
                return 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(call, range(4))), 1)
        self.send.assert_called_once()

    def test_failed_mark_releases_before_transport(self):
        with patch.object(ledger, "mark_call_in_flight", side_effect=ValueError(TEST_KEY)):
            with self.assertRaises(CloudError) as error:
                ask(self.cloud())
        self.assertNotIn(TEST_KEY,str(error.exception))
        self.send.assert_not_called()
        self.assertEqual(self.rows("SELECT state,charged_usd FROM daily_budget_ledger"),[("released",0.)])


if __name__ == "__main__":
    unittest.main()
