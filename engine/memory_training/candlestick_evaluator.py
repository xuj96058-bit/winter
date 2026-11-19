"""Offline, standalone QQQ daily-candle experiments with inspectable accounting.

The source snapshot has already participated in research. A later chronological
slice is reported separately, never represented as pristine out-of-sample data.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re

import numpy as np
import pandas as pd

from .candlestick_strategy import (compute_signals, describe_strategy, strategy_signature,
                                   validate_bars, validate_strategy)


VERSION = "candlestick-evaluator-1"
STATUS = "retrospective development; later history is not independent validation"
INITIAL_CASH = 20000.0
COST_BPS = 10.0
START = "2017-01-03"
SPLIT = "2024-01-02"
END = "2026-09-18"
FILL_COLUMNS = ["date", "signal_date", "side", "price", "quantity", "notional", "cost", "reason"]
TRADE_COLUMNS = ["entry_date", "exit_date", "entry_price", "exit_price", "quantity", "pnl", "return", "holding_sessions", "exit_reason"]
LIMITATIONS = [
    "所有資料均屬回溯研究，2024 年後區段只是時間切分，並非未接觸的獨立樣本外驗證。",
    "第一批只研究 US.QQQ；來源快照沒有 SPY，不能推廣到其他市場或標的。",
    "使用凍結來源的前復權日線與碎股；不另計現金利息、股息分配、稅費或交易所排隊。",
    "訊號只讀已完成 K 線，下一交易日開盤成交；停損及停利也是收盤觸發，隔夜跳空可能擴大損失。",
    "單邊成本固定 10 個基點；不是完整實盤滑價／流動性模型。",
    "期末持倉按收盤價計值，不假設期末強制平倉；最後訊號無下一交易日則不成交。",
    "書中觀點與此程式的數值化形態定義、閾值必須分開核對。",
]


def _clean(value):
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_clean(x) for x in value]
    if isinstance(value, np.generic):
        return _clean(value.item())
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _dump(path, value):
    path.write_text(json.dumps(_clean(value), ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _digest(value):
    return hashlib.sha256(json.dumps(_clean(value), sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _safe_id(value):
    reserved = {"CON", "PRN", "AUX", "NUL", *[f"COM{i}" for i in range(1, 10)], *[f"LPT{i}" for i in range(1, 10)]}
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value) or value.upper() in reserved:
        raise ValueError("candidate_id must be a safe, nonreserved directory name")


def account_metrics(curve, fills, trades, initial_cash, pending):
    equity = curve.equity.astype(float)
    returns = curve.port_ret.astype(float)
    deviation = float(returns.std(ddof=1)) if len(returns) > 1 else 0.
    high = pd.Series([initial_cash, *equity.tolist()]).cummax()
    extended = pd.Series([initial_cash, *equity.tolist()])
    drawdown = extended.div(high) - 1
    longest = current = 0
    for negative in drawdown.lt(-1e-12):
        current = current + 1 if negative else 0
        longest = max(longest, current)
    pnl = trades.pnl.astype(float) if len(trades) else pd.Series(dtype=float)
    return {
        "start": str(curve.date.iloc[0].date()), "end": str(curve.date.iloc[-1].date()),
        "sessions": len(curve), "initial_cash": initial_cash, "ending_equity": float(equity.iloc[-1]),
        "total_return": float(equity.iloc[-1] / initial_cash - 1),
        "annualized_return": float((equity.iloc[-1] / initial_cash) ** (252 / len(curve)) - 1),
        "sharpe": float(returns.mean() / deviation * math.sqrt(252)) if deviation > 1e-12 else 0.,
        "max_drawdown": float(drawdown.min()), "max_underwater_sessions": longest,
        "total_costs": float(fills.cost.sum()) if len(fills) else 0.,
        "total_turnover": float(curve.turnover.sum()), "average_exposure": float(curve.gross_exp.mean()),
        "fill_rows": len(fills), "entry_count": int(fills.side.eq("buy").sum()) if len(fills) else 0,
        "closed_trades": len(trades), "win_rate": float(pnl.gt(0).mean()) if len(pnl) else None,
        "open_position": bool(curve.quantity.iloc[-1] > 0), "terminal_pending_orders": int(pending is not None),
    }


def run_backtest(frame, spec, start, end, *, initial_cash=INITIAL_CASH, cost_bps=COST_BPS,
                 mode="strategy", fraction=None):
    """One position, daily close decisions and next observed session open fills.

    All periods start with fresh cash. Warmup may precede ``start`` but no trades
    occur there. A signal from the last warmup close can execute at the first
    period open. Buy-and-hold uses that same first open and fee convention.
    """
    validate_strategy(spec)
    bars = validate_bars(frame)
    if mode not in ("strategy", "buy_and_hold", "cash"):
        raise ValueError("Unknown replay mode")
    if (type(initial_cash) not in (int, float) or not math.isfinite(initial_cash) or initial_cash <= 0
            or type(cost_bps) not in (int, float) or not math.isfinite(cost_bps) or not 0 <= cost_bps <= 100):
        raise ValueError("Invalid replay cash or one-way trading cost")
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    if start not in bars.index or end not in bars.index or start > end:
        raise ValueError("Replay boundaries must be observed trading sessions")
    first = bars.index.get_loc(start)
    if first < 65:
        raise ValueError("At least 65 prior sessions are required for warmup")
    signals = compute_signals(bars, spec)
    dates = bars.loc[start:end].index
    allocation = spec["position_fraction"] if fraction is None else fraction
    if not isinstance(allocation, (int, float)) or isinstance(allocation, bool) or not 0 < allocation <= 1:
        raise ValueError("Allocation must be positive and no greater than one")
    fee = float(cost_bps) / 10000
    cash, quantity = float(initial_cash), 0.
    previous_equity = high_water = float(initial_cash)
    fills, curves, trades = [], [], []
    entry = None
    previous_date = bars.index[first - 1]
    pending = None
    if mode == "buy_and_hold" or (mode == "strategy" and bool(signals.at[previous_date, "entry_signal"])):
        pending = {"side": "buy", "signal_date": previous_date, "reason": "buy_and_hold" if mode == "buy_and_hold" else "pattern_entry"}
    for index, date in enumerate(dates):
        bar = bars.loc[date]
        day_cost = day_notional = 0.
        if pending is not None:
            price = float(bar.open)
            if pending["side"] == "buy":
                if quantity != 0:
                    raise AssertionError("Cannot buy while already holding")
                bought = cash * allocation / (price * (1 + fee))
                notional = bought * price
                day_cost = notional * fee
                cash -= notional + day_cost
                quantity = bought
                entry = {"date": date, "price": price, "cost": day_cost, "index": index}
            else:
                if quantity <= 0 or entry is None:
                    raise AssertionError("Cannot sell without a position")
                notional = quantity * price
                day_cost = notional * fee
                cash += notional - day_cost
                pnl = quantity * (price - entry["price"]) - entry["cost"] - day_cost
                trades.append({"entry_date": entry["date"], "exit_date": date, "entry_price": entry["price"],
                               "exit_price": price, "quantity": quantity, "pnl": pnl,
                               "return": pnl / (quantity * entry["price"] + entry["cost"]),
                               "holding_sessions": index - entry["index"], "exit_reason": pending["reason"]})
            fills.append({"date": date, "signal_date": pending["signal_date"], "side": pending["side"],
                          "price": price, "quantity": quantity, "notional": notional,
                          "cost": day_cost, "reason": pending["reason"]})
            day_notional = notional
            if pending["side"] == "sell":
                quantity, entry = 0., None
            pending = None
        equity = cash + quantity * float(bar.close)
        if cash < -1e-7 or quantity < 0 or not math.isfinite(equity) or equity <= 0:
            raise AssertionError("Replay cash/position invariant failed")
        high_water = max(high_water, equity)
        curves.append({"date": date, "equity": equity, "cash": cash, "quantity": quantity,
                       "close": float(bar.close), "port_ret": equity / previous_equity - 1,
                       "drawdown": equity / high_water - 1, "gross_exp": quantity * float(bar.close) / equity,
                       "cost": day_cost, "turnover": day_notional / previous_equity})
        previous_equity = equity
        if mode != "strategy":
            continue
        if quantity > 0:
            change = float(bar.close) / entry["price"] - 1
            held = index - entry["index"] + 1
            exits = spec["exit"]
            reason = ("close_stop_loss" if change <= -exits["stop_loss_pct"] else
                      "close_take_profit" if change >= exits["take_profit_pct"] else
                      "bearish_engulfing" if exits["bearish_engulfing"] and bool(signals.at[date, "bearish_engulfing"]) else
                      "holding_limit" if held >= exits["max_holding_sessions"] else None)
            if reason:
                pending = {"side": "sell", "signal_date": date, "reason": reason}
        elif bool(signals.at[date, "entry_signal"]):
            pending = {"side": "buy", "signal_date": date, "reason": "pattern_entry"}
    curve = pd.DataFrame(curves)
    fills = pd.DataFrame(fills, columns=FILL_COLUMNS)
    trades = pd.DataFrame(trades, columns=TRADE_COLUMNS)
    positions = {date: i for i, date in enumerate(bars.index)}
    if any(positions[row.date] - positions[row.signal_date] != 1 for row in fills.itertuples()):
        raise AssertionError("A fill did not follow its signal by exactly one trading session")
    if not np.allclose(curve.equity, curve.cash + curve.quantity * curve.close, rtol=1e-12, atol=1e-7):
        raise AssertionError("Account identity failed")
    return {"curve": curve, "fills": fills, "trades": trades, "signals": signals.loc[start:end].reset_index(),
            "metrics": account_metrics(curve, fills, trades, float(initial_cash), pending),
            "terminal_pending": _clean(pending), "checks": {"next_open_only": True, "no_borrowing": True,
            "account_identity": True, "no_forward_fill": True, "period_end_not_liquidated": True}}


class CandlestickEvaluator:
    """Versioned, immutable experiment folders backed by the frozen OHLCV file."""
    def __init__(self, root, output, *, start=START, split=SPLIT, end=END):
        self.root, self.output = Path(root).resolve(), Path(output).resolve()
        for protected in (self.root / "data", self.root / "runs"):
            if self.output == protected or self.output.is_relative_to(protected):
                raise ValueError("Candlestick experiments cannot write into frozen data or runs")
        self.start, self.split, self.end = start, split, end
        self._prepared = False

    def preflight(self):
        """Validate inputs before paid proposal calls, without writing artifacts.

        Call again before a resumed batch: prepared instances also verify that
        all previously inspected data and evaluator files remain unchanged.
        """
        self._prepare()
        return {"protocol": deepcopy(self.protocol), "fingerprint": _digest(self.protocol)}

    def _prepare(self):
        if self._prepared:
            self._assert_unchanged()
            return
        data = self.root / "data"
        manifest_path = data / "manifest.json"
        if not manifest_path.is_file():
            raise ValueError("Missing frozen daily-data manifest; research preflight failed")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        entries = {item["snapshot_path"]: item for item in manifest["files"]}
        paths = [data / "panel/daily.parquet", data / "intraday/calendar.parquet"]
        for path in paths:
            relative = path.relative_to(data).as_posix()
            if not path.is_file() or relative not in entries or _sha(path) != entries[relative]["snapshot_sha256"]:
                raise ValueError("Frozen OHLCV/calendar input changed or is missing")
        panel = pd.read_parquet(paths[0])
        if not {"date", "code", "open", "high", "low", "close", "volume"}.issubset(panel):
            raise ValueError("Frozen daily panel lacks required columns")
        panel["date"] = pd.to_datetime(panel.date)
        expected = pd.DatetimeIndex(sorted(panel.date.unique()))
        selected = panel.loc[panel.code.eq("US.QQQ"), ["date", "open", "high", "low", "close", "volume"]]
        if selected.empty:
            raise ValueError("Frozen snapshot has no US.QQQ bars")
        selected = selected.sort_values("date").set_index("date")
        self.bars = validate_bars(selected, expected_dates=expected)
        calendar = pd.read_parquet(paths[1])
        actual_calendar = pd.DatetimeIndex(pd.to_datetime(calendar.date))
        if actual_calendar.has_duplicates or not actual_calendar.is_monotonic_increasing:
            raise ValueError("Invalid frozen session calendar")
        if not self.bars.loc[actual_calendar.min():actual_calendar.max()].index.equals(actual_calendar):
            raise ValueError("QQQ bars do not match the independently frozen session calendar")
        for date in (self.start, self.split, self.end):
            if pd.Timestamp(date) not in self.bars.index:
                raise ValueError("Research boundaries are not observed sessions")
        if not pd.Timestamp(self.start) < pd.Timestamp(self.split) < pd.Timestamp(self.end):
            raise ValueError("Research boundaries must satisfy start < split < end")
        before_split = self.bars.index[self.bars.index < pd.Timestamp(self.split)][-1]
        self.periods = {"development": (self.start, str(before_split.date())), "later_history": (self.split, self.end)}
        tracked = [*paths, manifest_path, Path(__file__).resolve(), Path(__file__).with_name("candlestick_strategy.py")]
        self.hashes = {str(path): _sha(path) for path in tracked}
        self.protocol = {"version": VERSION, "research_status": STATUS, "symbol": "US.QQQ",
                         "start": self.start, "split": self.split, "end": self.end, "periods": self.periods,
                         "initial_cash": INITIAL_CASH, "one_way_cost_bps": COST_BPS, "warmup_sessions": 65,
                         "annualization_sessions": 252, "sharpe_risk_free_rate": 0.,
                         "execution": "completed daily-bar signals; next session open; close-triggered exits",
                         "period_accounts": "fresh cash per period; no position carried over split",
                         "data_hashes": {str(path.relative_to(self.root)): value for name, value in self.hashes.items()
                                         if (path := Path(name)).is_relative_to(self.root)},
                         "network_used": False, "limitations": LIMITATIONS}
        self._prepared = True

    def _assert_unchanged(self):
        if any(not Path(path).is_file() or _sha(path) != value for path, value in self.hashes.items()):
            raise ValueError("Research inputs or evaluator code changed during the batch")

    def _run(self, spec, start, end, **kwargs):
        return run_backtest(self.bars, spec, start, end, **kwargs)

    def evaluate_strategy(self, spec, candidate_id):
        validate_strategy(spec)
        _safe_id(candidate_id)
        self._prepare()
        signature = strategy_signature(spec)
        fingerprint = _digest({"strategy": signature, "protocol": self.protocol})
        directory = self.output / "candidates" / candidate_id
        if not directory.resolve().is_relative_to(self.output):
            raise ValueError("Candidate directory escapes the research output")
        if directory.exists():
            manifest_file = directory / "artifact_manifest.json"
            if not manifest_file.is_file():
                raise ValueError("Candidate directory is incomplete; use a new candidate ID")
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            if manifest.get("fingerprint") != fingerprint:
                raise ValueError("Candidate identity changed; existing artifacts are immutable")
            expected = manifest.get("files", {})
            actual = {p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()}
            if actual != set(expected) | {"artifact_manifest.json"}:
                raise ValueError("Candidate artifact set changed")
            for relative, digest in expected.items():
                path = (directory / relative).resolve()
                if not path.is_relative_to(directory.resolve()) or _sha(path) != digest:
                    raise ValueError("Candidate artifact changed")
            result = json.loads((directory / "result.json").read_text(encoding="utf-8"))
            return {**result, "cache_hit": True}
        full = self._run(spec, self.start, self.end)
        period_runs = {name: self._run(spec, *dates) for name, dates in self.periods.items()}
        baselines = {}
        baseline_runs = {}
        for name, kwargs in (("buy_and_hold", {"mode": "buy_and_hold", "fraction": 1.}),
                             ("matched_fraction_buy_and_hold", {"mode": "buy_and_hold", "fraction": spec["position_fraction"]}),
                             ("cash", {"mode": "cash"})):
            baseline_runs[name] = self._run(spec, self.start, self.end, **kwargs)
            baselines[name] = {"metrics": baseline_runs[name]["metrics"],
                               "periods": {label: self._run(spec, *dates, **kwargs)["metrics"] for label, dates in self.periods.items()}}
        signals = full["signals"]
        diagnostics = {"start": self.start, "end": self.end,
                       "pattern_count": int(signals.pattern.sum()), "eligible_pattern_count": int(signals.eligible_pattern.sum()),
                       "entry_signal_count": int(signals.entry_signal.sum()), "executed_entry_count": full["metrics"]["entry_count"],
                       "factors": describe_strategy(spec), "ablations": [],
                       "meaning": "同日期逐項移除規則的配對診斷；存在因子交互作用，不代表普遍因果效果。"}
        variants = []
        if spec["trend"]["required"]:
            variant = deepcopy(spec); variant["trend"]["required"] = False
            variants.append(("without_trend", variant))
        if spec["confirmation"] != "none":
            variant = deepcopy(spec); variant["confirmation"] = "none"
            variants.append(("without_confirmation", variant))
        for key, name in (("volume_ratio_min", "without_volume"), ("atr_pct_max", "without_volatility")):
            if spec["filters"][key]:
                variant = deepcopy(spec); variant["filters"][key] = 0.
                variants.append((name, variant))
        for name, variant in variants:
            diagnostic = self._run(variant, self.start, self.end)
            diagnostics["ablations"].append({"id": name, "strategy": variant, "metrics": diagnostic["metrics"],
                                            "later_history": self._run(variant, *self.periods["later_history"])["metrics"]})
        self._assert_unchanged()
        result = {"version": VERSION, "family": "candlestick", "candidate_id": candidate_id,
                  "strategy": deepcopy(spec), "strategy_signature": signature, "fingerprint": fingerprint,
                  "research_status": STATUS, "symbol": "US.QQQ", "metrics": full["metrics"],
                  "periods": {name: run["metrics"] for name, run in period_runs.items()}, "baselines": baselines,
                  "diagnostics": diagnostics, "artifact_dir": str(directory), "limitations": LIMITATIONS,
                  "terminal_pending": full["terminal_pending"], "checks": full["checks"], "cache_hit": False}
        directory.mkdir(parents=True, exist_ok=False)
        _dump(directory / "strategy.json", spec)
        _dump(directory / "protocol.json", self.protocol)
        _dump(directory / "factor_diagnostics.json", diagnostics)
        for label, run in {"primary": full, **period_runs, **baseline_runs}.items():
            location = directory / label
            location.mkdir()
            for table in ("curve", "fills", "trades", "signals"):
                run[table].to_csv(location / f"{table}.csv", index=False, encoding="utf-8-sig")
            _dump(location / "summary.json", run["metrics"])
            _dump(location / "checks.json", run["checks"])
        _dump(directory / "result.json", result)
        files = {p.relative_to(directory).as_posix(): _sha(p) for p in sorted(directory.rglob("*")) if p.is_file()}
        _dump(directory / "artifact_manifest.json", {"fingerprint": fingerprint, "files": files,
                                                    "created_at": datetime.now(timezone.utc).isoformat()})
        return result
