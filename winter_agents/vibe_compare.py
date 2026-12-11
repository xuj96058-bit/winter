"""Paired, point-in-time ETF experiments. Never writes to strategy or trading records."""
import hashlib
import json
import math
from pathlib import Path

import pandas as pd

from . import a1, a3, gs_quant_risk, qlib_ranking, vibe_factors
from .qlib_worker_io import run_worker
from .vibe_reports import history, load, save


def _closes(symbol, through, sha):
    # Yahoo quote.close (not adjclose) is expressed on the final split basis.
    # Trades still start after the last split. Use pre-split rows only for
    # warmup and fail closed on a discontinuity suggesting raw as-traded prices.
    raw = (a1.PRIVATE / "sector_price_cache" / f"{symbol}.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError(gs_quant_risk._MISMATCH)
    chart = json.loads(raw)["chart"]["result"][0]
    close = chart["indicators"]["quote"][0]["close"]
    values = {}
    for stamp, price in zip(chart["timestamp"], close, strict=True):
        day = a3._day(stamp)
        if day > through:
            continue
        if day in values or type(price) not in (int, float) or not math.isfinite(price) or price <= 0:
            raise ValueError(f"{symbol} {day} 收盤價無效。 / Invalid close.")
        values[day] = price
    days = sorted(values)
    for split in chart.get("events", {}).get("splits", {}).values():
        day = a3._day(split["date"])
        if day < days[0]:
            continue
        if day not in values:
            raise ValueError(gs_quant_risk._MISMATCH)
        idx = days.index(day)
        if idx and (split.get("splitRatio") != "2:1" or
                    abs(values[day] / values[days[idx - 1]] - 1) > 0.15):
            raise ValueError(f"{symbol} 拆股前後價格未通過檢查。 / Unverified split basis.")
    return values


def _panel(prepared, fields, sha, extend):
    days, symbols = prepared["days"], prepared["symbols"]
    if extend:
        series = {s: _closes(s, days[-1], sha[s]) for s in [*symbols, "SPY"]}
        first = max(min(v) for v in series.values())
        dates = sorted(d for d in series["SPY"] if d >= first)
        if (dates[-len(days):] != days or
                any(sorted(d for d in v if d >= first) != dates for v in series.values())):
            raise ValueError(gs_quant_risk._MISMATCH)
        return {"close": pd.DataFrame({s: [series[s][d] for d in dates] for s in symbols},
                                      index=pd.to_datetime(dates))}
    data = dict(prepared["data"])
    extras = fields & {"high", "low"}
    if extras:
        for s in symbols:
            bars, source = a3._history(s, days[-1], extra_fields=tuple(sorted(extras | {"volume"})))
            if source["sha256"] != sha[s]:
                raise ValueError(gs_quant_risk._MISMATCH)
            data[s] = bars
    needed = (fields | {"close"}) - {"returns"}
    panel = {k: pd.DataFrame({s: [data[s][d][k] for d in days] for s in symbols},
                             index=pd.to_datetime(days)) for k in sorted(needed)}
    if "returns" in fields:
        panel["returns"] = panel["close"].pct_change(fill_method=None)
        panel = {k: df.iloc[1:] for k, df in panel.items()}
    return {k: df for k, df in panel.items() if k in fields}


def compare(result, row, factor_id, direction="strongest"):
    if direction not in ("strongest", "weakest"):
        raise ValueError("排名方向無效。 / Invalid factor direction.")
    if result.get("id") != "QC-" + a1._digest({k: v for k, v in result.items() if k not in ("id", "created_at")}):
        raise ValueError(gs_quant_risk._MISMATCH)
    prepared = gs_quant_risk.prepare(result, row)
    meta = next((m for m in vibe_factors.active_catalog() if m["id"] == factor_id), None)
    if meta is None:
        raise ValueError("找不到因子。 / Unknown factor ID.")
    missing = vibe_factors.missing_inputs(meta)
    if missing:
        raise ValueError("缺少因子資料 / Missing inputs · " + ", ".join(missing))
    fields = vibe_factors.required_fields(meta)
    warmup = meta["min_warmup_bars"]
    sha = gs_quant_risk._fingerprints(result["history_sources"])
    decisions = prepared["decisions"]
    extend = fields == {"close"} and prepared["days"].index(decisions[0]["signal_date"]) + 1 < warmup
    panel = _panel(prepared, fields, sha, extend)
    dates = next(iter(panel.values())).index.strftime("%Y-%m-%d").tolist()
    usable = set(dates[warmup - 1:])
    ready = [d for d in decisions if d["signal_date"] in usable]
    if not ready:
        raise ValueError(f"因子需 {warmup} 日行情。此情境沒有足夠歷史及下一個調倉日，請選較晚結束的情境。 / "
                         f"Need {warmup} bars and a later execution. Choose a later end date.")
    signals = [d["signal_date"] for d in ready]
    scores = vibe_factors.compute(factor_id, panel, signal_dates=signals)
    if list(scores.index.strftime("%Y-%m-%d")) != signals or list(scores.columns) != prepared["symbols"]:
        raise ValueError("因子交易日或代碼不符。 / Factor panel mismatch.")
    scores.index = signals
    for date, values in scores.iterrows():
        if not all(math.isfinite(x) for x in values):
            raise ValueError(f"{date} 部分 ETF 沒有有效分數，已停止比較。 / Missing scores. Comparison stopped.")
    if scores.nunique(axis=1).max() == 1:
        raise ValueError("所有排名日全部同分，無法比較。 / No variation across ETFs on any signal date.")
    rule = qlib_ranking.normalize_strategy(row.get("strategy"))
    request = dict(bars=prepared["data"], strategy=rule, initial_cash=result["initial_cash"],
                   start_date=ready[0]["trade_date"], end_date=row["end"],
                   commission_bps=row["commission_bps"], slippage_bps=row["slippage_bps"],
                   scores=scores.to_dict("index"), direction=direction)
    book = run_worker(Path(__file__).with_name("vibe_book_worker.py"), request, isolated=True)
    if (book["original"]["rankings"] != ready or book["start"] != request["start_date"]
            or book["end"] != row["end"] or book["qlib_version"] != result["qlib_version"]):
        raise ValueError(gs_quant_risk._MISMATCH)
    if len(ready) == len(decisions):
        key = qlib_ranking.book_keys(rule)[0]
        expected = row["strategies"][key]["metrics"]["ending_nav"]
        if not math.isclose(expected, book["original"]["metrics"]["ending_nav"], rel_tol=1e-10):
            raise ValueError(gs_quant_risk._MISMATCH)
    book["protocol"]["original_score"] = book["protocol"].pop("score")
    book["protocol"]["factor_score"] = factor_protocol(meta)
    return save(dict(book, strategy=rule, skipped=len(decisions)-len(ready), direction=direction,
                     factor_id=factor_id, metadata=meta, vibe_version="0.1.20", source_sha256=sha,
                     source_details=result["history_sources"], scenario=row["name"], comparison_id=result["id"],
                     original_start=row["start"], warmup_start=dates[0], as_of=result["as_of"],
                     adjusted_warmup=dates[0] < prepared["days"][0], research_only=True))


def factor_protocol(meta):
    if meta.get("zoo") == "custom":
        return "Winter local formula on trailing closing prices. Ties use ascending ticker."
    return "Alpha Zoo on each signal-close prefix. Ties use ascending ticker."
