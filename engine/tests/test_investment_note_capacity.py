"""Actual request-size regression for exact research facts; no network calls."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from early_winter.investment_agent import InvestmentResearchTools, fit_model_messages
from early_winter.investment_agent_model import ResponsesInvestmentAgentModel, InvestmentAgentModelError, MAX_REQUEST_BYTES
from test_investment_judgment import fact, note


class NoteCapacityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.runtime = InvestmentResearchTools(yahoo=None, knowledge_db=None, records_dir=self.path,
            memory_search=lambda *a, **k: {"status": "unavailable", "memories": [], "receipts": []})
        self.calls = []
        def forbidden(*args, **kwargs):
            self.calls.append(True)
            raise AssertionError("No API request belongs in an offline capacity test")
        self.provider = ResponsesInvestmentAgentModel("offline-test-only", None, self.path / "requests", transport=forbidden)

    def tearDown(self):
        self.assertEqual(self.calls, [])
        self.temp.cleanup()

    def populated(self):
        self.runtime._add_evidence("get_news", {"symbol": "AAA"}, {"data": {"symbol": "AAA",
            "articles": [{"title": "Source " + str(index), "summary": "來源資料" * 375} for index in range(24)]},
            "captured_at": "2026-11-16T00:00:00+00:00"})
        self.runtime.execute("record_research_notes", {
            "facts": [fact("E1", f"/articles/{index}/summary") for index in range(24)],
            "notes": [note("The event date affects execution timing only.", impact="timing")]})
        self.runtime.execute("record_research_notes", {"facts": [], "notes": [
            note("Keep the directional view; use a conditional entry until the date is verified.",
                 kind="resolution", impact="timing", status="resolved", decision="conditional", supersedes=["N1"]),
            note("Margin stability remains an explicit assumption.", kind="assumption", impact="direction",
                 decision="reduce_conviction")]})

    def fit(self, messages, definitions):
        fitted = fit_model_messages(self.provider, messages, definitions, runtime=self.runtime)
        payload = self.provider.prepare_request(messages=fitted, tools=definitions)
        size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        self.assertLessEqual(size, MAX_REQUEST_BYTES)
        return json.loads(fitted[1]["content"])

    def test_large_ledger_fits_research_and_closing_without_losing_originals(self):
        self.populated()
        original = deepcopy(self.runtime.research_notes.context())
        fingerprint = self.runtime.research_notes.fingerprint()
        messages = self.runtime.messages("Equipment outlook", [], steps_left=5, tools_left=8)
        with self.assertRaises(InvestmentAgentModelError) as error:
            self.provider.prepare_request(messages=messages, tools=self.runtime.definitions())
        self.assertEqual(error.exception.code, "context_limit")
        state = self.fit(messages, self.runtime.definitions())
        research = state["research_state"]
        self.assertGreater(research["deferred"]["fact_count"], 0)
        notes = {row["id"]: row for row in research["notes"]}
        self.assertEqual(notes["N1"]["status"], "resolved")
        self.assertEqual(notes["N1"]["resolved_by"], ["N2"])
        self.assertEqual(notes["N3"]["status"], "open")
        self.assertIn("Margin stability", notes["N3"]["text"])
        preview, definitions = self.runtime.finalization_preview("Equipment outlook", steps_left=2, tools_left=4)
        self.fit(preview, definitions)
        self.assertEqual(self.runtime.research_notes.context(), original)
        self.assertEqual(self.runtime.research_notes.fingerprint(), fingerprint)

    def test_explicit_deferred_read_survives_next_capacity_fit(self):
        self.populated()
        state = self.fit(self.runtime.messages("Equipment outlook", [], steps_left=5, tools_left=8), self.runtime.definitions())
        available = {row["id"] for row in state["research_state"]["facts"]}
        identifier = next(row["id"] for row in self.runtime.research_notes.context()["facts"] if row["id"] not in available)
        reply = self.runtime.execute("read_research_notes", {"ids": [identifier], "offset": 0, "max_bytes": 16000})
        self.assertEqual(reply["records"][0]["value"], "來源資料" * 375)
        state = self.fit(self.runtime.messages("Equipment outlook", [], steps_left=4, tools_left=7), self.runtime.definitions())
        selected = {row["id"]: row for row in state["research_state"]["facts"]}
        self.assertEqual(selected[identifier], reply["records"][0])

    def test_more_than_24_record_ids_can_be_read_and_indexed(self):
        self.runtime._add_evidence("get_news", {"symbol": "AAA"}, {"data": {"values": list(range(30))},
            "captured_at": "2026-11-16T00:00:00+00:00"})
        self.runtime.execute("record_research_notes", {
            "facts": [fact("E1", f"/values/{index}") for index in range(30)], "notes": []})
        ids = [f"F{index}" for index in range(1, 31)]
        reply = self.runtime.execute("read_research_notes", {"ids": ids, "offset": 0, "max_bytes": 60000})
        self.assertEqual([row["value"] for row in reply["records"]], list(range(30)))
        seen, offset = [], 0
        while offset is not None:
            page = self.runtime.execute("read_research_notes", {"ids": [], "offset": offset, "max_bytes": 512})
            seen.extend(row["id"] for row in page["records"])
            offset = page["next_offset"]
        self.assertEqual(seen, ids)


if __name__ == "__main__":
    unittest.main()
