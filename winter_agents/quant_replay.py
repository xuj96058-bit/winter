"""Next-open research engine. No broker, execution, credential or remote data dependencies."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import json
import math

import numpy as np
import pandas as pd

from . import sector_history_archive as archive

PANEL = Path(__file__).resolve().parents[1] / "data" / "quant_reference_v1"
REFERENCE = {
    "adjusted_open.csv": "d4c1450678a40b19be1eb2cef6c8062b3f622c90b643f86ea87eb5d88744f996",
    "adjusted_close.csv": "49a41a5e648ea923c791762045f9aac15ba2d194b1167f2242fd421cf4bc1fbf",
    "manifest.json": "794fece0fa579f93798bf57b82c19c4a2f6f9f28b15620c4d44f6e50471de4e1",
}


@dataclass(frozen=True)
class Market:
    open: pd.DataFrame
    close: pd.DataFrame
    dividend: pd.DataFrame
    source: str

    def slice(self, stop):
        return Market(self.open.iloc[:stop], self.close.iloc[:stop], self.dividend.iloc[:stop], self.source)

    def signals(self):
        # Total return indices built causally in split-adjusted units.
        ratio = (self.close + self.dividend) / self.close.shift()
        ratio.iloc[0] = self.close.iloc[0]
        index = ratio.cumprod()
        if "^VIX" in index:
            index["^VIX"] = self.close["^VIX"]
        return index


def load(kind):
    if kind == "vrp":
        files = {}
        for name, checksum in REFERENCE.items():
            data = (PANEL / name).read_bytes()
            if sha256(data).hexdigest() != checksum:
                raise ValueError("SPY / VIX 資料指紋不符")
            files[name] = data
        op, cl = [pd.read_csv(BytesIO(files[key]), index_col="Date", parse_dates=True)
                  .loc["2005-01-01":] for key in ("adjusted_open.csv", "adjusted_close.csv")]
        if not op.index.equals(cl.index) or not cl.index.is_unique or not cl.index.is_monotonic_increasing:
            raise ValueError("VIX / SPY calendar")
        return Market(op, cl, cl * 0, REFERENCE["manifest.json"])
    bars, meta = archive.load_verified()
    def frame(field):
        result = pd.DataFrame({s: {day: row[field] for day, row in bars[s].items()}
                               for s in sorted(bars)}).sort_index()
        result.index = pd.to_datetime(result.index)
        return result
    return Market(frame("open"), frame("close"), frame("dividend"), meta["sha256"])


def signal(kind, close, variant=0):
    if kind == "rotation":
        rank = close.pct_change(20 + 5 * variant, fill_method=None).rank(
            axis=1, ascending=False, method="first")
        # The execution calendar applies the weekly mask after the signal.
        return (rank <= 3).astype(float) / 3
    from . import quant_papers
    return quant_papers.weights(kind, close, variant=variant)


def targets(kind, close, variant=0):
    w = signal(kind, close, variant)
    if (not w.index.equals(close.index) or not w.columns.equals(close.columns)
            or not np.isfinite(w.to_numpy()).all() or ("^VIX" in w and w["^VIX"].ne(0).any())):
        raise ValueError("Invalid weights or tradable volatility index")
    # Always de-lever to a maximum gross research target of 100%.
    return w.div(w.abs().sum(axis=1).clip(lower=1), axis=0)


def scheduled(kind, dates):
    if kind != "rotation":
        return np.ones(len(dates), dtype=bool)
    week = dates.isocalendar().week.to_numpy()
    return np.r_[False, week[1:] != week[:-1]]


def audit(market, weights, start, *, kind, cost=10, delay=1, borrow=100):
    """Independent self-financing reconstruction using relative holdings and cash fractions."""
    op, cl, div = [x.to_numpy() for x in (market.open, market.close, market.dividend)]
    positions = np.zeros(cl.shape[1])
    signals = weights.to_numpy()
    due = scheduled(kind, market.close.index)
    result = []
    for i in range(start, len(op)):
        prior = cl[i-1]
        overnight = positions * op[i] / prior
        cash = 1 - positions.sum() + (positions @ (div[i] / prior))
        cash -= np.maximum(-positions, 0).sum() * borrow / 2_520_000
        gross = cash + overnight.sum()
        if due[i-delay+1]:
            target = gross * signals[i-delay]
            cash += (overnight - target).sum() - cost / 10000 * np.abs(target - overnight).sum()
        else:
            target = overnight
        equity = cash + (target * cl[i] / op[i]).sum()
        if i == len(op) - 1:
            equity -= cost / 10000 * np.abs(target * cl[i] / op[i]).sum()
        result.append(equity - 1)
        positions = target * cl[i] / op[i] / equity
    return np.asarray(result)


def replay(market, weights, start, *, kind, cost=10, delay=1, borrow=100, verify=False):
    """Hold fractional shares, pay two-sided turnover, dividends, daily short fee, terminal exit."""
    if not (2 <= start < len(weights) and delay in (1, 2) and 0 <= cost <= 500 and 0 <= borrow <= 10000):
        raise ValueError("Replay configuration")
    for frame in (market.open, market.dividend, weights):
        if not frame.columns.equals(market.close.columns) or not frame.index.equals(market.close.index):
            raise ValueError("Misaligned research inputs")
    op, cl, div, signals = [x.to_numpy(dtype=float) for x in (market.open, market.close, market.dividend, weights)]
    if (not all(np.isfinite(x).all() for x in (op, cl, div, signals))
            or np.any(op <= 0) or np.any(cl <= 0) or np.any(div < 0)
            or (np.abs(signals).sum(axis=1) > 1.000001).any()
            or ("^VIX" in weights and weights["^VIX"].ne(0).any())):
        raise ValueError("Non-finite, leveraged or non-tradable input")
    dates = weights.index.strftime("%Y-%m-%d")
    due = scheduled(kind, weights.index)
    shares = np.zeros(cl.shape[1])
    cash = prior = 1.
    daily, fills = [], []
    fee_total = rental_total = turnover = 0.
    for i in range(start, len(op)):
        rental = -np.minimum(shares, 0) @ cl[i-1] * borrow / 10000 / 252
        cash += shares @ div[i] - rental
        rental_total += rental
        equity = cash + shares @ op[i]
        if equity <= 0:
            raise ValueError("Insolvent book")
        if due[i-delay+1]:
            units = signals[i-delay] * equity / op[i]
            delta = (units - shares) * op[i]
            amount = np.abs(delta).sum()
            if amount > 1e-13:
                fills.append([dates[i-delay], dates[i], round(float(amount), 12),
                              [round(float(x), 10) for x in delta]])
            fees = amount * cost / 10000
            turnover += amount / equity
            fee_total += fees
            cash -= delta.sum() + fees
            shares = units
        value = cash + shares @ cl[i]
        if i == len(op) - 1:
            exit_notional = np.abs(shares) @ cl[i]
            turnover += exit_notional / value
            fee_total += exit_notional * cost / 10000
            value -= exit_notional * cost / 10000
        if not math.isfinite(value) or value <= 0:
            raise ValueError("Invalid closing NAV")
        daily.append(value / prior - 1)
        prior = value
    series = pd.Series(daily, index=weights.index[start:], dtype=float)
    error = None
    if verify:
        check = audit(market, weights, start, kind=kind, cost=cost, delay=delay, borrow=borrow)
        error = float(np.max(np.abs(series.to_numpy() - check)))
        if not np.isfinite(error) or error > 1e-9:
            raise ValueError("Independent NAV replay disagrees")
    ledger = json.dumps(fills, separators=(",", ":"), allow_nan=False).encode()
    report = dict(metrics(series), rebalance_days=len(fills), execution_cost_pct=float(fee_total * 100),
                  borrow_pct=float(rental_total * 100), turnover=float(turnover), audit_error=error,
                  ledger_sha256=sha256(ledger).hexdigest(), first_fills=fills[:2])
    return series, report


def metrics(returns):
    values = np.asarray(returns, dtype=float)
    nav = np.cumprod(np.r_[1., 1 + values])
    sigma = values.std(ddof=1) if len(values) > 1 else 0.
    return dict(return_pct=float((nav[-1]-1)*100),
                max_drawdown_pct=float(np.max(1-nav/np.maximum.accumulate(nav))*100),
                sharpe=float(np.sqrt(252)*values.mean()/sigma) if sigma > 1e-12 else None)
