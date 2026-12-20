"""Execute confirmed daily-price rules with Winter's existing long-only accounting engine."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import math
import operator
import sys

from . import a1, a3
from .output_language import wording
from .rule_expression import evaluate_expression, required_fields
from .strategy_rules import PRICE_EXITS, RISK_EXITS, describe_condition, validate_spec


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


class _RiskExits:
    """Standing sell orders. Each period gets a fresh instance, armed only after an actual fill."""

    def __init__(self, spec, bars):
        self.spec = spec
        self.bars = bars
        self.entry = None

    def on_fill(self, fill):
        if fill["side"] == "sell":
            self.entry = None
            return
        self.entry = self.peak = fill["execution_price"]
        self.bought = self.peak_at = fill["executed_at"]
        self.held = 0

    @staticmethod
    def _level(price, change):
        # Crossing an exact decimal threshold is a hit even if the nearest
        # binary representation of (1 + pct / 100) rounds upward.
        return float(Decimal(str(price)) * (1 + Decimal(str(change)) / 100))

    def evaluate(self, row, *, opening):
        if self.entry is None:
            raise AssertionError("A standing exit must follow a buy")
        if opening:
            if self.held:
                self.entry /= row["split"]
                self.peak /= row["split"]
            self.held += 1
        spec = self.spec
        limits = []
        if "stop_loss_pct" in spec:
            limits.append((self._level(self.entry, -spec["stop_loss_pct"]), "stop_loss"))
        if "trailing_stop_pct" in spec:
            limits.append((self._level(self.peak, -spec["trailing_stop_pct"]), "trailing_stop"))
        target = self._level(self.entry, spec["take_profit_pct"]) if "take_profit_pct" in spec else None
        price, reason, threshold = None, None, None
        precision = "open" if opening else "session"
        if limits or target is not None:
            if opening:
                low = high = row["open"]
            else:
                bar = self.bars[row["date"]]
                low, high = bar["low"], bar["high"]
            # Tighter protective stops are touched first on a continuous
            # decline. If both sides traded, the downside is assumed first.
            if limits:
                stop, kind = max(limits, key=lambda pair: pair[0])
                if low <= stop:
                    threshold, reason = stop, kind
            if reason is None and target is not None and high >= target:
                threshold, reason = target, "take_profit"
            if reason:
                price = row["open"] if opening else threshold
        if not opening and reason is None:
            if self.held == spec.get("max_holding_days"):
                reason, price, precision = "max_holding_days", row["close"], "close"
            elif "trailing_stop_pct" in spec and high > self.peak:
                # A high observed in today's range can affect tomorrow only.
                self.peak, self.peak_at = high, row["close_at"].isoformat()
        if reason is None:
            return None
        return {"exit_reason": reason, "holding_days": self.held, "entry_price": self.entry,
                "armed_at": self.peak_at if reason == "trailing_stop" else self.bought,
                "trigger_price": threshold, "reference_price": price, "time_precision": precision,
                "gap": opening and price != threshold,
                **({"prior_high": self.peak} if reason == "trailing_stop" else {})}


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
    risk = bool(RISK_EXITS.intersection(spec))
    holding = False
    for day in sessions:
        when = decisions.get(day)
        if when is None:
            continue
        # Without protective exits, only the previous signal can change
        # inventory. Otherwise let the ledger select from both candidate sides.
        for selling in ((False, True) if risk else (holding,)):
            hit = (exit_hits if selling else entry_hits).get(day)
            if hit is None:
                continue
            side = "sell" if selling else "buy"
            cycle_id = f"custom-{symbol}-{day}-{side}"
            signals.append({"date": day, "decision_at": when.isoformat(), "side": side,
                            "cycle_id": cycle_id, "details": hit})
            cycles.append({"cycle_id": cycle_id, "as_of": when.isoformat(), "status": "completed",
                           "candidates": [{"proxy": symbol, "direction": "underweight" if selling else "overweight"}]})
            holding = not selling
    series = {s: [rows[day] for day in sessions] for s, rows in bars.items()}
    options = {"_exit_policy": _RiskExits(spec, bars[symbol])} if risk else {}
    result = engine.simulate_portfolio(series, cycles, config=config, _universe=(symbol,), **options)
    if risk:
        candidates = {signal["cycle_id"]: signal for signal in signals}
        signals = []
        for order in result["orders"]:
            cycle_id = order["cycle_id"]
            if cycle_id in candidates:
                signals.append(candidates[cycle_id])
            else:
                signals.append({"date": order["execute_at"][:10], "decision_at": order["decision_at"],
                                "side": "sell", "cycle_id": cycle_id,
                                "details": {k: order[k] for k in ("exit_reason", "trigger_price", "entry_price",
                                            "reference_price", "holding_days", "gap", "time_precision")}})
        result["protocol"].update(standing_exits={k: spec[k] for k in sorted(RISK_EXITS.intersection(spec))},
                                  entry_basis="filled_price_including_slippage_before_commission",
                                  gap_execution="opening_price_before_slippage", same_bar_priority="stop_before_profit",
                                  trailing_basis="entry_and_completed_prior_highs",
                                  intraday_timestamp="session_close_for_accounting_only",
                                  holding_limit="scheduled_close_of_Nth_session_including_entry")
    benchmark_symbol = spec.get("benchmark", "SPY")
    benchmark = engine.buy_and_hold_benchmark(series, benchmark_symbol, config=config)
    reasons = Counter(fill.get("exit_reason", "signal") for fill in result["trades"] if fill["side"] == "sell")
    return {"start": start, "end": end, "sessions": len(sessions), "metrics": result["metrics"],
            "benchmark": benchmark_symbol, "exit_reasons": dict(reasons),
            "benchmark_return_pct": benchmark["metrics"]["return_pct"], "signals": signals,
            "fills": result["trades"], "pending_orders": result["pending_orders"], "holdings": result["holdings"],
            "cash": result["cash"], "dividend_receivable": result["dividend_receivable"],
            "dividends": result["dividends"], "orders": result["orders"],
            "nav": [{"date": x["date"], "strategy": x["nav"], "benchmark": y["nav"]}
                    for x, y in zip(result["daily_nav"], benchmark["daily_nav"], strict=True)],
            "protocol": result["protocol"]}


def _risk_description(spec, full, t):
    names = {"stop_loss": t("止蝕", "Stop loss"), "take_profit": t("止盈", "Take profit"),
             "trailing_stop": t("移動止蝕", "Trailing stop"), "max_holding_days": t("持有上限", "Time limit"),
             "signal": t("賣出訊號", "Exit signal")}
    limits = [f"{label} {spec[key + '_pct']:g}%" for key, label in names.items() if key + "_pct" in spec]
    if "max_holding_days" in spec:
        n = spec["max_holding_days"]
        limits.append(t(f"持有上限 {n} 個交易日", f"Time limit {n} sessions"))
    exits = [f"{names[key]} {count}" for key, count in full["exit_reasons"].items()]
    lines = [t("**風控條件**　", "**Risk limits** · ") + " · ".join(limits),
             t("全期出場次數　", "Full-period exits · ") + (" · ".join(exits) or "0")]
    if PRICE_EXITS.intersection(spec):
        lines.append(t("每個交易日都檢查風控，包括買入當天。以含滑價、未計佣金的入場成交價為基準。"
                       "移動止蝕只採用入場價及此前已完成交易日的最高價。開市已越過門檻時採用開市價，"
                       "其餘按觸發價，再扣滑價及佣金。日線無法確定日內先後次序或成交時間，"
                       "止蝕與止盈同日觸發時先計止蝕，日內觸價以收市時間記帳。",
                       "Limits are checked daily from entry, using the buy fill after slippage and before fees. "
                       "Trailing stops use the entry fill and completed prior highs. Gaps fill at the open, "
                       "other touches at the threshold, before sell-side costs. Daily bars cannot resolve intraday "
                       "timing. When both thresholds trade, stops take priority. Intraday fills are posted at the close."))
    if "max_holding_days" in spec:
        lines.append(t("買入日計作第一個交易日。若未提早出場，持有期屆滿當天按收市價賣出，另計交易成本。",
                       "Entry counts as day one. A position still open on the final permitted session "
                       "is sold at that close, with execution costs."))
    return "\n\n".join(lines)


def run_custom_backtest(spec, *, as_of, draft_job_id, progress=None, output_language="zh-Hant",
                        source_report=None, report_basis=None, report_idea=None, autonomous=False,
                        initial_cash=None, full_only=False):
    from .strategy_market import history

    t = wording(output_language)
    spec = validate_spec(spec if initial_cash is None else dict(spec, initial_cash=initial_cash))
    initial_cash = spec.get("initial_cash", 100000.)
    if not isinstance(draft_job_id, str) or not draft_job_id.strip():
        raise ValueError(t("缺少已確認的規則草稿。", "Missing the confirmed rule draft."))
    as_of = date.fromisoformat(as_of).isoformat()
    cutoff = spec.get("end_date", as_of)
    if cutoff > as_of:
        raise ValueError(t(f"結束日 {cutoff} 晚於資料截止日 {as_of}。",
                           f"The requested end date {cutoff} is after the cutoff {as_of}."))
    symbol = spec["symbol"]
    benchmark = spec.get("benchmark", "SPY")
    if progress:
        progress(t("策略開發經理正在以已確認條件核對本機日線。", "The strategy development manager is checking local daily bars against the confirmed rules."))
    fields = {field for side in ("entry", "exit") if spec[side]["kind"] == "expression"
              for field in required_fields(spec[side]["expr"])}
    if PRICE_EXITS.intersection(spec):
        fields.update(("high", "low"))
    extras = sorted(fields & {"high", "low", "volume"})
    use_spy = "spy_close" in fields or any(spec[side]["kind"] == "relative_return" for side in ("entry", "exit"))
    tickers = [symbol, benchmark] + (["SPY"] if use_spy else [])
    bars, provenance = {}, []
    for ticker in dict.fromkeys(tickers):
        options = {"extra_fields": extras} if extras and ticker == symbol else {}
        rows, meta = history(ticker, cutoff, output_language, start=spec.get("start_date"), **options)
        bars[ticker] = {day: row for day, row in rows.items() if day <= cutoff}
        if not bars[ticker]:
            raise ValueError(t(f"{ticker} 在截止日期前沒有可用行情。", f"No {ticker} prices are available before the cutoff."))
        last = max(bars[ticker])
        if ("end_date" in spec and not meta.get("has_later_bars")
                and cutoff > (meta.get("available_through") or last)):
            raise ValueError(t(f"{ticker} 日線只到 {last}，無法回測至 {cutoff}。",
                               f"{ticker} daily prices end on {last}, before the requested end date {cutoff}."))
        provenance.append(dict(meta, first_bar=min(bars[ticker]), last_bar=last))
    start = max(min(rows) for rows in bars.values())
    end = min(max(rows) for rows in bars.values())
    instruments = " / ".join(bars)
    if start > end:
        raise ValueError(t(f"{instruments} 沒有共同交易日。", f"No common trading sessions for {instruments}."))
    days = sorted(day for day in bars[symbol] if start <= day <= end)
    if any(days != sorted(day for day in rows if start <= day <= end) for rows in bars.values()):
        raise ValueError(t(f"{instruments} 在共同期間有缺失交易日。",
                           f"Missing sessions within the shared {instruments} price history."))
    closes = [bars[symbol][day]["close"] for day in days]
    spy = [bars["SPY"][day]["close"] for day in days] if use_spy else []
    columns = {field: [bars[symbol][day][field] for day in days] for field in fields - {"weekday", "spy_close", "close"}}
    columns["close"] = closes
    if use_spy:
        columns["spy_close"] = spy
    def condition(side):
        rule = spec[side]
        if rule["kind"] == "risk_only":
            return 0, {}
        if rule["kind"] == "expression":
            return evaluate_expression(rule["expr"], days, columns)
        return _condition(rule, days, closes, spy)
    entry_warmup, entry_hits = condition("entry")
    exit_warmup, exit_hits = condition("exit")
    first = max(entry_warmup, exit_warmup)
    sessions = [day for day in days[first:] if day >= spec.get("start_date", start)]
    if not sessions:
        raise ValueError(t("指定區間在暖身後沒有交易日。", "No trading sessions remain after warm-up."))
    requested = spec.get("start_date")
    if requested and (requested < start or (first and requested <= days[first-1])):
        raise ValueError(t(f"要求由 {requested} 開始。{instruments} 的共同日線及指標暖身只容許由 {days[first]} 開始。",
                           f"Requested start {requested} is unavailable. After indicator warm-up, "
                           f"shared {instruments} history starts on {days[first]}."))
    if len(sessions) < 2 and not full_only:
        raise ValueError(t("本機行情在指定區間及指標暖身後不足兩個交易日。", "Fewer than two sessions remain after the requested dates and indicator warm-up."))
    if str(a1.ENGINE / "src") not in sys.path:
        sys.path.insert(0, str(a1.ENGINE / "src"))
    from early_winter import sector_backtest as engine

    decisions = _evaluation_days(days, spec["frequency"], cutoff)
    split = max(1, int(len(sessions) * .70))
    if "split_date" in spec:
        if spec["split_date"] not in sessions[1:]:
            raise ValueError(t("留出期首日必須是回測區間內的交易日，且之前至少有一個交易日。",
                               "The holdout split_date must be a trading session with at least one preceding session."))
        split = sessions.index(spec["split_date"])
    def run(window):
        period = _period(engine, spec, window, bars, decisions, entry_hits, exit_hits, cutoff, initial_cash)
        if any(source.get("adjusted") or source.get("split_basis") for source in provenance):
            period["protocol"]["price_basis"] = {source["symbol"]: ("adjusted" if source.get("adjusted") else
                                                  "split_adjusted_with_cash_dividends" if source.get("split_basis") else "as_traded")
                                                  for source in provenance}
        return period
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
                t("賣出條件　", "Exit rule · ") + describe_condition(spec["exit"], output_language), "",
                t(f"| 期間 | 日期 | 扣成本回報 | {benchmark} 買入持有 | 最大回撤 | 成交數 |",
                  f"| Window | Dates | Net return | {benchmark} buy and hold | Max drawdown | Fills |"),
                "|---|---|---:|---:|---:|---:|"]
    custom_split = "split_date" in spec
    for label, period in ((t("前段", "Training" if custom_split else "First 70%"), train),
                          (t("後段留出", "Holdout" if custom_split else "Final 30%"), holdout),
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
    costs = full["metrics"]
    markdown.extend(["", t(f"{instruments} 共同日線涵蓋 {start} 至 {end}。全期佣金共 {costs['commission']:,.2f} 美元，"
                            f"滑價成本共 {costs['slippage_cost']:,.2f} 美元。",
                            f"Shared daily bars for {instruments} span {start} to {end}. Full-period costs include "
                            f"US${costs['commission']:,.2f} in commissions and US${costs['slippage_cost']:,.2f} in slippage.")])
    if any(source.get("split_basis") for source in provenance):
        markdown.extend(["", t("長期板塊 ETF 行情按拆股後股數換算，現金股息另計。", "Long sector histories use split-adjusted shares and separate cash dividends.")])
    if any(source.get("adjusted") for source in provenance):
        markdown.extend(["", t("部分標的使用股息及拆股調整後的日線模擬成交，不重複計入股息。",
                               "Some instruments use dividend- and split-adjusted bars. Dividends are not credited twice.")])
    if RISK_EXITS.intersection(spec):
        markdown.extend(["", _risk_description(spec, full, t)])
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
                "benchmark": benchmark, "initial_cash": initial_cash, "split_date": holdout["start"],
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
