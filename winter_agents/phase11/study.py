"""One local, fixed four-scenario study. Portfolio gates are never overridden by a positive outcome."""
from __future__ import annotations

from collections import Counter
import math

import numpy as np
import pandas as pd

from ..alpha_lab import protocol, service
from ..alpha_lab.hub_io import Snapshot
from ..alpha_lab.phase10 import source
from . import (archive, contract, experiments as ex, factor_book, features, filings, portfolio,
               portfolio_diagnostics, portfolio_regimes, predict, tape)


def _records(frame, scores, days):
    # Keep a local audit of decision-time scores. No forward returns in the replay file.
    sel = scores.fold > 0
    values = pd.concat([frame.loc[sel, ["day", "symbol", "eligible", "formula"]], scores.loc[sel]], axis=1)
    values["day"] = values.day.dt.strftime("%Y-%m-%d")
    if values.day.unique().tolist() != days:
        raise ValueError("記錄的預測不覆蓋完整評估日。")
    return dict(columns=values.columns.tolist(), rows=values.astype(object).where(values.notna(), None).values.tolist())


def _surface(states, sectors, days):
    series = []
    for day in days:
        s = states[day]
        v = portfolio.verified_state(s, sectors[day])
        series.append({**{k:s[k] for k in ("day", "regime", "market_return", "trend20", "market_vol20",
                                            "stress_threshold", "market_count", "market_missing")},
                       **{k:v[k] for k in ("subset_count", "subset_coverage", "subset_valid", "full_count")}})
    return dict(counts=dict(Counter(r["regime"] for r in series)),
                full_days=len(days), usable_subset=sum(r["subset_valid"] for r in series),
                missing_market=sum(r["market_return"] is None for r in series), daily=series)


def _errors(doc):
    errors = []
    for case, arms in doc["accounts"].items():
        if sorted(arms) != sorted(ex.ARMS):
            errors.append("帳戶欠缺")
        for arm, row in arms.items():
            if (not row["matched"] and row["net"] is not None or row["max_audit_error"] > 1e-4
                    or row["verified_days"] > len(doc["days"]) or row["execution_authorized"] is not False
                    or (row["no_exposure"] and row["net"] is not None)):
                errors.append("現金核算無效 "+case+" "+arm)
            if arm in ("X/neutral", "X/subset") and row["neutral_plans"] > row["planned_active"]:
                errors.append("中性計數矛盾")
    if (doc["scores"]["witnesses_read"] or not doc["scores"]["timestamps_checked"]
            or len(doc["catalog"]["records"]) != 606 or not doc["features"]["external"]["prefix_only"]
            or len(doc["diagnostics"]) != 14 or set(doc["accounts"]) != set(ex.CASES)):
        errors.append("資料覆核不完整")
    return errors


def execute(job, plan, doc, signed, signature, tick, stage):
    rid = job["id"]
    key = signed["window"]
    win = plan["windows"][key]
    cfg = doc["config"]
    days = doc["days"]
    attachments = {}
    def put(name, payload):
        tick()
        if name in attachments:
            raise ValueError("重複稽核附件。")
        attachments[name] = archive.put(rid, name, signature, payload)

    stage(.02, "核對原有研究、股票身分與用途，隔離保留資料。")
    cal, names, boundary = contract.reserve(rid, doc, win)
    root = service.market_root()
    src = Snapshot(root, tick)
    if src.version != win["snapshot"]:
        raise ValueError("市場版本不一致。")
    stage(.04, "重建當期成分、日線、盤中品質、標籤與成本。")
    registration = dict(protected_from=win["protected_from"], selection=win["names_hash"])
    panel, frame, base, basic, inputs = source.inputs(root, cfg, cal, registration, names, src.version, tick)
    if (len(panel) != len(cal)*len(names) or set(panel.symbol.unique()) != set(names)
            or base != win["original_features"] or not inputs["label_audit"]["verified"]):
        raise ValueError("原有開發特徵與交易時鐘不符。")
    stage(.10, "核對財報、行業、歷史 CUSIP、申報時差與個股機構持倉。")
    facts, financial = filings.build(root, names, cal, pack=contract.pack(), tick=tick)
    states = portfolio.prepare(panel[["day", "symbol", "close", "member"]])
    sectors = ex.sectors_by_day(facts, days)
    market = _surface(states, sectors, days)
    stage(.13, "後繼代號只供清算，分開核對公告及發放日。")
    prices, eligible, calendars, execution = tape.build(src, panel, days, win["settlement_only"], tick)
    fixtures = ex.event_probes(prices, calendars, days, tick)
    put("corporate", dict(probes=fixtures, calendars=calendars, execution=execution))
    stage(.16, "計算模型目錄和已鎖定的外部研究因子。")
    def announce(text):
        position = .16
        if text.startswith("校準"):
            position = .22
        elif text.startswith("隔離"):
            position = .30
        elif text.startswith("美股因子快照"):
            parts = text.split()
            position = .30 + .31 * int(parts[1])/int(parts[3].split("。")[0])
        stage(position, text)
    extra, records, feature_audit, opening = features.build(src, panel, facts, states, cfg, contract.pack(),
                                                           tick=tick, notify=announce)
    stage(.62, "按預定窗口分段擬合，核對前向資料隔離。")
    scores, models, model_audit = predict.forecast(doc, frame, base, basic, extra, tick,
                                                  lambda text: stage(.63, text))
    put("forecasts", _records(frame, scores, days))
    put("models", models)
    asof = predict.asof(frame, scores, names, days, eligible)
    del extra, scores
    neutral, spreads = ex.neutral_checks(days, states, sectors, asof)
    put("neutral", spreads)
    put("clocks", dict(states=market["daily"], sector_coverage={d:len(sectors[d]) for d in days},
                       available_for_orders={d:len(eligible[d]) for d in days}))
    counts = dict(ledger_paths=len(ex.ARMS)*len(ex.CASES), comparisons=len(ex.CASES)*(
                  len(portfolio_regimes.PAIRS)+len(ex.EXTRA_PAIRS))*(len(portfolio_regimes.REGIMES)+1),
                  forecast_and_column_tests=model_audit["trials"], native_calibration=feature_audit["native"]["scheduled_trials"],
                  inventory_checks=606, diagnostic_views=2*14, corporate_probes=len(fixtures), neutral_views=2, formula=1)
    attempts = sum(counts.values())
    if attempts > signed["trial_reservation"]:
        raise ArithmeticError("實際研究檢查次數超出已登記上限。")
    previous = signed["prior_trials"]
    combined = previous + attempts
    books, comparisons, diagnostics, curves = {}, {}, {}, {}
    for ci, (case, (calendar, pressure)) in enumerate(ex.CASES.items()):
        accounts, summary = {}, {}
        replay = (days, states, sectors, asof, prices, calendars[calendar])
        for ai, arm in enumerate(ex.ARMS):
            stage(.68+.28*(ci+ai/len(ex.ARMS))/len(ex.CASES), f"重建現金帳簿 · {case} · {arm}")
            result, report = ex.run(arm, pressure, replay, tick)
            put(case+"_"+arm.replace("/", "_"), result)
            accounts[arm] = {k: result[k] for k in ("daily", "summary", "closed", "orders", "events", "targets")}
            summary[arm] = report
        books[case] = summary
        splits = ex.contrasts(states, days, accounts, tick)
        put(case+"_regimes", splits)
        comparisons[case] = {k:dict(days=v["days"], complete=v["complete"], first_gap=v["first_gap"],
                                    overall=v["overall"],
                                    by_regime={g:{f:m.get(f) for f in ("days","mean_net_diff","hac_se","sufficient",
                                        "win_rate","positive_years","negative_years","mean_cost_diff",
                                        "mean_turnover_diff","mean_gross_diff")}
                                               for g,m in v["by_regime"].items()})
                             for k,v in splits["pairs"].items()}
        if case in ("strict", "conditional"):
            stage(.68+.28*(ci+1)/len(ex.CASES), "核對持倉偏差、風險、日回報、成交與換手。")
            diag = portfolio_diagnostics.diagnose(accounts, days, trials=combined,
                                                  panel=panel, opening=opening, tick=tick)
            put(case+"_diagnostics", diag)
            diagnostics[case] = diag
            curves[case] = {arm:[r["nav"]/a["summary"]["capital"]-1 if r["valid"] else None
                                 for r in a["daily"]] for arm, a in accounts.items()}
        del accounts, result
    catalog = factor_book.finalise(records, {k:models[k] for k in ("X", "Y", "V")}, diagnostics["strict"])
    stage(.97, "覆核逐日帳戶、交易證據、因子用途和程式封存。")
    result = dict(id=rid, title=job["title"], kind=contract.KIND, version=contract.VERSION, window=key, config=cfg,
                  study_name=win["title"], source=doc["id"], source_hash=doc["signature"],
                  plan_sha256=signed["plan_sha256"], engine=signed["engine"], protocol_hash=signature,
                  state="completed", **contract.LIMITS, days=days, boundary=boundary, original=inputs,
                  filings=financial, features=feature_audit, scores=model_audit, catalog=catalog,
                  accounts=books, markets=market, execution=execution, corporate_probes=fixtures,
                  zero_beta=neutral, comparisons=comparisons, curves=curves, attachments=attachments,
                  diagnostics=diagnostics["strict"], conditional_diagnostics=diagnostics["conditional"],
                  trial_detail=counts, gate=dict(passed=False, prior=previous, new_trials=attempts, trials=combined,
                     selection_permitted=False, independent_test=False, p_value=None, explanation=plan["rules"]["scope"]),
                  verdict="已完成開發重播。只供比較與查錯，未完成獨立驗證，不可下單。")
    issues = _errors(result)
    if issues:
        raise ArithmeticError(" / ".join(issues[:3]))
    return result
