"""Post-close verification of breakout fills. Never rank or remove a signal here.

The two quote channels retain the registered five-minute order clocks. The first
minute's open and VWAP are independent reads of the underlying SIP tape, not an
independent vendor or proof that an order would have traded. Nothing here is a
feature. Only matured labels can be quarantined, never candidates or scores.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pyarrow.dataset as ds

from .events import CLOCK, _validate
from .hub import BAR, _valid
from .intraday import edges


_WIDTH = 78
_MAX_SESSIONS = 16_384
_LEGS = ("entry", "delayed", "exit")
_GAPS = ("complete", "missing_one", "missing_many", "missing_all")


def _record(state, index, valid):
    """0 absent, 1 verified, 2 invalid, 3 repeated, including across Arrow batches."""
    repeated = index[state[index] != 0]
    if (index[1:] <= index[:-1]).any():
        ordered = np.sort(index)
        repeated = np.r_[repeated, ordered[1:][ordered[1:] == ordered[:-1]]]
    state[index] = np.where(valid, 1, 2)
    state[repeated] = 3


def _scan(src, minutes, days, names, grid, starts, widths, info, tick):
    """Bounded state per ticker-day, no materialized whole minute table."""
    cadence = f"{minutes}m"
    clock = "start_ms" if minutes == 1 else "end_ms"
    size = (int(grid.max()) + 1, _WIDTH)
    state = np.zeros((*size, 5 // minutes), dtype=np.uint8)
    opening = np.full(size, np.nan)
    vwap = np.full(size, np.nan) if minutes == 1 else None
    fields = ["symbol", "day", "available_on", clock, *BAR]
    dates = days[(grid >= 0).any(axis=1)].date
    condition = ds.field("day").isin(dates.tolist())
    if minutes == 1:
        fields += ["trade_count", "valid", "vwap"]
        condition &= ds.field("session") == "rth"
    table = src.dataset("us_sip_" + cadence, fields, dates[0], dates[-1],
                        ids=names.tolist(), extra=condition)
    for batch in table.to_batches():
        tick()
        if not batch.num_rows:
            continue
        frame = batch.to_pandas(date_as_object=False, use_threads=False)
        d, s = days.get_indexer(frame.day), names.get_indexer(frame.symbol)
        if (d < 0).any() or (s < 0).any():
            raise ValueError("成交核對讀到未登記的日期或代號。")
        session = grid[d, s]
        # Only count sessions with an eligible candidate. The same time grid
        # can be used by many separate events, but each missing bar counts once.
        offset = frame[clock].to_numpy(float) - starts[d] - (300_000 if minutes == 5 else 0)
        aligned = ((offset >= 0) & (offset < widths[d] * 300_000)
                   & (offset % (minutes * 60_000) == 0))
        info["off_grid_" + cadence] += int(np.sum((session >= 0) & ~aligned))
        use = (session >= 0) & aligned
        if not use.any():
            continue
        frame, offset, session = frame.loc[use], offset[use].astype(np.int64), session[use]
        slot = session * _WIDTH + offset // 300_000
        inner = (offset % 300_000) // 60_000
        index = slot * (5 // minutes) + inner
        known = frame.available_on.le(frame.day).fillna(False).to_numpy(bool)
        good = _valid(frame)
        if minutes == 1:
            trades = frame.trade_count.to_numpy(float)
            good &= frame.valid.eq(True).fillna(False).to_numpy(bool) & np.isfinite(trades) & (trades > 0)
        info["late_" + cadence] += int((~known).sum())
        info["invalid_" + cadence] += int((~good).sum())
        _record(state.reshape(-1), index, known & good)
        first = inner == 0
        opening.flat[slot[first]] = frame.open.to_numpy(float)[first]
        if minutes == 1:
            # An unusable VWAP must not remove a separately verifiable open.
            price = frame.vwap.to_numpy(float)
            valid = (np.isfinite(price) & (price > 0) & (price <= frame.high.to_numpy(float) * (1 + 1e-7))
                     & (price >= frame.low.to_numpy(float) * (1 - 1e-7)))
            vwap.flat[slot[first]] = np.where(valid, price, np.nan)[first]

    info["duplicate_" + cadence] += int((state == 3).sum())
    opening[state[:, :, 0] != 1] = np.nan
    if minutes == 1:
        vwap[state[:, :, 0] != 1] = np.nan
    return state, opening, vwap


def _match(src, events, days, names, grid, starts, widths, session, slots, info, tick):
    raw, op, vwap = _scan(src, 1, days, names, grid, starts, widths, info, tick)
    archive, bar, _ = _scan(src, 5, days, names, grid, starts, widths, info, tick)
    distinct = (raw == 1).sum(axis=2, dtype=np.uint8)
    expected = np.empty(len(op), dtype=np.int64)
    ix, iy = np.nonzero(grid >= 0)
    expected[grid[ix, iy]] = widths[ix]
    regular = np.arange(_WIDTH) < expected[:, None]
    missing = regular & ~np.isfinite(bar)
    counts = np.bincount(distinct[missing], minlength=6)
    for key, count in zip(_GAPS, (counts[5], counts[4], counts[1:4].sum(), counts[0])):
        info["missing_5m"][key] += int(count)
    info["sessions"] += len(op)
    info["expected_5m"] += int(expected.sum())
    info["incomplete_1m_where_5m_exists"] += int((np.isfinite(bar) & (distinct < 5)).sum())

    # A missing pre-exit bar can have changed a half-hour EMA decision.
    # Neither a later print nor a valid final auction reconstructs that path.
    agree = np.isclose(bar, op, atol=1e-9, rtol=1e-7)
    conflict = np.isfinite(op) & np.isfinite(bar) & ~agree
    info["opening_mismatches"] += int(conflict.sum())
    holes = regular & ((distinct != 5) | ~agree)
    first_gap = np.where(holes.any(axis=1), holes.argmax(axis=1), _WIDTH)
    intact = first_gap[session] >= slots[2]
    info["path_gaps"] += int((~intact).sum())
    verified, quotes = {}, {}
    for name, slot in zip(_LEGS, slots):
        at = session, slot
        original = events[name].to_numpy(float)
        match = np.isclose(original, op[at], atol=1e-9, rtol=1e-7)
        present = np.isfinite(original) & (original > 0)
        # A missing aggregate may still have a verifiable first minute. A
        # contradictory print is ambiguous and must never supply a replacement.
        trustworthy = ((archive[:, :, 0][at] <= 1) & ~conflict[at]
                       & (~present | match) & np.isfinite(op[at]))
        # Count a quote independently of whether the exit clock survived.
        # This diagnostic is never returned as an executable price on its own.
        info["missing_legs"][name]["first_minute"] += int((trustworthy & ~present).sum())
        if name == "exit":
            trustworthy &= intact
        verified[name] = trustworthy & agree[at] & match
        info[name + "_unverified"] += int((~verified[name]).sum())
        info[name + "_first_only"] += int((trustworthy & ~present).sum())
        quotes["open1m_" + name] = np.where(trustworthy, op[at], np.nan)
        quotes["vwap1m_" + name] = np.where(trustworthy, vwap[at], np.nan)
    return quotes, ~(verified["entry"] & verified["exit"]), ~(verified["delayed"] & verified["exit"])


def audit(src, panel, rows, *, tick=lambda: None) -> dict:
    """Add diagnostic execution columns and quarantine suspect *training* labels.

    Missing source tables retain the original research path for diagnosis.
    The caller must veto promotion when status is unavailable. With observed
    tables, any suspect original fill also becomes a post-close quality issue.
    """
    days, names = _validate(panel)
    eligible = rows.eligible.to_numpy(bool)
    index = np.flatnonzero(eligible)
    info = dict(status="unavailable", eligible=len(index), verified=0, unverified=len(index),
                delay_verified=0, open1m_verified=0, vwap_verified=0, quarantined=0,
                scope="eligible_candidate_sessions", sessions=0, expected_5m=0,
                missing_5m=dict.fromkeys(_GAPS, 0), incomplete_1m_where_5m_exists=0,
                opening_mismatches=0, path_gaps=0, missing_legs={}, recovered_paths=0)
    for width in ("1m", "5m"):
        for issue in ("off_grid_", "late_", "invalid_", "duplicate_"):
            info[issue + width] = 0
    missing = {}
    for leg in _LEGS:
        original = rows[leg].to_numpy(float)
        missing[leg] = eligible & (~np.isfinite(original) | (original <= 0))
        info["missing_legs"][leg] = dict(missing=int(missing[leg].sum()), first_minute=0, complete_path=0)
        info[leg + "_unverified"] = 0
        info[leg + "_first_only"] = 0
    broken = missing["entry"] | missing["exit"]
    info["missing_paths"] = int(broken.sum())
    quotes = {f"{route}_{leg}": np.full(len(rows), np.nan)
              for route in ("open1m", "vwap1m") for leg in _LEGS}
    issue, delayed = eligible.copy(), eligible.copy()
    absent = src.missing("us_sip_1m", "us_sip_5m")
    if absent or not len(index):
        info["reason"] = "缺少 " + "、".join(absent) if absent else "沒有合資格的盤中候選。"
        for leg in _LEGS:
            info[leg + "_unverified"] = len(index)
    else:
        starts, ends = edges(days)
        widths = (ends - starts) // 300_000
        symbols = pd.Index(names)
        pos = symbols.get_indexer(rows.symbol)
        dates = days.get_indexer(rows.day)
        if (pos < 0).any() or (dates < 0).any() or (widths > _WIDTH).any():
            raise ValueError("成交核對日期或股票超出登記面板。")
        block = max(1, _MAX_SESSIONS // len(days))
        for start in range(0, len(names), block):
            tick()
            group = index[(pos[index] >= start) & (pos[index] < start + block)]
            if not len(group):
                continue
            selected, codes = np.unique(pos[group], return_inverse=True)
            ids = symbols[selected]
            d = dates[group]
            grid = np.full((len(days), len(ids)), -1, dtype=np.int32)
            keys, session = np.unique(d * len(ids) + codes, return_inverse=True)
            grid.flat[keys] = np.arange(len(keys))
            events = rows.iloc[group, rows.columns.get_indexer((*_LEGS, "entry_step", "exit_step", "clock"))]
            entry = events.entry_step.to_numpy(float) - d * CLOCK
            stop = events.exit_step.to_numpy(float) - d * CLOCK
            if not ((entry >= 0) & (entry == np.floor(entry)) & (entry + 1 < stop)
                    & (stop == np.floor(stop)) & (stop < widths[d])
                    & (events.clock.to_numpy() == events.entry_step.to_numpy())).all():
                raise ValueError("盤中成交時點與交易日或五分鐘時間格不符。")
            slots = tuple(v.astype(np.int64) for v in (entry, entry + 1, stop))
            result, issue[group], delayed[group] = _match(
                src, events, days, ids, grid, starts, widths, session, slots, info, tick)
            for key, values in result.items():
                quotes[key][group] = values
        info["quarantined"] = int((issue & rows.target.notna().to_numpy()).sum())
        rows["quality_issue"] = rows.quality_issue.to_numpy(bool) | issue
        rows["target"] = rows.target.mask(issue)
        info["unverified"] = int(issue.sum())
        info["verified"] = len(index) - info["unverified"]
        info["delay_verified"] = len(index) - int(delayed.sum())
        for route, key in (("open1m", "open1m_verified"), ("vwap1m", "vwap_verified")):
            ok = np.isfinite(quotes[route + "_entry"]) & np.isfinite(quotes[route + "_exit"])
            info[key] = int(ok.sum())
        # Entry and exit describe the same classic path. A delayed order has
        # its own start, but still requires a verifiable original exit clock.
        exit_ok = np.isfinite(quotes["open1m_exit"])
        full = np.isfinite(quotes["open1m_entry"]) & exit_ok
        delay_full = np.isfinite(quotes["open1m_delayed"]) & exit_ok
        info["recovered_paths"] = int((broken & full).sum())
        for leg in _LEGS:
            covered = delay_full if leg == "delayed" else full
            info["missing_legs"][leg]["complete_path"] = int((missing[leg] & covered).sum())
        info["status"] = ("available" if min(info["verified"], info["delay_verified"],
                                              info["vwap_verified"]) == len(index) else "partial")
    for key, values in quotes.items():
        rows[key] = values
    rows["fill_issue"], rows["delay_fill_issue"] = issue, delayed
    return info
