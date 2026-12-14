"""Offline research diagnostics for aligned, net, decimal daily strategy returns.

No allocation or statistical result grants approval, creates an account or places
an order. The caller owns the candidate universe, chronological data provenance,
costs internal to each strategy and the count of every trial actually attempted.

References for the statistics:
Bailey & López de Prado (2014), The Deflated Sharpe Ratio, eqs. 1-2.
Bailey et al. (2017), The Probability of Backtest Overfitting, CSCV.
"""
from __future__ import annotations

from itertools import combinations
import math
from numbers import Integral, Real
from statistics import NormalDist

import numpy as np
import pandas as pd

_YEAR = 252
_MIN_TRAIN, _TEST, _PURGE, _EMBARGO = 126, 35, 5, 5
_BLOCKS = 8
_LOOKBACK = 63
_COST_BPS = 10.0
_EPS = 1e-12


def _base():
    return dict(status="insufficient", reason_codes=[], passes=False, research_only=True,
                execution_authorized=False, risk_owner="Risk", observations=0,
                strategies=[], start=None, end=None, units="daily_simple_decimal_net",
                annualization_sessions=_YEAR, risk_free_rate=0.0)


def _reject(report, code):
    report.update(status="insufficient", passes=False)
    report["reason_codes"].append(code)
    return report


def _panel(frame, report, minimum):
    """Never reorder, forward fill, select survivors or combine unlike calendars."""
    if not isinstance(frame, pd.DataFrame):
        raise ValueError("returns_must_be_dataframe")
    report["observations"] = len(frame)
    if (not isinstance(frame.index, pd.DatetimeIndex) or frame.index.hasnans
            or not frame.index.is_monotonic_increasing or not frame.index.is_unique):
        raise ValueError("invalid_session_index")
    # Group by the supplied exchange-local dates, without UTC conversion.
    dates = frame.index.tz_localize(None).normalize()
    if not dates.is_unique:
        raise ValueError("multiple_observations_one_session")
    if (not frame.columns.is_unique or any(not isinstance(c, str) or not c.strip()
            or c != c.strip() for c in frame.columns)):
        raise ValueError("invalid_strategy_names")
    report["strategies"] = list(frame.columns)
    if len(frame):
        report.update(start=dates[0].date().isoformat(), end=dates[-1].date().isoformat())
    if len(frame.columns) < 2:
        raise ValueError("at_least_two_candidates")
    if len(frame) < minimum:
        raise ValueError("insufficient_sessions")
    if any(not pd.api.types.is_numeric_dtype(d) or pd.api.types.is_bool_dtype(d)
           or pd.api.types.is_complex_dtype(d) for d in frame.dtypes):
        raise ValueError("returns_must_be_numeric")
    data = frame.to_numpy(dtype=float, na_value=np.nan, copy=True)
    if not np.isfinite(data).all() or np.any(data <= -1.0):
        raise ValueError("missing_nonfinite_or_ruin")
    return data, dates


def _date(dates, i):
    return dates[i].date().isoformat()


def _scores(x):
    vol = x.std(axis=0, ddof=1)
    if np.any(vol <= _EPS):
        raise ValueError("zero_volatility")
    return x.mean(axis=0) / vol


def _metrics(net):
    """Positive peak-to-trough loss, including a loss on the first session."""
    nav = np.r_[1.0, np.cumprod(1.0 + net)]
    if not np.isfinite(nav).all() or np.any(nav <= 0):
        raise ValueError("invalid_compounded_equity")
    drawdown = 1.0 - nav / np.maximum.accumulate(nav)
    vol = float(net.std(ddof=1))
    return dict(observations=len(net), return_pct=float(100 * (nav[-1] - 1)),
                max_drawdown_pct=float(100 * drawdown.max()),
                volatility_pct=100 * vol * math.sqrt(_YEAR),
                sharpe=float(net.mean() / vol * math.sqrt(_YEAR)) if vol > _EPS else None)


def _dsr(x, scores, total):
    # All SR, dispersion and moment inputs use daily units. Annualise only for display.
    distribution = NormalDist()
    gamma = 0.5772156649015329
    sigma = float(scores.std(ddof=1))
    if sigma <= _EPS:
        raise ValueError("undefined_trial_dispersion")
    expected = sigma * ((1 - gamma) * distribution.inv_cdf(1 - 1 / total)
                        + gamma * distribution.inv_cdf(1 - 1 / (total * math.e)))
    z = (x - x.mean()) / x.std(ddof=0)
    skewness = float(np.mean(z ** 3))
    kurtosis = float(np.mean(z ** 4))  # Pearson, not excess.
    sr = float(_scores(x))
    variance = 1.0 - skewness * sr + (kurtosis - 1) * sr * sr / 4
    if variance <= _EPS:
        raise ValueError("invalid_sharpe_variance")
    statistic = (sr - expected) * math.sqrt(len(x) - 1) / math.sqrt(variance)
    return dict(probability=distribution.cdf(statistic), observed_sharpe=sr * math.sqrt(_YEAR),
                benchmark_sharpe=expected * math.sqrt(_YEAR), skewness=skewness,
                kurtosis=kurtosis, trial_sharpe_std=sigma * math.sqrt(_YEAR),
                trial_count=total, method="DSR_daily_moments_annualized_display",
                caveat="Independence approximation. Observed cross-trial dispersion only.")


def _pbo(data, names):
    """Symmetric partitions are a selection diagnostic, never a chronological forecast."""
    n, k = data.shape
    head = n % _BLOCKS
    blocks = data[head:].reshape(_BLOCKS, -1, k)
    losses, win_counts, logits = [], np.zeros(k), []
    for subset in combinations(range(_BLOCKS), _BLOCKS // 2):
        mask = np.zeros(_BLOCKS, dtype=bool)
        mask[list(subset)] = True
        train = _scores(blocks[mask].reshape(-1, k))
        held = _scores(blocks[~mask].reshape(-1, k))
        winners = np.flatnonzero(np.isclose(train, train.max(), atol=_EPS, rtol=0))
        win_counts[winners] += 1 / len(winners)
        below, ranks = [], []
        for j in winners:
            ties = np.isclose(held, held[j], atol=_EPS, rtol=0)
            rank = np.count_nonzero((held < held[j]) & ~ties) + (1 + ties.sum()) / 2
            fraction = float(rank / (k + 1))
            ranks.append(math.log(fraction / (1 - fraction)))
            below.append(float(fraction <= .5))
        losses.append(float(np.mean(below)))
        logits.append(float(np.mean(ranks)))
    return dict(method="CSCV", probability=float(np.mean(losses)), splits=len(losses),
                blocks=_BLOCKS, block_length=blocks.shape[1], unused_head=head,
                mean_logit=float(np.mean(logits)), candidate_count=k,
                training_wins={s: float(v) for s, v in zip(names, win_counts)},
                tie_rule="Shared in-sample winners, midrank out of sample. At or below median counts as failure.",
                scope="visible_candidates_only")


def _bootstrap(x, total):
    """Circular moving blocks. The one-sided null resamples the mean-centred series."""
    n = len(x)
    length = max(5, round(n ** (1/3)))
    whole, remainder = divmod(n, length)
    draws = max(1999, min(9999, 40 * (total or 1) - 1))
    seed = 8103
    rng = np.random.default_rng(seed)
    prefix = np.r_[0., np.cumsum(np.r_[x, x[:length]])]
    samples = np.empty(draws)
    for i in range(0, draws, 128):
        count = min(128, draws - i)
        starts = rng.integers(n, size=(count, whole))
        sums = (prefix[starts + length] - prefix[starts]).sum(axis=1)
        if remainder:
            tail = rng.integers(n, size=count)
            sums += prefix[tail + remainder] - prefix[tail]
        samples[i:i+count] = sums / n
    mean = float(x.mean())
    p = (1 + int(np.count_nonzero(samples - mean >= mean))) / (draws + 1)
    lower, upper = np.quantile(samples, [.025, .975])
    return dict(method="circular_moving_block", estimate=mean, unit="daily_mean_decimal",
                lower=float(lower), upper=float(upper), confidence=.95,
                p_value=p, null="daily_mean_le_zero", block_length=length,
                repetitions=draws, seed=seed, selection_adjusted_interval=False)


def _walk_forward(data, dates, names, selected):
    """Expanding training sample, gaps before tests and excluded post-test embargo dates."""
    folds, out, chosen = [], [], []
    allowed = np.ones(len(data), dtype=bool)
    test = _MIN_TRAIN + _PURGE
    while test + _TEST <= len(data):
        cutoff = test - _PURGE
        train = np.flatnonzero(allowed[:cutoff])
        end = test + _TEST
        embargo_end = min(len(data), end + _EMBARGO)
        allowed[end:embargo_end] = False
        scores = _scores(data[train])
        best = min(range(len(names)), key=lambda j: (-scores[j], names[j]))
        frozen = data[test:end, best]
        reference = data[test:end, selected]
        out.append(frozen)
        chosen.append(reference)
        folds.append(dict(fold=len(folds)+1, train_start=_date(dates, train[0]),
                     train_end=_date(dates, train[-1]), train_observations=len(train),
                     excluded_prior_embargo=cutoff-len(train),
                     purge_start=_date(dates, cutoff), purge_end=_date(dates, test-1),
                     test_start=_date(dates, test), test_end=_date(dates, end-1),
                     embargo_start=_date(dates, end) if end < len(data) else None,
                     embargo_end=_date(dates, embargo_end-1) if embargo_end > end else None,
                     embargo_observations=embargo_end-end, winner=names[best],
                     train_sharpe=float(scores[best]*math.sqrt(_YEAR)),
                     test=_metrics(frozen), selected_test=_metrics(reference)))
        test = end + _EMBARGO
    if len(folds) < 3:
        raise ValueError("insufficient_walk_forward_folds")
    return dict(training="expanding", purge=_PURGE, embargo=_EMBARGO,
                minimum_train=_MIN_TRAIN, test_sessions=_TEST, folds=folds,
                unused_tail=len(data)-end, stitched=_metrics(np.concatenate(out)),
                selected_diagnostic=_metrics(np.concatenate(chosen)),
                profitable_folds=sum(f["test"]["return_pct"] > 0 for f in folds),
                caveat="Test windows only. Fixed selected column can be ex post. No independent unseen holdout.")


def assess(returns, *, total_trials=None, selected=None):
    """Estimate research robustness. Unknown search size cannot pass a multiple-testing gate."""
    report = dict(_base(), total_trials=None, selected=None, dsr=None, pbo=None,
                  bootstrap=None, multiple_testing=None, walk_forward=None,
                  minimum_observations=_YEAR, failure_flags=[],
                  thresholds=dict(dsr_min=.95, pbo_max_exclusive=.5, adjusted_p_max=.05,
                                  positive_walk_forward=True, majority_profitable_folds=True))
    try:
        with np.errstate(over="raise", divide="raise", invalid="raise"):
            data, dates = _panel(returns, report, _YEAR)
            names = report["strategies"]
            if selected is not None and (not isinstance(selected, str) or selected not in names):
                raise ValueError("unknown_selected_strategy")
            if total_trials is not None:
                if isinstance(total_trials, bool) or not isinstance(total_trials, Integral) or total_trials < len(names):
                    raise ValueError("invalid_total_trials")
                total_trials = int(total_trials)
                report["total_trials"] = total_trials
            if len({col.tobytes() for col in data.T}) != len(names):
                raise ValueError("duplicate_strategy_paths")
            scores = _scores(data)
            best = (names.index(selected) if selected is not None
                    else min(range(len(names)), key=lambda j: (-scores[j], names[j])))
            report.update(selected=names[best], selection_method="specified" if selected else "full_sample_sharpe",
                          selected_metrics=_metrics(data[:, best]))
            pbo = _pbo(data, names)
            boot = _bootstrap(data[:, best], total_trials)
            walk = _walk_forward(data, dates, names, best)
            dsr = _dsr(data[:, best], scores, total_trials) if total_trials is not None else None
            adjusted = min(1., boot["p_value"] * total_trials) if total_trials is not None else None
            multiple = dict(method="bonferroni_one_sided_block_bootstrap",
                            observed_trials=len(names), total_trials=total_trials,
                            raw_p_value=boot["p_value"], adjusted_p_value=adjusted)
    except (ValueError, ArithmeticError, TypeError) as exc:
        code = str(exc) if type(exc) is ValueError and str(exc).isidentifier() else "invalid_numeric_sample"
        return _reject(report, code)
    if total_trials is None:
        report["reason_codes"].append("unknown_total_trials")
    elif total_trials > len(names):
        report["reason_codes"].append("incomplete_candidate_panel")
    checks = {"nonpositive_lower_bound": boot["lower"] <= 0,
              "multiple_testing_not_significant": adjusted is None or adjusted > .05,
              "low_deflated_sharpe": dsr is None or dsr["probability"] < .95,
              "high_backtest_overfitting": pbo["probability"] >= .5,
              "nonpositive_walk_forward": walk["stitched"]["return_pct"] <= 0,
              "weak_fold_consistency": walk["profitable_folds"] <= len(walk["folds"])/2}
    flags = [key for key, failed in checks.items() if failed]
    report.update(status="limited" if report["reason_codes"] else "ok", failure_flags=flags,
                  passes=not flags and not report["reason_codes"], dsr=dsr, pbo=pbo,
                  bootstrap=boot, multiple_testing=multiple, walk_forward=walk)
    return report


def _target(vol, cap):
    """Inverse volatility with a hard rebalance weight ceiling, no borrowing or shorts."""
    if np.any(vol <= _EPS):
        raise ValueError("zero_trailing_volatility")
    inv = 1. / vol
    remaining = np.ones(len(vol), dtype=bool)
    weights = np.zeros(len(vol))
    while remaining.any():
        ids = np.flatnonzero(remaining)
        plan = inv[ids] / inv[ids].sum() * (1. - weights.sum())
        full = plan > cap
        if not full.any():
            weights[ids] = plan
            break
        weights[ids[full]] = cap
        remaining[ids[full]] = False
    if np.any(weights < -_EPS) or np.any(weights > cap + _EPS) or abs(weights.sum()-1) > _EPS:
        raise ValueError("infeasible_risk_cap")
    return weights


def _mapping(names, vector):
    return {s: float(value) for s, value in zip(names, vector)}


def _simulate(data, targets):
    """One-sided gross traded notional. Both buys and sells incur overlay costs."""
    units = _COST_BPS / 10000
    weights = np.zeros(data.shape[1])
    nav = 1.
    turnover = paid = 0.
    live = []
    start = min(targets)
    for i in range(start, len(data)):
        weight = targets.get(i)
        traded = 0.
        if weight is not None:
            traded = float(np.abs(weight - weights).sum())
            turnover += traded
            paid += nav * units * traded
            weights = weight
        # A daily movement changes relative holdings until the next monthly rebalance.
        end = weights * (1. + data[i])
        growth = float(end.sum())
        net = growth * (1. - traded * units) - 1.
        nav *= 1. + net
        weights = end / growth
        live.append(net)
    series = np.array(live)
    result = _metrics(series)
    result.update(turnover=turnover, cost_bps=_COST_BPS, cost_paid_pct=paid * 100.,
                  trailing_63_return_pct=_metrics(series[-_LOOKBACK:])["return_pct"])
    return result


def allocate(returns, *, risk_cap=0.4):
    """Monthly historical comparison of capped inverse volatility against equal weight.

    risk_cap is a target weight limit at rebalancing, not a guaranteed volatility
    or loss limit. The first simulation return is from the first observed new
    month after 63 full observations. No future data determine a past target.
    """
    report = dict(_base(), risk_cap=None, failure_flags=[], correlations={}, weights=[],
                  concentration=None, risk_weighted=None, equal_weight=None, lookback=_LOOKBACK,
                  simulation_start=None, minimum_observations=2*_LOOKBACK,
                  cost_bps=_COST_BPS, method="monthly_capped_inverse_volatility",
                  convention="Prior 63 observed sessions. Target cap applies at rebalances only. "
                             "Weights drift during each month. Overlay cost on buys and sells including initial entry. "
                             "Net inputs already include individual strategy costs. End marked to market.",
                  failure_thresholds=dict(positive_correlation=.90, risk_share=.60,
                                          drawdown_pct=20., trailing_loss_sessions=_LOOKBACK))
    try:
        with np.errstate(over="raise", divide="raise", invalid="raise"):
            data, dates = _panel(returns, report, 2*_LOOKBACK)
            if (isinstance(risk_cap, bool) or not isinstance(risk_cap, Real)
                    or not math.isfinite(risk_cap) or not 0 < risk_cap <= 1):
                raise ValueError("invalid_risk_cap")
            cap = report["risk_cap"] = float(risk_cap)
            names = report["strategies"]
            if len(names) * cap < 1. - _EPS:
                raise ValueError("infeasible_risk_cap")
            months = dates.to_period("M")
            targets, equal, history = {}, {}, []
            for i in range(_LOOKBACK, len(dates)):
                if months[i] == months[i - 1]:
                    continue
                trailing = data[i-_LOOKBACK:i]
                vol = trailing.std(axis=0, ddof=1)
                weights = _target(vol, cap)
                covariance = np.cov(trailing, rowvar=False)
                exposure = covariance @ weights
                variance = float(weights @ exposure)
                if variance <= _EPS**2:
                    raise ValueError("zero_trailing_portfolio_variance")
                shares = weights * exposure / variance
                hhi = float(weights @ weights)
                targets[i] = weights
                equal[i] = np.full(len(names), 1. / len(names))
                history.append(dict(date=_date(dates, i), as_of=_date(dates, i-1),
                                    training_start=_date(dates, i-_LOOKBACK),
                                    weights=_mapping(names, weights),
                                    trailing_volatility_pct=_mapping(names, vol * math.sqrt(_YEAR) * 100),
                                    variance_contributions=_mapping(names, shares),
                                    max_risk_share=float(shares.max()), hhi=hhi, effective_count=1. / hhi))
            if len(targets) < 3 or len(data)-min(targets) < _LOOKBACK:
                raise ValueError("insufficient_live_history")
            start = min(targets)
            live = data[start:]
            if np.any(live.std(axis=0, ddof=1) <= _EPS):
                raise ValueError("undefined_correlation")
            corr = np.corrcoef(live, rowvar=False)
            if not np.isfinite(corr).all():
                raise ValueError("undefined_correlation")
            peak = float(corr[np.triu_indices(len(names), 1)].max())
            matrix = {s: _mapping(names, c) for s, c in zip(names, corr)}
            weighted = _simulate(data, targets)
            benchmark = _simulate(data, equal)
            concentration = dict(latest_hhi=history[-1]["hhi"],
                                 max_hhi=max(h["hhi"] for h in history),
                                 minimum_effective_count=min(h["effective_count"] for h in history),
                                 max_risk_share=max(h["max_risk_share"] for h in history),
                                 max_target_weight=max(max(h["weights"].values()) for h in history),
                                 max_pair_correlation=peak)
    except (ValueError, ArithmeticError, TypeError) as exc:
        code = str(exc) if type(exc) is ValueError and str(exc).isidentifier() else "invalid_numeric_sample"
        return _reject(report, code)
    tests = {"concentrated_risk_share": concentration["max_risk_share"] > .60,
             "high_correlation": peak >= .90, "large_drawdown": weighted["max_drawdown_pct"] >= 20,
             "trailing_loss": weighted["trailing_63_return_pct"] < 0,
             "nonpositive_return": weighted["return_pct"] <= 0,
             "underperformed_equal_weight": weighted["return_pct"] + 1e-9 < benchmark["return_pct"],
             "undefined_live_sharpe": weighted["sharpe"] is None or benchmark["sharpe"] is None}
    flags = [code for code, failed in tests.items() if failed]
    report.update(status="ok", failure_flags=flags, passes=not flags, correlations=matrix,
                  weights=history, concentration=concentration, simulation_start=_date(dates, start),
                  risk_weighted=weighted, equal_weight=benchmark,
                  excess_return_pp=weighted["return_pct"]-benchmark["return_pct"])
    return report
