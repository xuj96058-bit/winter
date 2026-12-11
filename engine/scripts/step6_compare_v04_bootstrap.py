"""Step 6.2: Fair v0.4 vs fixed_half comparison across 1x/2x/3x costs + paired block bootstrap (5/10/20d)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import numpy as np
import pandas as pd


def apply_cost_model(
    daily_df: pd.DataFrame,
    *,
    cost_multiplier: float = 1.0,
    commission_bps: float = 2.0,
    slippage_bps: float = 8.0,
    annual_borrow_bps: float = 50.0,
    initial_cash: float = 100_000.0,
) -> tuple[pd.DataFrame, dict]:
    """Separate commission, slippage, and borrow costs; note explicit borrow assumption if absent."""
    df = daily_df.sort_values("date").reset_index(drop=True).copy()
    comm = df["turnover"] * (commission_bps * cost_multiplier / 10_000.0)
    slip = df["turnover"] * (slippage_bps * cost_multiplier / 10_000.0)
    has_borrow_col = "short_exposure" in df.columns
    short_exp = df["short_exposure"].astype(float) if has_borrow_col else 0.0
    borrow = short_exp * (annual_borrow_bps * cost_multiplier / 10_000.0 / 252.0)
    df["commission_cost"] = comm
    df["slippage_cost"] = slip
    df["borrow_cost"] = borrow
    df["net_ret"] = df["gross_ret"] - comm - slip - borrow
    df["equity"] = initial_cash * (1.0 + df["net_ret"]).cumprod()
    meta = {
        "cost_multiplier": cost_multiplier,
        "commission_bps": commission_bps * cost_multiplier,
        "slippage_bps": slippage_bps * cost_multiplier,
        "annual_borrow_bps": annual_borrow_bps * cost_multiplier,
        "borrow_data_assumption": "actual_short_exposure_column" if has_borrow_col else "long_only_zero_borrow_assumed",
    }
    return df, meta


def compute_curve_metrics(net_rets: np.ndarray, rf_daily: np.ndarray | None = None) -> dict:
    equity = np.cumprod(1.0 + net_rets)
    total_return = float(equity[-1] - 1.0)
    excess = net_rets - (rf_daily if rf_daily is not None else 0.0)
    std = float(np.std(excess, ddof=1)) if len(excess) > 1 else 0.0
    sharpe = float(np.mean(excess) / std * np.sqrt(252.0)) if std > 1e-12 else 0.0
    running_peak = np.maximum.accumulate(equity)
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
    n_boot: int = 2000,
    seed: int = 20261211,
) -> dict:
    """Same-date paired block bootstrap: rebuild both equity curves per draw and evaluate differences."""
    if len(v04_net_rets) != len(half_net_rets) or len(v04_net_rets) == 0:
        raise ValueError("v04_net_rets and half_net_rets must have the same non-zero length")
    n = len(v04_net_rets)
    rng = np.random.default_rng(seed)
    results = {}

    for b in block_lengths:
        ret_diffs, sharpe_diffs, dd_diffs, uw_diffs = [], [], [], []
        n_blocks = int(np.ceil(n / b))
        for _ in range(n_boot):
            starts = rng.integers(0, n, size=n_blocks)
            idx = np.concatenate([(np.arange(s, s + b) % n) for s in starts])[:n]
            m_v04 = compute_curve_metrics(v04_net_rets[idx])
            m_half = compute_curve_metrics(half_net_rets[idx])
            ret_diffs.append(m_v04["total_return"] - m_half["total_return"])
            sharpe_diffs.append(m_v04["sharpe"] - m_half["sharpe"])
            dd_diffs.append(m_v04["max_drawdown"] - m_half["max_drawdown"])
            uw_diffs.append(m_v04["max_underwater_sessions"] - m_half["max_underwater_sessions"])

        def _summ(arr):
            a = np.asarray(arr, dtype=float)
            return {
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
    n_boot: int = 2000,
    seed: int = 20261211,
) -> dict:
    """Compare v0.4 vs fixed_half across 1x/2x/3x cost scenarios on aligned dates."""
    merged_dates = sorted(set(v04_daily["date"]).intersection(set(half_daily["date"])))
    v04_aligned = v04_daily[v04_daily["date"].isin(merged_dates)].sort_values("date").reset_index(drop=True)
    half_aligned = half_daily[half_daily["date"].isin(merged_dates)].sort_values("date").reset_index(drop=True)

    scenarios = {}
    for mult in multipliers:
        v_df, v_meta = apply_cost_model(v04_aligned, cost_multiplier=mult)
        h_df, h_meta = apply_cost_model(half_aligned, cost_multiplier=mult)
        v_rets = v_df["net_ret"].to_numpy(dtype=float)
        h_rets = h_df["net_ret"].to_numpy(dtype=float)
        scenarios[f"cost_{int(mult)}x"] = {
            "cost_meta": v_meta,
            "v04_metrics": compute_curve_metrics(v_rets),
            "fixed_half_metrics": compute_curve_metrics(h_rets),
            "paired_bootstrap": paired_block_bootstrap(v_rets, h_rets, n_boot=n_boot, seed=seed),
        }
    return {"aligned_sessions": len(merged_dates), "scenarios": scenarios}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v04-csv", type=Path, required=True)
    parser.add_argument("--fixed-half-csv", type=Path, required=True)
    parser.add_argument("--n-boot", type=int, default=2000)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    report = compare_cost_scenarios(pd.read_csv(args.v04_csv), pd.read_csv(args.fixed_half_csv), n_boot=args.n_boot)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved comparison report -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
