"""Exact focused financial evidence and persistent selected-field views."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from early_winter.investment_evidence_views import (append_json_pointer, field_locator,
    merge_evidence_fields, read_evidence_fields, resolve_json_pointer)


def size(value):
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                          separators=(",", ":")).encode("utf-8"))


def financial_source():
    return {"id": "E8", "sha256": "snapshot-one", "available_at": "2026-11-15T10:00:00Z",
        "data": {"symbol": "NVT", "statement": "income", "freq": "quarterly", "currency": "USD",
            "rows": [{"item": "Total Revenue", "2026-09-30": 1_251_500_000, "2026-06-30": 1_187_300_000},
                     {"item": "Diluted EPS", "2026-09-30": 1.23456789012345, "2026-06-30": None},
                     {"item": "Net Income", "2026-09-30": -18_500_000, "2026-06-30": 0}]}}


class EvidenceViewTests(unittest.TestCase):
    def test_financial_index_exposes_metric_rows_and_actual_period_paths(self):
        source = financial_source()
        index = field_locator(source["data"])
        fields = {row["pointer"]: row for row in index["fields"]}
        self.assertEqual(set(fields), {"/symbol", "/statement", "/freq", "/currency", "/rows"})
        self.assertEqual(fields["/rows"]["columns"], ["item", "2026-09-30", "2026-06-30"])
        self.assertEqual(fields["/rows"]["rows"][1],
                         {"pointer": "/rows/1", "label_field": "item", "label": "Diluted EPS"})
        pointer = append_json_pointer(fields["/rows"]["rows"][1]["pointer"], "2026-09-30")
        self.assertEqual(resolve_json_pointer(source["data"], pointer), 1.23456789012345)
        self.assertNotIn("1251500000", json.dumps(index))
        self.assertTrue(index["complete"])

    def test_read_exact_numeric_null_and_zero_values_with_source_identity(self):
        source = financial_source()
        paths = ["/rows/0/2026-09-30", "/rows/1/2026-09-30", "/rows/1/2026-06-30",
                 "/rows/2/2026-09-30", "/rows/2/2026-06-30"]
        result = read_evidence_fields(source, paths)
        self.assertEqual([row["value"] for row in result["fields"]],
                         [1_251_500_000, 1.23456789012345, None, -18_500_000, 0])
        self.assertEqual(result["source_sha256"], source["sha256"])
        self.assertEqual(result["evidence_id"], "E8")
        self.assertEqual(result["available_at"], source["available_at"])
        self.assertEqual(result["deferred_count"], 0)

    def test_json_pointer_escaping_dotted_keys_empty_keys_and_arrays(self):
        data = {"a/b": {"~key": {"trailing.PE": [0, {"": 18.75}]}},
                "~1": "literal-tilde-one", "a%2Fb": "percent-literal"}
        path = "/a~1b/~0key/trailing.PE/1/"
        self.assertEqual(resolve_json_pointer(data, path), 18.75)
        self.assertEqual(resolve_json_pointer(data, "/~01"), "literal-tilde-one")
        self.assertEqual(resolve_json_pointer(data, "/a%2Fb"), "percent-literal")
        copied = resolve_json_pointer(data, "")
        copied["a/b"].clear()
        self.assertTrue(data["a/b"])

    def test_invalid_pointer_is_content_free_and_does_not_guess_alternative_path(self):
        data = {"a": [1, 2], "a.b": "private-value"}
        for path in ("a.b", "#/a/0", "/a/-", "/a/-1", "/a/01", "/a/+1", "/a/2",
                     "/a/0/x", "/bad~escape", "/bad~", "/a/b", None):
            with self.subTest(path=path), self.assertRaises(ValueError) as failed:
                resolve_json_pointer(data, path)
            self.assertNotIn("private-value", str(failed.exception))
        result = read_evidence_fields({"id": "E1", "data": data}, ["/missing", "/a.b"])
        self.assertEqual([row["status"] for row in result["fields"]], ["invalid_pointer", "ok"])

    def test_large_array_returns_narrow_locator_instead_of_a_raw_json_page(self):
        source = financial_source()
        source["data"]["rows"] *= 500
        result = read_evidence_fields(source, ["/rows"], max_bytes=1800)
        row = result["fields"][0]
        self.assertEqual(row["status"], "too_large")
        self.assertNotIn("value", row)
        self.assertIn("locator", row)
        self.assertFalse(row["locator"]["complete"])
        self.assertLessEqual(size(result), 1800)
        exact = read_evidence_fields(source, ["/rows/1499/2026-09-30"], max_bytes=600)
        self.assertEqual(exact["fields"][0]["value"], -18_500_000)

    def test_field_index_keeps_sibling_keys_before_enriching_large_table(self):
        source = financial_source()
        source["data"]["rows"] *= 100
        source["data"]["after_rows"] = {"reporting.period": "2026-Q3"}
        index = field_locator(source["data"], max_bytes=1600)
        self.assertIn("/after_rows", [row["pointer"] for row in index["fields"]])
        self.assertLessEqual(size(index), 1600)
        self.assertFalse(index["complete"])
        narrow = field_locator(source["data"], pointer="/rows/299")
        self.assertEqual([row["pointer"] for row in narrow["fields"]],
                         ["/rows/299/item", "/rows/299/2026-09-30", "/rows/299/2026-06-30"])

    def test_repeated_focused_reads_merge_by_pointer_without_losing_prior_facts(self):
        source = financial_source()
        first = read_evidence_fields(source, ["/rows/0/2026-09-30", "/rows/0/2026-09-30"])
        self.assertEqual(first["requested_count"], 1)
        kept = merge_evidence_fields(None, first)
        second = read_evidence_fields(source, ["/rows/1/2026-09-30", "/rows/0/2026-09-30"])
        combined = merge_evidence_fields(kept, second)
        self.assertEqual([row["pointer"] for row in combined["fields"]],
                         ["/rows/0/2026-09-30", "/rows/1/2026-09-30"])
        self.assertEqual([row["value"] for row in combined["fields"]], [1_251_500_000, 1.23456789012345])
        combined["fields"][0]["value"] = 99
        self.assertEqual(kept["fields"][0]["value"], 1_251_500_000)

    def test_failed_read_cannot_erase_retained_field_and_new_snapshot_cannot_merge(self):
        source = financial_source()
        view = merge_evidence_fields(None, read_evidence_fields(source, ["/rows/0/2026-09-30"]))
        failed = {"evidence_id": "E8", "source_sha256": "snapshot-one", "available_at": source["available_at"],
                  "fields": [{"pointer": "/rows/0/2026-09-30", "status": "invalid_pointer"}]}
        self.assertEqual(merge_evidence_fields(view, failed), view)
        failed["source_sha256"] = "snapshot-two"
        with self.assertRaisesRegex(ValueError, "evidence_snapshot_changed"):
            merge_evidence_fields(view, failed)

    def test_retained_fact_count_is_not_capped_when_byte_capacity_allows(self):
        source = {"id": "E1", "data": {str(index): index for index in range(150)}}
        view = None
        for start in (0, 50, 100):
            response = read_evidence_fields(source, ["/" + str(index) for index in range(start, start + 50)])
            self.assertEqual(response["deferred_count"], 0)
            view = merge_evidence_fields(view, response)
        self.assertEqual(len(view["fields"]), 150)
        self.assertEqual([row["value"] for row in view["fields"]], list(range(150)))

    def test_combined_capacity_defers_whole_fields_instead_of_truncating_values(self):
        source = {"id": "E1", "data": {"one": "a" * 250, "two": "b" * 250}}
        response = read_evidence_fields(source, ["/one", "/two"], max_bytes=650)
        self.assertEqual(response["fields"][0]["value"], "a" * 250)
        self.assertEqual(response["deferred_count"], 1)
        self.assertEqual(len(response["fields"]), 1)
        self.assertLessEqual(size(response), 650)

    def test_input_validation_and_read_calls_leave_source_unchanged(self):
        source = financial_source()
        before = deepcopy(source)
        field_locator(source["data"])
        read_evidence_fields(source, ["/rows/0", ""])
        self.assertEqual(source, before)
        for capacity in (0, 511, True, 800.0):
            with self.subTest(capacity=capacity), self.assertRaises(ValueError):
                field_locator(source["data"], max_bytes=capacity)
        for pointers in ([], "", [1]):
            with self.subTest(pointers=pointers), self.assertRaises(ValueError):
                read_evidence_fields(source, pointers)


if __name__ == "__main__":
    unittest.main()
