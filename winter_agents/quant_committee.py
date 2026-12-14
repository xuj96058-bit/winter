"""Reproducible paper replications. Statistical decisions cannot be relaxed by a model."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import json
import numpy as np
import pandas as pd

from . import quant_replay as replay, quant_statistics as stats, quant_papers as papers

RULES = {"rotation": dict(title="行業輪動 · 20 日動量", source="", authors="Winter",
                         description="每週按過去 20 日總回報排名，等權持有首三隻行業 ETF。",
                         limitations="固定 11 隻 ETF，未涵蓋更早期的行業分類及成分變化。", windows=[15, 20, 25]),
         **papers.PAPERS}
DEV_END = "2024-12-31"
START = "2020-03-02"
STOP = "2026-11-13"
VER = "winter-quant-v1"
POLICY = dict(version=VER, development=[START, DEV_END], embargo_sessions=5, archive_end=STOP,
              commission_bps=5, slippage_bps=5, short_fee_bps_per_year=100, gross_target_cap=1,
              terminal_liquidation=True, risk_free_rate=0., minimum_rebalances=20,
              minimum_neighbor_sharpe_fraction=.5, maximum_drawdown_pct=25, trial_count=len(RULES)*3,
              minimum_dsr_probability=.95, maximum_adjusted_p=.05, pbo_strict_upper=.5,
              family="fixed models x predeclared windows only; no external searches included")


def encode(doc):
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(doc):
    return sha256(encode(doc)).hexdigest()


def protocol():
    code = {}
    for module in (replay, stats, papers, Path(__file__)):
        path = module if isinstance(module, Path) else Path(module.__file__)
        code[path.name] = sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    return dict(POLICY, code=code, sources=[replay.archive.MANIFEST_SHA256, replay.REFERENCE["manifest.json"]])


def _markets(*, sealed=False):
    market = replay.load("rotation")
    vix = replay.load("vrp")
    dates = market.close.loc[:STOP if sealed else DEV_END].index
    if dates[-1].strftime("%Y-%m-%d") != (STOP if sealed else DEV_END):
        raise ValueError("Archive period changed")
    if not vix.close.loc[dates[0]:dates[-1]].index.equals(dates):
        raise ValueError("SPY and sector calendars do not agree")
    primary = market.slice(len(dates))
    proxy = replay.Market(*(f.loc[dates] for f in (vix.open, vix.close, vix.dividend)), vix.source)
    return {k: proxy if k == "vrp" else primary for k in RULES}


def _prefix(kind, prices, target):
    # Reconstruct truncated histories without allowing future prices to reach the calculator.
    checkpoints = [len(prices)//2, len(prices)*3//4, len(prices)-17]
    for cut in checkpoints:
        earlier = replay.targets(kind, prices.iloc[:cut])
        if not np.allclose(target.iloc[:cut], earlier, atol=1e-10, rtol=1e-10):
            raise ValueError("Non-causal target detected")
    return [str(prices.index[i-1].date()) for i in checkpoints]


def _stress(kind, market, start, target, series, main, neighbors):
    delayed, late = replay.replay(market, target, start, kind=kind, delay=2, verify=True)
    _, doubled = replay.replay(market, target, start, kind=kind, cost=20, borrow=200, verify=True)
    _, expensive = replay.replay(market, target, start, kind=kind, borrow=500, verify=True)
    no_winners = series.copy()
    no_winners.loc[series.nlargest(5).index] = 0.
    passive = pd.DataFrame(1., index=target.index, columns=target.columns)
    if "^VIX" in passive:
        passive["^VIX"] = 0.
    passive = passive.div(passive.sum(axis=1), axis=0)
    bench, reference = replay.replay(market, passive, start, kind="equal", verify=True)
    market_beta = float(series.cov(bench) / bench.var()) if bench.var() > 1e-15 else None
    excess = float((series-bench).mean()*252*100)
    years = {str(y): replay.metrics(r) for y,r in series.groupby(series.index.year)}
    no_best = replay.metrics(no_winners)
    flags = {
        "negative_net": main["return_pct"] <= 0,
        "rare_rebalances": main["rebalance_days"] < POLICY["minimum_rebalances"],
        "cost_fragile": doubled["return_pct"] <= 0,
        "execution_delay": late["return_pct"] <= 0,
        "borrow_fragile": expensive["return_pct"] <= 0,
        "top_five_dependency": no_best["return_pct"] <= 0,
        "unstable_neighbors": (main["sharpe"] or 0) <= 0 or any(
            (n["sharpe"] or 0) < .5*(main["sharpe"] or 0) for n in neighbors),
        "drawdown": main["max_drawdown_pct"] >= POLICY["maximum_drawdown_pct"],
        "year_concentration": sum(y["return_pct"] > 0 for y in years.values()) <= len(years)/2,
    }
    return dict(double=doubled, delay=late, high_borrow=expensive, without_top_five=no_best,
                neighboring_windows=neighbors, years=years, equal_daily=reference, beta=market_beta,
                annual_mean_excess_pp=excess, flags=[k for k,v in flags.items() if v])


def _research(kind, market):
    prices = market.signals()
    start = prices.index.get_loc(START)
    variants, checks = {}, {}
    for v, label in ((0, "main"), (-1, "short"), (1, "long")):
        w = replay.targets(kind, prices, v)
        returns, record = replay.replay(market, w, start, kind=kind, verify=True)
        variants[kind+"_"+label] = returns
        checks[label] = record
        if not v:
            prefix = _prefix(kind, prices, w)
            main_weights = w
    attack = _stress(kind, market, start, main_weights, variants[kind+"_main"], checks["main"],
                     [checks["short"], checks["long"]])
    return variants, dict(kind=kind, rule=RULES[kind], data_sha256=market.source,
                          symbols=list(prices.columns), base=checks["main"], stress=attack,
                          prefix_checks=prefix, first_session=START, last_session=DEV_END)


def decide(item, assessment):
    failures = [*item["stress"]["flags"], *assessment["failure_flags"], *assessment["reason_codes"]]
    walk = assessment.get("walk_forward")
    if walk and (walk["selected_diagnostic"]["return_pct"] <= 0 or
                 sum(r["selected_test"]["return_pct"] > 0 for r in walk["folds"]) <= len(walk["folds"])/2):
        failures.append("weak_fixed_rule")
    if assessment["status"] != "ok":
        decision = "insufficient"
    elif "negative_net" in failures or "drawdown" in failures:
        decision = "reject"
    elif not assessment["passes"] or failures:
        decision = "revise"
    else:
        decision = "eligible_for_holdout"
    return dict(decision=decision, flags=list(dict.fromkeys(failures)), execution_authorized=False,
                evidence=dict(manager="fixed_family", researcher=item["kind"], developer=VER,
                              data_auditor=item["data_sha256"], backtest_auditor=item["base"]["audit_error"],
                              statistician=assessment["status"], critic=item["stress"]["flags"],
                              committee=decision))


def run(progress=None):
    markets = _markets()
    reports, paths = {}, {}
    for key, market in markets.items():
        if progress:
            progress(key)
        trial_paths, reports[key] = _research(key, market)
        paths.update(trial_paths)
    panel = pd.DataFrame(paths)
    if panel.isna().any().any() or len(panel.columns) != POLICY["trial_count"]:
        raise ValueError("Incomplete trial family")
    for name, item in reports.items():
        assessment = stats.assess(panel, selected=name+"_main", total_trials=len(paths))
        item.update(statistics=assessment, **decide(item, assessment))
    portfolio = stats.allocate(pd.DataFrame({k: paths[k+"_main"] for k in reports}))
    portfolio.update(scope="diagnostic_all_including_rejected", eligible_for_allocation=False)
    doc = dict(protocol=protocol(), research_only=True, execution_authorized=False, strategies=reports,
               allocation=portfolio, dates=panel.index.strftime("%Y-%m-%d").tolist(),
               returns={k: v.tolist() for k, v in paths.items()})
    encode(doc)
    return doc


def open_archive(doc, names):
    """Run the frozen rules on the historical tail only, never optimize using these results."""
    if (doc["protocol"] != protocol() or not names or set(names) != {
            k for k in RULES if decide(doc["strategies"][k],doc["strategies"][k]["statistics"])["decision"]
            == "eligible_for_holdout"}):
        raise ValueError("Plan or code has changed")
    markets = _markets(sealed=True)
    rows = {}
    for key in names:
        market = markets[key]
        start = market.close.index.get_loc(DEV_END)+1+POLICY["embargo_sessions"]
        target = replay.targets(key, market.signals())
        _, normal = replay.replay(market, target, start, kind=key, verify=True)
        _, double = replay.replay(market, target, start, kind=key, cost=20, borrow=200, verify=True)
        passed = normal["return_pct"] > 0 and double["return_pct"] > 0 and normal["max_drawdown_pct"] < 25
        rows[key] = dict(base=normal, double=double, start=str(market.close.index[start].date()), end=STOP,
                         decision="forward_observation_only" if passed else "reject")
    return dict(results=rows, independent=False, research_only=True, execution_authorized=False,
                limitation="Historical snapshot already accessible outside this lab")
