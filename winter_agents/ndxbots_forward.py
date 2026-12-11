"""Read-only native NDXBots signal and T+1 plan for a forward stock universe."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from . import vibe_paper_quotes as calendar


def _code(symbol):
    return "US." + str(symbol).strip().upper().removeprefix("US.")


def scan(roster, panel, *, signal_date, execution_date, close_minute=None,
         account=None, previous_state=None, regime=None):
    """Evaluate one completed session. Return an unsigned, non-submitted local preview.

    A stock's historical bars warm its factors and the native holding rules. Membership
    is the observed universe of this forward scan, not a historical membership series.
    The optional account is a local whole-share book with cash, nav, and positions.
    """
    from ndxbots.config import load_settings
    from ndxbots.factors.compute import compute_factor_table
    from ndxbots.factors.custom import hurst_batched
    from ndxbots.paper.planner import build_plan
    from ndxbots.regime.compute import compute_regime
    from ndxbots.strategy.scores import build_score_table

    day = pd.Timestamp(signal_date)
    if day.tz is not None or day != day.normalize() or not calendar.session(day.date()):
        raise ValueError("NDXBots 需要已完成交易日的日線。")
    signal, execution = day.date().isoformat(), pd.Timestamp(execution_date).date().isoformat()
    if execution != calendar.following(signal):
        raise ValueError("NDXBots 的執行日必須是訊號日之後的下一個交易日。")
    verified_close = 780 if execution in calendar.EARLY else 960
    if close_minute is not None and close_minute != verified_close:
        raise ValueError("NDXBots 的收市時間與美股交易日曆不一致。")
    if not isinstance(roster, Mapping) or str(roster.get("as_of")) != signal:
        raise ValueError("股票名單快照與訊號日期不一致。")
    members = {_code(s) for s in roster["symbols"]}
    root = Path(__file__).resolve().parents[1]
    settings = replace(load_settings(), data_root=root / "engine/data")
    benchmark = settings.benchmark
    if not members or benchmark in members:
        raise ValueError("需要股票聯集，QQQ 只能用作基準。")
    illustrative = account is None
    account = ({"cash": settings.initial_cash, "nav": settings.initial_cash, "positions": {}}
               if illustrative else account)
    account_id = account.get("acc_id", 1)
    positions = {_code(symbol): qty for symbol, qty in account["positions"].items() if qty}
    required = members | {benchmark} | set(positions)
    fields = {"date", "code", "open", "high", "low", "close", "raw_close", "volume"}
    if not isinstance(panel, pd.DataFrame) or not fields.issubset(panel.columns):
        raise ValueError("日線缺少調整 OHLC、原始收市價或成交量。")
    history = panel.copy()
    history["date"] = pd.to_datetime(history.date, errors="raise").dt.normalize()
    history["code"] = history.code.map(_code)
    history = history.loc[history.date.le(day) & history.code.isin(required)].copy()
    if history.duplicated(["date", "code"]).any():
        raise ValueError("同一股票在同一交易日有重複日線。")
    today = history.loc[history.date.eq(day)].set_index("code")
    missing = required - set(today.index)
    if missing:
        raise ValueError(f"日線缺少 {len(missing)} 檔於 {signal} 的收市資料：" + ", ".join(sorted(missing)[:12]))
    price_fields = ["open", "high", "low", "close", "raw_close"]
    price = history[price_fields].to_numpy(dtype=float)
    volume = history.volume.to_numpy(dtype=float)
    if (not np.isfinite(price).all() or np.any(price <= 0) or not np.isfinite(volume).all()
            or np.any(volume < 0) or (history.low > history[["open", "close"]].min(axis=1)).any()
            or (history.high < history[["open", "close"]].max(axis=1)).any()):
        raise ValueError("日線價格、成交量或高低價無效。")
    benchmark_sessions = history.loc[history.code.eq(benchmark), "date"]
    if len(benchmark_sessions) < 252:
        raise ValueError("QQQ 日線不足 252 個交易日，無法暖機。")
    if not history.date.isin(benchmark_sessions).all():
        raise ValueError("股票交易日與基準日曆不一致。")

    # A departed holding still has to be priced and may need a native exit. Its
    # data must not enter the active universe's cross-sectional ranking.
    ranking_history = history.loc[history.code.isin(members | {benchmark})]
    factors = compute_factor_table(ranking_history, benchmark, hurst_calculator=hurst_batched)
    scored = build_score_table(factors, settings)
    at_signal = scored.loc[scored.date.eq(day)].copy()
    latest_factors = factors.loc[factors.date.eq(day) & factors.code.isin(members)].set_index("code")
    ready = latest_factors[["my_ma200_slope_atr","my_efficiency_21","my_ma50_gap",
                            "my_struct_gap","my_atr_pct_20"]].notna().all(axis=1)
    short_history = sorted(members - set(ready.index[ready]))
    selected = []
    for row in at_signal.loc[at_signal.in_hold].sort_values(["combo_rank","code"]).itertuples():
        selected.append({"symbol":row.code.removeprefix("US."), "side":row.side,
                         "rank":None if pd.isna(row.combo_rank) else int(row.combo_rank),
                         "score":float(row.long_score if row.side == "long" else row.short_score)})
    if regime is None:
        # Recompute the native Nasdaq breadth, crowding and lagged leverage
        # actuator. Extra S&P names are in the ranking, not the NDX regime mask.
        forward_inputs = root / "data/ndxbots_market/regime_inputs"
        leverage_settings = (replace(settings, data_root=forward_inputs)
                             if (forward_inputs / "meta/finra_margin_debt.csv").is_file() else settings)
        regime = compute_regime(ranking_history, settings, leverage_settings=leverage_settings)
    snapshot = dict(env="SIMULATE", acc_id=account_id, nav=account["nav"], cash=account["cash"],
                    positions=positions, orders=account.get("orders", []))
    plan = build_plan(settings, acc_id=account_id, signal_date=signal, execution_date=execution,
                      close_minute=verified_close, snapshot=snapshot, raw_closes=today.raw_close.to_dict(),
                      previous_state=previous_state, panel=history, factors=factors, scored=scored, regime=regime)
    current_regime = regime.loc[pd.to_datetime(regime.date).eq(day)] if "date" in regime else pd.DataFrame()
    state = current_regime.iloc[0] if not current_regime.empty else {}
    diagnostic = {key:state.get(key) for key in ("regime_data_reason", "membership_source", "leverage_source")}
    return dict(strategy="NDXBots", signal_date=signal, execution_date=execution,
                universe_count=len(members), quoted_count=len(members), factor_ready_count=int(ready.sum()),
                eligible_count=int(at_signal.eligible.sum()), selected=selected,
                short_history_symbols=[s.removeprefix("US.") for s in short_history],
                benchmark=benchmark, membership_observed_at=roster.get("membership_observed_at"),
                history_start=benchmark_sessions.min().date().isoformat(),
                account_basis="illustrative_cash" if illustrative else "provided",
                plan=plan, regime=diagnostic, preview_only=True)
