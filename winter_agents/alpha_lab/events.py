"""Signals at completed bars, fills on later opens. Keep rejected and unlabelled candidates."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .intraday import edges
from ..quant_science import estimators

BASIC = ("f_ret", "f_gap", "f_range", "f_mom5", "f_mom20", "f_vol20", "f_volume")
NEAR = -.001500502
CLOCK = 100  # spacing between regular sessions in the exchange trading grid


def formula(panel, hypothesis):
    if hypothesis == "momentum":
        return panel.f_mom20
    if hypothesis == "reversion":
        return -panel.f_mom5
    if hypothesis not in ("liquidity", "discovery"):
        raise ValueError("未知的假設。")
    # Phase 7's fixed Amihud/DFA transform, applied to the daily turnover proxy.
    cfg = estimators.scaling_null()["dfa"]
    return np.tanh(panel.f_amihud_z) + np.tanh((panel.f_dfa - cfg["center"]) / cfg["sd"])


def net(entry, exit_price, bps):
    fee = bps / 20_000
    return exit_price * (1 - fee) / (entry * (1 + fee)) - 1


def _validate(panel):
    if panel.empty or panel.duplicated(["day", "symbol"]).any():
        raise ValueError("面板為空或包含重複證券日。")
    days = pd.DatetimeIndex(panel.day.unique())
    names = list(panel.symbol.unique())
    if (not days.is_monotonic_increasing or len(panel) != len(days)*len(names)
            or not np.array_equal(panel.day.to_numpy(), np.repeat(days.to_numpy(), len(names)))
            or not (panel.symbol.to_numpy().reshape(-1, len(names)) == np.array(names)).all()):
        raise ValueError("面板須按交易所日曆對齊，缺失的價格要保留空值。")
    return days, names


def daily(panel, cfg, features):
    days, names = _validate(panel)
    n, h = len(names), cfg["horizon"]
    selected = panel[["day", "symbol", *features]].reset_index(drop=True)
    g = panel.reset_index(drop=True)
    selected["eligible"] = g.member & (g.close > 0) & (g.volume > 0)
    selected["formula"] = formula(g, cfg["hypothesis"])
    selected["clock"] = np.repeat(np.arange(len(days), dtype="int32"), n) * CLOCK + 80
    selected["entry_step"] = selected.clock + 20
    selected["exit_step"] = selected.entry_step + h * CLOCK
    selected["label_end"] = g.day.shift(-(h + 1) * n)
    selected["entry"] = g.open.shift(-n)
    selected["delayed"] = g.open.shift(-2*n)
    selected["exit"] = g.open.shift(-(h + 1) * n)
    selected["target"] = net(selected.entry, selected.exit, cfg["cost_bps"])
    # Positions can outlive index membership. No survivorship screen on the future exit.
    selected.loc[~selected.eligible, "target"] = np.nan
    return selected


def decay(panel, cfg, witness=()):
    """Unconditional, formula-pass and rejected samples. No tuning by highest return."""
    _, symbols = _validate(panel)
    n = len(symbols)
    valid = panel.member & (panel.close > 0) & (panel.volume > 0) & ~panel.symbol.isin(witness)
    vote = formula(panel, cfg["hypothesis"])
    take = valid & (vote > 0)
    skip = valid & (vote <= 0)
    rows = []
    for horizon in (1, 5, 10, 20):
        target = net(panel.open.shift(-n), panel.open.shift(-(horizon+1)*n), cfg["cost_bps"])
        def stats(mask):
            a = target[mask].dropna()
            return len(a), float(a.mean()) if len(a) else None
        size, avg = stats(valid)
        hit, high = stats(take)
        miss, low = stats(skip)
        rows.append(dict(horizon=horizon, rows=size, mean_net=avg, passed=hit, rejected=miss,
                         pass_net=high, reject_net=low,
                         spread=high-low if high is not None and low is not None else None))
    return rows


def _events(bars, days, symbol, tick):
    """Vectorized per session. A gap never removes already observed decision events."""
    starts, ends = edges(days)
    widths = (ends-starts)//300_000
    ids = days.get_indexer(bars.day)
    slot = (bars.end_ms.to_numpy(dtype=np.int64)-starts[ids])//300_000 - 1
    if (ids < 0).any() or (slot < 0).any() or (slot >= widths[ids]).any():
        raise ValueError("盤中行情時間超出時段。")
    o, hi, lo, c, vol = (np.full((len(days), 78), np.nan) for _ in range(5))
    for k, col in zip((o, hi, lo, c, vol), ("open", "high", "low", "close", "volume")):
        k[ids,slot] = bars[col].to_numpy()
    ema = c[:,0]
    complete = np.ones(len(days), bool)
    out = []
    prior = np.full(len(days), np.nan)
    slope = np.full(len(days), np.nan)
    exits = np.zeros_like(o, dtype=bool)
    # Confirm on completed half-hour boundaries and exit at the following open.
    for j in range(77):
        complete &= np.isfinite(c[:,j])
        if j:
            ema = ema + (2/25)*(c[:,j]-ema)
        if j % 6 != 5:
            continue
        exits[:,j+1] = complete & (c[:,j] < ema)
        if j < 12:
            continue
        prior = np.max(hi[:,j-12:j], axis=1)
        slope = c[:,j] / prior - 1
        idx = np.flatnonzero(complete & (slope > NEAR) & (j+1 < widths-1))
        if not len(idx):
            continue
        part = pd.DataFrame({
            "day":days[idx], "symbol":symbol, "_i":idx, "_j":j+1,
            "f_break":slope[idx], "f_ema_distance":c[idx,j]/ema[idx]-1,
            "f_session_ret":c[idx,j]/o[idx,0]-1,
            "f_bar_range":(hi[idx,j]-lo[idx,j])/o[idx,j],
            "f_bar_volume":vol[idx,j]/np.mean(vol[idx,j-11:j+1],axis=1),
            "f_session_fraction":(j+1)/widths[idx],
        })
        out.append(part)
    if not out:
        return None
    tick()
    ev = pd.concat(out, ignore_index=True)
    di, entry = ev.pop("_i").to_numpy(), ev.pop("_j").to_numpy()
    # Exit no later than the last regular five-minute bar's OPEN, even on a half-day.
    # Keep decisions on gapped paths but withhold unresolved labels from training.
    stop = widths[di]-1
    for j in range(72, 17, -6):
        stop = np.where((j > entry) & (j < stop) & exits[di,j], j, stop)
    bad = np.cumsum(~np.isfinite(o), axis=1)
    broken = bad[di,stop] > 0
    ev["clock"] = di*CLOCK + entry
    ev["entry_step"] = di*CLOCK + entry
    ev["exit_step"] = di*CLOCK + stop
    ev["entry"] = o[di,entry]
    ev["exit"] = np.where(broken, np.nan, o[di,stop])
    ev["delayed"] = o[di,entry+1]
    ev["label_end"] = ev.day
    return ev


def breakout(root, panel, cfg, features, *, tick=lambda:None):
    """One tradable event per completed near-high confirmation. No daily hindsight flags."""
    from .hub import bars
    days, names = _validate(panel)
    parts = []
    for i in range(0, len(names), 12):
        batch = names[i:i+12]
        frame = bars(root, batch, str(days[0].date()), str(days[-1].date()), tick=tick)
        for sym, b in frame.groupby("symbol", sort=False):
            part = _events(b, days, sym, tick)
            if part is not None:
                parts.append(part)
        tick()
    if not parts:
        raise ValueError("這段時間未找到符合時點要求的五分鐘候選事件。")
    ev = pd.concat(parts, ignore_index=True)
    # Same-day data (including EOD checks and membership changes) must not enter intraday models.
    prior = panel[["day", "symbol"]].copy()
    values = panel[[*features, "member"]].copy()
    values["formula"] = formula(panel, cfg["hypothesis"])
    values["quoted"] = panel.close > 0
    prior = pd.concat([prior, values.shift(len(names))], axis=1)
    ev = ev.merge(prior, how="left", on=["day","symbol"], validate="many_to_one")
    ev["eligible"] = ev.pop("member").eq(True) & ev.pop("quoted").eq(True)
    ev["target"] = net(ev.entry, ev.exit, cfg["cost_bps"]).where(ev.eligible)
    # Retain the calendar even for sessions without signals, keeping fold boundaries independent.
    missing = days.difference(ev.day)
    if len(missing):
        empty = pd.DataFrame({"day": missing, "symbol": names[0], "eligible": False,
                              "clock": days.get_indexer(missing)*CLOCK, "entry_step": -1, "exit_step": -1})
        ev = pd.concat([ev, empty], ignore_index=True)
    return ev.sort_values(["clock","symbol"], ignore_index=True)
