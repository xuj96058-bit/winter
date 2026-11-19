"""As-of sector price context and matured outcome observations, not trading P&L."""
from __future__ import annotations

from datetime import datetime, time, timezone, timedelta
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo

from .research_prices import evaluate_price_windows
from .sector_service import timestamp, digest

PROXIES = {"energy": "XLE", "materials": "XLB", "industrials": "XLI",
    "consumer_discretionary": "XLY", "consumer_staples": "XLP", "health_care": "XLV",
    "financials": "XLF", "information_technology": "XLK", "communication_services": "XLC",
    "utilities": "XLU", "real_estate": "XLRE"}


def normalise_prices(series):
    result = {}
    for symbol, rows in series.items():
        out = []
        seen = set()
        for row in sorted(rows, key=lambda r: r["date"]):
            day = datetime.fromisoformat(row["date"]).date()
            if day.isoformat() in seen:
                raise ValueError("Duplicate price session")
            seen.add(day.isoformat())
            close = row.get("close")
            adj = row.get("adjclose", row.get("adjusted_close", close))
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0 for v in (close, adj)):
                raise ValueError("Invalid price")
            floor = datetime.combine(day, time(16), ZoneInfo("America/New_York")).astimezone(timezone.utc)
            available = max(floor, timestamp(row.get("available_at", floor.isoformat())))
            out.append({**row, "date": day.isoformat(), "close": close, "adjclose": adj,
                        "available_at": available.isoformat()})
        result[symbol] = out
    return result


def load_prices(path):
    path = Path(path)
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        return normalise_prices(data.get("series", data))
    series = {}
    for file in sorted(path.glob("*.json")):
        data = json.loads(file.read_text(encoding="utf-8"))
        if "rows" in data and "symbol" in data:
            series[data["symbol"]] = data["rows"]
            continue
        if "chart" not in data:
            continue
        block = data["chart"]["result"][0]
        symbol = block["meta"]["symbol"]
        quote = block["indicators"]["quote"][0]["close"]
        adjusted = block["indicators"].get("adjclose", [{"adjclose": quote}])[0]["adjclose"]
        rows = []
        for ts, close, adj in zip(block.get("timestamp", []), quote, adjusted):
            if close is None or adj is None:
                continue
            day = datetime.fromtimestamp(ts, timezone.utc).astimezone(ZoneInfo("America/New_York")).date().isoformat()
            rows.append({"date": day, "close": close, "adjclose": adj,
                         "provider": "Yahoo Finance", "source_file_sha256": digest(data)})
        series[symbol] = rows
    return normalise_prices(series)


def price_context(series, as_of):
    """No future values, no terminal-price based ratios or full-series hashes."""
    cutoff = timestamp(as_of)
    visible = {s: [r for r in rows if timestamp(r["available_at"]) <= cutoff] for s, rows in series.items()}
    result = {}
    for sector, symbol in PROXIES.items():
        rows = visible.get(symbol, [])
        if not rows:
            continue
        last = rows[-1]
        changes = {}
        for days in (30, 90, 180):
            target = datetime.fromisoformat(last["date"]).date() - timedelta(days=days)
            prior = next((r for r in reversed(rows) if r["date"] <= target.isoformat()), None)
            changes[str(days)] = round((last["close"] / prior["close"] - 1) * 100, 4) if prior else None
        pid = "P-" + symbol + "-" + last["date"]
        content = {"symbol": symbol, "last_session": last["date"], "close": last["close"],
                   "prior_calendar_day_price_returns_pct": changes,
                   "valuation": "No historical consensus or sector multiple supplied. Past returns are not valuation.",
                   "basis": "provider split-adjusted close; retrospectively downloaded, not an archived executable quote"}
        result[sector] = {"id": pid, "source_id": pid, "as_of": last["available_at"],
            "proxy": symbol, "price_context": content, "text": json.dumps(content, ensure_ascii=False),
            "source_ids": [pid], "price_status": "known", "valuation_status": "unknown",
            "url": "https://finance.yahoo.com/quote/" + symbol + "/history/",
            "provenance": {"kind": "historical_price_reconstruction", "visible_data_sha256": digest(content)},
            "reconstruction": True}
    return result


def fetch_sector_prices(cache_dir, *, now=None):
    """Explicit public-price refresh; fixed hosts, no credentials or search API."""
    from urllib.request import Request, urlopen
    from .workbench.research_api import write_json
    cutoff = timestamp(now) if now else datetime.now(timezone.utc)
    folder = Path(cache_dir)
    folder.mkdir(parents=True, exist_ok=True)
    errors = {}
    for symbol in [*PROXIES.values(), "SPY"]:
        path = folder / (symbol + ".json")
        if path.exists() and cutoff.timestamp() - path.stat().st_mtime < 3600:
            continue
        url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + symbol +
               "?interval=1d&period1=" + str(int((cutoff - timedelta(days=400)).timestamp())) +
               "&period2=" + str(int(cutoff.timestamp())) + "&events=div%2Csplits")
        try:
            with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0 EarlywinterResearch/1.0"}), timeout=20) as response:
                data = json.loads(response.read(5_000_000))
            data["earlywinter_capture"] = {"captured_at": cutoff.isoformat(), "url": url}
            write_json(path, data)
        except Exception as exc:
            errors[symbol] = type(exc).__name__
    return load_prices(folder), errors


def evaluate_case(case, series, *, as_of):
    """Score the frozen proxy/horizon; market results never prove causal thesis."""
    symbol = case.get("proxy") or PROXIES.get(case["sector"])
    if symbol not in series or "SPY" not in series:
        return {"status": "pending", "reason": "Missing proxy/benchmark prices"}
    horizon = int(case.get("horizon_days", 90))
    decision_at = case["as_of"]
    windows = tuple(sorted(set((30, 90, 180, horizon))))
    def rows(sym, adjusted):
        return [{"date": r["date"], "close": r["adjclose"] if adjusted else r["close"],
                 "available_at": r["available_at"]} for r in series[sym]]
    common = dict(publication_date=decision_at[:10], as_of=as_of, windows=windows)
    price = evaluate_price_windows(rows(symbol, False), rows("SPY", False), rows(symbol, False), **common)
    total = evaluate_price_windows(rows(symbol, True), rows("SPY", True), rows(symbol, True), **common)
    primary = next(w for w in price["windows"] if w["window_days"] == horizon)
    total_primary = next(w for w in total["windows"] if w["window_days"] == horizon)
    direction = case.get("direction", "observe")
    investment_v2 = case.get("research_profile") == "investment_v2"
    investment_view = case.get("investment_view", "unknown")
    thesis_direction = ({"bullish": "overweight", "positive": "overweight", "overweight": "overweight",
                         "bearish": "underweight", "negative": "underweight", "underweight": "underweight"}
                        .get(investment_view, "observe") if investment_v2 else direction)
    result = {"status": primary["status"], "symbol": symbol, "benchmark": "SPY",
              "primary_horizon_days": horizon, "price": price, "adjusted_close": total,
              "hypothesis_outcome": "unknown", "cause": "unknown", "direction": direction,
              "notice": "Price observations; no portfolio, weights, execution or transaction costs. Causality remains unverified."}
    if investment_v2:
        result.update(investment_view=investment_view, thesis_direction=thesis_direction,
                      allocation_action=case.get("action", "wait"),
                      waiting_review_required=direction == "observe" or case.get("action") == "wait",
                      waiting_reason_assessment="requires_original_conditions_and_available_evidence")
    if primary["status"] != "final":
        return result
    change, excess = primary["stock_return_pct"], total_primary["excess_benchmark_pp"]
    maturity = max(timestamp(r["available_at"]) for sym in (symbol, "SPY") for r in series[sym]
                   if price["anchor_date"] <= r["date"] <= primary["end_date"])
    result.update(price_return_pct=change, excess_return_pp=excess,
        requires_failure_review=(thesis_direction == "overweight" and (change <= 0 or excess <= 0)) or
                                (thesis_direction == "underweight" and excess >= 0),
        absolute_price_success=(change > 0 if thesis_direction == "overweight" else None),
        relative_success=(excess > 0 if thesis_direction == "overweight" else excess < 0 if thesis_direction == "underweight" else None),
        matured_at=maturity.isoformat())
    return result


def record_matured_reviews(store, series, *, as_of):
    """Connect price follow-up to the existing immutable thesis ledger.

The automatic receipt only establishes price results. Business-cause attribution
is left unknown for later source-grounded review; it never invents a failure cause.
"""
    count = 0
    for latest in store.latest(as_of):
        prior_reviews = store.reviews(latest["case_id"])
        completed = {r["version"] for r in prior_reviews if r["status"] == "final"}
        for case in store.history(latest["case_id"]):
            investment_v2 = case.get("research_profile") == "investment_v2"
            if (timestamp(case["as_of"]) >= timestamp(as_of)
                    or (case["direction"] == "observe" and not investment_v2) or case["version"] in completed):
                continue
            outcome = evaluate_case(case, series, as_of=as_of)
            if outcome["status"] != "final":
                continue
            failed = outcome["requires_failure_review"]
            lesson = (f"原判斷{case['direction']}，凍結期限{case['horizon_days']}日。"
                f"板塊價格回報{outcome['price_return_pct']:.4f}%，相對SPY調整收盤回報差{outcome['excess_return_pp']:.4f}個百分點。"
                + ("價格／相對表現未符合原方向，列入失敗覆核。" if failed else "價格方向符合所列檢查。")
                + "價格結果不能證明業務假設；機制、定價或時點何者導致結果仍未知。後續須分開核對中間經營指標與市場預期，不能把價格結果當作原機制的證明。")
            if investment_v2:
                from .sector_conditions import condition_history
                checks = [row for row in condition_history(store, case["case_id"])
                          if row["version"] == case["version"] and timestamp(row["checked_at"]) <= timestamp(as_of)]
                triggered = [row for row in checks if any(reason.startswith("entry_condition_met:")
                                                        for reason in row["due_reasons"])]
                outcome["entry_trigger_recorded"] = bool(triggered) if checks else None
                outcome["entry_trigger_first_seen_at"] = min((row["checked_at"] for row in triggered), default=None)
                subsequent = [row for row in store.history(case["case_id"])
                              if row["version"] > case["version"] and timestamp(row["as_of"]) <= timestamp(as_of)]
                outcome["next_recommendation_at"] = min((row["as_of"] for row in subsequent), default=None)
                outcome["waiting_reason_assessment"] = ("entry_trigger_requires_timing_review" if triggered
                                                        else "no_recorded_entry_trigger" if checks
                                                        else "condition_observations_missing")
                if outcome["thesis_direction"] == "observe":
                    lesson = (f"原投資方向{outcome['investment_view']}、建議行動{outcome['allocation_action']}，"
                              f"凍結期限{case['horizon_days']}日。價格回報{outcome['price_return_pct']:.4f}%，"
                              f"相對SPY回報差{outcome['excess_return_pp']:.4f}個百分點。"
                              "沒有已登記的多空預測，因此不計方向命中率；價格結果不會自動把等待判錯。")
                else:
                    lesson += (f"投資方向{outcome['investment_view']}與行動{outcome['allocation_action']}分開評價。"
                               "觀望也已登記結果；是否錯失機會須回看原條件是否滿足和當時可用證據。")
            observation = {k: outcome[k] for k in ("symbol", "benchmark", "primary_horizon_days", "direction", "price_return_pct", "excess_return_pp", "matured_at", "notice")}
            if investment_v2:
                observation.update({key: outcome[key] for key in ("investment_view", "allocation_action",
                    "waiting_reason_assessment", "entry_trigger_recorded", "entry_trigger_first_seen_at",
                    "next_recommendation_at")})
            evidence = {"id": "outcome-" + digest([case["case_id"], case["version"], outcome["matured_at"]])[:20],
                "title": "Frozen sector outcome", "text": json.dumps(observation, ensure_ascii=False),
                "url": "https://finance.yahoo.com/quote/" + case["proxy"] + "/history/",
                # The v2 action audit may include checks/revisions after price maturity.
                # Its combined evidence is first available at this review, never backdated.
                "published_at": as_of if investment_v2 else outcome["matured_at"],
                "available_at": as_of if investment_v2 else outcome["matured_at"],
                "reconstruction": True, "scope": "sector", "sector": case["sector"],
                "provenance_status": "market_data", "provenance": {"kind": "market_data", "evaluation_sha256": digest(outcome)}}
            store.record_review(case["case_id"], case["version"], {"status": "final", "observed_at": as_of,
                "matured_at": outcome["matured_at"], "lesson": lesson, "sources": [evidence],
                "outcome": outcome, "cause": "unknown", "requires_failure_review": failed,
                "review_kind": "investment_thesis_and_action_outcome" if investment_v2 else "price_outcome_with_attribution_pending"})
            count += 1
    return count
