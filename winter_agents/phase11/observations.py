"""Strict five-minute close summaries and independent share-price checks for the research catalogue."""
from __future__ import annotations

from collections import Counter

import numpy as np
import pandas as pd

from ..alpha_lab import intraday
from ..strategy_rsi import signals
from .factor_book import BAR

BARS = ["open", "high", "low", "close", "volume"]
STEP = 300_000
LIMIT = 10.0


def dimensions(panel):
    days = pd.DatetimeIndex(panel.day.unique())
    symbols = pd.Index(panel.symbol.unique())
    if (not len(days) or not len(symbols) or not days.is_monotonic_increasing
            or not symbols.is_monotonic_increasing or days.tz is not None
            or not pd.MultiIndex.from_frame(panel[["day", "symbol"]]).equals(
                pd.MultiIndex.from_product([days, symbols]))):
        raise ValueError("必須是先交易日、再證券排列的完整面板。")
    return days, symbols


def _daily(df, days, names, supplied, bars):
    """Accept only full regular sessions. Missing a single slot invalidates that day, not its history."""
    if df.empty:
        return None
    f = df.sort_values(["day", "end_ms"], kind="stable").reset_index(drop=True)
    first, stop = intraday.edges(days)
    d = days.get_indexer(f.day)
    if np.any(d < 0):
        raise ValueError("五分鐘行情超出登記時段。")
    expected = (stop-first) // STEP
    offset = f.end_ms.to_numpy() - STEP - first[d]
    o, h, l, c, v = x = f[BARS].to_numpy(float).T
    valid = ((offset % STEP == 0) & (offset >= 0) & (offset // STEP < expected[d])
             & (x > 0).all(0) & np.isfinite(x).all(0) & (l <= np.minimum(o, c)) & (h >= np.maximum(o, c))
             & (f.available_on <= f.day).to_numpy() & ~f.end_ms.duplicated(keep=False).to_numpy())
    n = np.bincount(d, minlength=len(days))
    keep = supplied & (n == expected) & (np.bincount(d[~valid], minlength=len(days)) == 0)
    if not keep.any():
        return None
    f = f.loc[keep[d]].copy()
    d = d[keep[d]]
    raw = f[BARS].astype(float)
    raw.index = pd.DatetimeIndex(pd.to_datetime(f.end_ms.to_numpy()-STEP, unit="ms", utc=True)).tz_convert("America/New_York")
    # Feed the unchanged Winter program its exact five-minute inputs. It resets its state at gaps.
    result = signals.prepare(raw, {"higher": True})
    last = np.flatnonzero(np.r_[d[:-1] != d[1:], True])
    p = d[last]
    r = result.iloc[last]
    if not r.day_end.all() or not np.array_equal(p, np.flatnonzero(keep)):
        raise ValueError("收市時鐘不符。")
    for key in names:
        column = key[4:]
        values = r[column].to_numpy(dtype=float, na_value=np.nan)
        if column.startswith(("h4_", "d1_")):
            values = np.where(r[column[:3]+"close"].notna().to_numpy(), values, np.nan)
        if column in ("daily_return", "gap"):
            contiguous = np.r_[False, np.diff(p) == 1]
            if column == "daily_return":
                contiguous &= np.r_[False, contiguous[:-1]]
            values = np.where(contiguous, values, np.nan)
        bars[key][p] = np.where(np.isfinite(values), values, np.nan)
    c = raw.close.to_numpy()
    h = raw.high.to_numpy()
    l = raw.low.to_numpy()
    v = raw.volume.to_numpy()
    move = np.log(c/np.r_[c[0], c[:-1]])
    begin = np.r_[0, last[:-1]+1]
    move[begin] = np.log(c[begin]/raw.open.to_numpy()[begin])
    rv = np.sqrt(np.add.reduceat(move*move, begin))
    # The legacy bar.distance_vwap remains the original typical-price definition.
    # The external factor VWAP comes only from the volume-weighted SIP field below.
    w = f.vwap.to_numpy(dtype=float, na_value=np.nan)
    ok = np.isfinite(w) & (w > 0) & (w >= l*.999) & (w <= h*1.001)
    value = np.add.reduceat(np.where(ok, w*v, np.nan), begin)
    mean = value / np.add.reduceat(v, begin)
    # The shortfall audit receives these observed, original-scale fields only after the account closes.
    window = begin[:, None] + np.arange(6)
    typical = (h[window]+l[window]+c[window])/3
    return p, dict(rv=rv, actual_vwap=mean, bar_close=c[last],
                   window_open=raw.open.to_numpy()[begin], window_twap=typical.mean(1),
                   window_vwap=(typical*v[window]).sum(1)/v[window].sum(1),
                   roc4h=r.h4_ret.to_numpy(dtype=float),
                   amount=np.add.reduceat((h+l+c)/3*v, begin))


def _per_share(src, panel, facts, result):
    days, symbols = dimensions(panel)
    blanks = np.full(len(panel), np.nan)
    if facts.report_end.notna().sum() == 0 or not np.isfinite(result["bar_close"]).any():
        return blanks
    left, right = days[0].date(), days[-1].date()
    fields = ["day", "available_on", "symbol", "raw_close", "close"]
    prices = src.read("us_sip_day", fields, left, right, ids=list(symbols))
    if prices.duplicated(["symbol", "day"]).any():
        raise ValueError("日終報價有重複鍵。")
    keys = pd.MultiIndex.from_frame(panel[["day", "symbol"]])
    matched = prices.loc[prices.available_on <= prices.day].set_index(["day", "symbol"]).reindex(keys)
    raw = matched.raw_close.to_numpy(float)
    bar = result["bar_close"].reshape(-1)
    valid = np.isfinite(raw) & (raw > 0)
    for arr in (bar, matched.close.to_numpy(float), panel["_quote"].to_numpy(float)):
        with np.errstate(divide="ignore", invalid="ignore"):
            valid &= np.isfinite(arr) & (arr > 0) & (np.abs(arr/raw-1) <= LIMIT/1e4)
    # Same-day information and earlier only. Do not age a pre-split share count through a known split.
    act = src.read("us_actions", ["day", "symbol", "available_on", "split"], left, right, ids=list(symbols))
    report = facts.report_end.to_numpy(dtype="datetime64[D]")
    date = panel.day.to_numpy(dtype="datetime64[D]")
    valid &= (report >= np.datetime64(left)) & (report < date)
    for s, sub in act.groupby("symbol", sort=False):
        splits = sub.loc[~sub.split.isin([0, 1]) & sub.available_on.notna()]
        for row in splits.itertuples(index=False):
            start = np.datetime64(row.day.date())
            known = np.datetime64(row.available_on.date())
            valid &= ~((panel.symbol.to_numpy() == s) & (report < start) & (date >= max(start, known)))
    return np.where(valid, raw, np.nan)


def build(src, panel, facts, records, *, enabled=True, tick=lambda: None):
    days, symbols = dimensions(panel)
    shape = (len(days), len(symbols))
    names = [r["key"] for r in records if r["section"] == BAR]
    result = {k: np.full(shape, np.nan) for k in ("rv", "actual_vwap", "bar_close", "roc4h", "amount",
                                                 "window_open", "window_twap", "window_vwap", *names)}
    flags = Counter()
    if enabled:
        lo, hi = days[0].date(), days[-1].date()
        qa = src.read("us_intraday_checks", ["day", "symbol", "available_on", "complete", "upstream_flag", "close_gap_bps"],
                      lo, hi, ids=list(symbols))
        if qa.duplicated(["day", "symbol"]).any():
            raise ValueError("五分鐘品質表重複。")
        warm = qa.loc[(qa.available_on <= qa.day) & qa.complete.eq(True) & qa.upstream_flag.eq(False)
                      & qa.close_gap_bps.abs().le(LIMIT)]
        index = pd.MultiIndex.from_frame(panel[["day", "symbol"]])
        allowed = index.isin(pd.MultiIndex.from_frame(warm[["day", "symbol"]])).reshape(shape)
        flags.update(quality_rows=len(qa), eligible=int(allowed.sum()))
        for a in range(0, len(symbols), 9):
            ids = list(symbols[a:a+9])
            if not allowed[:, a:a+len(ids)].any():
                continue
            frame = src.read("us_sip_5m", ["day", "symbol", "available_on", "end_ms", *BARS, "vwap"], lo, hi, ids=ids)
            for symbol, f in frame.groupby("symbol", sort=False):
                tick()
                column = symbols.get_loc(symbol)
                got = _daily(f, days, names, allowed[:, column], {k: result[k][:, column] for k in names})
                if got is None:
                    continue
                p, summary = got
                for k, v in summary.items():
                    result[k][p, column] = v
            del frame
    raw = _per_share(src, panel, facts, result)
    result["legal_close"] = raw.reshape(shape)
    # Translate observed SIP price levels into the existing adjusted basis at this close only.
    ratio = panel.close.to_numpy().reshape(shape) / result["bar_close"]
    result["vwap"] = result["actual_vwap"] * ratio
    flags.update(complete=int(np.isfinite(result["bar_close"]).sum()), observed_vwap=int(np.isfinite(result["vwap"]).sum()),
                 comparable_prices=int(np.isfinite(raw).sum()))
    return {k: pd.DataFrame(v, index=days, columns=symbols) for k, v in result.items()}, dict(flags)
