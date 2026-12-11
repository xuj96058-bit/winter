"""Isolated Qlib worker for Winter's sector ranking portfolios.

Winter supplies the archived session calendar and unadjusted, post-split bars.
Qlib's Exchange and Position handle order fills, share balances and commissions.
The adapter adds Winter's ex-date dividend policy and audit-friendly ledgers.
"""
import argparse
from datetime import date
from importlib.metadata import version
import json
import math
from pathlib import Path

import pandas as pd
from qlib.backtest.decision import Order
from qlib.backtest.exchange import Exchange
from qlib.backtest.position import Position
from qlib.config import C, REG_US

if __package__:
    from . import qlib_ranking
else:
    import qlib_ranking


SECTORS = ("XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY")


class WinterExchange(Exchange):
    """Use the double-precision archived quote panel directly in Qlib."""

    def __init__(self, panel, commission):
        self._archive = panel
        super().__init__(
            freq="day", codes=list(SECTORS), deal_price=("$buy_open", "$sell_open"),
            open_cost=commission, close_cost=commission, min_cost=0.0, impact_cost=0.0,
            trade_unit=None, volume_threshold=None,
        )

    def get_quote_from_qlib(self):
        self.quote_df = self._archive
        self.trade_w_adj_price = False
        self._update_limit(self.limit_threshold)


def _number(value, field, *, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{field} must be a finite number")
    if value < 0 or (positive and value == 0):
        raise ValueError(f"Invalid {field}")
    return float(value)


def _bars(raw):
    data = {}
    for symbol in SECTORS:
        rows = raw[symbol]
        items = rows.items() if isinstance(rows, dict) else ((row["date"], row) for row in rows)
        series = {}
        for day, row in items:
            if day in series or date.fromisoformat(day).isoformat() != day or row.get("date", day) != day:
                raise ValueError(f"Invalid or duplicate trading session for {symbol}: {day}")
            series[day] = {
                "open": _number(row["open"], "open", positive=True),
                "close": _number(row["close"], "close", positive=True),
                "dividend": _number(row.get("dividend", 0), "dividend"),
                "volume": _number(row.get("volume", 0), "volume"),
            }
        if not series:
            raise ValueError(f"Missing history for {symbol}")
        data[symbol] = series
    first = max(min(series) for series in data.values())
    last = min(max(series) for series in data.values())
    calendars = [sorted(d for d in series if first <= d <= last) for series in data.values()]
    if any(days != calendars[0] for days in calendars):
        raise ValueError("The ETFs have different trading sessions within their common coverage")
    return data, calendars[0]


def _build_exchange(data, days, slip, commission):
    rows = []
    for symbol in SECTORS:
        for day in days:
            bar = data[symbol][day]
            opening = bar["open"]
            rows.append((symbol, pd.Timestamp(day), opening * (1 + slip), opening * (1 - slip),
                         bar["close"], bar["volume"], 1.0, 0.0))
    frame = pd.DataFrame(rows, columns=[
        "instrument", "datetime", "$buy_open", "$sell_open", "$close", "$volume", "$factor", "$change",
    ]).set_index(["instrument", "datetime"])
    C.set(region=REG_US, expression_cache=None, dataset_cache=None)
    return WinterExchange(frame, commission)


def _rank(data, days, earliest_trade, rule):
    return qlib_ranking.rank(data, days, earliest_trade, rule, SECTORS)


def _target_value(current, selected, cash, commission, slip):
    # Solve for an identical post-cost opening value in each selected ETF.
    # Buy/sell slippage changes the execution price; commission is on actual notional.
    buy_factor = (1 + slip) * (1 + commission)
    sell_factor = (1 - slip) * (1 - commission)
    low = 0.0
    high = (cash + sum(current.values())) / len(selected)
    for _ in range(60):
        target = (low + high) / 2
        after = cash
        for symbol, value in current.items():
            delta = (target if symbol in selected else 0.0) - value
            after -= delta * (buy_factor if delta >= 0 else sell_factor)
        if after >= 0:
            low = target
        else:
            high = target
    return low


def _rebalance(exchange, position, data, decision, selected, commission, slip):
    day = decision["trade_date"]
    stamp = pd.Timestamp(day)
    values = {s: position.get_stock_amount(s) * data[s][day]["open"] for s in SECTORS}
    target = _target_value(values, selected, position.get_cash(), commission, slip)
    changes = []
    for symbol in SECTORS:
        opening = data[symbol][day]["open"]
        new_shares = target / opening if symbol in selected else 0.0
        delta = new_shares - position.get_stock_amount(symbol)
        if abs(delta * opening) > 0.00002:
            changes.append((delta, symbol, opening))
    fills = []
    for delta, symbol, opening in sorted(changes, key=lambda x: (x[0] > 0, x[1])):
        direction = Order.BUY if delta > 0 else Order.SELL
        order = Order(stock_id=symbol, amount=abs(delta), direction=direction, start_time=stamp, end_time=stamp)
        notional, fee, price = exchange.deal_order(order, position=position)
        if not math.isclose(order.deal_amount, abs(delta), abs_tol=1e-7, rel_tol=1e-9) or notional <= 0:
            raise RuntimeError(f"Unexpected unfilled Qlib order on {day} for {symbol}")
        fills.append({"date": day, "signal_date": decision["signal_date"], "symbol": symbol,
                      "side": "buy" if delta > 0 else "sell", "shares": float(order.deal_amount),
                      "open": opening, "price": float(price), "notional": float(notional),
                      "commission": float(fee), "slippage": float(abs(price - opening) * order.deal_amount)})
    if position.get_cash() < -1e-6:
        raise RuntimeError(f"Negative cash after Qlib fills on {day}")
    return fills


def _run_book(name, exchange, data, days, decisions, initial, commission, slip):
    position = Position(cash=initial)
    receivable = 0.0
    fills, dividends, nav, rebalances = [], [], [], []
    peak = initial
    max_drawdown = 0.0
    for day in days:
        for symbol in sorted(position.get_stock_list()):
            per_share = data[symbol][day]["dividend"]
            if per_share:
                shares = position.get_stock_amount(symbol)
                amount = shares * per_share
                receivable += amount
                dividends.append({"date": day, "symbol": symbol, "shares": shares, "per_share": per_share,
                                  "amount": amount})
        if day in decisions and (name != "equal_hold" or day == days[0]):
            decision = decisions[day]
            selected = decision["selected"] if name == "ranked" else SECTORS
            fills.extend(_rebalance(exchange, position, data, decision, selected, commission, slip))
            rebalances.append({"date": day, "signal_date": decision["signal_date"], "selected": list(selected),
                               "opening_holdings": dict(sorted(position.get_stock_amount_dict().items()))})
        for symbol in position.get_stock_list():
            position.update_stock_price(symbol, data[symbol][day]["close"])
        # The Qlib position lists instruments through a set. Sum in a stable
        # order so identical inputs produce the same saved result across jobs.
        marked = math.fsum(position.get_stock_amount(s) * position.get_stock_price(s)
                           for s in sorted(position.get_stock_list()))
        equity = position.get_cash() + marked + receivable
        peak = max(peak, equity)
        drawdown = 100 * (1 - equity / peak)
        max_drawdown = max(max_drawdown, drawdown)
        nav.append({"date": day, "nav": equity, "cash": position.get_cash(),
                    "dividend_receivable": receivable, "drawdown_pct": drawdown})
    ending = nav[-1]["nav"]
    traded = sum(f["notional"] for f in fills)
    metrics = {"return_pct": 100 * (ending / initial - 1), "max_drawdown_pct": max_drawdown,
               "ending_nav": ending, "total_commission": sum(f["commission"] for f in fills),
               "total_slippage": sum(f["slippage"] for f in fills), "trade_count": len(fills),
               "dividend_income": receivable, "total_traded_notional": traded,
               "rebalance_count": len(rebalances)}
    metrics["total_cost"] = metrics["total_commission"] + metrics["total_slippage"]
    return {"metrics": metrics, "nav": nav, "fills": fills, "dividends": dividends,
            "rebalances": rebalances, "holdings": dict(sorted(position.get_stock_amount_dict().items()))}


def run(payload):
    rule = qlib_ranking.normalize_strategy(payload.get("strategy"))
    initial = _number(payload.get("initial_cash", 100000), "initial_cash", positive=True)
    commission_bps = _number(payload.get("commission_bps", 5), "commission_bps")
    slippage_bps = _number(payload.get("slippage_bps", 5), "slippage_bps")
    if max(commission_bps, slippage_bps) > 100:
        raise ValueError("Costs must be 0–100 basis points per side")
    commission, slip = commission_bps / 10000, slippage_bps / 10000
    data, days = _bars(payload["bars"])
    if not days:
        raise ValueError("No common ETF history")
    limit = payload.get("end_date") or days[-1]
    days = [day for day in days if day <= limit]
    if len(days) <= rule["lookback_sessions"] + 1:
        raise ValueError("Insufficient common sessions for momentum warm-up and a subsequent execution")
    decisions = _rank(data, days, payload.get("start_date") or days[0], rule)
    if not decisions:
        raise ValueError("No completed ranking signal with a subsequent rebalance in the requested period")
    trading_days = [day for day in days if day >= decisions[0]["trade_date"]]
    exchange = _build_exchange(data, trading_days, slip, commission)
    indexed = {d["trade_date"]: d for d in decisions}
    strategies = {key: _run_book(book, exchange, data, trading_days, indexed, initial, commission, slip)
                  for key, book in zip(qlib_ranking.book_keys(rule), ("ranked", "equal_hold", "equal_rebalanced"))}
    period_end = "month-end" if rule["rebalance"] == "monthly" else "week-end"
    return {
        "start": trading_days[0], "end": trading_days[-1], "warmup_start": days[0],
        "sessions": len(trading_days), "common_sessions": len(days), "qlib_version": version("pyqlib"),
        "universe": list(SECTORS), "rankings": decisions, "strategies": strategies,
        "protocol": {"engine": "qlib.backtest.exchange.Exchange.deal_order + qlib.backtest.position.Position",
                     "score": f"{rule['lookback_sessions']}-session price return from post-split closes; ties use ascending ticker",
                     "trade": f"{period_end} close rank, next session opening basket; fractional shares sized at execution open",
                     "capital": initial, "commission_bps": commission_bps, "slippage_bps": slippage_bps,
                     "cost": "commission on executed notional; adverse buy/sell slippage on the archived open",
                     "dividends": "prior-close holdings earn an ex-date receivable, included in NAV and unspent",
                     "end": "gross holdings marked at final close; no forced sale or liquidation charge"},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = run(json.loads(args.input.read_text(encoding="utf-8-sig")))
    args.output.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
