"""Predeclare one comparison, then derive bounded follow-up ideas from development only.

An adaptive comparison is exploratory. Never promote a strategy or feed cross-symbol,
validation or final outcomes, report prose, ticker names or model code to the planner.
"""
from __future__ import annotations

import math


THEORIES = {
    "momentum": "動量延續", "reversion": "短期反轉", "liquidity": "流動性與持續性",
    "discovery": "資料探索",
}
MODELS = {
    "raw": "原始對照", "formula": "公式門檻", "simple": "每五日一次", "turnover": "相同下單名額",
    "ridge": "Ridge", "elastic": "Elastic Net", "lightgbm": "LightGBM",
    "filtered": "公式後再篩選", "basic": "基礎價量 LightGBM",
    "xgboost": "XGBoost", "shuffled": "打亂標籤",
    "filtered_shuffled": "公式組內打亂標籤",
    "xgb_filtered": "公式後 XGBoost", "xgb_basic": "基礎價量 XGBoost",
    "xgb_shuffled": "XGBoost 打亂標籤", "xgb_filtered_shuffled": "XGBoost 公式組內打亂標籤",
}
_FORMULA = {
    "momentum": "20 日價格動量", "reversion": "5 日價格反轉",
    "liquidity": "Amihud 與 DFA 的組合",
}
FEATURES = {
    "f_ret": "單日回報", "f_gap": "隔夜跳空", "f_range": "日內振幅", "f_mom5": "5 日動量",
    "f_mom20": "20 日動量", "f_mom60": "60 日動量", "f_vol20": "20 日波動",
    "f_volume": "相對成交量", "f_dfa": "去趨勢波動 DFA", "f_hurst_rs": "Hurst R/S",
    "f_amihud": "Amihud 非流動性", "f_amihud_z": "標準化 Amihud", "f_drawdown": "價格回撤",
    "f_efficiency": "趨勢效率", "f_parkinson": "高低價波動", "f_entropy": "資訊熵",
    "f_js": "JS 散度", "f_mi": "互資訊", "f_cash_assets": "現金佔資產比率",
    "f_debt_assets": "長期負債佔資產比率", "f_net_margin": "淨利率", "f_insider_flow20": "內部人淨交易",
    "f_13f_activity": "13F 申報活動", "f_13f_breadth": "13F 持倉廣度",
    "f_ewma":"指數加權波動", "f_kalman":"卡爾曼濾波", "f_adaptive":"自適應卡爾曼濾波",
    "f_hmm":"隱藏馬可夫狀態", "f_cusum":"累積和", "f_hawkes":"Hawkes 強度",
    "f_garch":"GARCH 波動", "f_hurst":"變異函數 Hurst", "f_adf":"ADF 統計量",
    "f_kpss":"KPSS 統計量", "f_vr":"變異比率",
    "f_break": "與前高的距離", "f_ema_distance": "偏離 EMA24",
    "f_session_ret": "開盤以來回報", "f_bar_range": "五分鐘振幅",
    "f_bar_volume": "五分鐘相對量能", "f_session_fraction": "交易時段進度",
    **{f"f_{field}{unit}m": f"{unit} 分鐘{label}"
       for unit in (1, 5, 30) for field, label in
       (("rv", "實現波動"), ("last", "尾段回報"), ("late_volume", "尾段量佔比"))},
}
_GROUPS = {
    "momentum": {"f_mom5", "f_mom20", "f_mom60", "f_dfa", "f_hurst_rs", "f_efficiency", "f_break"},
    "reversion": {"f_drawdown", "f_gap", "f_ret", "f_range", "f_ema_distance", "f_session_ret"},
    "liquidity": {"f_volume", "f_amihud", "f_amihud_z", "f_vol20", "f_parkinson", "f_bar_volume"},
}


def _num(x):
    return x if type(x) in (int, float) and -1e15 < x < 1e15 and math.isfinite(x) else None


def agenda(config):
    """Preregister the target contrast independently of model rankings."""
    theory = config.get("hypothesis", "discovery")
    horizon = config.get("horizon", 5)
    if theory not in THEORIES or horizon not in (1, 5, 10, 20):
        raise ValueError("未知的研究假設或持有期。")
    event = config.get("mode") == "breakout"
    model = config.get("model","lightgbm")
    if model not in ("lightgbm","xgboost"):
        raise ValueError("未登記的主要模型。")
    xgb = model=="xgboost"
    clock = ("盤中接近前高，下一根五分鐘線開盤入場，按 EMA24 或收市前規則離場。"
             if event else f"收市後評分，翌日開盤入場，持有 {horizon} 個交易日後於開盤離場。")
    if theory == "discovery":
        question = "加入數學與市場特徵後，模型的扣費回報能否超越只用基礎價量的版本？"
        primary, control = model, "xgb_basic" if xgb else "basic"
    else:
        question = f"通過{_FORMULA[theory]}門檻後，再用 {MODELS[model]} 篩選能否改善扣費回報？"
        primary, control = "xgb_filtered" if xgb else "filtered", "formula"
    return {
        "question": question, "primary": primary, "control": control,
        "contrast": f"{MODELS[primary]} 對 {MODELS[control]}",
        "experiment": clock,
        "prediction": "固定資金與成本，主要版本的淨回報較高，日終最大回撤不增加。",
        "falsifier": "若淨回報未提高或日終回撤增加，撤回這項改善假設。任一組無成交則證據不足。",
    }


def _lead(learning, filtered=False, xgb=False):
    """Only locally defined feature keys with positive, finite training gain."""
    gains = {}
    field = "filtered_effects" if filtered and "filtered_effects" in learning else "effects"
    if xgb:
        field = "xgb_filtered_effects" if filtered else "xgb_effects"
    for row in learning.get(field) or []:
        key = row.get("feature")
        gain = _num(row.get("importance"))
        if key in FEATURES and gain is not None and 0 < gain <= 1:
            gains[key] = gain
    return max(sorted(gains), key=gains.get, default="")


def _trade_result(portfolio, name):
    row = portfolio.get(name) or {}
    if ((_num(row.get("trades")) or 0) <= 0 or row.get("matched") is False
            or any((row.get("rejected") or {}).values()) or row.get("unresolved") or row.get("quality_issues")):
        return None
    return _num(row.get("net"))


def summarize(report):
    """Use only fixed pair comparisons. Numerical ranks never select a new 'winner'."""
    if report.get("kind", "development") != "development":
        return {"findings": [], "warnings": [], "next": {}, "reason": "封存樣本不參與選題。",
                "feature": "", "focus": "", "outcome": "excluded"}
    config = report["config"]
    plan = agenda(config)
    theory = config.get("hypothesis", "discovery")
    horizon = config.get("horizon", 5)
    learning = report.get("learning") or {}
    portfolio = report.get("portfolio") or {}
    name, control = plan["primary"], plan["control"]
    main, base = portfolio.get(name) or {}, portfolio.get(control) or {}
    net, ref = _trade_result(portfolio, name), _trade_result(portfolio, control)
    dd, base_dd = _num(main.get("drawdown")), _num(base.get("drawdown"))
    tree_name = config.get("model","lightgbm")
    feature = _lead(learning, name in ("filtered","xgb_filtered"), tree_name=="xgboost")
    findings, warnings = [], []
    result = "insufficient"
    if None not in (net, ref, dd, base_dd):
        result = "supported" if net > ref and dd <= base_dd else "rejected"
        findings.append(f"{plan['contrast']}，淨回報相差 {(net-ref)*100:+.2f} 個百分點，"
                        f"日終最大回撤相差 {(dd-base_dd)*100:+.2f} 個百分點。")
        if result == "supported":
            findings.append("開發期符合預設的相對改善條件，仍需獨立驗證。")
        else:
            findings.append("開發期未同時提高淨回報及控制回撤，撤回這項改善假設。")
        if net <= 0:
            warnings.append("主要版本扣費後未盈利。")
    else:
        warnings.append("主要對照缺少成交、完整估值或已結算的回報，暫不能比較。")
    gross, stress = _num(main.get("gross")), _num(main.get("stress_net"))
    placebo_key = {"lightgbm":"shuffled","filtered":"filtered_shuffled","xgboost":"xgb_shuffled",
                   "xgb_filtered":"xgb_filtered_shuffled"}[name]
    within = name in ("filtered","xgb_filtered")
    legacy = name=="filtered" and placebo_key not in portfolio and not config.get("model")
    shuffled = _trade_result(portfolio, "shuffled" if legacy else placebo_key)
    tree = _trade_result(portfolio, "lightgbm" if legacy else name)
    overloaded = net is not None and ((net <= 0 and gross is not None and gross > 0) or
                                      (net > 0 and stress is not None and stress <= 0))
    placebo = tree is not None and shuffled is not None and tree <= shuffled
    if overloaded:
        warnings.append("主要版本在原有或加壓成本下失去正回報。")
    if placebo:
        warnings.append(("公式篩選後的" if within else "完整特徵的") + f" {MODELS[tree_name]} 未勝過打亂標籤的對照，訊號可能來自偶然。")
    if feature:
        findings.append(f"{MODELS[tree_name]} 訓練時以「{FEATURES[feature]}」的分裂增益最高，只代表模型使用程度。")

    # One interpretable intervention at a time, independent of witness_net and decay maxima.
    alternative = "reversion" if theory == "momentum" else "momentum"
    follow = {"hypothesis": alternative}
    if result == "insufficient":
        focus, reason = "sparse", "先檢查可用特徵和成交數量，再以另一個預設條件做對照。"
        follow = {"hypothesis": "discovery" if theory != "discovery" else "momentum"}
    elif overloaded:
        focus = "cost"
        if config.get("mode") != "breakout" and horizon < 20:
            follow = {"horizon": {1: 5, 5: 10, 10: 20}[horizon]}
            reason = "沿用原假設，把持有期延長一級，檢查減少換手能否抵消成本。"
        else:
            follow = {"hypothesis": "liquidity" if theory != "liquidity" else "discovery"}
            reason = "對照流動性門檻和直接評分，觀察扣費後差距。"
    elif placebo:
        focus, reason = "negative", "先用不同方向的簡單假設尋找反例，保留打亂標籤對照。"
    elif (_num(main.get("concentration")) or 0) > .65:
        focus, reason = "concentration", "表現集中於少數股票，換一個假設檢查集中情況是否延續。"
    elif (_num(main.get("positive_folds")) is not None and
          main["positive_folds"] * 2 <= len(learning.get("folds") or [])):
        focus, reason = "unstable", "最多一半時段錄得正回報，改查另一個條件能否跨時段重現。"
    elif dd > base_dd:
        focus, reason = "drawdown", "主要版本的回撤擴大，對照流動性條件對下行風險的影響。"
        follow = {"hypothesis": "liquidity" if theory != "liquidity" else "discovery"}
    else:
        suggested = next((key for key, group in _GROUPS.items() if feature in group), "")
        if suggested and suggested != theory:
            follow = {"hypothesis": suggested}
            focus, reason = "challenge", f"從訓練時的「{FEATURES[feature]}」線索提出可反駁的公式對照。"
        else:
            focus, reason = "challenge", "用另一個價格方向的假設作對照，檢查改善是否只跟隨大市。"
    if tree_name=="xgboost" and config.get("policy","standard")=="standard":
        if focus=="cost":
            follow, reason = {"policy":"buffer"}, "只改用入場門檻和冷卻期，檢查交易減少後成本與淨回報。"
        elif focus in ("unstable","drawdown"):
            follow, reason = {"policy":"regime"}, "只改用事前市場狀態限制，檢查避開弱勢高波動時能否改善回撤。"
    return {"findings": findings, "warnings": warnings, "next": follow, "reason": reason,
            "feature": feature, "focus": focus, "outcome": result}


def proposals(report):
    """Translate local development evidence to bounded, executable legacy proxy tests.

    Keep the bridge free of user notes, ticker names, arbitrary fields and performance
    values. Legacy intraday features are proxies and cannot replicate a daily model.
    """
    if (report.get("kind") != "development" or report.get("state") != "completed"
            or not report.get("config") or not report.get("portfolio")):
        return []
    lesson = summarize(report)
    if lesson["outcome"] == "insufficient":
        return []
    theory = lesson["next"].get("hypothesis", report["config"]["hypothesis"])
    anchor, direction, event = {
        "momentum": ("trend", "high", "偏離均線偏高"),
        "reversion": ("stretch", "low", "相對近期均值偏低"),
        "liquidity": ("volume_shock", "high", "相對量能偏高"),
        "discovery": ("range_break", "high", "價格接近前高"),
    }[theory]
    focus = lesson["focus"]
    if focus == "cost":
        family, lane, need = "hold", "deepen", "persistence"
        change = "僅把退出條件改為日線轉弱"
    elif focus in ("negative", "challenge"):
        family, lane, need = "contrast", "challenge", "regime"
        change = "改為同一指標的相反分組"
    else:
        family, lane = "regime", "deepen"
        need = "breadth" if focus == "concentration" else "regime"
        change = "只加入短線波動偏低的條件"
    return [dict(anchor=anchor, context="vol12", condition="low", direction=direction,
                 family=family, lane=lane, need=need, focus=focus,
                 question=f"以{event}作基準，{change}能否提高扣費回報？",
                 why="依多股開發線索提出盤中代理檢驗，另取樣本，重新估計門檻。",
                 experiment=f"先測{event}，再{change}，其餘設定保持一致。",
                 prediction="扣費後淨回報增加，最大回撤不擴大。",
                 falsifier="若淨回報沒有增加或回撤擴大，放棄這項改動。",
                 origin="多股票機器學習的開發復盤", parent=None, reading="", generator="local")]
