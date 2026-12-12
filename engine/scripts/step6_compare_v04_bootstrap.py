"""Reprice fixed daily trade paths and compare them with a paired block bootstrap."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd


def _daily(daily):
    df = daily.copy()
    df["date"] = pd.to_datetime(df["date"], format="%Y-%m-%d", errors="raise")
    if df.empty or df.date.isna().any() or df.date.duplicated().any() or not df.date.eq(df.date.dt.normalize()).all():
        raise ValueError("Expected one row per session and a nonempty series")
    return df.sort_values("date").reset_index(drop=True)


def _numbers(df, col):
    if col not in df:
        raise ValueError(f"Missing curve column: {col}")
    result = pd.to_numeric(df[col], errors="raise").astype(float)
    if not np.isfinite(result).all():
        raise ValueError(f"Missing or non-finite values in {col}")
    return result


def apply_cost_model(
    daily_df: pd.DataFrame,
    *,
    cost_multiplier: float = 1.0,
    commission_bps: float = 2.0,
    slippage_bps: float = 8.0,
    annual_borrow_bps: float = 50.0,
    initial_cash: float | None = None,
) -> tuple[pd.DataFrame, dict]:
    """Separate commission, slippage, and borrow costs; note explicit borrow assumption if absent."""
    df = _daily(daily_df)
    if not all(np.isfinite(n) and n >= 0 for n in (cost_multiplier, commission_bps, slippage_bps, annual_borrow_bps)):
        raise ValueError("Cost inputs must be finite and nonnegative")
    native = "port_ret_gross" in df
    if native:
        gross = _numbers(df, "port_ret_gross")
        equity = _numbers(df, "equity")
        recorded = _numbers(df, "port_ret")
        if (equity <= 0).any() or (recorded <= -1).any():
            raise ValueError("Native account must have positive NAV")
        prior = equity / (1.0 + recorded)
        if not np.allclose(prior.iloc[1:], equity.iloc[:-1], atol=1e-6, rtol=1e-8):
            raise ValueError("Discontinuous native account curve")
        if "cost" in df:
            cost = _numbers(df, "cost")
            if (cost < 0).any() or not np.allclose(gross - cost / prior, recorded, atol=1e-9, rtol=1e-8):
                raise ValueError("Native returns do not reconcile with recorded costs")
        if initial_cash is None:
            initial_cash = float(prior.iloc[0])
        # Native turnover is half of traded notional / pre-trade mark.
        # Costs are one-sided and gross return uses the previous close as denominator.
        traded = _numbers(df, "abs_traded_notional") / prior
    else:
        gross = _numbers(df, "gross_ret")
        traded = _numbers(df, "turnover")
        if initial_cash is None:
            initial_cash = 100_000.0
    if not np.isfinite(initial_cash) or initial_cash <= 0 or (traded < 0).any():
        raise ValueError("Expected positive cash and nonnegative traded notional")
    comm = traded * (commission_bps * cost_multiplier / 10_000.0)
    slip = traded * (slippage_bps * cost_multiplier / 10_000.0)
    if "short_exposure" in df:
        short_exp = _numbers(df, "short_exposure")
        assumption = "actual_short_exposure_column"
    elif {"gross_exp", "net_exp"}.issubset(df):
        gross_exp, net_exp = _numbers(df, "gross_exp"), _numbers(df, "net_exp")
        if (gross_exp < net_exp.abs() - 1e-10).any():
            raise ValueError("Gross exposure must cover absolute net exposure")
        short_exp = (gross_exp - net_exp) / 2.0
        assumption = "closing_short_exposure_from_gross_and_net"
    elif native or "n_short" in df and _numbers(df, "n_short").gt(0).any():
        raise ValueError("Borrow cost requires short exposure or both gross and net exposure")
    else:
        short_exp = pd.Series(0., index=df.index)
        assumption = "long_only_zero_borrow_assumed"
    if (short_exp < -1e-10).any():
        raise ValueError("Short exposure must be a positive magnitude")
    short_exp = short_exp.clip(lower=0)
    borrow = short_exp * (annual_borrow_bps * cost_multiplier / 10_000.0 / 252.0)
    df["commission_cost"] = comm
    df["slippage_cost"] = slip
    df["borrow_cost"] = borrow
    df["net_ret"] = gross - comm - slip - borrow
    if (df.net_ret <= -1).any() or not np.isfinite(df.net_ret).all():
        raise ValueError("Cost scenario produced invalid or nonpositive NAV")
    df["equity"] = initial_cash * (1.0 + df["net_ret"]).cumprod()
    meta = {
        "cost_multiplier": cost_multiplier,
        "commission_bps": commission_bps * cost_multiplier,
        "slippage_bps": slippage_bps * cost_multiplier,
        "annual_borrow_bps": annual_borrow_bps * cost_multiplier,
        "borrow_data_assumption": assumption,
        "turnover_basis": "abs_traded_notional / previous_nav" if native else "one_sided_notional / previous_nav",
        "initial_cash": initial_cash,
        "method": "fixed_trade_path_repricing",
        "cost_return_sums": {"commission": float(comm.sum()), "slippage": float(slip.sum()),
                             "borrow": float(borrow.sum())},
    }
    return df, meta


def compute_curve_metrics(net_rets: np.ndarray, rf_daily: np.ndarray | None = None) -> dict:
    net_rets = np.asarray(net_rets, dtype=float)
    if net_rets.ndim != 1 or not len(net_rets) or not np.isfinite(net_rets).all() or (net_rets <= -1).any():
        raise ValueError("Invalid net returns")
    if rf_daily is not None and (np.shape(rf_daily) != net_rets.shape or not np.isfinite(rf_daily).all()):
        raise ValueError("Invalid aligned risk-free returns")
    equity = np.cumprod(1.0 + net_rets)
    total_return = float(equity[-1] - 1.0)
    excess = net_rets - (rf_daily if rf_daily is not None else 0.0)
    std = float(np.std(excess, ddof=1)) if len(excess) > 1 else 0.0
    sharpe = float(np.mean(excess) / std * np.sqrt(252.0)) if std > 1e-12 else None
    running_peak = np.maximum.accumulate(np.maximum(equity, 1.0))
    dd = equity / running_peak - 1.0
    max_drawdown = float(np.min(dd))
    underwater = 0
    max_underwater = 0
    for v in dd:
        if v < -1e-12:
            underwater += 1
            if underwater > max_underwater:
                max_underwater = underwater
        else:
            underwater = 0
    return {
        "total_return": total_return,
        "sharpe": sharpe,
        "max_drawdown": max_drawdown,
        "max_underwater_sessions": int(max_underwater),
    }


def paired_block_bootstrap(
    v04_net_rets: np.ndarray,
    half_net_rets: np.ndarray,
    *,
    block_lengths: tuple[int, ...] = (5, 10, 20),
    rf_daily: np.ndarray | None = None,
    n_boot: int = 2000,
    seed: int = 20261211,
) -> dict:
    """Same-date paired block bootstrap: rebuild both equity curves per draw and evaluate differences."""
    if len(v04_net_rets) != len(half_net_rets) or len(v04_net_rets) == 0:
        raise ValueError("v04_net_rets and half_net_rets must have the same non-zero length")
    if n_boot < 1 or not block_lengths or any(b < 1 for b in block_lengths):
        raise ValueError("Require positive sample count and block lengths")
    n = len(v04_net_rets)
    if rf_daily is not None and np.shape(rf_daily) != (n,):
        raise ValueError("Risk-free returns are not aligned")
    rng = np.random.default_rng(seed)
    results = {}

    for b in block_lengths:
        ret_diffs, sharpe_diffs, dd_diffs, uw_diffs = [], [], [], []
        n_blocks = int(np.ceil(n / b))
        for _ in range(n_boot):
            starts = rng.integers(0, n, size=n_blocks)
            idx = np.concatenate([(np.arange(s, s + b) % n) for s in starts])[:n]
            rf = rf_daily[idx] if rf_daily is not None else None
            m_v04 = compute_curve_metrics(v04_net_rets[idx], rf)
            m_half = compute_curve_metrics(half_net_rets[idx], rf)
            ret_diffs.append(m_v04["total_return"] - m_half["total_return"])
            if m_v04["sharpe"] is not None and m_half["sharpe"] is not None:
                sharpe_diffs.append(m_v04["sharpe"] - m_half["sharpe"])
            dd_diffs.append(m_v04["max_drawdown"] - m_half["max_drawdown"])
            uw_diffs.append(m_v04["max_underwater_sessions"] - m_half["max_underwater_sessions"])

        def _summ(arr):
            if not arr:
                return {"valid_draws": 0, "mean_diff": None, "ci95": None, "p_v04_gt_half": None}
            a = np.asarray(arr, dtype=float)
            return {
                "valid_draws": len(a),
                "mean_diff": round(float(np.mean(a)), 6),
                "ci95": [round(float(np.percentile(a, 2.5)), 6), round(float(np.percentile(a, 97.5)), 6)],
                "p_v04_gt_half": round(float(np.mean(a > 0)), 4),
            }

        results[f"block_{b}d"] = {
            "return_diff": _summ(ret_diffs),
            "sharpe_diff": _summ(sharpe_diffs),
            "max_drawdown_diff": _summ(dd_diffs),
            "underwater_days_diff": _summ(uw_diffs),
        }
    return results


def compare_cost_scenarios(
    v04_daily: pd.DataFrame,
    half_daily: pd.DataFrame,
    *,
    multipliers: tuple[float, ...] = (1.0, 2.0, 3.0),
    rf_daily: pd.Series | None = None,
    n_boot: int = 2000,
    seed: int = 20261211,
) -> dict:
    """Compare v0.4 vs fixed_half across 1x/2x/3x cost scenarios on aligned dates."""
    v04_aligned, half_aligned = _daily(v04_daily), _daily(half_daily)
    if not v04_aligned.date.equals(half_aligned.date):
        raise ValueError("Both policies must cover exactly the same sessions")
    if ("port_ret_gross" in v04_aligned) != ("port_ret_gross" in half_aligned):
        raise ValueError("Both policies must use the same return convention")
    rf = None if rf_daily is None else rf_daily.reindex(v04_aligned.date).to_numpy(dtype=float)

    scenarios = {}
    for mult in multipliers:
        v_df, v_meta = apply_cost_model(v04_aligned, cost_multiplier=mult)
        h_df, h_meta = apply_cost_model(half_aligned, cost_multiplier=mult)
        v_rets = v_df["net_ret"].to_numpy(dtype=float)
        h_rets = h_df["net_ret"].to_numpy(dtype=float)
        scenarios[f"cost_{mult:g}x"] = {
            "cost_meta": v_meta,
            "fixed_half_cost_meta": h_meta,
            "v04_metrics": compute_curve_metrics(v_rets, rf),
            "fixed_half_metrics": compute_curve_metrics(h_rets, rf),
            "paired_bootstrap": paired_block_bootstrap(v_rets, h_rets, n_boot=n_boot, seed=seed, rf_daily=rf),
        }
    return {"aligned_sessions": len(v04_aligned), "scenarios": scenarios,
            "risk_free": "supplied_aligned_daily" if rf is not None else "zero_assumed",
            "bootstrap": {"seed": seed, "draws": n_boot, "method": "paired_circular_blocks",
                          "p_v04_gt_half": "fraction of valid draws above zero, not a p-value"}}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v04-csv", type=Path, required=True)
    parser.add_argument("--fixed-half-csv", type=Path, required=True)
    parser.add_argument("--n-boot", type=int, default=2000)
    parser.add_argument("--risk-free", type=Path, help="Optional local DGS3MO.csv")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    primary = _daily(pd.read_csv(args.v04_csv))
    rates = None
    if args.risk_free is not None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        from early_winter.training_v3 import load_risk_free
        rates, _ = load_risk_free(args.risk_free, primary.date)
    report = compare_cost_scenarios(primary, pd.read_csv(args.fixed_half_csv), rf_daily=rates, n_boot=args.n_boot)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"Saved comparison report -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
