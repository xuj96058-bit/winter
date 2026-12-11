"""Run comparable date and trading-cost scenarios on one archived Winter dataset."""
from bisect import bisect_left
from datetime import date
from pathlib import Path

from . import portfolio_draft, qlib_portfolio_data, qlib_ranking
from .qlib_worker_io import run_worker


MAX_SCENARIOS = 8
_FIELDS = {"name", "start_date", "end_date", "commission_bps", "slippage_bps"}


def _iso(value, label):
    if type(value) is date:
        return value.isoformat()
    if isinstance(value, str):
        try:
            if value == date.fromisoformat(value).isoformat():
                return value
        except ValueError:
            pass
    raise ValueError(f"{label} 須為 YYYY-MM-DD 日期 / Expected a YYYY-MM-DD date.")


def _coverage(bars, rule):
    calendar = [r["date"] for r in bars["SPY"]]
    windows = list(qlib_ranking.decision_windows(calendar, rule))
    if not windows:
        raise ValueError(f"行情不足以計算 {rule['lookback_sessions']} 日升幅並在下個調倉日成交。 / "
                         "Insufficient history for the specified lookback and a subsequent rebalance.")
    middle = len(windows) // 2
    return {"history_start": calendar[0], "first_trade_date": windows[0][2], "last_date": calendar[-1],
            "rebalance_dates": [trade for _, _, trade in windows],
            "split_first_end": windows[middle][1] if middle else None,
            "split_second_start": windows[middle][2] if middle else None}


def metadata(*, as_of=None, strategy=None):
    cutoff = date.today().isoformat() if as_of is None else _iso(as_of, "截至日期")
    bars, _ = qlib_portfolio_data.load_portfolio_data(cutoff)
    return _coverage(bars, qlib_ranking.normalize_strategy(strategy))


def _validate(scenarios, bars):
    if not isinstance(scenarios, list) or not 1 <= len(scenarios) <= MAX_SCENARIOS:
        raise ValueError("請提供 1 至 8 個情境。 / Supply one to eight scenarios.")
    checked = []
    names = set()
    for i, row in enumerate(scenarios, 1):
        if not isinstance(row, dict) or row.keys() - {"strategy"} != _FIELDS:
            raise ValueError(f"情境 {i} 須包含名稱、起訖日、佣金及滑價。 / Invalid scenario fields.")
        if not isinstance(row["name"], str) or not row["name"].strip():
            raise ValueError(f"請為情境 {i} 命名。 / Enter a scenario name.")
        name = row["name"].strip()
        if name.casefold() in names:
            raise ValueError(f"{name}：情境名稱重複。 / Duplicate scenario name.")
        names.add(name.casefold())
        start = _iso(row["start_date"], name)
        end = _iso(row["end_date"], name)
        if start > end:
            raise ValueError(f"{name}：開始日須早於或等於結束日。 / Start must be on or before end.")
        if "strategy" in row and not isinstance(row["strategy"], dict):
            raise ValueError(f"{name}：請提供排名規則。 / Expected a strategy object.")
        rule = qlib_ranking.normalize_strategy(row.get("strategy"))
        coverage = _coverage(bars, rule)
        days = coverage["rebalance_dates"]
        low = coverage["first_trade_date"] if rule == qlib_ranking.DEFAULT else coverage["history_start"]
        high = coverage["last_date"]
        if start < low or end > high:
            raise ValueError(f"{name}：可回測範圍 / Available backtest dates: {low} – {high}.")
        first_entry = bisect_left(days, start)
        if first_entry == len(days) or days[first_entry] > end:
            raise ValueError(f"{name}：所選期間沒有符合暖身期的調倉日。 / "
                             f"Choose a period containing an eligible {rule['rebalance']} entry session.")
        for key in ("commission_bps", "slippage_bps"):
            val = row[key]
            if type(val) not in (int, float) or not 0 <= val <= 100:
                raise ValueError(f"{name}：單邊佣金和滑價各須為 0 至 100 基點。 / "
                                 "Commission and slippage must each be 0–100 bps per side.")
        normalized = dict(name=name, start_date=start, end_date=end, commission_bps=float(row["commission_bps"]),
                          slippage_bps=float(row["slippage_bps"]))
        if rule != qlib_ranking.DEFAULT:
            normalized["strategy"] = rule
        checked.append(normalized)
    return checked


def validate_scenarios(scenarios, *, as_of=None):
    """Validate the exact archive-bound draft without executing a Qlib trade."""
    cutoff = date.today().isoformat() if as_of is None else _iso(as_of, "截至日期")
    bars, _ = qlib_portfolio_data.load_portfolio_data(cutoff)
    return _validate(scenarios, bars)


def run_scenarios(scenarios, *, as_of=None):
    cutoff = date.today().isoformat() if as_of is None else _iso(as_of, "截至日期")
    bars, sources = qlib_portfolio_data.load_portfolio_data(cutoff)
    checked = _validate(scenarios, bars)
    preset = portfolio_draft.make_spec()
    result = run_worker(Path(__file__).with_name("qlib_scenarios_worker.py"),
                        {"bars": bars, "initial_cash": preset["initial_cash"], "scenarios": checked})
    version = qlib_ranking.VERSION if any("strategy" in row for row in checked) else portfolio_draft.METHOD
    return dict(result, strategy_version=version, initial_cash=preset["initial_cash"],
                as_of=cutoff, history_sources=sources)
