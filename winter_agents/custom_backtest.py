"""Execute confirmed daily-price rules with Winter's existing long-only accounting engine."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import math
import operator
import sys

from . import a1, a3
from .output_language import wording
from .rule_expression import evaluate_expression, required_fields
from .strategy_rules import describe_condition, validate_spec


_COMPARE = {"gt": operator.gt, "gte": operator.ge, "lt": operator.lt, "lte": operator.le}


def _ema(values, length):
    """Seed the EMA with its first fully observed SMA, then update on each close."""
    output = [None] * len(values)
    seed = []
    ema = None
    alpha = 2 / (length + 1)
    for i, value in enumerate(values):
        if value is None:
            continue
        if ema is None:
            seed.append(value)
            if len(seed) < length:
                continue
            ema = math.fsum(seed) / length
        else:
            ema += alpha * (value - ema)
        output[i] = ema
    return output


def _histogram(closes, rule):
    fast = _ema(closes, rule["fast"])
    slow = _ema(closes, rule["slow"])
    line = [a - b if b is not None else None for a, b in zip(fast, slow, strict=True)]
    signal = _ema(line, rule["signal"])
    return [a - b if b is not None else None for a, b in zip(line, signal, strict=True)]


def _condition(rule, days, closes, benchmark):
    """Yield the observations that satisfy the condition on its confirmation day."""
    hits = {}
    if rule["kind"] == "relative_return":
        lookback = rule["lookback"]
        threshold = Decimal(str(rule["threshold_pp"]))
        for i in range(lookback, len(days)):
            j = i - lookback
            asset_now, asset_old, ref_now, ref_old = (Decimal(str(value)) for value in
                (closes[i], closes[j], benchmark[i], benchmark[j]))
            # Compare the two gross returns by cross-multiplication so exactly 5pp
            # does not accidentally clear a strict 5pp hurdle through float round-off.
            spread = 100 * (asset_now * ref_old - ref_now * asset_old)
            denominator = asset_old * ref_old
            if _COMPARE[rule["op"]](spread, threshold * denominator):
                hits[days[i]] = {"from": days[j], "close": closes[i], "prior_close": closes[j],
                                 "spy_close": benchmark[i], "spy_prior_close": benchmark[j],
                                 "excess_pp": float(spread / denominator), "threshold_pp": float(threshold)}
        return lookback, hits
    if rule["kind"] == "sma_cross":
        fast, slow = rule["fast"], rule["slow"]
        prefix = [Decimal(0)]
        for close in closes:
            prefix.append(prefix[-1] + Decimal(str(close)))
        previous = None
        for i in range(slow - 1, len(days)):
            fast_sum = prefix[i + 1] - prefix[i + 1 - fast]
            slow_sum = prefix[i + 1] - prefix[i + 1 - slow]
            difference = fast_sum * slow - slow_sum * fast
            short_avg, long_avg = float(fast_sum / fast), float(slow_sum / slow)
            if previous is not None:
                up = previous[0] <= 0 < difference
                down = previous[0] >= 0 > difference
                if (rule["direction"] == "above" and up) or (rule["direction"] == "below" and down):
                    hits[days[i]] = {"previous_date": days[i - 1], "previous_fast": previous[1],
                                     "previous_slow": previous[2], "fast": short_avg, "slow": long_avg}
            previous = difference, short_avg, long_avg
        return slow, hits
    if rule["kind"] != "macd_divergence":
        raise ValueError("Unknown confirmed rule type")
    osc = _histogram(closes, rule)
    width = rule["pivot"]
    bullish = rule["direction"] == "bullish"
    previous = None
    warmup = rule["slow"] + rule["signal"] - 2
    for i in range(max(warmup + width, 2 * width), len(days)):
        pivot = i - width
        price = closes[pivot]
        others = closes[pivot - width:pivot] + closes[pivot + 1:i + 1]
        is_pivot = price < min(others) if bullish else price > max(others)
        if not is_pivot:
            continue
        if previous is not None:
            diverging = (price < closes[previous] and osc[pivot] > osc[previous] if bullish else
                         price > closes[previous] and osc[pivot] < osc[previous])
            if diverging and not math.isclose(osc[pivot], osc[previous], rel_tol=1e-12, abs_tol=1e-12):
                hits[days[i]] = {"previous_pivot_date": days[previous], "previous_pivot_close": closes[previous],
                                 "previous_histogram": osc[previous], "pivot_date": days[pivot],
                                 "pivot_close": price, "histogram": osc[pivot], "confirmed_on": days[i]}
        previous = pivot
    return max(warmup + width, 2 * width), hits


def _evaluation_days(days, frequency, cutoff):
    if frequency == "daily":
        return {day: datetime.combine(date.fromisoformat(day), time(16), a3.NY) for day in days}
    # The final close in a week is evaluated on Saturday. A truncated archive
    # ending before Friday cannot establish that its final session closed the week.
    out = {}
    for i, value in enumerate(days):
        day = date.fromisoformat(value)
        saturday = day + timedelta(days=5 - day.weekday())
        if saturday.isoformat() > cutoff:
            continue
        if i + 1 < len(days):
            if days[i + 1] <= saturday.isoformat():
                continue
        elif day.weekday() != 4:
            continue
        out[value] = datetime.combine(saturday, time(12), a3.NY)
    return out


def _period(engine, spec, sessions, bars, decisions, entry_hits, exit_hits, cutoff, initial_cash=100000.):
    """Each window starts flat. Confirmed indicator history is shared across windows."""
    start, end = sessions[0], sessions[-1]
    symbol = spec["symbol"]
    ledger_end = end
    if end in decisions:
        ledger_end = min(cutoff, max(end, decisions[end].date().isoformat()))
    config = engine.BacktestConfig(start_date=start, end_date=ledger_end, initial_cash=initial_cash,
                                   target_weight=spec["target_pct"] / 100,
                                   commission_bps=spec["commission_bps"], slippage_bps=spec["slippage_bps"])
    cycles, signals = [], []
    holding = False
    for day in sessions:
        when = decisions.get(day)
        if when is None:
            continue
        hit = (exit_hits if holding else entry_hits).get(day)
        if hit is None:
            continue
        side = "sell" if holding else "buy"
        cycle_id = f"custom-{symbol}-{day}-{side}"
        signals.append({"date": day, "decision_at": when.isoformat(), "side": side,
                        "cycle_id": cycle_id, "details": hit})
        cycles.append({"cycle_id": cycle_id, "as_of": when.isoformat(), "status": "completed",
                       "candidates": [{"proxy": symbol, "direction": "underweight" if holding else "overweight"}]})
        # This single-asset engine buys fractional shares at the next available
        # open. There is exactly one close per session before the following open.
        holding = not holding
    series = {s: [rows[day] for day in sessions] for s, rows in bars.items()}
    result = engine.simulate_portfolio(series, cycles, config=config, _universe=(symbol,))
    benchmark = engine.buy_and_hold_benchmark(series, "SPY", config=config)
    return {"start": start, "end": end, "sessions": len(sessions), "metrics": result["metrics"],
            "benchmark_return_pct": benchmark["metrics"]["return_pct"], "signals": signals,
            "fills": result["trades"], "pending_orders": result["pending_orders"], "holdings": result["holdings"],
            "cash": result["cash"], "dividend_receivable": result["dividend_receivable"],
            "dividends": result["dividends"], "orders": result["orders"],
            "nav": [{"date": x["date"], "strategy": x["nav"], "benchmark": y["nav"]}
                    for x, y in zip(result["daily_nav"], benchmark["daily_nav"], strict=True)],
            "protocol": result["protocol"]}


def run_custom_backtest(spec, *, as_of, draft_job_id, progress=None, output_language="zh-Hant",
                        source_report=None, report_basis=None, report_idea=None, autonomous=False,
                        initial_cash=100000., full_only=False):
    spec = validate_spec(spec)
    t = wording(output_language)
    if not isinstance(draft_job_id, str) or not draft_job_id.strip():
        raise ValueError(t("缺少已確認的規則草稿。", "Missing the confirmed rule draft."))
    as_of = date.fromisoformat(as_of).isoformat()
    cutoff = min(as_of, spec.get("end_date", as_of))
    symbol = spec["symbol"]
    if progress:
        progress(t("策略開發經理正在以已確認條件核對本機日線。", "The strategy development manager is checking local daily bars against the confirmed rules."))
    fields = {field for side in ("entry", "exit") if spec[side]["kind"] == "expression"
              for field in required_fields(spec[side]["expr"])}
    extras = sorted(fields & {"high", "low", "volume"})
    bars, provenance = {}, []
    for ticker in dict.fromkeys((symbol, "SPY")):
        options = {"extra_fields": extras} if extras and ticker == symbol else {}
        bars[ticker], meta = a3._history(ticker, cutoff, output_language, **options)
        if not bars[ticker]:
            raise ValueError(t(f"{ticker} 在截止日期前沒有可用行情。", f"No {ticker} prices are available before the cutoff."))
        provenance.append(meta)
    start = max(min(rows) for rows in bars.values())
    end = min(max(rows) for rows in bars.values())
    days = sorted(day for day in bars[symbol] if start <= day <= end)
    if days != sorted(day for day in bars["SPY"] if start <= day <= end):
        raise ValueError(t("標的與 SPY 在共同期間有缺失交易日。", "There are missing sessions within the shared price history."))
    closes = [bars[symbol][day]["close"] for day in days]
    benchmark = [bars["SPY"][day]["close"] for day in days]
    columns = {field: [bars[symbol][day][field] for day in days] for field in fields - {"weekday", "spy_close", "close"}}
    columns.update(close=closes, spy_close=benchmark)
    def condition(side):
        rule = spec[side]
        if rule["kind"] == "expression":
            return evaluate_expression(rule["expr"], days, columns)
        return _condition(rule, days, closes, benchmark)
    entry_warmup, entry_hits = condition("entry")
    exit_warmup, exit_hits = condition("exit")
    first = max(entry_warmup, exit_warmup)
    sessions = [day for day in days[first:] if day >= spec.get("start_date", start)]
    if not sessions:
        raise ValueError(t("指定區間在暖身後沒有交易日。", "No trading sessions remain after warm-up."))
    if len(sessions) < 2 and not full_only:
        raise ValueError(t("本機行情在指定區間及指標暖身後不足兩個交易日。", "Fewer than two sessions remain after the requested dates and indicator warm-up."))
    if str(a1.ENGINE / "src") not in sys.path:
        sys.path.insert(0, str(a1.ENGINE / "src"))
    from early_winter import sector_backtest as engine

    decisions = _evaluation_days(days, spec["frequency"], cutoff)
    split = max(1, int(len(sessions) * .70))
    def run(window):
        return _period(engine, spec, window, bars, decisions, entry_hits, exit_hits, cutoff, initial_cash)
    if full_only:
        return {"full": run(sessions), "history_sources": provenance}
    train, holdout, full = run(sessions[:split]), run(sessions[split:]), run(sessions)
    metrics = holdout["metrics"]
    summary = t(f"{symbol} 已確認規則完成本機回測。全期 {full['sessions']} 個交易日，"
                f"{len(full['signals'])} 次訊號、{len(full['fills'])} 筆成交，扣成本回報 {full['metrics']['return_pct']:+.2f}%。",
                f"The confirmed {symbol} strategy produced {len(full['signals'])} signals and {len(full['fills'])} fills "
                f"over {full['sessions']} sessions, returning {full['metrics']['return_pct']:+.2f}% after costs.")
    if autonomous:
        summary = t(f"{symbol} 歷史回測涵蓋 {full['sessions']} 個交易日，扣成本回報 {full['metrics']['return_pct']:+.2f}%。",
                    f"The {symbol} backtest covered {full['sessions']} sessions and returned {full['metrics']['return_pct']:+.2f}% after costs.")
    markdown = [summary, "",
                t("買入條件　", "Buy when ") + describe_condition(spec["entry"], output_language), "",
                t("賣出條件　", "Sell when ") + describe_condition(spec["exit"], output_language), "",
                t("| 期間 | 日期 | 扣成本回報 | SPY 買入持有 | 最大回撤 | 成交數 |",
                              "| Window | Dates | Net return | SPY buy and hold | Max drawdown | Fills |"),
                "|---|---|---:|---:|---:|---:|"]
    for label, period in ((t("前段", "First 70%"), train), (t("後段留出", "Final 30%"), holdout),
                          (t("全期連續", "Full period"), full)):
        m = period["metrics"]
        markdown.append(f"| {label} | {period['start']} – {period['end']} | {m['return_pct']:+.2f}% | "
                        f"{period['benchmark_return_pct']:+.2f}% | {m['max_drawdown_pct']:.2f}% | {m['trade_count']} |")
    markdown.extend(["", t(f"每個區間都以 {initial_cash:,g} 美元現金起步。入場目標倉位為 {spec['target_pct']:g}%，每邊佣金 {spec['commission_bps']:g} 基點、滑價 {spec['slippage_bps']:g} 基點。"
                           "收市確認訊號後，於下一交易日開市成交。"
                           "期末持倉按收市價計值，最後一日的訊號如無後續行情會保留為待成交。",
                           f"Each window starts with US${initial_cash:,g} in cash. Entry targets {spec['target_pct']:g}% of NAV, with {spec['commission_bps']:g} bps commission and {spec['slippage_bps']:g} bps slippage per side. "
                           "Signals use completed closes and fill at the next session open. "
                           "Open holdings are marked to the final close. Signals lacking a subsequent open remain pending.")])
    rule_hash = a1._digest(spec)
    if source_report:
        markdown.extend(["", t(f"來源研報的資料截至 {source_report['as_of']}。以上成交是已確認規則在所列歷史區間的模擬結果。",
                               f"The source report used data as of {source_report['as_of']}. "
                               "These fills simulate the confirmed rules over the historical dates shown.")])
        if report_basis == "price_trend":
            markdown.append(t("讀者選用了價格趨勢代理。這段回測衡量該價格訊號的表現。估值、盈利或公告的影響需要相應的歷史資料另行驗證。",
                              "The reader selected a price-trend proxy. This test measures that price signal. "
                              "Valuation, earnings or announcement effects require separate historical data."))
    artifact = {"type": "backtest", "strategy_version": "custom_rules_v1", "rule_source": "assistant_historical_draft" if autonomous else "confirmed_draft",
                "rule_spec": spec, "rule_hash": rule_hash, "draft_job_id": draft_job_id,
                "title": t(f"{symbol} 自訂策略回測", f"{symbol} custom strategy backtest"),
                "symbol": symbol, "as_of": as_of, "summary": summary, "markdown": "\n".join(markdown),
                "history_sources": provenance, "metrics": metrics, "train": train, "holdout": holdout, "full": full,
                "target_pct": spec["target_pct"], "commission_bps": spec["commission_bps"],
                "slippage_bps": spec["slippage_bps"], "output_language": output_language}
    if source_report:
        artifact.update(report_context=deepcopy(source_report), report_job_id=source_report["job_id"],
                        report_id=source_report["report_id"], report_revision_id=source_report["revision_id"])
        if report_basis:
            artifact["report_basis"] = report_basis
        if report_idea is not None:
            artifact["report_idea"] = report_idea
    artifact["revision_id"] = a1._digest(artifact)
    artifact["id"] = "A3-" + artifact["revision_id"][:20]
    return artifact
