"""Close-time estimates and independent exposure checks for offline Phase 11."""
from __future__ import annotations

from collections import defaultdict
import math

import numpy as np
import pandas as pd


SLOTS, MAX_NAME, VOL_LIMIT, BETA_LIMIT = 10, .20, .12, 1.
SECTOR_TOL, BETA_TOL = .05, .10
MIN_POOL, FAST, SLOW, ANNUAL, QUANTILE = 5, 20, 63, 252, .75
MIN_SUBSET, SUBSET_FRACTION = 20, .50
EPS = 1.e-10
REGIMES = {"up_calm": 1., "up_stress": .75, "down_calm": .5,
           "down_stress": 0., "unknown": 0.}


def finite(x):
    return isinstance(x, (int, float, np.integer, np.floating)) and not isinstance(x,bool) and math.isfinite(x)


def _number(x):
    return float(x) if np.isfinite(x) else None


def risk_ok(data):
    return bool(data and finite(data.get("vol")) and data["vol"] > EPS and finite(data.get("beta")))


def sector_id(sectors, symbol):
    value = sectors.get(symbol)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.casefold() in ("", "none", "unknown", "nan", "na", "n/a", "null", "-", "未知", "未分類"):
        return None
    return text


def _panel(panel):
    columns = {"day", "symbol", "close", "member"}
    if (not isinstance(panel,pd.DataFrame) or panel.empty or not panel.columns.is_unique
            or set(panel.columns) != columns or not pd.api.types.is_datetime64_any_dtype(panel.day)
            or panel.day.dt.tz is not None or panel.day.isna().any()
            or not (panel.day == panel.day.dt.normalize()).all()
            or not panel.day.is_monotonic_increasing
            or not pd.api.types.is_bool_dtype(panel.member) or panel.member.isna().any()
            or not pd.api.types.is_numeric_dtype(panel.close)
            or pd.api.types.is_bool_dtype(panel.close) or pd.api.types.is_complex_dtype(panel.close)):
        raise ValueError("市場面板只接收按日期排列的已核實日線收盤及當日成員。")
    days = pd.DatetimeIndex(panel.day.unique())
    names = np.asarray(panel.symbol.unique(),dtype=object)
    shape = (len(days),len(names))
    if (len(panel) != len(days)*len(names)
            or any(not isinstance(s,str) or not s.strip() or s != s.strip() for s in names)
            or not np.array_equal(panel.day.to_numpy(),np.repeat(days.to_numpy(),len(names)))
            or not (panel.symbol.to_numpy().reshape(shape) == names).all()):
        raise ValueError("每日股票次序、交易日完整性或證券代碼不符。")
    close = panel.close.to_numpy(dtype=float,na_value=np.nan).reshape(shape)
    members = panel.member.to_numpy(dtype=bool).reshape(shape)
    return days.strftime("%Y-%m-%d"), names, close, members


def prepare(panel):
    """Materialize each close as a self-contained, JSON-safe decision snapshot.

    Market constituents are frozen at the *preceding* close. A missing exit
    spoils that day's market return, even for a name that left membership.
    A break in the price history cannot create synthetic flat returns.
    """
    days, names, close, members = _panel(panel)
    priced = np.isfinite(close) & (close > 0)
    active = members & priced
    returns = np.full_like(close,np.nan)
    valid = priced[1:] & priced[:-1]
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        np.divide(close[1:],close[:-1],out=returns[1:],where=valid)
        returns -= 1.
    returns[~np.isfinite(returns) | (returns <= -1)] = np.nan
    prior = np.zeros_like(active)
    prior[1:] = active[:-1]
    count = prior.sum(axis=1)
    missing = (prior & ~np.isfinite(returns)).sum(axis=1)
    market = np.full(len(days),np.nan)
    ready = (count >= MIN_POOL) & (missing == 0)
    market[ready] = np.where(prior,returns,0.).sum(axis=1)[ready] / count[ready]
    market[~np.isfinite(market) | (market <= -1)] = np.nan
    index = pd.Series(market)
    daily = pd.DataFrame(returns)
    sigma = daily.rolling(FAST).std().to_numpy()*math.sqrt(ANNUAL)
    trend = np.expm1(np.log1p(index).rolling(FAST).sum()).to_numpy()
    vol = index.rolling(FAST).std()*math.sqrt(ANNUAL)
    # The test observation never participates in its own threshold.
    threshold = vol.shift(1).rolling(SLOW).quantile(QUANTILE).to_numpy()
    var = index.rolling(SLOW).var(ddof=0)
    cross = daily.mul(index,axis=0).rolling(SLOW).mean()
    covariance = cross - daily.rolling(SLOW).mean().mul(index.rolling(SLOW).mean(),axis=0)
    beta = covariance.div(var.where(var > EPS**2),axis=0).to_numpy()
    out = {}
    for i,day in enumerate(days):
        t, v, q = _number(trend[i]), _number(vol.iat[i]), _number(threshold[i])
        regime = "unknown"
        if None not in (t,v,q) and v > EPS and q > EPS:
            regime = ("up" if t >= 0 else "down") + ("_stress" if v > q else "_calm")
        stocks = {}
        for j in np.flatnonzero(active[i]):
            s = _number(sigma[i,j])
            stocks[names[j]] = dict(vol=s if s is not None and s > EPS else None,
                                    beta=_number(beta[i,j]))
        out[day] = dict(day=day, regime=regime, scope="full", market_return=_number(market[i]),
                        market_count=int(count[i]), market_missing=int(missing[i]),
                        unpriced=int(np.count_nonzero(members[i] & ~priced[i])),
                        trend20=t, market_vol20=v, stress_threshold=q, stocks=stocks)
    return out


def verified_state(state, sectors):
    """Additional research universe. The original market clock and beta stay fixed."""
    if state.get("scope","full") != "full":
        raise ValueError("可核對子池只能從當日原始基準建立。")
    stocks = state["stocks"]
    subset = {s:v for s,v in stocks.items() if sector_id(sectors,s) and risk_ok(v)}
    n, covered = len(stocks),len(subset)
    return dict(state, stocks=subset, full_stocks=stocks, scope="verified_subset",
                full_count=n, subset_count=covered, subset_coverage=covered/n if n else None,
                subset_valid=covered >= MIN_SUBSET and covered >= n*SUBSET_FRACTION)


def benchmark(state, sectors):
    """The reference set is independent of model coverage and holdings."""
    stocks = state["stocks"]
    n = len(stocks)
    counts = defaultdict(int)
    betas = []
    covered = 0
    for symbol,stock in stocks.items():
        sector = sector_id(sectors,symbol)
        if sector:
            counts[sector] += 1
        if risk_ok(stock):
            betas.append(stock["beta"])
            covered += int(bool(sector))
    classified = sum(counts.values())
    reasons = []
    if n < MIN_POOL:
        reasons.append("small_benchmark")
    if classified != n:
        reasons.append("missing_benchmark_sector")
    if len(betas) != n:
        reasons.append("missing_benchmark_risk")
    if state.get("scope","full") == "verified_subset":
        full = state["full_stocks"]
        expected = {s for s,v in full.items() if risk_ok(v) and sector_id(sectors,s)}
        if (not state["subset_valid"] or n < MIN_SUBSET or n < len(full)*SUBSET_FRACTION
                or expected != stocks.keys() or any(full[s] != v for s,v in stocks.items())):
            reasons.append("subset_coverage")
    reference = {k:v/n for k,v in sorted(counts.items())} if classified == n and n else None
    return dict(scope=state.get("scope","full"), count=n, risk_count=len(betas),
                sector_count=classified, covered=covered,
                coverage=covered/n if n else None, verified=not reasons, reasons=reasons,
                beta=math.fsum(betas)/n if n and len(betas)==n else None, sectors=reference)


def audit(state, weights, sectors):
    """Recompute from actual NAV fractions, never trust the proposed allocations.

    Sector and beta deviations use the invested sleeve. Cash cannot mask a
    sector or beta tilt. Absolute beta and volatility use total NAV.
    """
    return inspect(state,weights,sectors,benchmark(state,sectors))


def inspect(state, weights, sectors, reference):
    if not isinstance(weights,dict) or not all(isinstance(k,str) and finite(v) for k,v in weights.items()):
        raise ValueError("曝險核對只接收按證券列示的有限權重。")
    active = {k:float(v) for k,v in weights.items() if v != 0}
    gross = math.fsum(abs(v) for v in active.values())
    largest = max((abs(v) for v in active.values()),default=0.)
    issues = list(reference["reasons"])
    if not active or gross <= EPS:
        issues.append("cash")
    if (len(active)>SLOTS or largest > MAX_NAME + EPS or gross > 1 + EPS
            or any(w < 0 for w in active.values())):
        issues.append("long_only_limits")
    exposure = defaultdict(float)
    beta_terms, vol_terms = [], []
    for symbol,w in active.items():
        stock = state["stocks"].get(symbol)
        if risk_ok(stock):
            beta_terms.append(w*stock["beta"])
            vol_terms.append(abs(w)*stock["vol"])
        sector = sector_id(sectors,symbol)
        if sector:
            exposure[sector] += w
        elif "missing_holding_sector" not in issues:
            issues.append("missing_holding_sector")
    known = len(beta_terms) == len(active)
    if not known:
        issues.append("missing_holding_risk")
    beta = math.fsum(beta_terms) if known else None
    abs_beta = math.fsum(map(abs,beta_terms)) if known else None
    vol = math.fsum(vol_terms) if known else None
    stock_beta = beta/gross if known and gross > EPS else None
    gap = stock_beta-reference["beta"] if None not in (stock_beta,reference["beta"]) else None
    fractions = ({s:v/gross for s,v in sorted(exposure.items())}
                 if gross > EPS and "missing_holding_sector" not in issues else None)
    sector_gap = None
    if fractions and reference["sectors"]:
        groups = set(fractions).union(reference["sectors"])
        sector_gap = max(abs(fractions.get(s,0.)-reference["sectors"].get(s,0.)) for s in groups)
    verified = not issues
    if gap is not None and abs(gap) > BETA_TOL+EPS:
        issues.append("beta_tilt")
    if sector_gap is not None and sector_gap > SECTOR_TOL+EPS:
        issues.append("sector_tilt")
    risk_limits = (known and abs_beta <= BETA_LIMIT+EPS and vol <= VOL_LIMIT+EPS
                   and "long_only_limits" not in issues
                   and all(v <= VOL_LIMIT/SLOTS+EPS for v in vol_terms))
    neutral = verified and not issues
    full = reference
    fg, fs, fn = gap, sector_gap, neutral
    if state.get("scope","full") == "verified_subset":
        original = audit(dict(day=state["day"],stocks=state["full_stocks"]),active,sectors)
        full = original["benchmark"]
        fg, fs, fn = original["beta_gap"],original["sector_gap"],original["neutral"]
    return dict(day=state["day"], scope=reference["scope"], gross=gross, stock_count=len(active), largest=largest,
                beta=beta, abs_beta=abs_beta, stock_beta=stock_beta, beta_gap=gap,
                sector_weights=fractions, sector_gap=sector_gap, vol_budget=vol,
                risk_verified=known, risk_limits=risk_limits, benchmark=reference,
                full_benchmark=full, full_beta_gap=fg, full_sector_gap=fs, full_neutral=fn,
                verified=verified, neutral=neutral, reasons=issues)
