"""Cross-stage provenance and budget boundaries; all model actions are offline."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench import research_api as channel
from early_winter.workbench import research_experiment_store as snapshots
from early_winter.workbench import research_harness as configs
from early_winter.workbench import research_harness2 as bridge
from early_winter.workbench import research_experiment_workflow as workflow
from test_research_harness2 import FakeAPI


class ResearchBoundaries(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="experiment-boundary-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.knowledge = KnowledgeStore(self.root / "knowledge.db")
        self.source = self.knowledge.import_source("method.txt", b"Demand revenue 100. Cash flow 40.", "Method")
        self.library = bridge.ExperienceStore(self.root / "library")
        self.config = configs.freeze_config({**configs.validate_config(configs.freeze_config()),
            "name": "candidate", "research_guidance": "CANDIDATE-GUIDANCE: verify the evidence."})
        self.exp = {"cue": "financial research", "lesson": "Read source context before writing.",
                    "evidence": "base/find and aggregate/find", "limitations": "one development observation"}
        socket_guard = patch("socket.socket.connect", side_effect=AssertionError("network forbidden"))
        socket_guard.start()
        self.addCleanup(socket_guard.stop)

    def snapshot(self, name, *, news=None, knowledge=None, source=None):
        knowledge, source = knowledge or self.knowledge, source or self.source
        return snapshots.create_snapshot(self.root / "snapshots", knowledge, [source["id"]],
            as_of=datetime.now(timezone.utc).isoformat(), case_id=name,
            objective="Research demand revenue.", news_db_path=news)

    def add_experience(self, snapshot, event, *, ancestors=()):
        return self.library.add(snapshot_dir=snapshot["snapshot_dir"], event_id=event,
            harness=self.config, experience=self.exp, experiment_id="experiment-" + event,
            split="development", ancestors=ancestors)

    def candidate_file(self, snapshot, name="candidate"):
        directory = self.root / name
        directory.mkdir()
        channel.write_json(directory / "candidate.json", self.config)
        provenance = {"version": 1, "harness_id": self.config["id"], "split": "development",
            "event_ids": [snapshot["case_id"] + "-event"], "lineage": [{"snapshot_dir": snapshot["snapshot_dir"],
                "snapshot_id": snapshot["snapshot_id"]}], "experiment_id": snapshot["case_id"]}
        provenance["digest"] = bridge._trace_digest(provenance)
        channel.write_json(directory / "candidate_provenance.json", provenance)
        return directory / "candidate.json"

    def news(self):
        path = self.root / "private-news.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE articles (id TEXT PRIMARY KEY,metadata_json TEXT,canonical_url TEXT,first_seen TEXT,updated_at TEXT,published_sort TEXT)")
            when = "2025-01-01T00:00:00+00:00"
            db.execute("INSERT INTO articles VALUES(?,?,?,?,?,?)", ("one", json.dumps({"title": "private report",
                "content": "Scoped private news facts", "published_at": when, "content_scope": "full_text"}),
                "https://example.org/one", when, when, when))
        return path

    def test_library_does_not_import_news_from_an_unauthorized_database(self):
        prior = self.snapshot("prior", news=self.news())
        self.add_experience(prior, "prior-event")
        current = self.snapshot("current")  # No news database authorized for this task.
        receipts = self.library.export_for(current, self.root / "library-view", event_id="current-event")
        self.assertEqual(receipts, [], "Earlier news-derived guidance must require the same authorized news scope.")

    def test_ancestor_event_experience_does_not_reenter_that_event(self):
        first = self.snapshot("first")
        self.add_experience(first, "event-A")
        second = self.snapshot("second")
        ancestors = self.library.export_for(second, self.root / "second-view", event_id="event-B")
        self.assertEqual(len(ancestors), 1)
        self.add_experience(second, "event-B", ancestors=ancestors)
        current = self.snapshot("current")
        receipts = self.library.export_for(current, self.root / "current-view", event_id="event-A")
        self.assertEqual(receipts, [], "A descendant of event-A still contains event-A improvement information.")

    def test_ancestor_source_revocation_prevents_reusing_descendant_experience(self):
        first = self.snapshot("first")
        self.add_experience(first, "event-A")
        second = self.snapshot("second")
        ancestors = self.library.export_for(second, self.root / "second-view", event_id="event-B")
        self.add_experience(second, "event-B", ancestors=ancestors)
        current = self.snapshot("current")
        # The descendant's own snapshot remains intact; its earlier fixture is invalidated.
        (Path(first["snapshot_dir"]) / "knowledge.sqlite3").write_bytes(b"revoked fixture")
        receipts = self.library.export_for(current, self.root / "current-view", event_id="event-C")
        self.assertEqual(receipts, [])

    def test_library_entry_content_must_match_its_content_addressed_id(self):
        prior = self.snapshot("prior")
        identifier = self.add_experience(prior, "prior-event")
        path = self.library.root / (identifier + ".json")
        entry = json.loads(path.read_text(encoding="utf-8"))
        entry["experience"]["lesson"] = "Changed after the original experience was recorded."
        channel.write_json(path, entry)
        current = self.snapshot("current")
        receipts = self.library.export_for(current, self.root / "view", event_id="current-event")
        self.assertEqual(receipts, [], "An edited experience cannot retain its original content-addressed identity.")

    def test_fixed_config_rechecks_development_lineage_before_every_model_request(self):
        development = self.snapshot("development")
        candidate_dir = self.root / "candidate"
        candidate_dir.mkdir()
        channel.write_json(candidate_dir / "candidate.json", self.config)
        provenance = {"version": 1, "harness_id": self.config["id"], "split": "development",
            "event_ids": ["development-event"], "lineage": [{"snapshot_dir": development["snapshot_dir"],
                "snapshot_id": development["snapshot_id"]}], "experiment_id": "development"}
        provenance["digest"] = bridge._trace_digest(provenance)
        channel.write_json(candidate_dir / "candidate_provenance.json", provenance)
        heldout_knowledge = KnowledgeStore(self.root / "heldout.db")
        heldout_source = heldout_knowledge.import_source("heldout.txt", b"Demand revenue 120. Cash flow 45.", "Heldout")
        heldout = self.snapshot("heldout", knowledge=heldout_knowledge, source=heldout_source)
        budget = channel.Budget(self.root / "budget.json", max_usd=15)
        api = channel.ResearchAPI("offline-boundary-placeholder", budget,
            transport=lambda *args: self.fail("No transport permitted"))
        calls = []
        def step(provider, model, credential, messages, definitions):
            calls.append(deepcopy(messages))
            observations = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            if not observations:
                self.knowledge.delete_source(self.source["id"])
                return {"kind": "tool", "name": "search_knowledge", "arguments": {"query": "Demand revenue", "limit": 2}, "call_id": "find", "usage": {}}
            eid = observations[0]["evidence"][0]["id"]
            return {"kind": "tool", "name": "save_research_result", "arguments": {"title": "Report",
                "text": "Revenue is supported by the source. [" + eid + "]", "citations": [eid], "gaps": ["Limited context"]},
                "call_id": "save", "usage": {}}
        with self.assertRaises(ValueError):
            workflow.evaluate_configs([{"snapshot_dir": heldout["snapshot_dir"], "event_id": "heldout-event", "split": "heldout"}],
                self.root / "evaluation", api=api, candidate_config=candidate_dir / "candidate.json", repeats=1,
                model_step=step, judge=lambda _: {})
        self.assertEqual(len(calls), 1, "Revoked development guidance must not be sent in a second model request.")

    def test_continued_optimization_keeps_base_ancestors_in_candidate_and_experience(self):
        prior = self.snapshot("prior")
        previous = self.candidate_file(prior)
        current = self.snapshot("current")
        api = FakeAPI(self.root)
        report = bridge.run_experiment(current["snapshot_dir"], self.root / "continued", api=api,
            base_config=previous, model_step=api.step, submit=api.submit, library_root=self.root / "new-library")
        self.assertEqual(report["status"], "candidate_ready")
        config, provenance = bridge.read_config_provenance(self.root / "continued" / "candidate.json")
        self.assertEqual(config["parent_id"], self.config["id"])
        self.assertEqual({r["snapshot_id"] for r in provenance["lineage"]},
                         {prior["snapshot_id"], current["snapshot_id"]})
        self.assertIn("prior-event", provenance["event_ids"])
        experience = json.loads((self.root / "new-library" / (report["experience_id"] + ".json")).read_text(encoding="utf-8"))
        self.assertIn(prior["snapshot_id"], [r["snapshot_id"] for r in experience["lineage"]])
        (Path(prior["snapshot_dir"]) / "knowledge.sqlite3").write_bytes(b"withdrawn earlier fixture")
        with self.assertRaises(ValueError):
            bridge.read_config_provenance(self.root / "continued" / "candidate.json")

    def test_custom_base_without_lineage_is_rejected_before_execution(self):
        current = self.snapshot("current")
        api = FakeAPI(self.root)
        with self.assertRaises(ValueError):
            bridge.run_experiment(current["snapshot_dir"], self.root / "unsafe", api=api,
                base_config=self.config, model_step=api.step, submit=api.submit)
        self.assertFalse((self.root / "unsafe").exists())
        self.assertEqual(api.model_calls, [])
        self.assertEqual(api.submissions, [])
        self.assertIsNone(bridge.read_config_provenance(None)[1])

    def test_keep_base_is_reported_as_no_change_and_cannot_be_registered(self):
        current = self.snapshot("current")
        api = FakeAPI(self.root)
        def keep(name, properties, prompt, *, system, label):
            self.assertEqual(name, "submit_harness", "No-change experiments should not pay for reflection.")
            api._charge(prompt, label)
            return {field: "" for field in bridge.COMPONENTS.values()} | {"notes": "KEEP_BASE"}
        report = bridge.run_experiment(current["snapshot_dir"], self.root / "unchanged", api=api,
            model_step=api.step, submit=keep, library_root=self.root / "new-library")
        self.assertEqual(report["status"], "no_change")
        self.assertFalse(report["guidance_changed"])
        self.assertIsNone(report["experience_id"])
        self.assertNotEqual(report["base_harness_id"], report["candidate_harness_id"],
                            "Metadata identity can change without guidance changing.")
        with self.assertRaises(ValueError):
            workflow.register_candidate(self.root / "registry", self.root / "unchanged" / "candidate.json",
                experiment_report=report, snapshot_dirs=[current["snapshot_dir"]])
        self.assertFalse((self.root / "registry" / "candidates").exists())

    def test_storage_reparse_metadata_is_rejected_before_any_write_or_resolution(self):
        # Windows sandbox may prohibit creating a real junction. Exercise the
        # same metadata result against real storage paths without creating one.
        directory = self.root / "reparse-output"
        directory.mkdir()
        actual = getattr(Path, "is_junction", lambda _: False)
        with patch.object(Path, "is_junction", lambda path: path == directory or actual(path), create=True):
            with self.assertRaises(ValueError):
                channel.write_json(directory / "receipt.json", {"status": "must not write"})
            with self.assertRaises(ValueError):
                channel.Budget(directory / "budget.json")
        self.assertEqual(list(directory.iterdir()), [])

    def test_shared_budget_persists_unknown_cost_across_channel_recreation(self):
        path = self.root / "budget.json"
        budget = channel.Budget(path, max_usd=0.10)
        payload = {"model": "gpt-6.1-sol", "service_tier": "default", "input": "test", "max_output_tokens": 4096}
        identifier = budget.reserve(payload, "failed-once")
        budget.settle(identifier, failed=True)
        reopened = channel.Budget(path, max_usd=0.10)
        self.assertEqual(reopened.summary()["unknown_requests"], 1)
        with self.assertRaises(channel.BudgetExceeded):
            reopened.reserve(payload, "second")
        self.assertLessEqual(reopened.summary()["estimated_upper_usd"], 0.10)

    @unittest.skipUnless(os.name == "nt", "Windows junction boundary")
    def test_json_writer_and_budget_reject_windows_junction_paths(self):
        target = self.root / "outside-output-namespace"
        target.mkdir()
        link = self.root / "apparently-local-output"
        result = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            self.skipTest("Windows junction creation unavailable")
        self.addCleanup(link.rmdir)
        self.assertTrue(link.is_junction())
        with self.subTest(operation="write_json"):
            with self.assertRaises(ValueError):
                channel.write_json(link / "receipt.json", {"status": "test"})
        with self.subTest(operation="Budget"):
            with self.assertRaises(ValueError):
                channel.Budget(link / "budget.json")


if __name__ == "__main__":
    unittest.main()
