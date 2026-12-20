"""Streaming regular-session descriptors for close-time models, never for intraday entries."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pyarrow.dataset as ds

from ..lab_data_sources import close_hour


def edges(days):
    """US regular open and exclusive close, correctly handling DST and early closes."""
    opening = (days + pd.Timedelta(hours=9, minutes=30)).tz_localize("America/New_York")
    first = opening.as_unit("ms").asi8
    n = np.array([60 * close_hour("XNYS", d.date()) - 570 for d in days], dtype="int64")
    return first, first + n * 60_000


def sessions(src, cadence, days, symbols):
    """Collect resolution-specific intrabar variations in bounded memory.

    f_rv is sqrt(sum(log(C/O)^2)) within bars (no inter-bar jumps). f_last
    is the final bar's log(C/O). f_late_volume is the share of regular volume
    traded in the final 30 minutes, even on short days. The 1m feed must pass
    the same daily reference check as its 5m aggregation and its own grid test.
    """
    width = {"30m": 30, "5m": 5, "1m": 1}[cadence]
    bars = "us_sip_" + cadence
    quality = "us_30m_checks" if width == 30 else "us_intraday_checks"
    size = (len(days), len(symbols))
    output = {"f_" + name + cadence: np.full(size, np.nan) for name in ("rv", "last", "late_volume")}
    missing = src.missing(bars, quality)
    if missing:
        return output, "缺少 " + "、".join(missing)
    lo, hi = days[0].date(), days[-1].date()
    qa = src.read(quality, ["symbol", "day", "available_on", "complete", "upstream_flag", "close_gap_bps"],
                  lo, hi, ids=symbols)
    if qa.duplicated(["day", "symbol"]).any():
        raise ValueError("盤中品質表出現重複證券日。")
    qa = qa.loc[(qa.available_on <= qa.day) & qa.complete.eq(True) & qa.upstream_flag.eq(False)
                & qa.close_gap_bps.abs().le(10)]
    if qa.empty:
        return output, "沒有合資格的正常時段資料。"
    cols = pd.Index(symbols)
    rows, syms = days.get_indexer(qa.day), cols.get_indexer(qa.symbol)
    if (rows < 0).any() or (syms < 0).any():
        raise ValueError("盤中品質表包含未登記的日期或股票。")

    # A compact bitmap proves that every expected minute was observed exactly
    # once across Arrow batches, even with out-of-order rows. Never sort or fill
    # millions of bars in RAM. Reject the whole day on an invalid or duplicate slot.
    n = len(qa)
    keys = np.full(size, -1, dtype=np.int32)
    keys[rows, syms] = np.arange(n, dtype=np.int32)
    first, stop = edges(days)
    step = width * 60_000
    expected = (stop - first) // step
    occupied = np.zeros((n, (int(expected.max()) + 63) // 64), dtype=np.uint64)
    count = np.zeros(n, dtype=np.int32)
    invalid = np.zeros(n, dtype=bool)
    sq, last, total, late = np.zeros((4, n))
    clock = "end_ms" if width == 5 else "start_ms"
    fields = ["day", "symbol", "available_on", clock, "open", "high", "low", "close", "volume"]
    if width != 5:
        fields.append("valid")
    scanner = src.dataset(bars, fields, lo, hi, ids=sorted(qa.symbol.unique()),
                          extra=None if width == 5 else ds.field("session") == "rth")
    for batch in scanner.to_batches():
        if not batch.num_rows:
            continue
        src.tick()
        part = batch.to_pandas(use_threads=False, date_as_object=False)
        d, s = days.get_indexer(part.day), cols.get_indexer(part.symbol)
        if (s < 0).any():
            raise ValueError("盤中資料含未登記股票。")
        k = keys[d, s]
        keep = (d >= 0) & (k >= 0)
        if not keep.any():
            continue
        part, d, k = part.loc[keep], d[keep], k[keep]
        offset = part[clock].to_numpy() - first[d] - (step if width == 5 else 0)
        slot = offset // step
        x = part[["open", "high", "low", "close", "volume"]].to_numpy(dtype=float)
        o, h, low, c, v = x.T
        valid = ((offset % step == 0) & (slot >= 0) & (slot < expected[d])
                 & np.isfinite(x).all(axis=1) & (x > 0).all(axis=1)
                 & (h >= np.maximum(o, c)) & (low <= np.minimum(o, c))
                 & (part.available_on <= part.day).to_numpy())
        if width != 5:
            valid &= part.valid.eq(True).to_numpy()
        invalid[k[~valid]] = True
        k, d, slot = k[valid], d[valid], slot[valid].astype(np.int64)
        move, v = np.log(c[valid] / o[valid]), v[valid]
        np.add.at(count, k, 1)
        bits = np.left_shift(np.uint64(1), (slot % 64).astype(np.uint64))
        np.bitwise_or.at(occupied, (k, slot // 64), bits)
        np.add.at(sq, k, move**2)
        np.add.at(total, k, v)
        final = slot == expected[d] - 1
        last[k[final]] = move[final]
        tail = slot >= expected[d] - 30 // width
        np.add.at(late, k[tail], v[tail])
    ok = ~invalid & (count == expected[rows]) & (total > 0)
    # Explicit expected masks also work with NumPy 1.26, without bitwise_count.
    for length in np.unique(expected):
        want = np.array([(1 << max(0, min(64, int(length) - 64 * k))) - 1
                         for k in range(occupied.shape[1])], dtype=np.uint64)
        group = expected[rows] == length
        ok[group] &= (occupied[group] == want).all(axis=1)
    at = rows[ok], syms[ok]
    output["f_rv" + cadence][at] = np.sqrt(sq[ok])
    output["f_last" + cadence][at] = last[ok]
    output["f_late_volume" + cadence][at] = late[ok] / total[ok]
    return output, ""
