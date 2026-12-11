"""Run Winter's native NDXBots research strategy in its own simulated account."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
TABLES = {"curve": "equity", "fills": "fills", "holdings": "holdings", "targets": "target_orders",
          "completion": "completion", "decisions": "decisions"}


def _read_history(path, end):
    table = pd.read_parquet(path)
    table["date"] = pd.to_datetime(table["date"]).dt.normalize()
    return table.loc[table["date"] <= pd.Timestamp(end)].copy()


def _validate(result, panel, settings):
    equity, fills = result["curve"], result["fills"]
    benchmark = panel.loc[panel["code"].eq(settings.benchmark)].set_index("date")["close"].sort_index()
    sessions = benchmark.loc[settings.bt_start:settings.bt_end].index
    if not pd.DatetimeIndex(equity["date"]).equals(sessions):
        raise ValueError("The native ledger does not cover every benchmark session.")
    if abs(float(equity.iloc[0]["equity"]) - settings.initial_cash) > 1e-7:
        raise ValueError("The native account did not open at the specified capital.")
    if not fills.empty and not (pd.to_datetime(fills["date"]) > pd.to_datetime(fills["signal_date"])).all():
        raise ValueError("A T+1 fill predates its eligible trading session.")
    audit = result["audit"]
    if any(audit[name] for name in ("signal_missing_quotes", "execution_missing_quotes", "stale_position_marks",
                                    "execution_failure_rows", "deadline_missed_order_rows")):
        raise ValueError("The native ledger contains an unresolved price or execution failure.")
    if not equity["agent_multiplier"].eq(1.0).all():
        raise ValueError("The independent NDXBots book received an exposure overlay.")
    return benchmark, sessions


def run(out, *, start="2025-01-01", end="2025-06-30", capital=100000.0, desk=None):
    """Write into a new directory, then return its JSON-compatible completion receipt."""
    from early_winter.runner import clean_json, sha256, verify_inputs, write_json
    from ndxbots.config import load_settings
    from ndxbots.backtest.engine import run_backtest
    from ndxbots.backtest.intraday import IncompleteExecutionError, run_intraday_backtest
    from ndxbots.backtest.intraday_prices import IntradayPriceStore
    from ndxbots.strategy.scores import build_score_table

    target = Path(out).resolve()
    if target.exists():
        raise FileExistsError(f"Choose a new output directory: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    data = ROOT / "engine/data"
    manifest = verify_inputs(data)
    scope = manifest["scope"]
    if not (pd.Timestamp(scope["backtest_start"]) <= pd.Timestamp(start) <= pd.Timestamp(end)
            <= pd.Timestamp(scope["backtest_end"])):
        raise ValueError("Requested dates are outside the frozen market snapshot.")
    settings = replace(load_settings(), data_root=data, intraday_root=data / "intraday/kline",
                       bt_start=start, bt_end=end, initial_cash=capital)
    panel = _read_history(data / "panel/daily.parquet", end)
    factors = _read_history(data / "factors/daily.parquet", end)
    store = IntradayPriceStore(settings.intraday_root)
    if desk is None:
        from .local_trading_desk import LocalTradingDesk
        desk = LocalTradingDesk("ndxbots", mode="historical")
    request = dict(start=start, end=end, initial_cash=capital, benchmark=settings.benchmark,
                   policy="native_ndxbots", exposure_overlay=False)
    scored = None

    def score():
        nonlocal scored
        scored = build_score_table(factors, settings)
        return dict(status="completed", counts={"scored_rows":len(scored)}, score_rows=len(scored), factors=list(settings.strategy_factors),
                    data_manifest_sha256=sha256(data / "manifest.json"))

    strategy = desk.call("A3", "strategy.run_ndxbots", request, score)
    result = None
    strict_error = None
    benchmark = sessions = None

    def match():
        nonlocal result, strict_error, benchmark, sessions
        try:
            result = run_backtest(settings, panel, factors, scored=scored, minute_store=store)
        except IncompleteExecutionError as exc:
            # Winter's native constrained policy rejects unfunded additions and retains fully
            # funded obligations. Other data and execution failures still abort the run.
            strict_error = str(exc)
            result = run_intraday_backtest(settings, panel, factors, scored, minute_store=store,
                                           completion_policy="constrained")
        benchmark, sessions = _validate(result, panel, settings)
        return dict(status="completed", counts={"fills":len(result["fills"]), "sessions":len(result["curve"])},
                    fills=len(result["fills"]), sessions=len(result["curve"]),
                    final_equity=float(result["curve"].iloc[-1]["equity"]))

    execution = desk.call("Execution", "execution.match_ndxbots", dict(request, score_rows=strategy["score_rows"]), match)
    equity, fills = result["curve"], result["fills"]
    last = equity.iloc[-1]
    marked = float(last["equity"])
    drawdown = equity["equity"] / equity["equity"].cummax() - 1
    summary = dict(strategy="NDXBots native T+1", trace_id=desk.trace_id, start=start, end=end,
                   first_session=str(sessions[0].date()), last_session=str(sessions[-1].date()),
                   sessions=len(sessions), initial_cash=capital, ending_equity_usd=marked, pnl_usd=marked-capital,
                   net_return=marked/capital-1, max_drawdown=float(drawdown.min()), ending_cash=float(last["cash"]),
                   fills=len(fills), fill_days=int(fills["date"].nunique()), fees_usd=float(fills["cost"].sum()),
                   traded_names=sorted(fills["code"].unique()), qqq_first_session_close_return=float(
                       benchmark.loc[sessions[-1]]/benchmark.loc[sessions[0]]-1),
                   qqq_previous_close_return=float(benchmark.loc[sessions[-1]]/benchmark.loc[benchmark.index < sessions[0]].iloc[-1]-1),
                   strict_contract_error=strict_error, completion_policy=result["audit"]["completion_policy"],
                   warmup_since=str(panel["date"].min().date()), manifest_sha256=strategy["data_manifest_sha256"],
                   instrument_data_source="Futu OpenD daily QFQ and native five-minute regular-session bars, Winter frozen research snapshot",
                   price_basis="Unadjusted five-minute bars are scaled by adjusted daily open divided by native first open, in research units.",
                   department_routes=getattr(desk, "routes", {}),
                   limitations=["2025 data were used during earlier rule research; this is not an independent holdout.",
                                "Archived stock universe and adjusted prices are not a fully point-in-time reconstruction.",
                                "FINRA release lags are estimated. Research units are fractional, with no borrowing fee, margin or taxes.",
                                "Short proceeds can be reused subject to native cash and holding constraints.",
                                "The last session marks open inventory at its closing price."],
                   native_config=dict(allow_short=settings.allow_short, rebalance_weekdays=settings.rebalance_weekdays,
                                      max_hold=settings.max_hold, cost_bps=settings.cost_bps, hurst_gate_mode=settings.hurst_gate_mode,
                                      strategy_factors=settings.strategy_factors, strategy_quality_weight=settings.strategy_quality_weight,
                                      bt_exec=settings.bt_exec), execution=execution, audit=result["audit"])
    with TemporaryDirectory(dir=target.parent, prefix=".ndxbots-") as scratch:
        artifact = Path(scratch) / "result"
        artifact.mkdir()
        for name, filename in TABLES.items():
            result[name].to_csv(artifact / (filename + ".csv"), index=False)
        write_json(artifact / "summary.json", summary)
        artifact.rename(target)
    return clean_json(summary)

