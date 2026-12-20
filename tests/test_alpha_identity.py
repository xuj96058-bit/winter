"""Only synthetic in-memory Arrow crosswalks. No market files, prices or journals."""
from datetime import date
import unittest
from unittest.mock import patch

import pyarrow as pa
import pyarrow.dataset as ds

from winter_agents.alpha_lab import hub_io, identity


def entry(symbol, first="2019-01-01", last="2021-12-31", **columns):
    return dict(symbol=symbol, day=date.fromisoformat(first),
                through_day=date.fromisoformat(last) if last else None, **columns)


def crosswalk(lo="2020-01-01", hi="2020-12-31", **tables):
    # Retain the actual Snapshot.dataset date predicate and Arrow projection.
    datasets = {}
    for name, rows in tables.items():
        fields = ["index_ticker", "yahoo_ticker"] if name == "us_identifiers" else ["vendor_code"]
        schema = pa.schema([("day", pa.date32()), ("through_day", pa.date32()),
                            ("symbol", pa.string()), *((k, pa.string()) for k in fields)])
        datasets[name] = ds.dataset(pa.Table.from_pylist(rows, schema=schema))

    def init(src, _root):
        src.tables = datasets
        src.tick = lambda: None

    def memory_table(name, *, format):
        return datasets[name]

    with patch.object(hub_io.Snapshot, "__init__", init), \
         patch.object(hub_io.Snapshot, "path", lambda src, name: name), \
         patch.object(ds, "dataset", memory_table):
        return identity.aliases(None, lo, hi)


class Conflicts(unittest.TestCase):
    def test_transitive_rename_and_bidirectional_lookup(self):
        aliases = crosswalk(
            us_identifiers=[entry("NEW", index_ticker="OLD", yahoo_ticker="new.a")],
            us_segments=[entry("OLD", vendor_code="PRIOR"),
                         entry("NEW", first="2020-06-01", vendor_code="NEXT")])
        group = frozenset(["NEW", "OLD", "NEW-A", "PRIOR", "NEXT"])
        self.assertEqual(set(aliases), group)
        for code in (*group, "US.OLD", "NEW.A", "PRIOR.US", "NEXT~202112"):
            self.assertEqual(identity.keys(code, aliases), group)
            self.assertIsInstance(identity.keys(code, aliases), frozenset)

    def test_inclusive_overlap_and_no_unrelated_future_or_past_bridges(self):
        records = [
            entry("BASE", last="2019-12-31", vendor_code="PAST"),
            entry("BASE", last="2020-01-01", vendor_code="LEFT"),
            entry("BASE", first="2020-12-31", vendor_code="RIGHT"),
            entry("BASE", first="2021-01-01", vendor_code="FUTURE"),
            entry("RIGHT", first="2021-01-01", vendor_code="OTHER"),
            entry("OTHER", last=None, vendor_code="OPEN"),
        ]
        aliases = crosswalk(us_segments=records)
        self.assertEqual(aliases["LEFT"], {"LEFT", "RIGHT", "BASE"})
        self.assertEqual(aliases["OPEN"], {"OTHER", "OPEN"})
        self.assertNotIn("PAST", aliases)
        self.assertNotIn("FUTURE", aliases)
        one = crosswalk(hi="2020-01-01", us_segments=records)
        self.assertEqual(one["BASE"], {"BASE", "LEFT"})

    def test_reused_name_conflicts_only_in_overlapping_windows(self):
        rows = [
            entry("AAA~202005", last="2020-05-31", index_ticker="PREV"),
            entry("AAA", first="2020-07-01", index_ticker="POST"),
        ]
        both = crosswalk(us_identifiers=rows)
        self.assertEqual(identity.keys("AAA~202005", both), {"AAA", "PREV", "POST"})
        self.assertEqual(crosswalk(lo="2020-06-01", us_identifiers=rows)["AAA"], {"AAA", "POST"})
        self.assertEqual(crosswalk(hi="2020-06-30", us_identifiers=rows)["AAA"], {"AAA", "PREV"})

    def test_invalid_values_do_not_create_shared_null_aliases(self):
        aliases = crosswalk(us_identifiers=[
            entry("ONE", index_ticker=None, yahoo_ticker="--"),
            entry("TWO", index_ticker=None, yahoo_ticker="--"),
            entry("THREE", index_ticker="US.BRK.B", yahoo_ticker="BAD~DATE"),
        ])
        self.assertEqual(aliases["ONE"], {"ONE"})
        self.assertEqual(aliases["TWO"], {"TWO"})
        self.assertEqual(aliases["THREE"], {"THREE", "BRK-B"})
        self.assertEqual(set(aliases), {"ONE", "TWO", "THREE", "BRK-B"})
        for value in [None, float("nan"), True, "", "  ", "Ａ", "A~12345", "a/b", "AB~1234567"]:
            with self.subTest(value=value):
                self.assertEqual(identity.keys(value, aliases), frozenset())

    def test_absent_tables_and_unknown_valid_name(self):
        self.assertEqual(crosswalk(), {})
        self.assertEqual(crosswalk(us_segments=[]), {})
        self.assertEqual(identity.keys("US.brk.b~201601", {}), frozenset(["BRK-B"]))
        self.assertEqual(identity.keys("abc.US", {}), frozenset(["ABC"]))
        with self.assertRaises(ValueError):
            crosswalk(lo="2021-01-01")
        with self.assertRaises(ValueError):
            crosswalk(lo="20200101")
