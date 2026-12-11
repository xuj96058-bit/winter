"""Run the price hypothesis explicitly published by A1 with Earlywinter's execution engine."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import hashlib
import json
import math
import re
import sys
from zoneinfo import ZoneInfo

from . import a1
from .output_language import wording

NY = ZoneInfo("America/New_York")
_RECURRING_INVESTMENT = re.compile(
    r"定投|定期定[額额]|月供|每(?:個|个)?(?:月|週|周|季).{0,18}?(?:[買买]|投入|入金|供款)|"
    r"(?a:\bdca\b|\bdollar[- ]cost[- ]averag(?:e|ing)\b|\brecurring (?:investments?|purchases?)\b|"
    r"\b(?:monthly|weekly) (?:contributions?|deposits?|buys?|purchases?)\b)", re.I,
)
_DIFFERENT_INSTRUMENT = re.compile(
    r"(?a:\b(?:QQQM?|TQQQ|SQQQ|VOO|VTI|IVV|IWM|DIA|TLT|SMH|GLD|NDX|nasdaq)\b)|"
    r"[納纳]斯[達达]克|[納纳]指|[恒恆]生指[數数]", re.I,
)
_CHANGE_RULE = re.compile(
    r"(?:改[成為为用]|[換换][成作用])(?!\s*(?:回[測测]|[驗验][證证]|用歷史資料驗證))|"
    r"更[換换](?:[標标]的|基[準准]|[規规][則则]|策略)|"
    r"(?a:\b(?:change|switch|replace)\b.{0,25}?\b(?:to|with)\b(?!\s+(?:a\s+)?backtest))", re.I,
)


def _day(stamp):
    return datetime.fromtimestamp(stamp, NY).date().isoformat()


def _history(symbol, cutoff, output_language="zh-Hant", *, extra_fields=()):
    t = wording(output_language)
    path = a1.PRIVATE / "sector_price_cache" / f"{symbol}.json"
    if not path.is_file():
        raise ValueError(t(
            f"缺少 {symbol} 的封存日線。請先按 README 的行情準備步驟執行 prepare_market_data.py。",
            f"Archived daily prices for {symbol} are missing. Run prepare_market_data.py as described in the README.",
        ))
    raw = path.read_bytes()
    payload = json.loads(raw)
    chart = payload["chart"]["result"][0]
    if chart["meta"]["symbol"] != symbol or chart["meta"].get("dataGranularity") != "1d":
        raise ValueError(t(f"{symbol} 的行情身份或週期不符。", f"The instrument or frequency of the {symbol} price series does not match."))
    prices = chart["indicators"]["quote"][0]
    if set(extra_fields) - {"high", "low", "volume"}:
        raise ValueError(t("不支援指定的行情欄位。", "Unsupported price field."))
    for field in extra_fields:
        if not isinstance(prices.get(field), list) or len(prices[field]) != len(chart["timestamp"]):
            raise ValueError(t(f"{symbol} 缺少完整的 {field} 日線欄位。", f"No complete daily {field} series for {symbol}."))
    events = chart.get("events", {})
    # Yahoo's historical OHLC uses the final split basis. Only use sessions on or after
    # the last split in the raw capture; their OHLC and distributions are as traded.
    last_split = max((_day(s["date"]) for s in events.get("splits", {}).values()), default="")
    dividends = {_day(d["date"]): float(d["amount"]) for d in events.get("dividends", {}).values()}
    bars = {}
    for index, (stamp, opened, closed) in enumerate(zip(chart["timestamp"], prices["open"], prices["close"], strict=True)):
        day = _day(stamp)
        if day > cutoff or day < last_split:
            continue
        if not all(isinstance(v, (float, int)) and math.isfinite(v) and v > 0 for v in (opened, closed)):
            raise ValueError(t(f"{symbol} 在 {day} 缺少可成交價格。", f"No tradable price is available for {symbol} on {day}."))
        if day in bars:
            raise ValueError(t(f"{symbol} 在 {day} 有重複行情。", f"Duplicate price records for {symbol} on {day}."))
        bars[day] = {"date": day, "open": opened, "close": closed, "dividend": dividends.get(day, 0)}
        for field in extra_fields:
            value = prices[field][index]
            valid = type(value) in (int, float) and math.isfinite(value)
            if field == "high":
                valid = valid and value >= max(opened, closed)
            elif field == "low":
                valid = valid and 0 < value <= min(opened, closed)
            else:
                valid = valid and value >= 0
            if not valid:
                raise ValueError(t(f"{symbol} 在 {day} 的 {field} 無效。", f"Invalid {field} for {symbol} on {day}."))
            bars[day][field] = value
    meta = {"symbol": symbol, "sha256": hashlib.sha256(raw).hexdigest(),
            "captured_at": payload.get("earlywinter_capture", {}).get("captured_at", ""),
            "last_split": last_split, "url": f"https://finance.yahoo.com/quote/{symbol}/history/"}
    return bars, meta


def _cycles(days, bars, symbol, lookback):
    cycles = []
    for i in range(lookback, len(days) - 1):
        day = date.fromisoformat(days[i])
        if day.isocalendar()[:2] == date.fromisoformat(days[i + 1]).isocalendar()[:2]:
            continue
        # Evaluate the completed US market week during the weekend. This uses only
        # closes available before the decision, including holiday-shortened weeks.
        decision_date = day + timedelta(days=5 - day.weekday())
        decision = datetime.combine(decision_date, time(12), NY)
        prev = days[i-lookback]
        def growth(ticker):
            return bars[ticker][days[i]]["close"] / bars[ticker][prev]["close"]
        strong = growth(symbol) > growth("SPY")
        cycles.append({"cycle_id": f"{symbol}-{days[i]}", "as_of": decision.isoformat(),
                       "signal_date": days[i], "status": "completed",
                       "candidates": [{"proxy": symbol, "direction": "overweight" if strong else "underweight"}]})
    return cycles


def _period(engine, start, end, days, bars, cycles, symbol, commission, slippage, target_pct=100, *, initial_cash=100000.):
    config = engine.BacktestConfig(start_date=start, end_date=end, target_weight=target_pct / 100, initial_cash=initial_cash,
                                   commission_bps=commission, slippage_bps=slippage)
    session_days = [d for d in days if start <= d <= end]
    values = {k: [series[d] for d in session_days] for k, series in bars.items()}
    result = engine.simulate_portfolio(values, cycles, config=config)
    benchmark = engine.buy_and_hold_benchmark(values, "SPY", config=config)
    asset = engine.buy_and_hold_benchmark(values, symbol, config=config)
    return {"start": start, "end": end, "sessions": len(session_days),
            "metrics": result["metrics"], "benchmark_return_pct": benchmark["metrics"]["return_pct"],
            "asset_buy_hold_return_pct": asset["metrics"]["return_pct"],
            "excess_vs_spy_pp": result["metrics"]["return_pct"] - benchmark["metrics"]["return_pct"],
            "nav": [{"date": x["date"], "strategy": x["nav"], "benchmark": y["nav"]}
                    for x, y in zip(result["daily_nav"], benchmark["daily_nav"], strict=True)],
            "fills": result["trades"], "protocol": result["protocol"]}


def run_backtest(task, progress):
    options = task.get("options") or {}
    language = options.get("output_language", "zh-Hant")
    t = wording(language)
    report = task.get("report") or {}
    question = str(task.get("question", ""))
    requested, _ = a1._tokens(question)
    if _RECURRING_INVESTMENT.search(question):
        raise ValueError(t("A3 目前支援行業 ETF 相對 SPY 的十日動能回測。定期投入需要逐期入金和買入的回測規則。", "A3 supports ten-session sector ETF momentum relative to SPY. Recurring investment requires rules for deposits and purchases."))
    if report:
        hypothesis = report.get("hypothesis") or {}
        if not report.get("revision_id") or hypothesis.get("method") != "sector_relative_strength_v1":
            raise ValueError(t("此研報未定義可由現有行情驗證的規則。可先請 A1 為指定行業 ETF 建立相對 SPY 的價格假設。", "This report does not define a rule that can be tested with the available prices. Ask A1 for a sector ETF price hypothesis relative to SPY."))
        signed_body = {k: v for k, v in report.items() if k not in {"id", "revision_id"}}
        if a1._digest(signed_body) != report["revision_id"] or report.get("id") != "A1-" + report["revision_id"][:20]:
            raise ValueError(t("研報內容與所選版本的雜湊不符。", "The report content does not match its saved version hash."))
        if _CHANGE_RULE.search(question):
            raise ValueError(t("這次要求更換原設定。依研報回測只能執行該版本記錄的標的與價格規則。", "The request changes the original settings. A report-based backtest must use the instrument and price rule in that report version."))
    else:
        q = question.casefold()
        ten_days = re.search(r"(?<![\d一二三四五六七八九A-Za-z])(?:10|十|ten)\s*(?:個?交易日|个?交易日|日|天|[- ]?(?:days?|sessions?)\b)", q)
        if (len(requested) != 1 or "spy" not in q or not ten_days or not any(
                t in q for t in ("動能", "动能", "強弱", "强弱", "momentum", "relative strength"))):
            raise ValueError(t("請指定可執行的規則，例如「回測 XLE 相對 SPY 的十日動能」，或從 A1 研報發起回測。", "Specify a supported rule, such as “Backtest ten-day XLE momentum relative to SPY,” or start from an A1 report."))
        hypothesis = a1.price_rule(next(iter(requested)), language)
    symbol = hypothesis.get("symbol")
    if symbol not in a1.SECTORS or hypothesis.get("benchmark") != "SPY":
        raise ValueError(t("此報告超出目前可執行的行業 ETF 規則範圍。", "The report falls outside the supported sector ETF rules."))
    from .equity import equity_candidates
    targets = requested | equity_candidates(question)
    option_targets = {str(options[k]).upper() for k in ("symbol", "ticker") if options.get(k)}
    if (targets - {symbol, "SPY"} or option_targets - {symbol} or _DIFFERENT_INSTRUMENT.search(question)
            or str(options.get("benchmark", "SPY")).upper() != "SPY"):
        raise ValueError(t(f"這次要求含有其他標的，現有規則只能驗證 {symbol} 相對 SPY 的十日動能。", f"The request includes other instruments. This rule can only test ten-session {symbol} momentum relative to SPY."))
    if options.get("strategy") and options["strategy"] != hypothesis["method"]:
        raise ValueError(t("要求的策略與可執行的相對強弱規則不同。", "The requested strategy differs from the supported relative strength rule."))
    if a1._nonstandard_rule(question) or any(t in question.casefold() for t in (
            "財報因子", "earnings factor", "event study")):
        raise ValueError(t("這個要求需要額外訊號資料。所附研報定義的價格規則無法驗證指定因子。", "The requested factor needs additional signal data and cannot be tested using the report’s price rule."))
    lookback = int(hypothesis["lookback_sessions"])
    if lookback != 10:
        raise ValueError(t("研報規則的回看窗口與策略版本不符。", "The report’s lookback window does not match the strategy version."))
    dates = (task.get("as_of") or date.today(), report.get("as_of") or "9999-12-31",
             options.get("end_date") or "9999-12-31")
    cutoff = min(date.fromisoformat(str(value)[:10]) for value in dates).isoformat()
    commission = float(options.get("commission_bps", 5))
    slippage = float(options.get("slippage_bps", 5))
    target_pct = options.get("target_pct", 100)
    if type(target_pct) not in (int, float) or not 0 < target_pct <= 100:
        raise ValueError(t("目標倉位必須大於 0% 且不超過 100%。", "Target allocation must be above 0% and at most 100%."))
    progress(t("A3 正在驗證行情檔案、研報版本和可用交易區間", "A3 is checking price files, the report version and the available trading dates."))
    if str(a1.ENGINE / "src") not in sys.path:
        sys.path.insert(0, str(a1.ENGINE / "src"))
    from early_winter import sector_backtest as engine
    bars, provenance = {}, []
    for ticker in (symbol, "SPY"):
        bars[ticker], meta = _history(ticker, cutoff, language) if language == "en" else _history(ticker, cutoff)
        provenance.append(meta)
    if not all(bars.values()):
        raise ValueError(t("此截止日前沒有足夠的行業和基準行情。", "There are insufficient sector and benchmark prices before the cutoff."))
    first = max(min(v) for v in bars.values())
    last = min(max(v) for v in bars.values())
    spy_days = {d for d in bars["SPY"] if first <= d <= last}
    sector_days = {d for d in bars[symbol] if first <= d <= last}
    if spy_days != sector_days:
        raise ValueError(t("行業 ETF 與 SPY 在重疊期間有缺失交易日。", "The sector ETF and SPY have missing trading sessions in their common period."))
    days = sorted(spy_days)
    eligible = days[lookback:]
    if options.get("start_date"):
        eligible = [d for d in eligible if d >= date.fromisoformat(options["start_date"]).isoformat()]
    if len(eligible) < 60:
        raise ValueError(t("共同可用行情太短，十日訊號暖身後至少需要 60 個交易日作分期檢驗。", "The common period is too short. At least 60 sessions are required after the ten-session warm-up."))
    split = int(len(eligible) * 0.70)
    cycles = _cycles(days, bars, symbol, lookback)
    progress(t("A3 正在按先後時序計算訊號、下一交易日開市成交和交易成本", "A3 is computing signals, next-session opening trades and transaction costs."))
    def run(start, end):
        return _period(engine, start, end, days, bars, cycles, symbol, commission, slippage, target_pct)
    train = run(eligible[0], eligible[split-1])
    test = run(eligible[split], eligible[-1])
    full = run(eligible[0], eligible[-1])
    metrics = test["metrics"]
    source_id = report.get("id", "")
    description = a1.price_rule(symbol, language)["description"]
    if target_pct != 100:
        description += t(f" 入場時以當時淨值的 {target_pct:g}% 為目標倉位。",
                         f" Each entry targets {target_pct:g}% of portfolio value at the decision.")
    attribution = (f"使用 A1 研報 {source_id}，來源週報版本 {report['source_report_id']}。"
                   if report else "規則來源為使用者本次指定的行業相對 SPY 十日動能。")
    summary = t(f"後段 {test['sessions']} 個交易日，{symbol} 規則扣成本回報 {metrics['return_pct']:+.2f}%，"
               f"同期 SPY {test['benchmark_return_pct']:+.2f}%，差額 {test['excess_vs_spy_pp']:+.2f} 個百分點。",
               f"Over the {test['sessions']} holdout sessions, the {symbol} strategy returned {metrics['return_pct']:+.2f}% after costs. "
               f"SPY returned {test['benchmark_return_pct']:+.2f}%, a difference of {test['excess_vs_spy_pp']:+.2f} percentage points.")
    if language == "en":
        attribution = (f"Source: A1 report {source_id}, archived edition {report['source_report_id']}." if report else
                       "Source: the user specified the ten-session sector momentum rule relative to SPY.")

    def row(label, p):
        separator = t("至", "to")
        return (f"| {label} | {p['start']} {separator} {p['end']} | {p['metrics']['return_pct']:+.2f}% | "
                f"{p['benchmark_return_pct']:+.2f}% | {p['metrics']['max_drawdown_pct']:.2f}% | "
                f"{p['metrics']['trade_count']} |")
    markdown = "\n".join((
        summary, "", description, "",
        t("| 區間 | 交易日 | 策略淨回報 | SPY 買入持有 | 最大回撤 | 成交數 |", "| Period | Dates | Strategy net return | SPY buy and hold | Max drawdown | Fills |"),
        "|---|---|---:|---:|---:|---:|",
        row(t("前 70%", "First 70%"), train), row(t("後 30% 時序留出", "Final 30% holdout"), test), row(t("全期連續", "Full period"), full), "",
        t(f"各區間由 100,000 美元現金起步。每邊佣金 {commission:g} 基點、滑價 {slippage:g} 基點；"
        f"後段佣金 {metrics['commission']:.2f} 美元、滑價成本 {metrics['slippage_cost']:.2f} 美元。"
        f"同期單純持有 {symbol} 為 {test['asset_buy_hold_return_pct']:+.2f}%。",
          f"Each period starts with US$100,000 in cash. Per side: {commission:g} bps commission and {slippage:g} bps slippage. "
          f"Holdout commission was US${metrics['commission']:.2f} and slippage US${metrics['slippage_cost']:.2f}. "
          f"Buying and holding {symbol} returned {test['asset_buy_hold_return_pct']:+.2f}% over the same period."), "",
        t("資料是事後取得的歷史行情。兩段行情都早於本次提出規則，後段是時序留出對照；"
        "未經前瞻樣本外驗證。回測只涵蓋相對價格訊號，未驗證盈利和估值論點。"
        "股息在除息日列作應收，現金利息為零。",
          "Historical prices were retrieved retrospectively. Both periods predate the proposed rule. The final 30% is a chronological holdout. "
          "Prospective validation is still pending. The test covers relative prices and cannot establish earnings or valuation claims. "
          "Dividends accrue on ex-dividend dates and cash earns zero interest."), "",
        attribution))
    artifact = {"type": "backtest", "title": t(f"{symbol} 相對 SPY 價格規則回測", f"{symbol} relative to SPY: price-rule backtest"), "summary": summary,
                "markdown": markdown, "report_id": source_id or None, "report_revision_id": report.get("revision_id"),
                "source_report_id": report.get("source_report_id"), "as_of": cutoff,
                "rule_source": "a1_report" if report else "user_request", "question": question,
                "strategy_version": hypothesis["method"], "hypothesis": hypothesis, "symbol": symbol,
                "history_sources": provenance, "evidence": report.get("evidence", []),
                "evidence_ids": report.get("evidence_ids", []),
                "metrics": metrics, "train": train, "holdout": test, "full": full,
                "commission_bps": commission, "slippage_bps": slippage}
    if target_pct != 100:
        artifact["target_pct"] = target_pct
    if language == "en":
        artifact["output_language"] = language
    artifact["revision_id"] = a1._digest(artifact)
    artifact["id"] = "A3-" + artifact["revision_id"][:20]
    progress(t("A3 已建立扣成本結果、淨值及逐筆成交記錄", "A3 saved the net-of-cost results, equity curve and fills."))
    return artifact
