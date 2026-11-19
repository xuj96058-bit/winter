"""Native controls for analyst procedures, company projections and valuation."""
import copy
import json
import pandas as pd
import streamlit as st

LABELS = {"revenue": "收入", "gross_profit": "毛利", "operating_expenses": "營運費用",
    "operating_income": "營業利潤", "depreciation_amortization": "折舊及攤銷", "capital_expenditure": "資本開支",
    "operating_working_capital": "經營營運資金", "cash": "現金及投資", "debt": "有息負債", "diluted_shares": "攤薄股數",
    "gross_margin": "毛利率", "opex_ratio": "營運費用／收入", "tax_rate": "稅率", "da_ratio": "折舊攤銷／收入",
    "capex_ratio": "資本開支／收入", "nwc_ratio": "經營營運資金／收入", "dilution_rate": "股數變化率",
    "exposed_share": "受影響業務占比", "demand_growth": "需求增長", "realization_rate": "收入兌現比例",
    "other_growth": "其他業務增長", "comparable_share": "同店業務占比", "traffic_growth": "客流增長",
    "ticket_growth": "客單價增長", "new_space_growth": "新店收入貢獻"}


def method_catalog_view():
    from early_winter.research_methods import method_catalog
    st.subheader("分析師的 11 個研究程序")
    st.caption("依 William Kong／牆街研究猿的既有蒸餾整理。每次只選相關程序；數值核驗通過仍需研究者判斷。")
    for method in method_catalog():
        with st.expander(method["title"]):
            st.caption(f"原方法記憶 K{method['parent_memory_id']}")
            for name, value in method.items():
                if name in {"id", "title", "parent_memory_id", "original_memory_ids", "teacher_source_ids", "trigger_terms"}:
                    continue
                label = {"trigger": "適用情況", "required_evidence": "所需證據", "checks": "檢查步驟",
                         "stop_conditions": "停止條件", "stop_criteria": "停止條件", "attribution": "方法歸屬", "limitations": "適用限制", "procedure": "操作"}.get(name, name)
                if isinstance(value, list):
                    st.markdown("**" + label + "**")
                    for item in value:
                        st.text(str(item))
                else:
                    st.text(label + "：" + str(value))


def method_results(packet):
    plan = packet.get("plan", {})
    result = packet.get("result", {})
    st.caption("選法會保留本次的檢索與規則依據；執行包含來源、口徑與數值檢查。待查項目不會被當成已完成的研究結論。")
    from .rag_controls import retrieval_receipt
    retrieval_receipt(plan)
    labels = {"pass": "所列核對通過", "unresolved": "待補證", "blocked": "停止：資料不符"}
    rows = result.get("results", [])
    if rows:
        st.dataframe(pd.DataFrame([{"研究程序": item["title"], "狀態": labels.get(item["status"], item["status"]),
            "檢查／缺口": "；".join(c["label"] for c in item.get("checks", []))} for item in rows]),
            hide_index=True, alt="本次選用的分析師方法、執行結果與缺失證據")
    for item in rows:
        with st.expander(item["title"] + " · " + labels.get(item["status"], item["status"])):
            st.text(item.get("selection_reason", ""))
            for action in item.get("actions", []):
                st.text(action.get("label", ""))
                if action.get("formula"):
                    st.caption(action["formula"])
                if action.get("required_evidence"):
                    st.caption("所需證據：" + "；".join(action["required_evidence"]))
            if item.get("output") is not None:
                st.json(item["output"], expanded=False)
            st.caption("停止條件：" + item.get("stop_criteria", ""))
    if plan.get("not_selected"):
        st.caption(f"另有 {len(plan['not_selected'])} 個方法本輪未選用；可在新增相關證據後重新選法。")


def company_results(packet, expectations=()):
    result = packet["result"]
    st.caption("已披露財務基準與研究假設分開保存；每次保存均重新計算。DCF 為情境估值，非目標價保證。")
    for key in ("forecast", "forecasts", "forecast_rows"):
        if isinstance(result.get(key), list):
            frame = pd.DataFrame(result[key])
            fields = [c for c in ("period", "revenue", "ebit", "depreciation_amortization", "capital_expenditure", "change_working_capital", "fcff") if c in frame]
            shown = frame[fields].copy()
            for field in fields:
                if field != "period":
                    shown[field] = shown[field] / 1e9
            st.caption("下表金額單位：十億美元。Y1 至 Y5 為證據截止日後逐個完整十二個月，歷史財年只作校準。")
            st.dataframe(shown.rename(columns={**LABELS, "period": "預測期間", "ebit": "營業利潤", "change_working_capital": "營運資金增加", "fcff": "企業自由現金流"}),
                         hide_index=True, alt="公司未來收入、營業利潤與自由現金流情境，單位十億美元")
            break
    for key in ("valuation", "dcf"):
        if isinstance(result.get(key), dict):
            values = result[key]
            with st.container(horizontal=True):
                for field, label in (("per_share", "情境每股價值（美元）"), ("current_price", "比較股價（美元）"), ("upside_ratio", "相對股價差異")):
                    if isinstance(values.get(field), (float, int)):
                        st.metric(label, f"{values[field]:.1%}" if field == "upside_ratio" else f"{values[field]:,.2f}")
            st.caption("價格時點：" + str(values.get("price_observed_at", "")))
    if result.get("scenarios"):
        st.markdown("**保守、基準與樂觀情境**")
        st.dataframe(pd.DataFrame([{"情境": {"base": "基準", "downside": "保守", "upside": "樂觀"}.get(s["name"], s["name"]),
            "每股價值（美元）": s["valuation"]["per_share"], "相對股價差異 %": s["valuation"]["upside_ratio"] * 100,
            "終值占企業價值 %": s["valuation"]["terminal_value_share"] * 100} for s in result["scenarios"]]),
            hide_index=True, alt="三種財務及折現假設的估值比較")
    reverse = result.get("reverse_valuation", {})
    if reverse.get("status") == "solved":
        st.metric("固定其他假設時，股價對應的年收入增長率", f"{reverse['required_constant_revenue_growth']:.1%}")
    if reverse.get("interpretation"):
        st.caption(reverse["interpretation"])
    st.markdown("**預期差與比較基準**")
    if not expectations:
        st.info("尚未取得可核對的事前預期基準。估值假設不會被標作市場共識。")
    for comparison in expectations:
        expectation = comparison["result"]
        st.caption(f"{expectation['company']} · {expectation['period']} · {expectation['metric']} · {expectation['basis']}")
        rows = []
        for item in expectation["comparisons"]:
            midpoint = item.get("estimate", item.get("midpoint"))
            relative = item.get("relative_difference", item.get("relative_difference_from_midpoint"))
            rows.append({"類型": "公司指引" if item["kind"] == "company_guidance" else "外部分析師共識",
                "提供者": item.get("provider") or "公司", "事前基準": midpoint,
                "實際披露": expectation["actual"], "差異 %": relative * 100 if relative is not None else None})
        if rows:
            st.dataframe(pd.DataFrame(rows), hide_index=True, alt="實際披露相對事前公司指引及外部共識的差異")
        st.caption("單位：" + expectation["unit"] + "。這是已公布業績的歷史比較，與本研究之後的驗證結果分開。")
        if expectation.get("consensus_coverage_status") == "count_unknown":
            st.caption("共識來源未公布估計人數，覆蓋範圍保留未知。")
        with st.expander("比較時間、原始摘錄與口徑"):
            st.json(comparison, expanded=False)
    for note in result.get("limitations", []):
        st.caption(str(note))
    with st.expander("全部計算與來源輸入"):
        st.json(packet, expanded=False)


def company_editor(packet, key):
    """Change forward assumptions, keeping actual disclosed facts and their provenance."""
    spec = copy.deepcopy(packet.get("spec", packet))
    st.markdown("**公司財務模型與估值假設**")
    st.caption("歷史實績保留原來源；以下前瞻比例以小數輸入，例如 10%＝0.1。修訂保存為新版本。")
    with st.expander("已披露的基準與來源"):
        st.json({"company": spec.get("company"), "base_period": spec.get("base_period"), "base": spec.get("base")}, expanded=False)
    rows = []
    for year in spec.get("forecasts", []):
        for field, item in year["inputs"].items():
            rows.append({"期間": year["period"], "變量": LABELS.get(field, field), "數值": float(item["value"]),
                         "假設理由": item.get("reason", ""), "_field": field})
    if rows:
        frame = pd.DataFrame(rows)
        edited = st.data_editor(frame, hide_index=True, disabled=["期間", "變量", "_field"],
            column_config={"_field": None}, key=key + "_company_forecasts", alt="逐年財務假設與理由")
        lookup = {(r["期間"], r["_field"]): r for r in edited.to_dict("records")}
        for year in spec["forecasts"]:
            for field, item in year["inputs"].items():
                row = lookup[(year["period"], field)]
                if row["數值"] != float(item["value"]) or row["假設理由"] != item.get("reason", ""):
                    year["inputs"][field] = {"value": row["數值"], "unit": item["unit"], "period": year["period"],
                        "assumption": True, "reason": row["假設理由"]}
    for field, label in (("wacc", "加權資本成本"), ("terminal_growth", "長期增長率"), ("terminal_roic", "長期投入資本回報率")):
        item = spec["valuation"][field]
        value = st.number_input(label + "（小數）", value=float(item["value"]), step=.005,
                                format="%.4f", key=key + "_" + field)
        reason = st.text_input(label + "假設理由", value=item.get("reason", ""), key=key + "_" + field + "_reason")
        if value != float(item["value"]) or reason != item.get("reason", ""):
            spec["valuation"][field] = {"value": value, "unit": "ratio", "period": "valuation", "assumption": True, "reason": reason}
    st.caption("比較股價與時間保留原始取證版本；更新實績、股價或基準時，先補齊新來源再建立研究版本。")
    return {"spec": spec}


def peer_results(packet):
    result = packet["result"]
    st.markdown("**同行歷史估值比較**")
    st.caption("同一供應商報告的 TTM 倍數；價格時點 " + result["observed_at"] + "。會計期末不同，未逐項調整為同一會計口徑。")
    st.dataframe(pd.DataFrame([{"公司": r["ticker"], "TTM 截至": r["ttm_period_end_month"],
        "收盤價（美元）": r["close_price"], "歷史市盈率": r["trailing_pe"], "EV／收入": r["ev_sales"],
        "EV／營業利潤": r["ev_ebit"]} for r in result["rows"]]), hide_index=True,
        alt="同一供應商的公司與同行歷史市盈率及企業價值倍數比較")
    st.caption(result["interpretation"])
    for row in result["rows"]:
        with st.expander(row["ticker"] + "：可比性與口徑限制"):
            st.text(row["peer_rationale"])
            for note in row.get("limitations", []):
                st.text(note)
    with st.expander("同行溢價計算與來源"):
        st.json(packet, expanded=False)
