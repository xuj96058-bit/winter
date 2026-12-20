"""Causal account comparisons and isolated entitlement probes. All runs are descriptive development studies."""
from __future__ import annotations

from collections import Counter
import math
from statistics import median

import numpy as np
import pandas as pd

from ..alpha_lab import protocol
from . import clearing, portfolio, portfolio_regimes, predict

ARMS = tuple([k+"/fixed" for k in predict.TITLES] +
             ["X/"+s for s in ("buffer", "risk", "regime", "adjusted", "neutral", "subset")])
CASES = {"strict": ("strict", "base"), "conditional": ("conditional", "base"),
         "double": ("conditional", "double"), "thin": ("conditional", "thin")}
EXTRA_PAIRS = tuple((s+"/fixed", "D/fixed") for s in "UVR") + (
    ("X/regime", "A/fixed"), ("X/regime", "D/fixed"), ("X/regime", "X/fixed"))
FOCUS = "X/regime"


def _average(items):
    return math.fsum(items)/len(items) if items else None


def sectors_by_day(facts, days):
    ok = facts.day.isin(pd.DatetimeIndex(days)) & facts.sector.notna()
    table = {d: {} for d in days}
    for d, f in facts.loc[ok].groupby("day", sort=False):
        if f.symbol.duplicated().any() or not f.sector.isin(list("ABCDEFGHIJ")).all():
            raise ValueError("行業代碼不可重複或使用未登記的分類。")
        table[d.date().isoformat()] = dict(zip(f.symbol, f.sector))
    return table


def _settled(day, account, state, sectors, choice):
    # The immutable actual account can differ from the previous target after fills, price movement or corporate events.
    result = portfolio.audit(state, account["weights"], sectors)
    return dict(day=day, valid=account["valid"], regime=state["regime"],
                invested=bool(account["weights"]), gross=result["gross"], largest=result["largest"],
                beta=result["beta"], beta_gap=result["beta_gap"], sector_gap=result["sector_gap"],
                full_beta_gap=result["full_beta_gap"], full_sector_gap=result["full_sector_gap"],
                risk_limits=result["risk_limits"], risk_verified=result["risk_verified"],
                neutral=result["neutral"], full_neutral=result["full_neutral"],
                benchmark_ok=result["benchmark"]["verified"], reasons=result["reasons"],
                intended=choice)


def _summary(book, decisions):
    notes = dict(book["summary"])
    seen = [r for r in decisions if r["valid"]]
    held = [r for r in seen if r["invested"]]
    plans = [r["intended"] for r in seen if r["intended"]]
    positive = [r for r in plans if r.get("proposed_gross", 0.) > 0]
    rejected = Counter()
    for p in plans:
        rejected.update(p.get("rejections", {}))
    sessions = set(r["day"] for r in seen)
    filled = [r for r in book["orders"] if r["filled"] and r["day"] in sessions]
    realized = [r for r in book["closed"] if r["exit_day"] in sessions]
    forced = [r for r in filled if r["filled"] < 0 and r["reason"] in portfolio_regimes.FORCED]
    units = sum(r["paid"] for r in realized)
    n = len(seen)
    events = [r for r in book["events"] if r["status"] not in ("no_entitlement", "included_in_adjusted_price")]
    valid_days = [r for r in book["daily"] if r["valid"]]
    if len(valid_days) != n or len(decisions) != notes["days"]:
        raise ValueError("帳戶與決策日數不一致。")
    confirmed = {r["day"] for r in valid_days}
    last = valid_days[-1] if valid_days else {}
    cap = notes["capital"]
    coverage = [r["notional"] for r in filled]
    daily_fees = [r["cost"] for r in valid_days]
    days = [r["day"] for r in valid_days]
    prior = [cap, *(r["nav"] for r in valid_days[:-1])]
    ratios = [r["turnover"]/v for r, v in zip(valid_days, prior)]
    strengths = Counter(r["regime"] for r in held)
    net_days = [r["net"] for r in valid_days]
    years = {}
    for year in sorted({d[:4] for d in days}):
        sample = [x for t, x in zip(days, net_days) if t[:4] == year]
        years[year] = dict(days=len(sample), net=math.prod(1.+x for x in sample)-1.)
    notes.update(
        verified_days=n, verified_until=last.get("day"), invested_days=len(held), invested_by_regime=dict(strengths),
        verified_prefix_return=last["nav"]/cap-1 if n else None,
        verified_prefix_drawdown=max((x["drawdown"] for x in valid_days), default=None),
        valued_years=years, mean_gross=_average([r["gross"] for r in seen]),
        maximum_holding=max((r["largest"] for r in held), default=None),
        median_holding_days=median([r["holding_days"] for r in realized]) if realized else None,
        paid_weighted_days=sum(r["holding_days"]*r["paid"] for r in realized)/units if units else None,
        turnover_per_year=252*sum(ratios)/n if n else None,
        verified_cost=math.fsum(daily_fees)/cap, verified_traded=math.fsum(coverage)/cap,
        executed_cost_bps=(math.fsum(daily_fees)/math.fsum(coverage)*1e4 if math.fsum(coverage) else None),
        forced_cost=math.fsum(v["cost"] for v in forced)/cap,
        forced_turnover=math.fsum(v["notional"] for v in forced)/cap, forced_orders=len(forced),
        risk_verified_days=sum(r["risk_verified"] for r in held), risk_compliant_days=sum(r["risk_limits"] for r in held),
        benchmark_days=sum(r["benchmark_ok"] for r in seen), neutral_days=sum(r["neutral"] for r in held),
        full_neutral_days=sum(r["full_neutral"] for r in held), planned_active=len(positive),
        neutral_plans=sum(r["neutral"] for r in positive), target_risk_passes=sum(r["risk_limits"] for r in positive),
        beta_gap_abs_mean=_average([abs(r["beta_gap"]) for r in held if r["beta_gap"] is not None]),
        sector_gap_mean=_average([r["sector_gap"] for r in held if r["sector_gap"] is not None]),
        reasons=dict(Counter(p["reason"] for p in plans)), brakes=dict(Counter(p["brake"] for p in plans)),
        rejected_candidates=dict(rejected), event_status=dict(Counter(x["status"] for x in events)),
        event_ids=sorted({x["id"] for x in events if "id" in x}), days_reconciled=len(confirmed),
        decision_sha256=protocol.digest(decisions), no_exposure=not bool(held),
        performance_usable=bool(notes["matched"] and held))
    # A silent cash book is a feasibility result. It is never a 0% performance observation.
    if not notes["performance_usable"]:
        notes.update(net=None, gross=None, drawdown=None)
    return notes


def run(arm, scenario, data, tick=lambda: None):
    method, mode = arm.split("/")
    days, states, sectors, scores, prices, events = data
    account = clearing.Account(scenario=scenario)
    decisions = []
    last = None
    for i, day in enumerate(days):
        if i % 40 == 0:
            tick()
        view = account.advance(day, prices[day], events.get(day, ()))
        groups = sectors[day]
        state = states[day]
        if mode == "subset":
            state = portfolio.verified_state(state, groups)
        chosen = None
        if i < len(days)-2 and view["nav"] > 0:
            if i:
                view["brake"] = last
            forecast = scores[method][day]
            action = portfolio.decide("neutral" if mode == "subset" else mode, state, forecast, groups, view, i)
            last = action["brake"]
            target = action["targets"]
            if target is not None:
                # A security received in a merger cannot be added just because we own it.
                for s, w in target.items():
                    if w > view["weights"].get(s, 0.) + 1e-10 and (s not in forecast or forecast[s] <= 0):
                        raise ArithmeticError("未獲當日正分的證券不得增持。")
                account.submit(day, target, action["reason"])
            audit = action["audit"]
            chosen = dict(reason=action["reason"], brake=action["brake_reason"], cap=action["gross_cap"],
                          proposed_gross=audit["gross"], risk_limits=audit["risk_limits"],
                          neutral=audit["neutral"], full_neutral=audit["full_neutral"],
                          actions=action["actions"], rejections=action["rejections"],
                          rebalance=action["rebalance"], refill=action["refill"], swaps=action["swaps"])
        elif i == len(days)-2:
            account.submit(day, {}, "final_exit")
        decisions.append(_settled(day, view, state, groups, chosen))
    report = account.report()
    notes = _summary(report, decisions)
    report["decisions"] = decisions
    return report, notes


def contrasts(states, days, accounts, tick):
    comparisons = portfolio_regimes.compare(states, days, accounts, tick=tick)
    used = {name for pair in EXTRA_PAIRS for name in pair}
    verified = {k: portfolio_regimes._prefix(accounts[k], days, tick) for k in used}
    for left, right in EXTRA_PAIRS:
        comparisons["pairs"][left+"-"+right] = portfolio_regimes._pair(states, days, left, right, verified)
    comparisons["comparisons"] = len(comparisons["pairs"])
    return comparisons


def neutral_checks(days, states, sectors, scores):
    """A unit-gross synthetic spread tests zero beta and zero sector exposure. No short orders or P&L."""
    summary, details = {}, {}
    for label in ("full", "subset"):
        records = []
        for day in days[:-2:10]:
            state = states[day]
            groups = sectors[day]
            if label == "subset":
                state = portfolio.verified_state(state, groups)
            item = portfolio.neutral_factor(state, scores["X"][day], groups)
            if item["execution_authorized"] or item["verified"] != bool(item["weights"]):
                raise ArithmeticError("中性暴露核對不一致。")
            records.append(item)
        ok = [r for r in records if r["verified"]]
        summary[label] = dict(scheduled=len(records), verified=len(ok),
                              max_abs_beta=max((abs(r["beta"]) for r in ok), default=None),
                              max_abs_net=max((abs(r["net"]) for r in ok), default=None),
                              max_sector_gap=max((abs(r["sector_gap"]) for r in ok), default=None),
                              reasons=dict(Counter(r["reason"] for r in records)),
                              research_only=True, execution_authorized=False)
        details[label] = records
    return summary, details


def event_probes(prices, windows, days, tick=lambda: None):
    """Hindsight fixtures, never included in allocation or returns. Use actual preceding auction and terms."""
    index = {day: i for i, day in enumerate(days)}
    records = []
    for scenario in ("strict", "conditional"):
        calendar = windows[scenario]
        for day, actions in calendar.items():
            for action in actions:
                tick()
                if action["kind"] not in {"exchange", "cash", "delist", "liquidation"}:
                    continue
                j = index[day]
                # Bought on the identified last trading day, or one session before accounting.
                start = index.get(action.get("last_trade"), j-1)
                if not 1 <= start < j:
                    raise ArithmeticError("測試持倉缺少入場前一日。")
                symbol = action["symbol"]
                account = clearing.Account()
                account.advance(days[start-1], prices[days[start-1]])
                account.submit(days[start-1], {symbol: .1}, "fixture")
                for t in days[start:min(j+35, len(days))]:
                    view = account.advance(t, prices[t], [x for x in calendar.get(t, []) if x["symbol"] == symbol])
                    if t >= day and view["weights"]:
                        account.submit(t, {}, "fixture_exit")
                    if t >= day and not view["weights"] and not view["receivable"]:
                        break
                doc = account.report()
                result = next(x for x in doc["events"] if x.get("id") == action["id"])
                bought = bool(doc["orders"] and doc["orders"][0]["filled"])
                records.append(dict(id=action["id"], symbol=symbol, day=day, case=scenario,
                                    purchase_date=days[start], purchased=bought, kind=action["kind"],
                                    status=result["status"], successor=result.get("successor"),
                                    ratio=result.get("ratio"), cash_per_share=result.get("cash"),
                                    cash_date=result.get("available_on"), tradable=result.get("tradable_on"),
                                    first_gap=doc["summary"]["first_gap"], issues=doc["summary"]["issues"],
                                    verified=bool(bought and doc["summary"]["matched"] and
                                                  result["status"] in ("converted", "retired")),
                                    max_audit_error=doc["summary"]["max_audit_error"], hindsight=True,
                                    included_in_performance=False))
    return records
