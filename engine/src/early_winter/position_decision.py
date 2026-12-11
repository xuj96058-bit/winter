"""Turn admitted Winter research actions into a long-only position proposal."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timezone
import math

from .hedge_analyst import UPSTREAM_VERSION, RiskLimits, Signal, apply_limits, blend_signals


_INCREASE = {"enter_probe", "enter", "add"}
_ACTIONS = _INCREASE | {"hold", "wait", "avoid", "trim", "exit"}
_EPS = 1e-10


def _fraction(value, name, *, positive=False):
    if (type(value) not in (int, float) or not math.isfinite(value)
            or not 0 <= value <= 1 or (positive and value == 0)):
        raise ValueError(f"{name} must be a finite portfolio weight within {'(0, 1]' if positive else '[0, 1]'}")
    return float(value)


def _timestamp(value):
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("A decision timestamp with timezone is required")
    return result


def _sizing_signals(rows, ticker, action, cutoff, horizon_days):
    """Keep every opinion in the receipt, but give each analyst a single current vote."""
    observed = []
    by_analyst = defaultdict(list)
    for index, row in enumerate(rows):
        names = set()
        for raw in row.get("analyst_signals", []):
            signal = Signal.model_validate(raw)
            if len(signal.date) == 10:
                available = datetime.combine(date.fromisoformat(signal.date), time.max, timezone.utc)
            else:
                available = _timestamp(signal.date)
            if (available > cutoff or signal.ticker != ticker
                    or not signal.model_name.strip() or signal.model_name in names):
                raise ValueError("Signal must be unique per analyst and available for this instrument at decision time")
            names.add(signal.model_name)
            record = signal.model_dump(mode="json")
            if len(rows) > 1:
                record["proposal_index"] = index
            observed.append(record)
            if action not in _INCREASE:
                record["usage"] = "research_only_action"
            elif row.get("use_analyst_sizing") is not True:
                record["usage"] = "research_only_by_choice"
            elif horizon_days is None or signal.horizon_days != horizon_days:
                record["usage"] = "research_only_horizon_mismatch"
            else:
                by_analyst[signal.model_name].append((available, signal, record))

    eligible = []
    for opinions in by_analyst.values():
        latest = max(when for when, _, _ in opinions)
        current = []
        for when, signal, record in opinions:
            if when < latest:
                record["usage"] = "superseded"
            else:
                current.append((signal, record))
        stances = {(signal.value, signal.metadata.get("abstained") is True) for signal, _ in current}
        if len(stances) > 1:
            for _, record in current:
                record["usage"] = "conflicting_analyst_signals"
            continue
        signal, first = current[0]
        eligible.append(signal)
        first["usage"] = "sizing"
        for _, record in current[1:]:
            record["usage"] = "duplicate_vote"
    return eligible, observed, bool(by_analyst)


def plan_positions(candidates, current_weights, *, as_of, allocation_budget, max_position, max_gross=1.0,
                   horizon_days=None):
    """Return an auditable proposal. Inputs are weights of total equity.

    Positive actions share one deployment budget. A probe uses half its share,
    add is an increment, trim halves current holdings, and exit liquidates.
    Supplied analyst signals replace the central action's sizing vote, so an
    opinion already incorporated in the action cannot be counted twice.
    """
    cutoff = _timestamp(as_of)
    budget = _fraction(allocation_budget, "allocation_budget", positive=True)
    if horizon_days is not None and (type(horizon_days) is not int or horizon_days < 1):
        raise ValueError("The strategy horizon must be a positive number of trading days")
    limits = RiskLimits(max_position_pct=_fraction(max_position, "max_position", positive=True),
                        max_gross_exposure=_fraction(max_gross, "max_gross", positive=True))
    held = {ticker: _fraction(weight, "current_weight") for ticker, weight in current_weights.items()}
    if sum(held.values()) > 1 + _EPS:
        raise ValueError("Current long-only weights exceed total equity")
    by_ticker = defaultdict(list)
    for candidate in candidates:
        ticker = candidate["proxy"]
        if not isinstance(ticker, str) or not ticker.strip() or candidate["action"] not in _ACTIONS:
            raise ValueError("Invalid research instrument or action")
        if candidate not in by_ticker[ticker]:
            by_ticker[ticker].append(candidate)
    proposals, signals, model_weights = {}, [], {}
    for ticker in sorted(set(by_ticker) | set(held)):
        rows = by_ticker[ticker]
        current = held.get(ticker, 0.0)
        actions = {row["action"] for row in rows}
        conflicts = len(actions) > 1
        action = rows[0]["action"] if rows and not conflicts else "hold"
        reasons = dict.fromkeys(row["action_reason"] for row in rows if row.get("action_reason"))
        evidence_ids = list(dict.fromkeys(eid for row in rows for eid in row.get("evidence_ids", [])))
        eligible, observed, has_sizing_opinion = _sizing_signals(rows, ticker, action, cutoff, horizon_days)
        receipt = {"ticker": ticker, "action": action, "current_weight": current,
                   "action_reason": "\n".join(reasons), "conflict": conflicts, "evidence_ids": evidence_ids,
                   "signals": [], "research_signals": observed, "reason": "conflicting_research" if conflicts else action}
        if len(rows) > 1:
            receipt["research_proposals"] = [{key: row[key] for key in
                ("case_id", "topic_key", "rank", "action", "action_reason", "evidence_ids") if key in row} for row in rows]
        proposals[ticker] = receipt
        if action not in _INCREASE:
            continue
        if not has_sizing_opinion:
            eligible = [Signal(model_name="winter_action", ticker=ticker, date=cutoff.isoformat(),
                               value=1.0, reasoning=receipt["action_reason"] or None)]
        elif not eligible:
            receipt["reason"] = "conflicting_analyst_signals"
        for signal in eligible:
            signals.append(signal)
            model_weights[signal.model_name] = 1.0
            receipt["signals"].append(signal.model_dump(mode="json"))
    blend = blend_signals(signals, model_weights, budget, mode="long_only",
                          investment_approaches={name: "long_only" for name in model_weights})
    raw_targets = {}
    for ticker, item in proposals.items():
        action, current = item["action"], item["current_weight"]
        share = blend.weights.get(ticker, 0.0)
        if action in _INCREASE:
            if share == 0 and item["reason"] == action:
                item["reason"] = "no_eligible_positive_signal"
            if action == "add":
                requested = current + share
            else:
                requested = max(current, share * (0.5 if action == "enter_probe" else 1.0))
        elif action == "trim":
            requested = current * 0.5
        elif action == "exit":
            requested = 0.0
        else:
            requested = current
        raw_targets[ticker] = requested
        item.update(blended_conviction=blend.convictions.get(ticker), allocated_weight=share, raw_weight=requested)
    risk = apply_limits(raw_targets, limits)
    clamps = [clamp.model_dump(mode="json") for clamp in risk.clamps]
    for ticker, item in proposals.items():
        final = risk.weights[ticker]
        delta = final - item["current_weight"]
        item.update(target_weight=final, delta_weight=delta,
                    side="buy" if delta > _EPS else "sell" if delta < -_EPS else "hold",
                    limits=[event for event in clamps if event.get("ticker") in (None, ticker)])
    return {"policy": "winter_actions_aihf_v1", "upstream_version": UPSTREAM_VERSION, "as_of": cutoff.isoformat(),
            "allocation_budget": budget, "max_position": max_position, "max_gross": max_gross, "horizon_days": horizon_days,
            "positions": list(proposals.values()), "cash_weight": max(0.0, 1 - sum(risk.weights.values())),
            "clamps": clamps}
