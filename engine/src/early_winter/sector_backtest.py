"""Deterministic, long-only paper execution of dated sector recommendations.

Research is supplied by the caller. This module never calls a model or broker.
OHLC must be as-traded (not Yahoo's split-adjusted historical values). Corporate
actions are applied only at their event time. Dividends without a verified
payment date remain unspendable receivables, included in NAV.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import datetime, time, timezone
import hashlib
import json
import math
from zoneinfo import ZoneInfo

ETFS = ("XLK", "XLF", "XLV", "XLI", "XLE", "XLB", "XLP", "XLY", "XLU", "XLRE", "XLC")
NY = ZoneInfo("America/New_York")
EPS = 1e-8


def _dt(value):
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Timezone is required")
    return result.astimezone(timezone.utc)


def _iso(value):
    return value.astimezone(timezone.utc).isoformat()


def _number(value, *, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("Non-finite or non-numeric market value")
    value = float(value)
    if value < 0 or (positive and value <= 0):
        raise ValueError("Negative or zero market value")
    return value


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class BacktestConfig:
    initial_cash: float = 100000.0
    target_weight: float = 0.20
    commission_bps: float = 5.0
    slippage_bps: float = 5.0
    start_date: str = "2025-01-01"
    end_date: str = "2025-12-31"

    def __post_init__(self):
        _number(self.initial_cash, positive=True)
        if not 0 < _number(self.target_weight, positive=True) <= 1:
            raise ValueError("Target weight must be within (0, 1]")
        if any(not 0 <= _number(x) < 10000 for x in (self.commission_bps, self.slippage_bps)):
            raise ValueError("Invalid execution cost")
        if self.start_date > self.end_date:
            raise ValueError("Invalid backtest date range")


def normalise_prices(prices):
    """Validate the flat ticker -> daily rows contract, preserving event times."""
    result = {}
    for ticker, rows in prices.items():
        seen, clean = set(), []
        for raw in rows:
            date = str(raw["date"])
            if date in seen:
                raise ValueError("Duplicate price date")
            seen.add(date)
            opened = _dt(raw.get("open_at") or datetime.combine(
                datetime.fromisoformat(date).date(), time(9, 30), NY).isoformat())
            closed = _dt(raw.get("close_at") or datetime.combine(
                datetime.fromisoformat(date).date(), time(16), NY).isoformat())
            if opened >= closed or opened.astimezone(NY).date().isoformat() != date:
                raise ValueError("Invalid session timestamps")
            row = {"date": date, "open": _number(raw["open"], positive=True),
                   "close": _number(raw["close"], positive=True),
                   "open_at": opened, "close_at": closed,
                   "dividend": _number(raw.get("dividend", 0)),
                   "split": _number(raw.get("split", 1), positive=True)}
            if raw.get("pay_date"):
                paid = datetime.combine(datetime.fromisoformat(raw["pay_date"]).date(),
                                        time(0), NY).astimezone(timezone.utc)
                if paid.date() < opened.date():
                    raise ValueError("Dividend payment predates entitlement")
                row["paid_at"] = paid
            clean.append(row)
        result[ticker] = sorted(clean, key=lambda row: row["open_at"])
    return result


def simulate_portfolio(prices, cycles, *, config=None, as_of=None, _universe=ETFS, _exit_policy=None):
    """Simulate dated completed cycles; ``as_of`` returns a historical snapshot.

    An overweight recommendation targets 20% of NAV *known at its decision*.
    Underweight closes a long; observe preserves existing holdings and cancels
    unfilled earlier orders. Repeated conflicting recommendations for one ETF
    in a cycle result in observe. Execution is strictly after the decision at
    that ETF's next session open. Sells precede proportionally funded buys.

    The single-instrument strategy runner can also arm standing exits on an
    actual buy fill. These settle here, using the same portfolio ledger, and
    update inventory before subsequent close-based signals are considered.
    """
    config = config or BacktestConfig()
    if isinstance(config, dict):
        config = BacktestConfig(**config)
    data = normalise_prices(prices)
    universe = frozenset(_universe)
    if _exit_policy is not None and len(universe) != 1:
        raise ValueError("Standing exits require a single instrument")
    start = _dt(config.start_date + "T00:00:00-05:00")
    end = _dt(config.end_date + "T23:59:59-05:00")
    stop = min(end, _dt(as_of)) if as_of else end
    if stop < start:
        raise ValueError("Snapshot predates start")
    timeline = defaultdict(lambda: {"opens": {}, "closes": {}, "decisions": [], "payments": []})
    for ticker, rows in data.items():
        if ticker not in universe:
            continue
        for row in rows:
            if row["open_at"] <= stop:
                timeline[row["open_at"]]["opens"][ticker] = row
            if row["close_at"] <= stop:
                timeline[row["close_at"]]["closes"][ticker] = row
            if row.get("paid_at") and row["paid_at"] <= stop:
                timeline[max(row["paid_at"], row["open_at"])]["payments"].append((ticker, row["date"]))
    unique = {}
    for raw in cycles:
        when = _dt(raw["as_of"])
        if when < start or when > stop:
            continue
        if raw.get("status", "completed") != "completed":
            raise ValueError("Uncompleted research cycle cannot be traded")
        ident = raw.get("cycle_id") or _hash({"as_of": raw["as_of"], "candidates": raw.get("candidates", [])})
        body = {"as_of": _iso(when), "candidates": raw.get("candidates", [])}
        if "position_limits" in raw:
            body["position_limits"] = raw["position_limits"]
        fingerprint = _hash(body)
        if ident in unique:
            if unique[ident] != fingerprint:
                raise ValueError("Conflicting duplicate research cycle")
            continue
        unique[ident] = fingerprint
        timeline[when]["decisions"].append({**body, "cycle_id": ident})
    cash, receivable = float(config.initial_cash), 0.0
    shares, marks = defaultdict(float), {}
    orders, trades, daily, decisions, dividends, splits = [], [], [], [], [], []
    entitlements = {}
    fees = slippage = traded = 0.0
    latest_valuation = None

    def nav():
        total = cash + receivable
        for ticker, quantity in shares.items():
            if quantity > EPS:
                if ticker not in marks:
                    raise ValueError("Held asset has no available valuation")
                total += quantity * marks[ticker]["price"]
        return total

    def trade(order, quantity, side, row, timestamp, *, trigger=None):
        nonlocal cash, fees, slippage, traded
        if quantity <= EPS:
            return
        slip = config.slippage_bps / 10000
        reference = _number(trigger["reference_price"], positive=True) if trigger else row["open"]
        execution = reference * (1 + slip if side == "buy" else 1 - slip)
        gross = quantity * execution
        fee = gross * config.commission_bps / 10000
        cash += gross - fee if side == "sell" else -gross - fee
        shares[order["ticker"]] += quantity if side == "buy" else -quantity
        fees += fee
        slippage += quantity * abs(execution - reference)
        traded += quantity * reference
        trades.append({"order_id": order["id"], "cycle_id": order["cycle_id"],
                       "decision_at": order["decision_at"], "executed_at": _iso(timestamp),
                       "ticker": order["ticker"], "side": side, "shares": quantity,
                       "open": row["open"], "execution_price": execution,
                       "gross": gross, "commission": fee,
                       "slippage_cost": quantity * abs(execution - reference), "cash_after": max(0, cash)})
        if _exit_policy is not None:
            trades[-1].update(trigger or {"reference_price": reference, "time_precision": "open"})
            if side == "sell" and not trigger:
                trades[-1]["exit_reason"] = "signal"
            _exit_policy.on_fill(trades[-1])
        if cash < -EPS or shares[order["ticker"]] < -EPS:
            raise AssertionError("Cash or inventory became negative")
        cash = max(0, cash)
        shares[order["ticker"]] = max(0, shares[order["ticker"]])

    for when, event in sorted(timeline.items()):
        # An ex-date purchaser is not entitled: actions occur before open fills.
        for ticker, row in sorted(event["opens"].items()):
            if when < start:
                continue
            ratio = row["split"]
            if ratio != 1:
                before = shares[ticker]
                shares[ticker] *= ratio
                if ticker in marks:
                    marks[ticker] = {**marks[ticker], "price": marks[ticker]["price"] / ratio}
                splits.append({"ticker": ticker, "at": _iso(when), "ratio": ratio,
                               "shares_before": before, "shares_after": shares[ticker]})
            if row["dividend"]:
                amount = shares[ticker] * row["dividend"]
                receivable += amount
                record = {"ticker": ticker, "ex_date": row["date"], "at": _iso(when),
                          "shares": shares[ticker], "per_share": row["dividend"],
                          "amount": amount, "status": "receivable", "payment_at": None}
                entitlements[(ticker, row["date"])] = record
                dividends.append(record)
        for key in event["payments"]:
            record = entitlements.get(key)
            if record and record["status"] == "receivable":
                cash += record["amount"]
                receivable -= record["amount"]
                record.update(status="paid", payment_at=_iso(when))
        active = [o for o in orders if o["status"] == "pending" and o["execute_at"] == _iso(when)]
        buys = []
        for order in sorted(active, key=lambda o: o["ticker"]):
            row = event["opens"].get(order["ticker"])
            if not row or when <= _dt(order["decision_at"]):
                raise AssertionError("Order has no strictly subsequent session open")
            desired = order["target_dollars"] / row["open"]
            difference = desired - shares[order["ticker"]]
            if order.get("planned_side") == "buy":
                difference = max(0.0, difference)
            elif order.get("planned_side") == "sell":
                difference = min(0.0, difference)
            if difference < -EPS:
                trade(order, -difference, "sell", row, when)
            elif difference > EPS:
                unit_cost = row["open"] * (1 + config.slippage_bps / 10000) * (1 + config.commission_bps / 10000)
                buys.append((order, difference, row, unit_cost))
            order.update(status="executed", actual_execution_at=_iso(when))
        cost = sum(quantity * unit for _, quantity, _, unit in buys)
        scale = min(1.0, cash / cost) if cost else 1.0
        for order, quantity, row, _ in buys:
            trade(order, quantity * scale, "buy", row, when)
            order["cash_fill_ratio"] = scale
        if _exit_policy is not None and when >= start:
            # At the open only the opening print is observable. Intraday
            # touches are booked at bar completion with session precision.
            for phase in ("opens", "closes"):
                for ticker, row in event[phase].items():
                    if shares[ticker] <= EPS:
                        continue
                    trigger = _exit_policy.evaluate(row, opening=phase == "opens")
                    if trigger is None:
                        continue
                    cycle_id = f"risk-{ticker}-{row['date']}-{trigger['exit_reason']}"
                    order = {"id": _hash([cycle_id, ticker])[:24], "cycle_id": cycle_id,
                             "ticker": ticker, "direction": "underweight", "target_dollars": 0.0,
                             "decision_at": trigger["armed_at"], "execute_at": _iso(when),
                             "actual_execution_at": _iso(when), "status": "executed", **trigger}
                    orders.append(order)
                    trade(order, shares[ticker], "sell", row, when, trigger=trigger)
        # Closing marks become available only here, never in the opening fills.
        for ticker, row in event["closes"].items():
            marks[ticker] = {"price": row["close"], "at": _iso(when)}
        if event["closes"] and when >= start:
            latest_valuation = _iso(when)
            daily.append({"date": when.astimezone(NY).date().isoformat(), "at": _iso(when),
                          "nav": nav(), "cash": cash, "dividend_receivable": receivable,
                          "positions_value": sum(shares[t] * marks[t]["price"] for t in shares if shares[t] > EPS)})
        for cycle in sorted(event["decisions"], key=lambda item: item["cycle_id"]):
            if _exit_policy is not None:
                # Only take a buy when flat or an exit when long. A standing
                # order may have closed a position after any previous signal.
                candidate, = cycle["candidates"]
                if (shares[candidate["proxy"]] > EPS) == (candidate["direction"] == "overweight"):
                    continue
            known_nav = nav()
            grouped = defaultdict(set)
            structured = any("action" in item for item in cycle["candidates"])
            candidates = []
            for candidate in cycle["candidates"]:
                ticker = candidate["proxy"]
                if ticker not in universe or ticker not in data:
                    raise ValueError("Recommendation outside fixed priced universe")
                if "action" in candidate:
                    candidates.append(candidate)
                else:
                    direction = candidate["direction"]
                    if direction not in {"overweight", "underweight", "observe"}:
                        raise ValueError("Invalid recommendation direction")
                    grouped[ticker].add(direction)
                    if structured:
                        action = {"overweight": "enter", "underweight": "exit", "observe": "hold"}[direction]
                        candidates.append({"proxy": ticker, "action": action})
            actions = []
            sizing = None
            if structured:
                from .position_decision import plan_positions
                weights = {t: q * marks[t]["price"] / known_nav for t, q in shares.items() if q > EPS}
                limits = {"allocation_budget": config.target_weight, "max_position": 1.0,
                          **cycle.get("position_limits", {})}
                sizing = plan_positions(candidates, weights, as_of=cycle["as_of"], **limits)
                for item in sizing["positions"]:
                    direction = {"buy": "overweight", "sell": "underweight", "hold": "observe"}[item["side"]]
                    actions.append({**item, "direction": direction})
            else:
                for ticker, directions in sorted(grouped.items()):
                    direction = next(iter(directions)) if len(directions) == 1 else "observe"
                    actions.append({"ticker": ticker, "direction": direction, "conflict": len(directions) > 1})
            targeted = {item["proxy"] for item in candidates}
            for item in actions:
                ticker, direction = item["ticker"], item["direction"]
                if structured and ticker not in targeted and direction == "observe":
                    continue
                for order in orders:
                    if order["ticker"] == ticker and order["status"] == "pending":
                        order.update(status="superseded", superseded_at=_iso(when))
                if direction == "observe":
                    continue
                weight = item.get("target_weight", config.target_weight if direction == "overweight" else 0.0)
                next_row = next((row for row in data[ticker] if row["open_at"] > when), None)
                execute_at = _iso(next_row["open_at"]) if next_row else None
                order = {"id": _hash([cycle["cycle_id"], ticker])[:24], "cycle_id": cycle["cycle_id"],
                         "ticker": ticker, "direction": direction, "decision_at": _iso(when),
                         "decision_nav": known_nav, "target_dollars": known_nav * weight,
                         "execute_at": execute_at, "status": "pending"}
                if structured:
                    order.update(action=item["action"], planned_side=item["side"], target_weight=weight)
                orders.append(order)
            decisions.append({"cycle_id": cycle["cycle_id"], "as_of": _iso(when),
                              "known_nav": known_nav, "cash": cash, "actions": actions,
                              "valuation_sources": {t: dict(marks[t]) for t in shares if shares[t] > EPS}})
            if sizing:
                decisions[-1]["position_policy"] = {key: value for key, value in sizing.items() if key != "positions"}
    peak, drawdown = config.initial_cash, 0.0
    for row in daily:
        peak = max(peak, row["nav"])
        drawdown = max(drawdown, 1 - row["nav"] / peak)
    equity = nav()
    holdings = {t: {"shares": q, "last_price": marks[t]["price"],
                    "price_at": marks[t]["at"], "market_value": q * marks[t]["price"]}
                for t, q in sorted(shares.items()) if q > EPS}
    result = {"config": asdict(config), "as_of": _iso(stop), "cash": cash, "nav": equity,
              "dividend_receivable": receivable, "holdings": holdings, "valuation_at": latest_valuation,
              "metrics": {"initial_cash": config.initial_cash, "final_nav": equity,
                          "net_profit": equity - config.initial_cash,
                          "return_pct": (equity / config.initial_cash - 1) * 100,
                          "max_drawdown_pct": drawdown * 100, "trade_count": len(trades),
                          "buy_count": sum(t["side"] == "buy" for t in trades),
                          "sell_count": sum(t["side"] == "sell" for t in trades),
                          "commission": fees, "slippage_cost": slippage,
                          "traded_notional": traded, "turnover_multiple": traded / config.initial_cash,
                          "dividends_entitled": sum(d["amount"] for d in dividends)},
              "daily_nav": daily, "trades": trades, "orders": orders,
              "decision_receipts": decisions, "dividends": dividends, "split_events": splits,
              "pending_orders": [o for o in orders if o["status"] == "pending"],
              "protocol": {"price_basis": "as_traded", "fill": "strictly_next_available_session_open",
                           "sizing": "decision_time_NAV", "fractional_shares": True,
                           "long_only": True, "borrowed_cash": False, "cash_interest": 0,
                           "dividends": "ex_date_entitlement; spendable_only_at_verified_payment_date",
                           "observe": "hold_inventory_and_cancel_prior_unfilled_order",
                           "year_end": "mark_to_market; no_forced_liquidation",
                           "target_weight_is_not_continuous_cap": True}}
    json.dumps(result, allow_nan=False)
    return result


def buy_and_hold_benchmark(prices, ticker="SPY", *, config=None, as_of=None):
    config = config or BacktestConfig()
    if isinstance(config, dict):
        config = BacktestConfig(**config)
    cycle = {"cycle_id": "benchmark-buy-and-hold-" + ticker,
             "as_of": config.start_date + "T00:00:00-05:00", "status": "completed",
             "candidates": [{"proxy": ticker, "direction": "overweight"}]}
    return simulate_portfolio(prices, [cycle], config=replace(config, target_weight=1.0),
                              as_of=as_of, _universe=(ticker,))


def compare_runs(baseline, candidate, benchmark=None):
    """Descriptive paired comparison; does not claim causal or statistical gains."""
    result = {"baseline": baseline["metrics"], "candidate": candidate["metrics"],
              "candidate_minus_baseline": {name: candidate["metrics"][name] - baseline["metrics"][name]
                                           for name in ("final_nav", "net_profit", "return_pct", "max_drawdown_pct", "trade_count")},
              "interpretation": "descriptive_single_year; no_statistical_or_out_of_sample_claim"}
    if benchmark is not None:
        result["benchmark"] = benchmark["metrics"]
    return result
