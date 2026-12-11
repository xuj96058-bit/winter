"""Behavioral checks for the bounded research loop; no provider or replay calls."""
from copy import deepcopy
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from memory_training import research_loop as loop
from memory_training import research_client


PARAMETERS = {"enable_boost": False, "shadow_vol_limit": .25,
              "shadow_stop_drawdown": -.08, "confirmation_sessions": 1,
              "cooldown_sessions": 3}
METRICS = {"total_return": .30, "sharpe": 1., "max_drawdown": -.10,
           "max_underwater_sessions": 20, "total_costs": 100., "turnover": 3.}


def event(label, note):
    identity = {"fixture": label}
    return {"identity": identity, "event_id": loop.memory.digest(identity),
            "created_at": "2020-01-01T00:00:00+00:00",
            "available_at": "2020-01-01T00:00:00+00:00", "note": note}


def proposal(parent=PARAMETERS, ids=(), **changes):
    return {"parameters": {**parent, **(changes or {"confirmation_sessions": 2})},
            "memory_ids": list(ids), "hypothesis": "待驗證的假設",
            "expected_effect": "可能減少回撤", "failure_conditions": "成本增加"}


class FakeClient:
    def __init__(self, proposals=None):
        self.calls = []
        self.proposals = proposals

    def request(self, purpose, instruction, data, schema):
        self.calls.append({"purpose": purpose, "data": deepcopy(data), "schema": schema})
        if purpose == "distill":
            value = dict.fromkeys(loop.memory.FIELDS, "")
            value.update(hypothesis="尚未驗證", source_quote=schema["properties"]["source_quote"]["enum"][0])
        else:
            ids = [m["memory_id"] for m in data["memories"][:1]]
            parent = data["parent"]["parameters"]
            values = self.proposals(data) if self.proposals else [proposal(
                parent, ids, confirmation_sessions=parent["confirmation_sessions"] + 1)]
            value = {"proposals": values}
        return {"request_id": "request-" + str(len(self.calls)), "value": value}

    def summary(self):
        return {"calls": len(self.calls), "cost_usd": 0}


class FakeEvaluator:
    def __init__(self, output, *, failing_once=None, metrics=None):
        self.output, self.failing_once = output, failing_once
        self.calls, self.baseline_calls = [], 0
        self.metrics = metrics
        self.provenance_data = {"fingerprint": "frozen-test-data-and-strategy"}

    def provenance(self):
        return deepcopy(self.provenance_data)

    def baselines(self):
        self.baseline_calls += 1
        return {name: deepcopy(METRICS) for name in ("baseline", "fixed_half", "incumbent")}

    def evaluate(self, parameters, candidate_id):
        self.calls.append((candidate_id, deepcopy(parameters)))
        if candidate_id == self.failing_once:
            self.failing_once = None
            raise RuntimeError("private remote error must not reach saved state")
        metrics = deepcopy(METRICS)
        metrics["sharpe"] += .10 * (parameters["confirmation_sessions"] - 1)
        if self.metrics:
            metrics.update(self.metrics(candidate_id))
        return {"candidate_id": candidate_id, "parameters": deepcopy(parameters),
                "metrics": metrics, "artifact_dir": str(self.output / candidate_id)}


class ResearchLoopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.root, self.output = self.folder / "source", self.folder / "result"
        self.model_path = self.root / "runs/stage4-diagnosed-20261025/models/latest-primary.json"
        loop.write_json(self.model_path, {"parameters": PARAMETERS})
        self.original = event("source", "ORIGINAL_SOURCE_SENTINEL 回撤觀察，歸因未確立。")
        self.events = self.folder / "events.json"
        loop.write_json(self.events, [self.original])
        self.config = {"model": "test/model", "arms": ["raw"], "rounds": 2,
                       "candidates_per_round": 1, "memory_limit": 1,
                       "max_calls": 12, "max_cost_usd": .50, "max_output_tokens": 2048}
        self.client = FakeClient()
        self.evaluator = FakeEvaluator(self.output / "evaluations")
        extractor = patch.object(loop, "build_events", side_effect=lambda path, worst_days: [
            event(path.name, "EVALUATION_SOURCE " + path.name)])
        extractor.start()
        self.addCleanup(extractor.stop)

    def run_loop(self, **config):
        return loop.run_loop(self.root, self.output, self.events,
                             {**self.config, **config}, self.client, self.evaluator)

    def saved(self):
        return json.loads((self.output / "research_state.json").read_text(encoding="utf-8"))

    def rows(self, arm, query, args=()):
        with closing(sqlite3.connect(self.output / arm / "memory.db")) as db:
            return db.execute(query, args).fetchall()

    def test_completed_feedback_is_supplied_to_next_round(self):
        state = self.run_loop()
        calls = [c["data"] for c in self.client.calls if c["purpose"] == "propose"]
        self.assertEqual(len(calls), 2)
        self.assertIn("ORIGINAL_SOURCE_SENTINEL", calls[0]["memories"][0]["raw"])
        feedback = calls[1]["memories"][0]["raw"]
        self.assertIn("raw-r01-c01", feedback)
        self.assertIn('"eligible": true', feedback)
        self.assertNotIn("ORIGINAL_SOURCE_SENTINEL", feedback)
        self.assertNotEqual(calls[0]["memories"][0]["memory_id"], calls[1]["memories"][0]["memory_id"])
        self.assertEqual(calls[1]["parent"]["parameters"]["confirmation_sessions"], 2)
        self.assertEqual(calls[1]["prior_attempts"][0]["candidate_id"], "raw-r01-c01")
        self.assertEqual(state["arms"]["raw"]["parent"]["parameters"]["confirmation_sessions"], 3)
        self.assertFalse(state["protocol"]["holdout_used"])

    def test_distilled_feedback_remains_unapproved_and_linked_to_source(self):
        state = self.run_loop(arms=["distilled"])
        calls = [c for c in self.client.calls if c["purpose"] == "distill"]
        self.assertEqual(len(calls), 2)
        self.assertIn("distilled-r01-c01", calls[1]["data"]["raw"])
        self.assertEqual(self.rows("distilled", "SELECT approved,approved_at FROM cards"), [(0, None), (0, None)])
        self.assertEqual(self.rows("distilled", "SELECT count(*) FROM evidence"), [(0,)])
        for rnd in state["arms"]["distilled"]["rounds"]:
            item = rnd["memories"][0]
            self.assertIn(item["draft"]["source_quote"], item["raw"])
            self.assertEqual(self.rows("distilled", "SELECT note_id FROM cards WHERE id=?", (item["card_id"],)), [(item["note_id"],)])
        contexts = [c["data"]["memories"] for c in self.client.calls if c["purpose"] == "propose"]
        self.assertTrue(all(c[0]["status"] == "unapproved_hypothesis" for c in contexts))

    def test_arms_have_isolated_corpora_and_no_memory_receives_no_event_text(self):
        self.run_loop(arms=list(loop.ARMS))
        for arm in loop.ARMS:
            with self.subTest(arm=arm):
                source = self.rows(arm, "SELECT count(*) FROM event_imports WHERE event_id=?", (self.original["event_id"],))
                self.assertEqual(source, [(1,)])
                notes = "\n".join(r[0] for r in self.rows(arm, "SELECT raw FROM notes"))
                self.assertIn(arm + "-r01-c01", notes)
                for other in set(loop.ARMS) - {arm}:
                    self.assertNotIn(other + "-r01-c01", notes)
        no_memory = [c["data"] for c in self.client.calls if c["purpose"] == "propose" and c["data"]["arm"] == "no_memory"]
        self.assertEqual(len(no_memory), 2)
        for data in no_memory:
            self.assertEqual(data["memories"], [])
            self.assertNotIn("ORIGINAL_SOURCE_SENTINEL", json.dumps(data))
            self.assertNotIn("EVALUATION_SOURCE", json.dumps(data))

    def test_proposals_require_exactly_one_in_domain_change_and_valid_citations(self):
        valid = proposal(ids=["known"])
        self.assertEqual(loop.validate_proposal(valid, PARAMETERS, {"known"}, "raw"), "confirmation_sessions")
        bad = [proposal(ids=["known"], **PARAMETERS),
               proposal(ids=["known"], confirmation_sessions=2, enable_boost=True),
               proposal(ids=["known"], confirmation_sessions=9),
               proposal(ids=["known"], confirmation_sessions=True),
               proposal(ids=["known"], confirmation_sessions=2.0),
               proposal(ids=["missing"]), proposal(ids=[]), proposal(ids=["known", "known"]),
               {**valid, "extra": "unexpected"}, {**valid, "hypothesis": "  "}]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                loop.validate_proposal(value, PARAMETERS, {"known"}, "raw")
        with self.assertRaises(ValueError):
            loop.validate_proposal(valid, PARAMETERS, {"known"}, "no_memory")
        loop.validate_proposal(proposal(), PARAMETERS, set(), "no_memory")

    def test_invalid_and_duplicate_proposals_never_reach_evaluator(self):
        def proposals(data):
            valid = proposal(ids=[data["memories"][0]["memory_id"]])
            return [valid, deepcopy(valid), proposal(ids=["unsupplied-memory"])]
        self.client = FakeClient(proposals)
        state = self.run_loop(rounds=1, candidates_per_round=3)
        records = state["arms"]["raw"]["rounds"][0]["records"]
        self.assertEqual([r["status"] for r in records], ["eligible", "rejected", "rejected"])
        self.assertIn("Duplicate", records[1]["rejection"])
        self.assertEqual([c[0] for c in self.evaluator.calls], ["initial-h006", "raw-r01-c01"])

    def test_failed_candidate_cannot_be_proposed_again_next_round(self):
        self.evaluator.metrics = lambda _: {"sharpe": 1.}
        state = self.run_loop()
        first, second = state["arms"]["raw"]["rounds"]
        self.assertEqual(first["records"][0]["status"], "not_eligible")
        self.assertEqual(second["records"][0]["status"], "rejected")
        self.assertIn("Duplicate", second["records"][0]["rejection"])
        self.assertEqual([c[0] for c in self.evaluator.calls], ["initial-h006", "raw-r01-c01"])

    def test_acceptance_uses_fixed_raw_metric_gates_and_rejects_nonfinite_metrics(self):
        good = {**METRICS, "sharpe": 1.03, "total_return": .28,
                "max_drawdown": -.105, "total_costs": 125.}
        self.assertTrue(loop.assess(good, METRICS)["eligible"])
        failures = {"sharpe": (1.019, "sharpe_gain"), "total_return": (.279, "return_guard"),
                    "max_drawdown": (-.106, "drawdown_guard"), "total_costs": (125.01, "cost_guard")}
        for field, (value, gate) in failures.items():
            with self.subTest(field=field):
                result = loop.assess({**good, field: value}, METRICS)
                self.assertFalse(result["eligible"])
                self.assertFalse(result["checks"][gate])
                self.assertEqual(result["delta"][field], value - METRICS[field])
        for value in (float("nan"), float("inf"), None, True, "1.1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                loop.assess({**good, "sharpe": value}, METRICS)
        self.assertFalse(loop.assess({**good, "total_costs": 1.}, {**METRICS, "total_costs": 0.})["eligible"])

    def test_completed_resume_has_no_new_client_or_evaluator_calls(self):
        expected = self.run_loop()
        counts = len(self.client.calls), len(self.evaluator.calls), self.evaluator.baseline_calls
        self.assertEqual(self.run_loop(), expected)
        self.assertEqual((len(self.client.calls), len(self.evaluator.calls), self.evaluator.baseline_calls), counts)

    def test_interrupted_evaluation_resumes_saved_proposals_without_model_recall(self):
        self.evaluator.failing_once = "raw-r01-c01"
        with self.assertRaises(RuntimeError):
            self.run_loop(rounds=1)
        stopped = self.saved()
        pending = stopped["arms"]["raw"]["rounds"][0]
        self.assertEqual(stopped["status"], "stopped")
        self.assertEqual(pending["records"][0]["status"], "pending")
        saved_response = deepcopy(pending["proposal_response"])
        count = len(self.client.calls)
        complete = self.run_loop(rounds=1)
        self.assertEqual(complete["status"], "complete")
        self.assertEqual(len(self.client.calls), count)
        self.assertEqual(complete["arms"]["raw"]["rounds"][0]["proposal_response"], saved_response)
        attempts = [p for candidate, p in self.evaluator.calls if candidate == "raw-r01-c01"]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(self.rows("raw", "SELECT count(*) FROM event_imports WHERE event_id=?", (self.original["event_id"],)), [(1,)])

    def test_errors_do_not_serialize_remote_exception_text(self):
        self.evaluator.failing_once = "raw-r01-c01"
        with self.assertRaises(RuntimeError):
            self.run_loop()
        self.assertEqual(self.saved()["stop_error_type"], "RuntimeError")
        for filename in ("research_state.json", "report.html"):
            self.assertNotIn("private remote error", (self.output / filename).read_text(encoding="utf-8"))

    def test_changed_parameters_config_or_source_events_refuse_completed_resume(self):
        self.run_loop()
        counts = len(self.client.calls), len(self.evaluator.calls)
        with self.assertRaisesRegex(ValueError, "Resume refused"):
            self.run_loop(memory_limit=2)
        loop.write_json(self.model_path, {"parameters": {**PARAMETERS, "cooldown_sessions": 5}})
        with self.assertRaisesRegex(ValueError, "Resume refused"):
            self.run_loop()
        loop.write_json(self.model_path, {"parameters": PARAMETERS})
        loop.write_json(self.events, [self.original, event("new-source", "New observation")])
        with self.assertRaisesRegex(ValueError, "Resume refused"):
            self.run_loop()
        self.assertEqual((len(self.client.calls), len(self.evaluator.calls)), counts)

    def test_changed_orchestrator_source_refuses_resume_without_side_effects(self):
        self.run_loop()
        original_read = Path.read_bytes
        def changed(path):
            result = original_read(path)
            return result + b"\n# changed code" if path.name == "research_loop.py" else result
        counts = len(self.client.calls), len(self.evaluator.calls)
        with patch.object(Path, "read_bytes", changed), self.assertRaisesRegex(ValueError, "Resume refused"):
            self.run_loop()
        self.assertEqual((len(self.client.calls), len(self.evaluator.calls)), counts)

    def test_changed_evaluator_data_or_strategy_identity_refuses_completed_resume(self):
        self.run_loop()
        counts = len(self.client.calls), len(self.evaluator.calls), self.evaluator.baseline_calls
        self.evaluator.provenance_data["fingerprint"] = "modified-data-or-strategy"
        with self.assertRaisesRegex(ValueError, "Resume refused"):
            self.run_loop()
        self.assertEqual((len(self.client.calls), len(self.evaluator.calls), self.evaluator.baseline_calls), counts)

    def test_source_events_import_the_snapshot_hashed_before_baseline_replay(self):
        frozen_bytes = self.events.read_bytes()
        replacement = event("replacement-source", "LATER_SOURCE_MUST_NOT_BE_IMPORTED")
        baselines = self.evaluator.baselines
        def mutate_source_during_replay():
            loop.write_json(self.events, [replacement])
            return baselines()
        with patch.object(self.evaluator, "baselines", side_effect=mutate_source_during_replay):
            state = self.run_loop(rounds=1)
        self.assertEqual(state["protocol"]["event_file_sha256"], hashlib.sha256(frozen_bytes).hexdigest())
        self.assertNotEqual(state["protocol"]["event_file_sha256"], hashlib.sha256(self.events.read_bytes()).hexdigest())
        originals = self.rows("raw", "SELECT body FROM event_imports WHERE event_id=?", (self.original["event_id"],))
        self.assertEqual([json.loads(row[0]) for row in originals], [self.original])
        self.assertEqual(self.rows("raw", "SELECT count(*) FROM event_imports WHERE event_id=?", (replacement["event_id"],)), [(0,)])
        supplied = self.client.calls[0]["data"]["memories"][0]
        self.assertEqual(supplied["raw"], self.original["note"])
        self.assertEqual(supplied["memory_id"], self.original["event_id"])

    def test_concurrent_run_is_refused_and_lock_is_released_after_exception(self):
        with self.assertRaisesRegex(RuntimeError, "interruption"):
            with loop.run_lock(self.output):
                with self.assertRaises(sqlite3.OperationalError):
                    self.run_loop()
                self.assertFalse(self.client.calls)
                self.assertFalse(self.evaluator.calls)
                raise RuntimeError("interruption")
        self.assertEqual(self.run_loop(rounds=1)["status"], "complete")

    def test_distillation_must_quote_source_and_cannot_invent_numbers(self):
        card = dict.fromkeys(loop.memory.FIELDS, "")
        card.update(source_quote="loss 2", hypothesis="loss 2")
        loop.check_card(card, "observed loss 2")
        for changed in ({**card, "source_quote": "not present"},
                        {**card, "source_quote": " "}, {**card, "action": "wait 999"},
                        {**card, "exceptions": None}, {**card, "extra": "field"}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                loop.check_card(changed, "observed loss 2")

    def test_distillation_quote_choices_are_exact_unique_and_bounded(self):
        sources = [
            "\r\n".join("  observation " + chr(65 + i) + " is still an unverified hypothesis  " for i in range(20)),
            "\n".join("  " + chr(65 + i) * 700 + "  " for i in range(20)),
            "\n\t來源指紋：excluded provenance\r\n重複研究觀察尚未驗證\r\n重複研究觀察尚未驗證\n  Another actual source sentence.  ",
        ]
        for raw in sources:
            with self.subTest(raw=raw[:60]):
                schema = loop.distillation_schema(raw)
                options = schema["properties"]["source_quote"]["enum"]
                self.assertGreater(len(options), 0)
                self.assertLessEqual(len(options), 12)
                self.assertLessEqual(sum(map(len, options)), 1400)
                self.assertEqual(len(options), len(set(options)))
                self.assertTrue(all(quote.strip() and len(quote) <= 240 and quote in raw for quote in options))
                research_client._check_schema(schema)
        self.assertNotIn("enum", loop.DISTILL_SCHEMA["properties"]["source_quote"])

    def test_distillation_quote_choices_handle_short_and_empty_observations(self):
        for raw in ("  短句  ", "\n---\n", "\n\t [] \n", "  A\nB  "):
            with self.subTest(raw=raw):
                options = loop.distillation_schema(raw)["properties"]["source_quote"]["enum"]
                self.assertEqual(len(options), 1)
                self.assertTrue(options[0].strip())
                self.assertIn(options[0], raw)
        for raw in ("", "  ", "\n\r\t"):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "empty observation"):
                loop.distillation_schema(raw)

    def test_offered_quotes_do_not_create_unsupported_truncated_numeric_tokens(self):
        sources = ["a" * 234 + " 123456789012345 observed",
                   "b" * 234 + " -0.123456789 observed",
                   "\n來源指紋：" + "c" * 225 + " 123456789012345 observed"]
        for raw in sources:
            with self.subTest(raw=raw[-35:]):
                options = loop.distillation_schema(raw)["properties"]["source_quote"]["enum"]
                self.assertTrue(options)
                for quote in options:
                    card = dict.fromkeys(loop.memory.FIELDS, "")
                    card["source_quote"] = quote
                    self.assertLessEqual(len(quote), 240)
                    self.assertIn(quote, raw)
                    loop.check_card(card, raw)

    def test_distillation_schema_accepts_offered_span_and_rejects_stitched_quote(self):
        raw = "First observed signal remains unverified.\nSecond observed signal has another possible explanation."
        schema = loop.distillation_schema(raw)
        options = schema["properties"]["source_quote"]["enum"]
        self.assertEqual(len(options), 2)
        card = dict.fromkeys(loop.memory.FIELDS, "")
        card["source_quote"] = options[0]
        self.assertTrue(research_client._matches(card, schema))
        loop.check_card(card, raw)
        stitched = options[0] + " " + options[1]
        self.assertTrue(all(word in raw for word in stitched.split()))
        self.assertNotIn(stitched, raw)
        card["source_quote"] = stitched
        self.assertFalse(research_client._matches(card, schema))
        with self.assertRaisesRegex(ValueError, "not an exact source excerpt"):
            loop.check_card(card, raw)
        next_options = loop.distillation_schema("An unrelated observation.")["properties"]["source_quote"]["enum"]
        self.assertTrue(set(next_options).isdisjoint(options))

    def test_distilled_rounds_send_quote_enum_bound_to_each_actual_source(self):
        state = self.run_loop(arms=["distilled"])
        calls = [call for call in self.client.calls if call["purpose"] == "distill"]
        self.assertEqual(len(calls), 2)
        for call, rnd in zip(calls, state["arms"]["distilled"]["rounds"]):
            options = call["schema"]["properties"]["source_quote"]["enum"]
            self.assertTrue(all(option in call["data"]["raw"] for option in options))
            draft = rnd["memories"][0]["draft"]
            self.assertIn(draft["source_quote"], options)
            self.assertTrue(research_client._matches(draft, call["schema"]))
        self.assertNotEqual(calls[0]["schema"]["properties"]["source_quote"]["enum"],
                            calls[1]["schema"]["properties"]["source_quote"]["enum"])

    def test_local_quote_check_still_blocks_invalid_model_output_before_card_save(self):
        self.original = event("source", "First observed signal remains unverified.\nSecond observed signal needs review.")
        loop.write_json(self.events, [self.original])
        original_request = self.client.request
        def stitched_response(purpose, instruction, data, schema):
            response = original_request(purpose, instruction, data, schema)
            if purpose == "distill":
                response["value"]["source_quote"] = " ".join(schema["properties"]["source_quote"]["enum"])
            return response
        with patch.object(self.client, "request", side_effect=stitched_response):
            with self.assertRaisesRegex(ValueError, "not an exact source excerpt"):
                self.run_loop(arms=["distilled"], rounds=1)
        self.assertEqual(self.saved()["status"], "stopped")
        self.assertEqual(self.rows("distilled", "SELECT count(*) FROM cards"), [(0,)])
        self.assertEqual([call["purpose"] for call in self.client.calls], ["distill"])
        self.assertEqual([candidate for candidate, _ in self.evaluator.calls], ["initial-h006"])

    def test_report_escapes_untrusted_text(self):
        self.output.mkdir()
        payload = '<script>alert("unsafe")</script>&'
        state = {"status": payload, "api_summary": {"label": payload}, "arms": {
            payload: {"rounds": [{"number": 1, "records": [{"candidate_id": payload,
                        "status": "rejected", "rejection": payload}]}]}}}
        loop.render_report(state, self.output)
        report = (self.output / "report.html").read_text(encoding="utf-8")
        self.assertNotIn("<script>", report)
        self.assertIn("&lt;script&gt;", report)
        self.assertIn("&amp;", report)

    def test_invalid_loop_bounds_stop_before_external_work(self):
        for settings in ({"rounds": 0}, {"rounds": 4}, {"candidates_per_round": 4},
                         {"memory_limit": 0}, {"arms": []}, {"arms": ["raw", "raw"]},
                         {"arms": ["unsupported"]}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.run_loop(**settings)
        self.assertFalse(self.client.calls)
        self.assertFalse(self.evaluator.calls)


if __name__ == "__main__":
    unittest.main()
