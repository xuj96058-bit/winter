"""Fabricated daily and session receipts only. Never access the installed hub."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from winter_agents.alpha_lab.hub_io import Snapshot
from winter_agents.settlement_review import quote_check
from tests.test_alpha_data import Archive


def synthetic(previous="2024-03-08", current="2024-03-11", *, half=False):
    before, day = pd.Timestamp(previous), pd.Timestamp(current)
    other = day + pd.Timedelta(days=3)
    panel = pd.DataFrame([
        dict(day=d, symbol=s, open=49., high=51., low=48., close=50., volume=12_080., _quote=100.,
             member=True, eligible=True, f_signal=.3, formula=.9, target=.1)
        for d in (before, day, other) for s in ("AAA", "BBB")
    ], index=[14, 29, 31, 53, 62, 70])
    panel.loc[31, ["open", *quote_check.FIELDS]] = np.nan
    panel.loc[31, ["member", "eligible"]] = False
    panel.loc[62, ["close", "_quote"]] = [10., 800.]
    start = int((day + pd.Timedelta(hours=9, minutes=30)).tz_localize("America/New_York").timestamp()*1000)
    count = 7 if half else 13
    stop = start + count * 1_800_000
    key = dict(day=day.date(), available_on=day.date(), symbol="AAA")
    qa = dict(**key, complete=True, upstream_flag=False, close_gap_bps=-10.)
    data = {
        "us_sip_day": dict(**key, raw_close=100.04, open=99., high=102., low=98., close=100.,
                           volume=1_052_643., aclose=777.),
        "us_30m_checks": dict(**qa, expected30=count, unique_bars=count, n=count, first_ms=start,
                              last_ms=stop-1_800_000, all_valid=True),
        "us_intraday_checks": dict(**qa, expected5=count*6, n=count*6,
                                   first_ms=start+300_000, last_ms=stop),
        "us_actions": dict(**key, dividend=0., split=0.),
    }
    return panel, data, [("AAA", current)]


class SettlementQuotes(unittest.TestCase):
    def archive(self, data, *, duplicate=None, absent=None, empty=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db = Archive(Path(temp.name))
        for table, row in data.items():
            if table == absent:
                continue
            tomorrow = (pd.Timestamp(row["day"]) + pd.Timedelta(days=1)).date()
            # In-range foreign and future same-name observations must never be read.
            rows = [dict(row, symbol="BBB"), dict(row, day=tomorrow, available_on=tomorrow)]
            if table != empty:
                rows.append(row)
            if table == duplicate:
                rows.append(row)
            db.write(table, rows)
        return Snapshot(db.root)

    def test_read_exact_keys_copy_only_permitted_fields_and_ignore_future_conversion(self):
        panel, data, request = synthetic()
        data["us_intraday_checks"].update(n=77, complete=False)
        src = self.archive(data, empty="us_actions")
        original = panel.copy()
        with patch.object(src, "read", wraps=src.read) as reader:
            changed, checks = quote_check.apply_close(panel, src, request)
        self.assertEqual(len(reader.call_args_list), 4)
        for call in reader.call_args_list:
            name, cols, lo, hi = call.args
            self.assertEqual(lo, hi)
            self.assertEqual(str(lo), request[0][1])
            self.assertEqual(["AAA"], call.kwargs["ids"])
            self.assertNotIn("aclose", cols)
            self.assertNotIn("adj_close", cols)
            self.assertIn(name, data)
        pd.testing.assert_frame_equal(panel, original)
        valid = original.copy()
        valid.loc[31, ["close", "high", "low", "_quote", "volume"]] = [
            50.02, 51.*1.0004, 49.*1.0004, 100.04, 1_052_643.]
        pd.testing.assert_frame_equal(valid, changed)
        self.assertTrue(np.isnan(changed.at[31, "open"]))
        item, = checks
        self.assertTrue(item["applied"])
        self.assertEqual("2024-03-08", item["prior_day"])
        self.assertEqual("ok", item["session_30m"])
        self.assertFalse(item["intraday_authorized"] or item["independent_vendor"])
        self.assertEqual(1, item["minute_audit"]["missing5"])
        self.assertFalse(item["minute_audit"]["complete_5m"])
        self.assertFalse(item["minute_audit"]["intraday_authorized"])
        self.assertEqual(src.version, item["snapshot"])
        self.assertEqual(set(data), set(item["sources"]))
        for name, ref in item["sources"].items():
            self.assertEqual(src.used[name]["sha256"], ref["sha256"])
        wire = json.dumps(checks, allow_nan=False)
        self.assertNotIn("100.04", wire)
        self.assertNotIn("1052643", wire)

    def test_holiday_short_session_and_zero_volume_mark(self):
        panel, data, request = synthetic("2024-11-27", "2024-11-29", half=True)
        panel.loc[31, ["close", "volume"]] = [50.01, 0.]
        out, checks = quote_check.apply_close(panel, self.archive(data), request)
        item, = checks
        self.assertTrue(item["applied"])
        self.assertEqual(42, item["minute_audit"]["expected5"])
        self.assertTrue(item["minute_audit"]["complete_5m"])
        self.assertFalse(item["minute_audit"]["intraday_authorized"])
        self.assertEqual("2024-11-27", item["prior_day"])
        self.assertAlmostEqual(50.02, out.at[31, "close"])

    def test_action_ohlc_basis_grid_clock_and_quality_are_mandatory(self):
        cases = {
            "us_actions": [dict(dividend=.01), dict(split=2.), dict(dividend=np.nan), dict(split=.25)],
            "us_sip_day": [dict(open=0.), dict(volume=0.), dict(low=100.), dict(high=99.5),
                           dict(raw_close=np.nan), dict(close=np.inf), dict(raw_close=102.)],
            "us_30m_checks": [dict(complete=False), dict(all_valid=False), dict(upstream_flag=True),
                              dict(n=14), dict(unique_bars=12), dict(expected30=7), dict(first_ms=0),
                              dict(last_ms=0), dict(close_gap_bps=np.nan), dict(close_gap_bps=10.0001),
                              dict(close_gap_bps=-10.0001)],
        }
        for name, edits in cases.items():
            for change in edits + [dict(available_on=pd.Timestamp("2024-03-12").date())]:
                with self.subTest(table=name, fields=change):
                    panel, data, request = synthetic()
                    data[name].update(change)
                    result, checks = quote_check.apply_close(panel, self.archive(data), request)
                    self.assertFalse(checks[0]["applied"])
                    self.assertTrue(checks[0]["reason"])
                    pd.testing.assert_frame_equal(panel, result)
                    json.dumps(checks, allow_nan=False)

    def test_missing_duplicate_and_optional_session_certificates(self):
        panel, data, request = synthetic()
        for name in data:
            for cause in ("absent", "empty", "duplicate"):
                with self.subTest(name=name, cause=cause):
                    src = self.archive(data, **{cause: name})
                    result, checks = quote_check.apply_close(panel, src, request)
                    if name == "us_intraday_checks":
                        self.assertTrue(checks[0]["applied"])
                        self.assertIsNone(checks[0]["minute_audit"]["complete_5m"])
                        self.assertFalse(checks[0]["intraday_authorized"])
                    elif name == "us_actions" and cause == "empty":
                        self.assertTrue(checks[0]["applied"])
                    else:
                        self.assertFalse(checks[0]["applied"])
                        pd.testing.assert_frame_equal(panel, result)

    def test_invalid_or_usable_panel_keys_need_no_reads(self):
        panel, data, request = synthetic()
        src = self.archive(data)
        cases = [
            (panel, [("BBB", request[0][1])]), (panel, [("NOTHERE", request[0][1])]),
            (panel, [("AAA", "2024-03-12")]), (panel, request * 2),
            (pd.concat([panel, panel.loc[[31]]]), request), (panel.drop(index=14), request),
            (pd.concat([panel, panel.loc[[14]]]), request),
        ]
        for key, bad in (("close", 0.), ("volume", 0.), ("_quote", np.nan), ("_quote", -1.)):
            corrupted = panel.copy()
            corrupted.at[14, key] = bad
            cases.append((corrupted, request))
        with patch.object(src, "read", side_effect=AssertionError("unexpected source query")):
            for other, req in cases:
                result, checks = quote_check.apply_close(other, src, req)
                self.assertTrue(all(not x["applied"] for x in checks))
                self.assertEqual(len(checks), len(req))
                pd.testing.assert_frame_equal(other, result)
            with self.assertRaises(ValueError):
                quote_check.apply_close(panel, src, [("../AAA", request[0][1])])
            with self.assertRaises(ValueError):
                quote_check.apply_close(panel, src, [("AAA", "2024-03-1")])

    def test_no_synthetic_chain_on_consecutive_missing_dates(self):
        panel, data, request = synthetic()
        panel.at[62, "day"] = pd.Timestamp("2024-03-12")
        panel.loc[62, list(quote_check.FIELDS)] = np.nan
        req = [*request, ("AAA", "2024-03-12")]
        out, checks = quote_check.apply_close(panel, self.archive(data), req)
        self.assertTrue(checks[0]["applied"])
        self.assertEqual("invalid_prior_session", checks[1]["reason"])
        self.assertTrue(np.isnan(out.at[62, "close"]))
        reversed_out, _ = quote_check.apply_close(panel, self.archive(data), req[::-1])
        pd.testing.assert_frame_equal(out, reversed_out)

    def test_snapshot_integrity_failure_is_not_downgraded_to_a_gap(self):
        panel, data, request = synthetic()
        src = self.archive(data)
        source = src.path("us_sip_day")
        source.write_bytes(b"corrupted synthetic archive")
        with self.assertRaises(ValueError):
            quote_check.apply_close(panel, src, request)
