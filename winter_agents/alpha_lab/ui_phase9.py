"""Read-only development diagnostics and evidence for the optional data sources."""
from __future__ import annotations

import streamlit as st

from .ui import POLICIES, clean, policy_label
from .ui_report import _count, _n, _number


_STATES = {"up_calm": "偏強、一般波動", "up_stress": "偏強、高波動", "down_calm": "偏弱、一般波動",
           "down_stress": "偏弱、高波動", "unknown": "資料不足"}
_ENSEMBLE = {"equal": "等權組合", "dynamic": "動態組合"}
_FILLS = {"open1m": "首分鐘開市價", "vwap1m": "首分鐘成交量加權均價"}
_LINKAGE = {
    "form4_verified_symbols": ("Form 4", "有申報佐證的股票數"),
    "form4_conflict_symbols": ("Form 4", "公司或申報身分有衝突的股票數"),
    "xbrl_mismatch_rows": ("XBRL", "公司識別碼不符而排除的指標筆數"),
    "xbrl_conflict_accessions": ("XBRL", "公司識別碼有衝突的文件數"),
    "cusip_candidate_symbols": ("CUSIP", "找到參考紀錄的股票數"),
    "cusip_ambiguous_symbols": ("CUSIP", "對照不唯一或有衝突的股票數"),
    "cusip_shared_codes": ("CUSIP", "多隻股票共用的識別碼數"),
    "cusip_quarter_links": ("CUSIP", "季末有效的股票與季度配對數"),
    "linked_13f_filings": ("13F", "原始申報文件與股票配對數"),
}


def _factor_rows(coverage):
    from ..quant_science.catalog import DEFS
    rows = []
    for item in coverage.get("factor_catalog") or []:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str):
            continue
        src = item.get("source")
        details = DEFS.get(src) if isinstance(src, str) and item["key"] == "f_" + src else None
        rows.append({"擴展因子": clean(item.get("name"), "未列明"),
                     "資料來源": details[0] if details else clean(src, "未列明"),
                     "觀察筆數": _count(coverage.get("feature_rows", {}).get(item["key"])),
                     "定義": details[3] if details else "—", "限制": details[4] if details else "—"})
    return rows


def sources(coverage):
    linkage = coverage.get("linkage") or {}
    linked = [{"來源": source, "核對項目": label, "數量": _count(linkage[k])}
              for k, (source, label) in _LINKAGE.items() if k in linkage]
    if linked:
        with st.expander("申報及證券身分核對明細", key="alpha_linkage"):
            st.dataframe(linked, hide_index=True, alt="Form 4、財報及機構申報的身分核對與衝突統計")
            st.caption("公司識別碼（CIK）對應申報人，證券識別碼（CUSIP）對應證券。"
                       "股票、文件和配對數的單位不同，不能直接相加。")
    audit = coverage.get("minute_audit")
    if audit:
        labels = {"available": "可用", "partial": "部分可用", "unavailable": "無法核對"}
        st.markdown("**首分鐘成交核對**　·　" + labels.get(audit.get("status"), "待核對"))
        st.dataframe([{"候選事件": _count(audit.get("eligible")), "已核對": _count(audit.get("verified")),
                       "未核對": _count(audit.get("unverified")), "新增隔離標籤": _count(audit.get("quarantined")),
                       "可核對延遲成交": _count(audit.get("delay_verified")),
                       "可核對首分鐘開市價": _count(audit.get("open1m_verified")),
                       "可核對加權均價": _count(audit.get("vwap_verified"))}],
                     hide_index=True, alt="五分鐘候選事件可由首分鐘行情核對的筆數及隔離標籤數量")
        if audit.get("status") == "unavailable":
            st.warning("本輪無法用一分鐘行情核對模擬成交。保留的數值僅供診斷。")
        else:
            st.caption("逐筆檢查原定進出場及離場前的五分鐘路徑。未能核對的結果不能當作可靠成交。")
        gaps = audit.get("missing_5m")
        if gaps and audit.get("status") != "unavailable":
            counts = [("齊全", "complete"), ("缺 1 分鐘", "missing_one"), ("缺 2–4 分鐘", "missing_many"),
                      ("全缺", "missing_all")]
            st.caption("只看原本缺少五分鐘線的區間，核對每格的一分鐘線。同一股票同一日的每格只計一次。"
                       + "　·　".join(f"{label} {_n(gaps.get(k))} 格" for label, k in counts))
        if audit.get("missing_legs") and audit.get("status") != "unavailable":
            legs = audit["missing_legs"]
            with st.expander("缺失成交價能否由首分鐘行情核實？", key="alpha_missing_fills"):
                st.text(f"原定進場或離場缺價共 {_n(audit.get('missing_paths'))} 筆候選事件，"
                        f"其中 {_n(audit.get('recovered_paths'))} 筆可完整核對。每件只計一次。")
                rows = [{"成交時點": label, "缺價": _count(legs[k].get("missing")),
                         "有首分鐘報價": _count(legs[k].get("first_minute")),
                         "路徑完整": _count(legs[k].get("complete_path"))}
                        for k, label in (("entry", "原定進場"), ("delayed", "延遲進場"), ("exit", "離場"))
                        if k in legs]
                if rows:
                    st.dataframe(rows, hide_index=True, alt="原定進場、延遲進場及離場缺價後的首分鐘覆核")
                st.caption("同一事件可在多個時點缺價，不能把各列相加。即使取得離場首價，"
                           "離場前若有行情缺口，仍無法確定原定離場時點。")
    if coverage.get("factor_catalog"):
        rows = _factor_rows(coverage)
        with st.expander(f"核對 {len(rows)} 項擴展因子的來源", key="alpha_factors"):
            st.dataframe(rows, hide_index=True, alt="候選擴展因子、來源、可觀察筆數和適用限制")
            st.caption("有觀察值的候選因子仍須通過逐段訓練檢查。下方可核對實際採用情況。")


def _regimes(rows):
    result = []
    for row in rows:
        if row.get("state") not in _STATES:
            continue
        valid = row.get("matched") is True
        result.append({"入場訊號市況": _STATES[row["state"]], "日數": _count(row.get("days")),
                       "主要貢獻 %": _number(row.get("net"), 100) if valid else None,
                       "對照貢獻 %": _number(row.get("control_net"), 100) if valid else None,
                       "已平倉": _count(row.get("trades")), "對照已平倉": _count(row.get("control_trades")),
                       "平均每筆基點": _number(row.get("mean_bps")) if valid else None,
                       "盈利交易 %": _number(row.get("win_rate"), 100) if valid else None,
                       "候選事件": _count(row.get("candidates")), "結果已知": _count(row.get("labels")),
                       "核對": "完整" if valid else "未完成"})
    return result


def _comparisons(rows, labels, selected=None):
    result = []
    for row in rows:
        key = row.get("key")
        if key not in labels:
            continue
        valid = row.get("matched") is True
        reference = row.get("control_matched") is True
        stress = row.get("stress_matched") is True
        reference_stress = row.get("control_stress_matched") is True
        missing = [k for k, ok in (("主要", valid), ("對照", reference), ("雙倍成本", stress),
                                    ("對照雙倍成本", reference_stress)) if not ok]
        result.append({"方法": labels[key] + ("（已登記）" if selected == key else ""),
                       "淨回報 %": _number(row.get("net"), 100) if valid else None,
                       "對照淨回報 %": _number(row.get("control_net"), 100) if reference else None,
                       "成本 %": _number(row.get("cost"), 100) if valid else None,
                       "總成交額／本金": _number(row.get("turnover")) if valid else None,
                       "未完成核對": "、".join(missing) or "無",
                       "雙倍成本淨回報 %": _number(row.get("stress_net"), 100) if stress else None,
                       "對照雙倍成本淨回報 %": _number(row.get("control_stress_net"), 100) if reference_stress else None,
                       "日終最大回撤 %": _number(row.get("drawdown"), 100) if valid else None,
                       "成交": _count(row.get("trades")), "對照成交": _count(row.get("control_trades")),
                       "對照成本 %": _number(row.get("control_cost"), 100) if reference else None,
                       "對照總成交額／本金": _number(row.get("control_turnover")) if reference else None,
                       "對照日終最大回撤 %": _number(row.get("control_drawdown"), 100) if reference else None})
    return result


def _execution_rows(rows, labels):
    result = []
    for row in rows:
        key = row.get("key")
        if key not in labels or "intents" not in row:
            continue
        rejected = row.get("rejected") or {}
        result.append({"方法": labels[key], "擬買入": _count(row["intents"]),
                       "冷卻期間跳過": _count(row.get("cooldown_skips")),
                       "未能買入": _count(rejected.get("no_fill", 0)),
                       "缺少離場價": _count(rejected.get("missing_exit", 0)),
                       "超過離場時點": _count(rejected.get("exit_already_due", 0)),
                       "未平倉": _count(row.get("unresolved")),
                       "行情異常": _count(row.get("quality_issues"))})
    return result


def show(report):
    """Only development snapshots contain these side-by-side research comparisons."""
    if report.get("kind") != "development" or not report.get("diagnostics"):
        return
    doc = report["diagnostics"]
    cfg = report["config"]
    ext=doc.get("extension")
    if ext:
        st.markdown("**同一批股票更改數學因子組**")
        st.caption("已核對股票、日期、交易時點、標籤及原對照評分與成交一致。以下為本次減去原研究的差額。")
        if ext.get("matched"):
            delta=ext["delta"]
            paired=ext["paired"]
            st.dataframe([{"改動":"加入" if ext["added"] else "移除", "因子數":len(ext["features"]),
                           "交易日":ext["days"], "原淨回報 %":_number(ext["previous_net"],100),
                           "本次淨回報 %":_number(ext["current_net"],100),
                           "淨回報差（百分點）":_number(delta["net"],100,3),
                           "回撤差（百分點）":_number(delta["drawdown"],100,3),
                           "成本差（百分點）":_number(delta["cost"],100,3),
                           "成交筆數差":delta["trades"], "校正後 p 值":_number(paired.get("p_adjusted"),1.,4)}],
                           hide_index=True,alt="同一批股票更改數學因子組的配對檢驗")
        else:
            st.warning("成交或估值不完整，不作因子增量比較。")
    st.caption(f"已登記規則　{policy_label(cfg)}　·　本頁探索 {_n(doc.get('trials'))} 次。"
               "其他方法只供比較，不能事後改為主方案。")
    regimes = _regimes(doc.get("regimes") or [])
    if regimes:
        st.markdown("**主要損益來自哪種市況？**")
        definition = clean(doc.get("regime_definition"), "")
        if definition:
            st.text(definition)
        st.dataframe(regimes, hide_index=True, alt="按入場訊號當時的市況歸入已平倉損益及對照組的貢獻")
        st.caption("每筆已平倉損益歸入進場訊號當時的市況。貢獻以初始本金為分母，"
                   "核對完整時加總得到組合淨回報。各列不能當成該段期間的回報率。")
    sections = [
        ("policies", "限制入場能否降低成本？", POLICIES,
         clean(doc.get("buffer_definition"), "比較不同入場規則對成交額、成本及日終回撤的影響。")),
        ("ensemble", "合併模型後的表現", _ENSEMBLE,
         clean(doc.get("ensemble_definition"), "比較等權與動態組合，沿用原有研究樣本。")),
        ("fills", "首分鐘成交價會怎樣影響結果？", _FILLS,
         "比較每個預定五分鐘區間首分鐘的開市價與成交量加權均價。兩種價格都屬模擬。"),
    ]
    execution = []
    for key, title, labels, explanation in sections:
        raw = doc.get(key) or []
        rows = _comparisons(raw, labels, cfg["policy"] if key == "policies" else None)
        if not rows:
            continue
        execution.extend(_execution_rows(raw, labels))
        st.markdown(f"**{title}**")
        st.text(explanation)
        st.dataframe(rows, hide_index=True, alt=title + "，列出淨回報、成交額、成本和回撤")
        if key == "policies":
            st.caption(f"門檻組使用 {_n(doc.get('buffer_bps'))} 基點。總成交額把買入及賣出金額相加，"
                       "再除以初始本金。數值 2 表示買賣合計為本金兩倍。")
    st.caption("空白表示未能核對或沒有可用數值，不應當成零回報。")
    if execution:
        with st.expander("各方法的下單、冷卻及核對明細", key="alpha_execution_detail"):
            st.dataframe(execution, hide_index=True, alt="各研究方法的下單意圖、冷卻期略過及未核實筆數")
            st.caption("冷卻期間跳過的候選未進入買單。同一筆交易可能同時缺少離場價和未平倉。")
