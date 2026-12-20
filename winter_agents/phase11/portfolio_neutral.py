"""Bounded long-only construction and a separate non-executable factor study."""
from __future__ import annotations

from collections import Counter, defaultdict
import math

from .portfolio_risk import (BETA_LIMIT, BETA_TOL, EPS, SECTOR_TOL, benchmark, finite,
                             risk_ok, sector_id)


def adjusted(score, stock):
    return float(score) / (stock["vol"]*max(1.,abs(stock["beta"])))


def additions(held, choices, slots, sectors, reference):
    """Reserve space for required sectors, staying in original order within sectors."""
    groups = defaultdict(list)
    for rank,s in enumerate(choices):
        groups[sector_id(sectors,s)].append((rank,s))
    counts = Counter(sector_id(sectors,s) for s in held)
    allocation = reference["sectors"]
    selected = []
    while groups and len(selected) < slots:
        def priority(g):
            mandatory = allocation[g] > SECTOR_TOL and counts[g] == 0
            return (not mandatory, -allocation[g]/(counts[g]+1), groups[g][0][0])
        group = min(groups,key=priority)
        _,s = groups[group].pop(0)
        selected.append(s)
        counts[group] += 1
        if not groups[group]:
            del groups[group]
    return selected


def project(caps, gross_cap, stocks, sectors, reference):
    """Find a feasible exposure for a fixed, bounded shortlist.

    For any fixed gross allocation, capacities, sector floors and sector ceilings
    are linear in sleeve weights. Fill sector floors first and then use remaining
    global capacity in beta order to find the lowest and highest possible betas.
    Convex combinations stay inside all sector and security bounds. A smaller
    gross only relaxes each security's relative ceiling.
    """
    if not caps or not reference["verified"] or gross_cap <= EPS:
        return {}
    by_name = {s:sector_id(sectors,s) for s in caps}
    beta = {s:stocks[s]["beta"] for s in caps}
    bounds = reference["sectors"]
    low = {g:max(0.,v-SECTOR_TOL) for g,v in bounds.items()}
    high = {g:min(1.,v+SECTOR_TOL) for g,v in bounds.items()}
    if any(low[g] > EPS and g not in by_name.values() for g in low):
        return {}
    ascending = sorted(caps,key=beta.get)
    target = reference["beta"]

    def solve(gross):
        limit = {s:w/gross for s,w in caps.items()}

        def fill(order):
            totals = dict.fromkeys(bounds,0.)
            x = dict.fromkeys(caps,0.)
            for s in order:
                g = by_name[s]
                x[s] = min(max(0.,low[g]-totals[g]),limit[s])
                totals[g] += x[s]
            if any(totals[g] < low[g]-1e-13 for g in low):
                return None
            rest = 1.-math.fsum(x.values())
            for s in order:
                g = by_name[s]
                change = max(0.,min(rest,limit[s]-x[s],high[g]-totals[g]))
                totals[g] += change
                x[s] += change
                rest -= change
            if rest > 1.e-13:
                return None
            return x, math.fsum(x[s]*b for s,b in beta.items())

        seed = fill(caps)
        if seed is None:
            return None
        w, b = seed
        if abs(b-target) <= BETA_TOL:
            return w
        endpoint = fill(ascending if b > target else ascending[::-1])
        if endpoint is None:
            return None
        y, end = endpoint
        if (b > target and end > target + BETA_TOL+1e-13
                or b < target and end < target - BETA_TOL-1e-13):
            return None
        mix = min(1.,max(0.,(target-b)/(end-b))) if end != b else 1.
        return {s:(1.-mix)*w[s]+mix*y[s] for s in w}

    gross = min(gross_cap,math.fsum(caps.values()))
    if gross <= EPS:
        return {}
    allocation = solve(gross)
    if allocation is None:
        lo, hi = 0.,gross
        for _ in range(23):
            mid = .5*(lo+hi)
            candidate = solve(mid)
            if candidate is None:
                hi = mid
            else:
                allocation,lo = candidate,mid
        if allocation is None or lo <= EPS:
            return {}
        gross = lo
    sensitivity = math.fsum(w*abs(beta[s]) for s,w in allocation.items())
    if sensitivity > 0:
        gross = min(gross,BETA_LIMIT/sensitivity)
    return {s:w*gross for s,w in allocation.items() if w*gross > 1.e-14}


def neutral_factor(state, scores, sectors):
    """Residualize a cross-section against sector indicators and market beta.

    This diagnostic has no target or instruction field. It assumes neither
    borrow availability nor executable short positions, financing, or fills.
    """
    stocks = state["stocks"]
    ref = benchmark(state,sectors)
    full = (benchmark({"stocks":state["full_stocks"]},sectors)
            if ref["scope"] == "verified_subset" else ref)
    names = sorted(s for s in scores if s in stocks)
    result = dict(day=state["day"],scope=ref["scope"],benchmark=ref,full_benchmark=full,
                  candidates=len(names),outside_scope=len(scores)-len(names),weights=None,
                  verified=False,research_only=True,execution_authorized=False,
                  gross=None,net=None,beta=None,sector_net=None,sector_gap=None)
    if not ref["verified"]:
        return dict(result,reason="unverified_benchmark")
    if len(names) < 3 or any(not finite(scores[s]) or not risk_ok(stocks[s]) for s in names):
        return dict(result,reason="invalid_factor_sample")
    groups = defaultdict(list)
    for s in names:
        groups[sector_id(sectors,s)].append(s)
    raw = {s:adjusted(scores[s],stocks[s]) for s in names}
    scale = max(abs(v) for v in raw.values())
    if not math.isfinite(scale) or scale <= 0:
        return dict(result,reason="no_factor_signal")
    x,b = {},{}
    for group in groups.values():
        center = math.fsum(raw[s]/scale for s in group)/len(group)
        mean_beta = math.fsum(stocks[s]["beta"] for s in group)/len(group)
        for s in group:
            x[s] = raw[s]/scale-center
            b[s] = stocks[s]["beta"]-mean_beta
    norm = math.fsum(v*v for v in b.values())
    slope = math.fsum(b[s]*x[s] for s in names)/norm if norm > EPS**2 else 0.
    residual = {s:x[s]-slope*b[s] for s in names}
    gross = math.fsum(map(abs,residual.values()))
    if not math.isfinite(gross) or gross <= EPS*len(names):
        return dict(result,reason="no_residual_direction")
    w = {s:v/gross for s,v in residual.items()}
    net = math.fsum(w.values())
    beta = math.fsum(w[s]*stocks[s]["beta"] for s in names)
    sector = {g:math.fsum(w[s] for s in group) for g,group in groups.items()}
    gap = max(map(abs,sector.values()))
    gross = math.fsum(map(abs,w.values()))
    if not all(abs(v) <= EPS for v in (gross-1.,net,beta,gap)):
        return dict(result,reason="residual_exposure")
    return dict(result,weights=w,verified=True,reason="diagnostic_only",gross=gross,net=net,
                beta=beta,sector_net=sector,sector_gap=gap)
