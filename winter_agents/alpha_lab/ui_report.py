"""Compact projections of one completed study. Never render or export arbitrary payloads."""
from __future__ import annotations

from collections import Counter
from datetime import date
import json
import math
import re

import streamlit as st

from . import insights, protocol
from .ui import EXTRAS, FILTERS, MODES, TREES, _TABLES, clean, policy_label


_BREAKOUT_DEFINITIONS = {
    "f_break": "五分鐘收市價相對之前 12 根最高價的偏離。",
    "f_ema_distance": "五分鐘收市價相對當日 EMA24 的偏離。",
    "f_session_ret": "五分鐘收市價相對當日開市價的變動。",
    "f_bar_range": "五分鐘高低價差除以該段開市價。",
    "f_bar_volume": "當段成交量除以最近 12 根的平均成交量，包含當段。",
    "f_session_fraction": "已完成的五分鐘線數佔全日預期根數的比例。",
}


def _number(value, scale=1., precision=2):
    if type(value) in (float, int) and math.isfinite(value):
        return round(float(value) * scale, precision)
    return None


def _n(value):
    return f"{value:,}" if type(value) is int else "—"


def _pct(value):
    return "—" if _number(value) is None else f"{value:+.2%}"


def _prob(value):
    return "—" if _number(value) is None else f"{value:.1%}"


def _metrics(*items):
    with st.container(horizontal=True):
        for label, value in items:
            st.metric(label, value, border=True)


def _notes(notes):
    for item in dict.fromkeys(clean(n, "") for n in notes):
        if item:
            st.text(item)


def _feature(name):
    return insights.FEATURES.get(name, "未列明特徵")


_DIAGNOSTIC = "僅供診斷，不能作為績效"


def _unsettled(row):
    return (row.get("matched") is False or any((_count(row.get(k)) or 0) > 0
             for k in ("unresolved","stale_marks","quality_issues"))
             or any((row.get("rejected") or {}).get(k) for k in ("no_fill", "missing_exit", "exit_already_due")))


def _quality(row):
    if _unsettled(row):
        return _DIAGNOSTIC
    if row.get("trades") == 0:
        return "未成交"
    return "完整" if row.get("matched") is True else "—"


def _placebo(primary):
    return {"lightgbm": "shuffled", "filtered": "filtered_shuffled",
            "xgboost": "xgb_shuffled", "xgb_filtered": "xgb_filtered_shuffled"}.get(primary)


def _outcomes(report):
    portfolio = report.get("portfolio", {})
    rows = []
    for key, name in insights.MODELS.items():
        if key not in portfolio:
            continue
        row = portfolio[key]
        rows.append({"版本": name, "估值及結算": _quality(row), "未平倉": _count(row.get("unresolved")),
                     "未能買入": _count((row.get("rejected") or {}).get("no_fill",0)),
                     "盤後核對異常": _count(row.get("quality_issues")),
                     "成交筆數": _count(row.get("trades")), "毛回報 %": _number(row.get("gross"), 100),
                     "成本 %": _number(row.get("cost"), 100), "淨回報 %": _number(row.get("net"), 100),
                     "日終最大回撤 %": _number(row.get("drawdown"), 100),
                     "雙倍成本淨回報 %": (None if row.get("stress_matched") is False or
                                      row.get("diagnostics_matched") is False else _number(row.get("stress_net"), 100)),
                     "正回報段數": _count(row.get("positive_folds")),
                     "盈利集中度 %": _number(row.get("concentration"), 100)})
    return rows


def _count(n):
    return n if type(n) is int and n >= 0 else None


def _chart(report, plan):
    trace = report.get("trace") or {}
    days, curves = trace.get("days", []), trace.get("curves", {})
    if not days:
        return
    selected = [plan["primary"], plan["control"]]
    valid = {k for k in insights.MODELS if k in curves and len(curves[k]) == len(days)
             and all(_number(v) is not None for v in curves[k])}
    if not set(selected) <= valid or sorted(set(days)) != days:
        st.caption("回報曲線與交易日未能對齊，暫不繪圖。")
        return
    other = [k for k in insights.MODELS if k in valid and k not in selected]
    with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
        st.markdown("**扣費後累計回報**")
        if other and report["kind"] == "development":
            extra = st.selectbox("疊加一個版本", other, index=None, key="alpha_curve_" + report["id"],
                                 label_visibility="collapsed", width=220, placeholder="再比較一個版本",
                                 format_func=insights.MODELS.get)
            if extra in other:
                selected.append(extra)
    incomplete = [k for k in selected if _unsettled(report["portfolio"].get(k, {}))]
    if incomplete:
        st.warning("圖中「" + "、".join(insights.MODELS[k] for k in incomplete) +
                   "」有未平倉、未成交、估值或行情核對缺口，曲線" + _DIAGNOSTIC + "。")
    legend = {k: insights.MODELS[k] + ("（僅供診斷）" if k in incomplete else "") for k in selected}
    frame = {"交易日": [date.fromisoformat(day) for day in days],
             **{legend[k]: [v * 100 for v in curves[k]] for k in selected}}
    st.line_chart(frame, x="交易日", y_label="累計淨回報（%）", height=280,
                  alt="按交易日比較累計淨回報，包括" + "、".join(legend.values()))


def _gate(gate, held):
    if not gate:
        return
    passed = gate.get("passed") is True
    stage = "獨立驗證" if held else "開發檢查"
    with st.container(border=True, gap="xsmall"):
        st.badge(("通過" if passed else "未通過") + stage,
                 color="blue" if passed else "orange", icon=":material/rule:")
        reasons = gate.get("reasons", [])
        _notes(reasons[:2])
        with st.expander("查看完整檢查依據", key="alpha_checks"):
            _notes(reasons[2:])
            if "lower_excess" in gate:
                lower = _number(gate.get("lower_excess"), 10000, 3)
                p = _number(gate.get("p_adjusted"), 1, 4)
                descriptor = "單一預設比較" if held else f"累計探索 {_n(gate.get('trials'))} 次"
                st.text(f"每日淨回報差的下界 {lower if lower is not None else '—'} 基點　·　"
                        f"{'單尾' if held else '校正後'} p 值 {p if p is not None else '—'}　·　{descriptor}")
                st.caption("按日配對主要版本及對照組，用移動區塊重抽樣估計平均差的第 5 百分位。"
                           + ("" if held else "單尾 p 值已按探索次數校正。"))
            if gate.get("dsr") or gate.get("pbo"):
                dsr = _prob((gate.get("dsr") or {}).get("probability"))
                pbo = _prob((gate.get("pbo") or {}).get("probability"))
                st.text(f"調整搜尋偏差後的夏普比率檢驗（DSR）　{dsr}　·　回測過擬合估計（PBO）　{pbo}")
                st.caption("DSR 檢查多次嘗試後的統計證據，PBO 比較候選組在不同切分中的排名反轉。"
                           "兩者都無法預測未來盈利機率。")
            _notes(gate.get("errors", []))


def _compare(report, plan, lesson, total, legacy):
    held = report["kind"] == "validation"
    if held:
        st.text("只核對事先指定的主要版本與對照組。這次結果不參與下一題選擇。")
    else:
        _notes([n for n in lesson["findings"] if "分裂增益" not in n])
        if lesson["warnings"]:
            st.warning(" ".join(clean(x) for x in lesson["warnings"]))
    gate = report.get("gate", {})
    _gate(gate, held)
    _chart(report, plan)
    outcomes = _outcomes(report)
    if not outcomes:
        st.caption("未取得可比的資金組合。")
        return
    placebo = _placebo(plan["primary"])
    priority = (plan["primary"], plan["control"], placebo)
    order = {insights.MODELS[k]: i for i, k in enumerate(priority) if k in insights.MODELS}
    outcomes.sort(key=lambda r: order.get(r["版本"], len(priority)))
    if not held and placebo in report["portfolio"] and placebo in insights.MODELS:
        st.caption(f"先看已登記的主要版本和對照，再看「{insights.MODELS[placebo]}」。"
                   "安慰劑沿用同一組模型和訓練樣本，只打亂訓練結果。")
    incomplete = [r["版本"] for r in outcomes if r["估值及結算"] == _DIAGNOSTIC]
    if incomplete:
        st.warning("下表「" + "、".join(incomplete) + "」有未平倉、未成交、估值或行情核對缺口，整列數值" + _DIAGNOSTIC + "。")
    st.dataframe(outcomes, hide_index=True, alt="各版本資金組合的成交數、毛回報、成本、淨回報和壓力測試")
    st.caption("回撤按日終權益計算，沒有反映盤中最低點。沒有成交或結算不完整的版本無法直接比較。")
    if not held:
        st.caption("相同下單名額按每個時點的預算比較，實際換手可以不同。")
    details = [{"版本": insights.MODELS[k], "估值及結算": _quality(v),
                **({} if held else {"1.5 倍成本淨回報 %": _number(v.get("higher_cost_net"), 100)}),
                "延遲成交淨回報 %": (None if v.get("delayed_matched") is False else _number(v.get("delayed_net"), 100)),
                "跨股票淨回報 %": _number(v.get("witness_net"), 100),
                "交易股票": v.get("active_names"), "無法證實成交": v.get("rejected", {}).get("no_fill", 0),
                "未結算": v.get("unresolved"), "沿用舊估值": v.get("stale_marks")}
               for k, v in report.get("portfolio", {}).items() if k in (plan["primary"], plan["control"])
               and ("delayed_net" in v or "higher_cost_net" in v or "witness_net" in v)]
    probes = []
    for item in report.get("sensitivity", []):
        feature = item.get("omit_feature")
        name = ("移除特徵「" + _feature(feature) + "」" if feature else
                "移除主要貢獻股票" if item.get("omit_symbol") else "移除條件後重驗")
        probes.append({"重估條件": name, "估值及結算": _quality(item), "主要淨回報 %": _number(item.get("net"), 100),
                       "對照淨回報 %": _number(item.get("control_net"), 100),
                       "成交筆數": item.get("trades")})
    if details or probes:
        with st.expander("成交敏感度與資料缺口", key="alpha_risk"):
            if any(r["估值及結算"] == _DIAGNOSTIC for r in details + probes):
                st.warning("估值、結算或重估檢查未通過的數值" + _DIAGNOSTIC + "。")
            if details:
                st.dataframe(details, hide_index=True, alt="主要版本及對照組延遲成交、加壓成本和未結算情況")
                if not held:
                    st.caption("跨股票組與訓練組共用日期，只用於開發診斷。")
            if probes:
                st.caption(f"按已登記的「{insights.MODELS[plan['primary']]}」及其對照作敏感度檢查。")
                st.dataframe(probes, hide_index=True, alt="各自移除單項特徵或主要股票後的重新訓練回測")
                st.caption("這些事後檢查量度結果對個別輸入的依賴，不能代替新時段的驗證。")
    config = _config(report)
    if legacy:
        config = {k: v for k, v in config.items() if k in report["config"]}
    summary = {"設定": config, "主要對照": plan["contrast"],
               "獨立驗證" if held else "開發期回測": outcomes,
               "檢查通過": bool(gate.get("passed")) if gate else None,
               "用途": "舊版存檔，僅供查閱" if legacy else "僅供本機研究"}
    name = "winter-alpha-comparison"
    if total:
        n = len(report["rounds"])
        summary.update(目前輪次=n, 最終輪次=total, 歷史輪次僅供查閱=n < total)
        name += f"-round-{n}-of-{total}"
    st.download_button("下載對照摘要", json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False),
                       name + ".json", "application/json", key="alpha_summary",
                       icon=":material/download:", on_click="ignore")


def _stamp(value):
    if isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value):
        return value[:12]
    return "—"


def _sources_used(report):
    coverage = report.get("coverage", {})
    tables = coverage.get("tables", {})
    if not tables:
        return
    with st.expander("核對這次使用的資料及版本", key="alpha_provenance"):
        st.caption("以下只列出這次實際讀取的資料表。指紋顯示首 12 位，方便核對兩次研究的輸入。")
        rows = [{"資料表": label, "資料指紋": _stamp(tables[k].get("sha256")),
                 "來源批次": _stamp(tables[k].get("version"))} for k, label in _TABLES.items() if k in tables]
        if rows:
            st.dataframe(rows, hide_index=True, alt="已使用資料表的內容及批次指紋")
        st.text(f"資料目錄 {_stamp(coverage.get('version'))}　·　研究程式 {_stamp(report.get('engine'))}"
                f"　·　預先登記 {_stamp(report.get('protocol_hash'))}")
        packages = report.get("versions", {})
        labels = [f"{insights.MODELS[k]} {v}" for k in ("lightgbm", "xgboost")
                  if isinstance(v := packages.get(k), str) and re.fullmatch(r"[0-9.]{1,25}", v)]
        if labels:
            st.caption("本機套件　" + "　·　".join(labels))


def _training_rows(folds, report):
    """Keep available labels separate from the rows the estimator actually received."""
    labels = {"all": "完整特徵", "filtered": "先通過公式", "basic": "基礎價量"}
    choices = [k for k in labels if any(k in f.get("views", {}) for f in folds)]
    if not choices:
        return folds, "完整特徵"
    st.markdown("**實際訓練用量**")
    rows = []
    for f in folds:
        for k in choices:
            v = f.get("views", {}).get(k, {})
            rows.append({"段": f["fold"], "訓練資料": labels[k], "合資格筆數": v.get("available_rows"),
                         "實際訓練筆數": v.get("fit_rows"), "特徵數": len(v.get("features", [])),
                         "說明": clean(v.get("error"), "—")})
    st.dataframe(rows, hide_index=True, alt="三種訓練資料在每一段的合資格筆數、實際用量及特徵數")
    st.caption("只計已知離場結果且未被隔離的訓練樣本。訓練時可能抽樣或剔除全空白事件。"
               "各段的訓練歷史重疊，不能直接相加。")
    key = "all" if report["config"]["hypothesis"] == "discovery" else "filtered"
    if key not in choices:
        key = choices[0]
    if len(choices) > 1:
        key = st.pills("檢查特徵的訓練組別", choices, format_func=labels.get, default=key,
                       required=True, key="alpha_feature_set_" + report["id"])
    return [f.get("views", {}).get(key, {}) for f in folds], labels[key]


def _usage(report):
    from . import ui_phase9
    c, learning = report.get("coverage", {}), report.get("learning", {})
    held = report["kind"] == "validation"
    shown = [("實際選取", "selected_symbols"), ("訓練組", "train_symbols"), ("跨股票檢查組", "witness_symbols")]
    if held:
        st.caption("沿用開發期已登記的股票及分組，表內筆數只計這次獨立驗證。")
    else:
        shown = [("歷史成分股", "initial_universe"), ("選取上限", "requested_symbols"),
                 *shown, ("重用開發股票", "reused_symbols")]
    st.dataframe([{name: c.get(key) for name, key in shown}], hide_index=True,
                 alt="歷史股票總數、預設上限、實際選股及樣本分組")
    if c.get("cohort_source") and not held:
        st.caption("這次對照沿用來源研究已登記的同一批股票，沒有重新選股。")
    elif report["config"].get("fresh_only") and not held:
        st.caption("首次選股排除了這個時段及暖機期用過的股票。同時段換股仍屬開發研究。")
    if c.get("conflict_keys"):
        st.caption(f"樣本登記覆蓋 {_n(c['conflict_keys'])} 個代號，當中 {_n(c.get('additional_aliases'))} 個為額外歷史別名。")
    if c.get("intraday_audit"):
        audit=c["intraday_audit"]
        st.markdown("**盤後核對**")
        st.dataframe([{"價格路徑不完整":audit["unpriced"],"未能核對":audit["unknown"],
                       "交易日不完整":audit["incomplete"],"上游標記":audit["upstream"],
                       "收市差異過大":audit["gap"],"核對異常事件":audit["affected"],
                       "額外隔離標籤":audit["quarantined"]}],hide_index=True,
                      alt="盤後逐項核對事件，個別原因可以重疊")
        st.caption("同一事件可能涉及多個原因。收市後才可見的核對資料不會改變當天的候選及下單次序。")
    excluded = dict(c.get("exclusions", {}), no_sip_at_anchor=c.get("no_sip_at_anchor", 0))
    labels = {"protected": "已有保護用途", "invalid_id": "識別碼不符", "limit": "達到上限",
              "previously_used": "已用於開發研究",
              "no_sip_at_anchor": "開始時沒有五分鐘樣本", "ambiguous_ticker": "代號重複"}
    reasons = [f"{label} {_n(excluded[k])} 隻" for k, label in labels.items() if excluded.get(k)]
    if reasons:
        st.caption("未納入的原因　" + "　·　".join(reasons))
    st.text(f"暖機自 {c.get('warmup_start', '—')} 起，共 {_n(c.get('warmup_sessions'))} 個交易日。"
            f"研究期涵蓋 {_n(c.get('sessions'))} 個交易日。")
    _metrics(("成分股股票日", _n(c.get("member_rows"))), ("有價量的股票日", _n(c.get("priced_member_rows"))),
             ("候選事件", _n(c.get("eligible_rows"))), ("有結果的事件", _n(c.get("labels"))))
    st.caption("一隻股票在一個交易日算一個股票日。候選事件可重疊，未必實際成交。")
    if "available_scores" in c:
        st.text(f"候選來自 {_n(c.get('candidate_symbols'))} 隻股票。公式可計算 {_n(c['available_scores'])} 筆，"
                f"通過門檻 {_n(c.get('pass_rows'))} 筆，缺少分數 {_n(c.get('formula_missing'))} 筆。")
        st.caption(FILTERS[report["config"]["hypothesis"]])
    extra_status = {"available": "可用", "partial": "部分可用", "unavailable": "未採用"}
    extra = [{"來源": EXTRAS[k], "狀態": extra_status.get(v.get("status"), "待核對"),
              "有值的股票日": v.get("rows"), "說明": clean(v.get("reason"), "—")}
             for k, v in c.get("extras", {}).items() if k in EXTRAS and k != "minute_audit"]
    if extra:
        st.dataframe(extra, hide_index=True, alt="補充資料匹配到的股票日及缺口")
    ui_phase9.sources(c)
    folds, group = _training_rows(learning.get("folds", []), report)
    retained = Counter(k for f in folds for k in f.get("features", []))
    features = list(dict.fromkeys([*c.get("features", []), *retained]))
    if features:
        st.markdown(f"**特徵覆蓋**　·　{len(features)} 項候選，{len(retained)} 項曾用於「{group}」訓練")
        rows = []
        count_label = "有值的候選事件" if report["config"]["mode"] == "breakout" else "有值的股票日"
        for name in features:
            why = [f.get("excluded", {}).get(name, "") for f in folds]
            labels = {"sparse": "觀察不足", "constant_or_extreme": "沒有變化或極端值", "redundant": "高度相關"}
            notes = [labels.get(x.split(":", 1)[0], "未採用") for x in why if x]
            if not retained[name] and not notes:
                notes.append("此組沒有採用")
            rows.append({"特徵": _feature(name), count_label: c.get("feature_rows", {}).get(name),
                         "採用段數": retained[name], "排除原因": "、".join(dict.fromkeys(notes)) or "—",
                         "定義": clean(c.get("definitions", {}).get(name), _BREAKOUT_DEFINITIONS.get(name, "—"))})
        st.dataframe(rows, hide_index=True, alt="各特徵的觀察數、進入完整模型的時段數及排除原因")
    _notes([*c.get("warnings", []), *learning.get("warnings", []), *report.get("warnings", [])])
    _sources_used(report)


def _timing(report):
    learning = report.get("learning", {})
    folds = learning.get("folds", [])
    if not folds:
        st.caption("沒有完整的向前測試段。")
        return
    st.caption("按登記設定在開發資料上重估一次，再核對未見時段。" if report["kind"] == "validation" else
               "訓練只使用離場結果已知、且早於隔離日的樣本，再對下一段逐日評分。每段重新估計特徵門檻。")
    states = {"ok": "完整", "partial": "部分可用", "insufficient": "不足"}
    st.dataframe([{"段": f["fold"], "狀態": states.get(f.get("status"), "待核對"),
                   "首個訓練日": f.get("train_start"), "最遲標籤日": f.get("label_end"),
                   "隔離日": f.get("embargo"), "測試起日": f.get("test_start"), "測試迄日": f.get("test_end"),
                   "訓練筆數": f.get("train_rows"), "剔除重疊": f.get("purged_rows"),
                   "測試候選": f.get("test_rows"), "實際訓練股票": f.get("train_symbols")} for f in folds],
                 hide_index=True, alt="各段訓練、標籤成熟、隔離及測試的先後順序")
    if report["kind"] == "validation":
        # Frozen calibration counts are from before blind observations were opened.
        actual = learning.get("predictions", {})
        counts = [{"版本": label, "原訓練組已評分": actual[k],
                   "跨股票組已評分": learning.get("witness_predictions", {}).get(k)}
                  for k, label in insights.MODELS.items() if k in actual]
        if counts:
            st.dataframe(counts, hide_index=True, alt="凍結版本在獨立時段的實際評分筆數")
        st.caption("驗證期的公式有值及通過門檻筆數請見「資料用量」。")
        return
    st.markdown("**各段公式覆蓋**")
    st.dataframe([{"段": f["fold"], "開發組候選": f.get("ordinary_rows"),
                   "開發組公式有值": f.get("formula_available"), "開發組通過": f.get("formula_pass"),
                   "跨股票候選": f.get("witness_rows"), "跨股票通過": f.get("witness_formula_pass"),
                   "估計模型數": len(f.get("fitted", []))} for f in folds],
                 hide_index=True, alt="逐段比較公式可計算及通過門檻的候選數")
    names = {"metrics": "開發組", "witness_metrics": "跨股票組"}
    key = st.pills("評分組別", list(names), format_func=names.get, required=True, default="metrics",
                   key="alpha_diagnostic")
    metrics = learning.get(key, {})
    if key == "witness_metrics":
        st.caption("跨股票組不參與訓練或下一題決策。它與開發組共用交易日期，仍屬開發診斷。")
    rows = [{"版本": insights.MODELS[k], "已評分": v.get("scored"), "結果已知": v.get("labeled"),
             "排名相關": _number(v.get("rank_ic"), 1, 4), "可比較日數": v.get("ic_days"),
             "首尾組差（基點）": _number(v.get("spread_bp"))}
            for k, v in metrics.items() if k in insights.MODELS]
    if rows:
        st.dataframe(rows, hide_index=True, alt="分組後的每日排名相關及首尾四分位候選回報差")
        st.caption("每日比較分數與實際淨回報的股票排名。少於三隻或排名完全相同時不計相關。"
                   "首尾四分位的差距按候選結果計算，未套用資金及持倉限制。")


def _signals(report, plan):
    learning = report.get("learning", {})
    st.caption("只解釋訓練資料中的模型行為。特徵重要度不代表因果關係。")
    primary = plan["primary"]
    filtered = primary in ("filtered", "xgb_filtered")
    family = "xgboost" if primary in ("xgboost", "xgb_filtered") else "lightgbm"
    model = TREES[family]
    prefix = "xgb_" if family == "xgboost" else ""
    use_gain = filtered and isinstance(learning.get(prefix + "filtered_effects"), list)
    use_probes = filtered and isinstance(learning.get(prefix + "filtered_interactions"), list)
    if filtered:
        missing = [name for name, present in (("特徵增益", use_gain), ("交互探測", use_probes)) if not present]
        if missing:
            st.caption("這份紀錄缺少公式組的「" + "、".join(missing) +
                       f"」，相應欄位沿用全樣本 {model}，不能直接解釋通過公式後的篩選。")
        else:
            st.caption(f"特徵增益和交互探測來自只用通過公式的事件訓練的 {model}。")
    effects = learning.get(prefix + ("filtered_effects" if use_gain else "effects")) or []
    gain = [{"特徵": _feature(x.get("feature")), "分裂增益佔比 %": _number(x.get("importance"), 100)}
            for x in sorted(effects, key=lambda row: -row.get("importance", 0)) if x.get("importance", 0) > 0]
    if gain:
        st.markdown(f"**{model} 主要特徵**　·　" + ("通過公式的訓練樣本" if use_gain else "全樣本"))
        st.bar_chart(gain[:10], x="特徵", y="分裂增益佔比 %", horizontal=True, sort=False,
                     height=min(330, 58 + 28 * len(gain)), alt="按平均訓練分裂增益列出首十項特徵")
    else:
        st.caption(f"沒有可核對的 {model} 分裂增益。")
    probes = learning.get(prefix + ("filtered_interactions" if use_probes else "interactions")) or []
    interactions = [{"特徵 A": _feature(x["left"]), "特徵 B": _feature(x["right"]),
                     "預測交互差（基點）": _number(x.get("interaction_bp")),
                     "探測段數": x.get("folds"), "正差段數": x.get("positive_folds")}
                    for x in probes]
    if interactions:
        st.markdown("**兩項特徵一起改變時**　·　" + ("通過公式的訓練樣本" if use_probes else "全樣本"))
        st.dataframe(interactions, hide_index=True, alt="兩因子分位數變動的交互預測差與方向")
        st.caption("把兩項輸入分別調至訓練期的高低四分位，檢查其中一項的預測差是否隨另一項改變。"
                   "這是人工改動輸入的估算，不能當作回測盈利。")
    regimes = learning.get("regimes", [])
    if regimes:
        st.markdown("**按訓練期中位數分組**　·　全樣本")
        st.dataframe([{"段": x.get("fold"), "條件": _feature(x.get("feature")),
                       "組別": "偏高" if x.get("state") == "high" else "偏低",
                       "候選筆數": x.get("rows"), "平均淨回報（基點）": _number(x.get("net_bp"))}
                      for x in regimes], hide_index=True, alt="各訓練段的市場狀態及候選回報")
    if report.get("decay"):
        st.markdown("**訊號與持有期**")
        st.dataframe([{"交易日": x.get("horizon"), "已知結果": x.get("rows"),
                       "平均淨回報（基點）": _number(x.get("mean_net"), 10000),
                       "通過公式": x.get("passed"), "未通過公式": x.get("rejected"),
                       "通過減未通過（基點）": _number(x.get("spread"), 10000)}
                      for x in report["decay"]], hide_index=True, alt="不同持有期的候選淨回報")
        st.caption("各期限可觀察的筆數可能不同。後續課題不會直接採用最高回報的期限。")


def _next(report, plan, lesson, prepare, snapshots):
    config = report["config"]
    st.markdown("**原有假設**")
    st.text(plan["question"])
    st.caption(plan["experiment"] + plan["prediction"] + plan["falsifier"])
    _notes([*lesson["findings"], *lesson["warnings"]])
    if report.get("rounds"):
        _rounds(report, snapshots)
    follow = lesson["next"]
    next_cfg = {**config, **follow}
    next_plan = insights.agenda(next_cfg)
    with st.container(border=True, gap="small"):
        st.markdown("**下一題**　·　" + insights.THEORIES[next_cfg["hypothesis"]])
        st.text(lesson["reason"])
        st.caption(next_plan["contrast"] + "　·　" + policy_label(next_cfg))
        st.text(next_plan["question"])
        st.caption(next_plan["experiment"] + ("同一時段重跑會改選股票。" if next_cfg.get("fresh_only") else "")
                   + "沿用資料屬再次探索。主要對照、成本與歷史用途仍須核對。")
        if prepare:
            st.button("填入下一題設定", icon=":material/edit_note:", key="alpha_follow", on_click=prepare,
                      args=(config, follow), help="只會填入設定，須按「開始本機研究」才會執行。")


def _rounds(report, snapshots):
    st.markdown("**每輪研究的預設對照**")
    rows = []
    outcome = {"supported": "符合相對改善", "rejected": "未符合改善", "insufficient": "證據不足"}
    for i, r in enumerate(report["rounds"], 1):
        source = snapshots[i - 1] if snapshots else (report if i == len(report["rounds"]) else {})
        books = source.get("portfolio", {})
        pair = [books.get(r.get(k), {}) for k in ("primary", "control")]
        quality = _DIAGNOSTIC if any(map(_unsettled, pair)) else (
            "完整" if all(x.get("matched") is True for x in pair) else "—")
        config = source.get("config", r)
        rows.append({"輪次": i, "估值及結算": quality, "假設": insights.THEORIES.get(r.get("hypothesis"), "—"),
                     "主模型": TREES.get(config.get("model"), "—"),
                     "規則": policy_label(config) if "policy" in config else "—",
                     "持有日數": r.get("horizon") if report["config"]["mode"] == "daily" else None,
                     "主要版本": insights.MODELS.get(r.get("primary"), "—"),
                     "主要淨回報 %": _number(r.get("net"), 100),
                     "對照": insights.MODELS.get(r.get("control"), "—"),
                     "對照淨回報 %": _number(r.get("control_net"), 100),
                     "主要版本成交": r.get("trades"), "假設結果": outcome.get(r.get("outcome"), "—"),
                     "開發檢查": "通過" if r.get("passed") else "未通過",
                     "探索次數": r.get("trials"), "後續研究依據": clean(r.get("reason"), "—")})
    if any(r["估值及結算"] == _DIAGNOSTIC for r in rows):
        st.warning("任一對照版本有未平倉、未成交、估值或行情核對缺口時，該輪數值" + _DIAGNOSTIC + "。")
    st.dataframe(rows, hide_index=True, alt="每次調整研究設定後的主模型、入場規則、對照結果及理由")
    st.caption("各輪共用開發資料。多次調整增加偶然找到好結果的機會。")


def _config(report):
    cfg = report["config"]
    if report.get("kind") != "validation" or cfg.get("folds") != 1:
        return protocol.checked(cfg)
    # Validation is a locked one-block study, never an editable launch configuration.
    return dict(protocol.checked({**cfg, "folds": 2}), folds=1)


def _historical(report, cfg):
    """Historical outcomes remain frozen even when the current decision rules have changed."""
    saved = report.get("agenda") or {}
    pair = (saved.get("primary"), saved.get("control"))
    plan = insights.agenda(cfg)
    if all(k in insights.MODELS for k in pair):
        a, b = pair
        plan.update(primary=a, control=b, contrast=f"{insights.MODELS[a]} 對 {insights.MODELS[b]}")
    info = report.get("insights") or {}
    return plan, {"findings": info.get("findings") or [], "warnings": info.get("warnings") or []}


def show(report, prepare, *, snapshots=(), legacy=False):
    if report.get("kind") not in ("development", "validation"):
        st.warning("未能識別這份研究的用途，請檢查報告版本。")
        return
    held = report["kind"] == "validation"
    config = _config(report)
    if legacy:
        plan, lesson = _historical(report, config)
    else:
        plan = insights.agenda(config)
        lesson = insights.summarize(report)
    coverage = report.get("coverage", {})
    main = report.get("portfolio", {}).get(plan["primary"], {})
    if held:
        st.badge("獨立驗證　·　僅供讀取", color="blue", icon=":material/lock:")
    st.markdown(f"**{MODES[config['mode']]}　·　{insights.THEORIES[config['hypothesis']]}**"
                f"　{config['start']} 至 {config['end']}　·　來回成本 {config['cost_bps']} 基點")
    rules = "　·　" + policy_label(config) if "policy" in report["config"] else ""
    family = TREES[config.get("model", "lightgbm")]
    comparison = f"{family}　·　" if family not in plan["contrast"] else ""
    st.caption(f"主要對照　{comparison}{plan['contrast']}{rules}　·　" + clean(report.get("origin"), "本機研究設定"))
    if _unsettled(main):
        st.warning(f"主要版本仍有未平倉、未成交、估值或行情核對缺口，數值{_DIAGNOSTIC}。")
    _metrics(("選取股票", _n(coverage.get("selected_symbols"))),
             ("主要版本成交", _n(main.get("trades"))),
             ("主要版本淨回報", "不可評估" if _unsettled(main) or main.get("trades") == 0 else _pct(main.get("net"))))
    pages = {"compare": "策略對照", "usage": "資料用量", "timing": "分段檢查"}
    if not held:
        if report.get("diagnostics"):
            pages["experiments"] = "市場與交易"
        pages.update(signals="模型線索", next="復盤與下一題" if not legacy and report["state"] == "completed" else "研究復盤")
    if st.session_state.get("alpha_report", "compare") not in pages:
        del st.session_state["alpha_report"]
    part = st.segmented_control("研究報告", list(pages), format_func=pages.get,
                                default="compare", required=True, key="alpha_report")
    if part == "compare":
        _compare(report, plan, lesson, len(snapshots), legacy)
    elif part == "experiments" and not held:
        from . import ui_phase9
        ui_phase9.show(report)
    elif part == "signals" and not held:
        _signals(report, plan)
    elif part == "next" and not held:
        if not legacy and report["state"] == "completed":
            _next(report, plan, lesson, prepare, snapshots)
        else:
            if legacy:
                st.caption("以下保留當時記錄的判斷，不會按新規則重新選題。")
            _notes(lesson["findings"] + lesson["warnings"])
            if report.get("rounds"):
                _rounds(report, snapshots)
    else:
        {"usage": _usage, "timing": _timing}[part](report)
