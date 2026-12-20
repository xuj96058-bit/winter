"""Synthetic first-minute execution checks. No production data or market services."""
from datetime import timedelta
import json
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds

from winter_agents.alpha_lab import events, fills, hub_io, study
from winter_agents.alpha_lab.intraday import edges


class Tape:
    """Use real Arrow date, security, session and projection predicates."""
    def __init__(self, raw, bars, *, batch=61):
        self.tables, self.calls, self.batch = {}, [], batch
        for name, rows in (("us_sip_1m", raw), ("us_sip_5m", bars)):
            if rows is not None:
                self.tables[name] = ds.dataset(pa.Table.from_pylist(rows))

    def missing(self, *names):
        return [n for n in names if n not in self.tables]

    def dataset(self, name, fields, lo, hi, *, ids, extra):
        self.calls.append((name, lo, hi, ids))
        where = ((ds.field("day") >= lo) & (ds.field("day") <= hi)
                 & ds.field("symbol").isin(ids) & extra)
        return self.tables[name].scanner(columns=list(fields), filter=where, use_threads=False,
                                         batch_size=self.batch)


def session(day, sym="AAA", price=75.):
    start, end = edges(pd.DatetimeIndex([day]))
    raw, bars = [], []
    common = dict(day=day.date(), available_on=day.date(), symbol=sym)
    for j in range(int((end[0] - start[0]) // 300_000)):
        base = price + j / 2
        bars.append(dict(**common, open=base, low=base - .01, high=base + .06, close=base + .05,
                         volume=500, end_ms=int(start[0]) + (j + 1) * 300_000))
        for i in range(5):
            op = base + i / 100
            raw.append(dict(**common, session="rth", open=op, high=op + .02, low=op - .01,
                            close=op + .01, volume=100, trade_count=5, vwap=op + .005, valid=True,
                            start_ms=int(start[0]) + (5 * j + i) * 60_000))
    return raw, bars


def decisions(days, bars, *, first=True):
    frame = pd.DataFrame(bars)
    frame["day"] = pd.to_datetime(frame.day)
    rows = []
    for symbol, group in frame.groupby("symbol"):
        part = events._events(group, pd.DatetimeIndex(days), symbol, lambda: None)
        if first:
            part = part.sort_values("clock").drop_duplicates("day")
        rows.append(part)
    out = pd.concat(rows, ignore_index=True).sort_values(["clock", "symbol"], ignore_index=True)
    out["eligible"] = True
    out["quality_issue"] = False
    out["target"] = events.net(out.entry, out.exit, 20)
    return out


def panel(days, symbols=("AAA",)):
    return pd.MultiIndex.from_product([days, symbols], names=["day", "symbol"]).to_frame(index=False)


class Fills(unittest.TestCase):
    def setUp(self):
        self.day = pd.Timestamp("2024-03-11")
        self.panel = panel([self.day])
        self.raw, self.bars = session(self.day)
        self.rows = decisions([self.day], self.bars)

    def run_audit(self):
        old = self.rows.drop(columns=["target", "quality_issue"]).copy()
        result = fills.audit(Tape(self.raw, self.bars), self.panel, self.rows)
        pd.testing.assert_frame_equal(self.rows[old.columns], old)
        json.dumps(result, allow_nan=False)
        return result

    def test_regular_dst_half_day_and_bounded_reads(self):
        days = pd.to_datetime(["2024-03-08", "2024-03-11", "2024-11-29"])
        a, b, c = [session(day) for day in days]
        self.assertEqual(a[0][0]["start_ms"] + 71 * 3_600_000, b[0][0]["start_ms"])
        self.assertEqual(len(c[1]), 42)
        raw, bars = (a[i] + b[i] + c[i] for i in (0, 1))
        rows = decisions(days, bars)
        other, other_bars = session(self.day, "OTHER")
        unused, unused_bars = session(pd.Timestamp("2024-04-01"))
        extra = [dict(raw[0], session="pre"), dict(c[0][-1], start_ms=c[1][-1]["end_ms"])]
        tape = Tape((raw + extra + other + unused)[::-1], bars + other_bars + unused_bars)
        ticks = []
        result = fills.audit(tape, panel(days), rows, tick=lambda: ticks.append(1))
        self.assertGreater(len(ticks), 3)
        self.assertTrue(all(ids == ["AAA"] and lo == days[0].date() and hi == days[-1].date()
                            for _, lo, hi, ids in tape.calls))
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["expected_5m"], 78 + 78 + 42)
        self.assertEqual(result["off_grid_1m"], 1)
        self.assertEqual(result["verified"], 3)
        self.assertEqual(result["delay_verified"], 3)
        self.assertEqual(result["vwap_verified"], 3)
        self.assertEqual(rows.exit_step.tolist(), [77, 177, 241])
        self.assertFalse(rows.quality_issue.any())
        for key in ("entry", "delayed", "exit"):
            np.testing.assert_allclose(rows["open1m_" + key], rows[key])
            np.testing.assert_allclose(rows["vwap1m_" + key], rows[key] + .005)

    def test_each_gap_counted_once_and_no_reconstructed_ema_exit(self):
        self.bars = [v for i, v in enumerate(self.bars) if i not in (30, 42, 54, 65)]
        dropped = {42 * 5 + 4, 54 * 5 + 2, 54 * 5 + 3, *range(65 * 5, 66 * 5)}
        self.raw = [v for i, v in enumerate(self.raw) if i not in dropped]
        self.rows = decisions([self.day], self.bars, first=False)
        report = self.run_audit()
        self.assertEqual(report["missing_5m"], {
            "complete": 1, "missing_one": 1, "missing_many": 1, "missing_all": 1})
        self.assertEqual(len(self.rows), 3)
        self.assertEqual(report["path_gaps"], 3)
        self.assertEqual(report["entry_first_only"], 1)
        self.assertEqual(report["missing_legs"]["entry"], dict(missing=1, first_minute=1, complete_path=0))
        self.assertEqual(report["missing_legs"]["exit"], dict(missing=3, first_minute=3, complete_path=0))
        self.assertEqual(report["missing_paths"], 3)
        self.assertEqual(report["recovered_paths"], 0)
        self.assertTrue(self.rows.open1m_entry.notna().all())
        self.assertTrue(self.rows.vwap1m_entry.notna().all())
        self.assertTrue(self.rows.open1m_exit.isna().all())
        self.assertTrue(self.rows.vwap1m_exit.isna().all())
        self.assertTrue(self.rows.quality_issue.all())

    def test_exit_first_minute_usable_even_if_later_minutes_missing(self):
        self.bars.pop()
        self.raw.pop()
        self.rows = decisions([self.day], self.bars)
        report = self.run_audit()
        self.assertTrue(self.rows.exit.isna().all())
        self.assertEqual(report["exit_first_only"], 1)
        self.assertEqual(report["open1m_verified"], 1)
        self.assertEqual(report["verified"], 0)
        self.assertEqual(report["path_gaps"], 0)
        self.assertEqual(report["missing_legs"]["exit"], dict(missing=1, first_minute=1, complete_path=1))
        self.assertEqual(report["missing_paths"], 1)
        self.assertEqual(report["recovered_paths"], 1)
        self.assertEqual(self.rows.open1m_exit.iat[0], self.raw[-4]["open"])
        self.assertTrue(self.rows.target.isna().all())

    def test_duplicate_late_invalid_and_missing_first_minute(self):
        for mode in ("late", "invalid", "nontrade", "duplicate", "missing", "off_grid"):
            with self.subTest(mode=mode):
                self.raw, self.bars = session(self.day)
                self.rows = decisions([self.day], self.bars)
                q = self.raw[18 * 5]
                if mode == "late":
                    q["available_on"] += timedelta(days=1)
                elif mode == "invalid":
                    q["valid"] = False
                elif mode == "nontrade":
                    q["trade_count"] = 0
                elif mode == "duplicate":
                    self.raw.append(dict(q))
                elif mode == "off_grid":
                    q["start_ms"] += 1
                else:
                    self.raw.remove(q)
                report = self.run_audit()
                self.assertEqual(report["quarantined"], 1)
                self.assertEqual(report["incomplete_1m_where_5m_exists"], 1)
                self.assertEqual(report["entry_unverified"], 1)
                self.assertEqual(report["path_gaps"], 1)
                self.assertTrue(self.rows.open1m_entry.isna().all())
                self.assertTrue(self.rows.open1m_exit.isna().all())
                self.assertTrue(self.rows.entry.notna().all())
                self.assertTrue(self.rows.target.isna().all())
                self.assertTrue(self.rows.quality_issue.all())
                if mode in ("late", "duplicate", "off_grid"):
                    self.assertEqual(report[mode + "_1m"], 1)

    def test_first_minute_conflict_and_vwap_independence(self):
        self.raw[18 * 5]["open"] += .002
        report = self.run_audit()
        self.assertEqual(report["opening_mismatches"], 1)
        self.assertEqual(report["verified"], 0)
        self.assertTrue(self.rows.vwap1m_entry.isna().all())
        self.raw, self.bars = session(self.day)
        self.rows = decisions([self.day], self.bars)
        self.raw[18 * 5]["vwap"] = self.raw[18 * 5]["high"] + 1
        report = self.run_audit()
        self.assertEqual(report["verified"], 1)
        self.assertEqual(report["vwap_verified"], 0)
        self.assertTrue(self.rows.open1m_entry.notna().all())
        self.assertTrue(self.rows.vwap1m_entry.isna().all())
        self.assertTrue(self.rows.target.notna().all())

    def test_no_future_filter_after_actual_exit_or_reversal_of_existing_veto(self):
        self.rows["exit_step"] = 24
        self.rows["exit"] = self.bars[24]["open"]
        self.rows["target"] = np.nan
        self.rows["quality_issue"] = True
        self.raw.pop(24 * 5 + 1)
        self.bars.pop(35)
        report = self.run_audit()
        self.assertEqual(report["verified"], 1)
        self.assertEqual(report["path_gaps"], 0)
        self.assertEqual(report["quarantined"], 0)
        self.assertTrue(self.rows.quality_issue.all())
        self.assertTrue(self.rows.target.isna().all())
        self.assertEqual(self.rows.open1m_exit.iat[0], self.bars[24]["open"])

    def test_no_tape_preserves_diagnostic_only_classic_prices_and_targets(self):
        self.rows["delayed"] = np.nan
        original = self.rows.copy()
        self.raw = None
        result = self.run_audit()
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["unverified"], 1)
        self.assertEqual(result["missing_legs"]["delayed"], dict(missing=1, first_minute=0, complete_path=0))
        self.assertEqual(result["missing_paths"], 0)
        pd.testing.assert_frame_equal(self.rows[original.columns], original)
        self.assertTrue(self.rows.fill_issue.all())
        self.assertTrue(self.rows.open1m_entry.isna().all())

    def test_delayed_price_without_original_exit_clock_is_only_a_quote(self):
        self.bars.pop(19)
        self.raw.pop(19 * 5 + 2)
        self.rows = decisions([self.day], self.bars)
        report = self.run_audit()
        self.assertEqual(report["missing_legs"]["delayed"], dict(missing=1, first_minute=1, complete_path=0))
        self.assertEqual(report["missing_legs"]["exit"], dict(missing=1, first_minute=1, complete_path=0))
        self.assertEqual(report["recovered_paths"], 0)
        self.assertTrue(self.rows.open1m_delayed.notna().all())
        self.assertTrue(self.rows.open1m_exit.isna().all())

    def test_duplicate_same_batch_and_cross_symbol_blocks(self):
        raw_b, bars_b = session(self.day, "BBB", 124.)
        self.rows = decisions([self.day], self.bars + bars_b)
        self.panel = panel([self.day], ("AAA", "BBB"))
        self.raw.insert(19 * 5, dict(self.raw[19 * 5]))
        self.raw += raw_b
        self.bars += bars_b
        with patch.object(fills, "_MAX_SESSIONS", 1):
            report = self.run_audit()
        self.assertEqual(report["duplicate_1m"], 1)
        self.assertEqual(report["delay_verified"], 1)
        self.assertEqual(self.rows.fill_issue.tolist(), [True, False])
        self.assertTrue(np.isnan(self.rows.open1m_delayed.iat[0]))
        self.assertEqual(self.rows.open1m_delayed.iat[1], 124 + 19 / 2)

    def test_bad_clock_and_unregistered_ticker_rejected_before_read(self):
        for field, value in [("clock", 0), ("exit_step", 78), ("entry_step", 17.5), ("symbol", "XYZ")]:
            tape = Tape(self.raw, self.bars)
            with self.subTest(field=field), self.assertRaises(ValueError):
                fills.audit(tape, self.panel, self.rows.assign(**{field: value}))
            self.assertEqual(tape.calls, [])

    def test_calendar_placeholders_are_not_orders(self):
        self.rows = self.rows.assign(eligible=False, entry_step=-1, exit_step=-1, target=np.nan)
        report = self.run_audit()
        self.assertEqual(report["eligible"], 0)
        self.assertFalse(self.rows.fill_issue.any())
        self.assertFalse(self.rows.quality_issue.any())

    def test_breakout_through_snapshot_and_post_close_quarantine(self):
        # Real hub.bars, Snapshot.dataset, event construction and quality joins,
        # with only the filesystem replaced by local in-memory Arrow tables.
        days = pd.to_datetime(["2024-03-08", "2024-03-11"])
        p = panel(days).assign(member=True, close=100., f_mom20=.05)
        check = dict(day=self.day.date(), symbol="AAA", available_on=self.day.date(), complete=True,
                     upstream_flag=False, close_gap_bps=0.)
        self.raw[19 * 5]["valid"] = False
        tables = Tape(self.raw, self.bars).tables
        tables["us_intraday_checks"] = ds.dataset(pa.Table.from_pylist([check]))

        def init(src, root, tick=lambda: None):
            src.tables, src.tick = tables, tick

        with patch.object(hub_io.Snapshot, "__init__", init), \
             patch.object(hub_io.Snapshot, "path", lambda src, name: name), \
             patch.object(ds, "dataset", lambda name, **kwargs: tables[name]):
            rows = events.breakout(None, p, dict(cost_bps=20, hypothesis="momentum"), ["f_mom20"])
            src = hub_io.Snapshot(None)
            close = study._close_audit(src, p, rows)
            self.assertEqual(close["affected"], 0)
            original = rows.drop(columns=["quality_issue", "target"]).copy()
            report = fills.audit(src, p, rows)
        pd.testing.assert_frame_equal(rows[original.columns], original)
        self.assertEqual(report["eligible"], 10)
        self.assertEqual(report["quarantined"], 10)
        self.assertEqual(report["incomplete_1m_where_5m_exists"], 1)
        self.assertEqual(report["path_gaps"], 10)
        self.assertTrue(rows.loc[rows.eligible, "quality_issue"].all())
        self.assertTrue(rows.target.isna().all())
        self.assertTrue(rows.loc[rows.eligible, "entry"].notna().all())
        self.assertTrue(rows.loc[rows.eligible, "open1m_exit"].isna().all())
