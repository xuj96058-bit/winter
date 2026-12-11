"""Native Streamlit workspace for evidence, calculations and frozen research."""
from __future__ import annotations

from early_winter.workbench.i18n import tr

import copy
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from early_winter.research_store import ResearchStore
from early_winter.research_engine import calculate_model
from early_winter.research_workflow import analyze_case
from early_winter.workbench.analyst_research import (
    method_catalog_view, method_results, company_results, company_editor, peer_results,
)
from early_winter.research_workflow import (
    ROOT, SECTORS, candidate_list, export_case, infer_drivers, knowledge_path,
    read_saved_news, register_case, research_path, review_case, sync_to_book, price_csv_rows,
)

AI_INPUTS = {
    "base_revenue": ("基期收入", "USD", 0.0),
    "exposed_share": ("受影響業務占比", "ratio", 1.0),
    "demand_growth": ("需求增長假設", "ratio", 0.0),
    "realization_rate": ("交付／收入兌現比例", "ratio", 1.0),
    "incremental_margin": ("增量利潤貢獻率", "ratio", 0.0),
    "incremental_opex": ("新增營運費用", "USD", 0.0),
    "incremental_capex": ("新增資本開支", "USD", 0.0),
    "incremental_working_capital": ("新增營運資金占用", "USD", 0.0),
}
RETAIL_INPUTS = {
    "base_revenue": ("基期收入", "USD", 0.0),
    "comparable_share": ("可比門店／業務占比", "ratio", 1.0),
    "traffic_growth": ("客流增長", "ratio", 0.0),
    "ticket_growth": ("客單價增長", "ratio", 0.0),
    "new_space_growth": ("新增營業面積收入貢獻", "ratio", 0.0),
    "base_gross_margin": ("基期毛利率", "ratio", 0.0),
    "gross_margin_change": ("毛利率變化", "ratio", 0.0),
    "incremental_opex": ("新增營運費用", "USD", 0.0),
    "incremental_capex": ("新增資本開支", "USD", 0.0),
    "incremental_working_capital": ("新增營運資金占用", "USD", 0.0),
}


def _now():
    return datetime.now(ZoneInfo("Asia/Hong_Kong")).isoformat(timespec="seconds")


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2)


def _error(error):
    st.error(str(error))


def _model_result(result):
    base = result["base"]
    with st.container(horizontal=True):
        st.metric(tr('情境收入（美元）', 'Scenario revenue (USD)'), f"{base['revenue']:,.0f}")
        st.metric(tr('營業利潤變化（美元）', 'Change in operating profit (USD)'), f"{base['operating_profit_delta']:,.0f}")
        st.metric(tr('現金流增量近似（美元）', 'Estimated incremental cash flow (USD)'), f"{base['fcf_proxy_delta']:,.0f}")
    st.caption(tr('現金流數值為稅前、未融資的增量近似；未完整調整稅、折舊及其他非現金項目。', 'Cash flow is an incremental, pre-tax, unlevered estimate. Taxes, depreciation and other noncash items are only partially adjusted.'))
    rows = [{"情境": "基準情境", **base}]
    rows.extend({"情境": scenario["name"], **scenario} for scenario in result.get("scenarios", []))
    frame = pd.DataFrame(rows)
    st.dataframe(frame[["情境", "revenue", "operating_profit_delta", "fcf_proxy_delta"]].rename(columns={
        "revenue": "收入（美元）", "operating_profit_delta": "營業利潤變化", "fcf_proxy_delta": "現金流增量近似"}),
        hide_index=True, alt=tr('基準及敏感度情境比較', 'Base and sensitivity scenarios'))
    for limitation in result.get("limitations", []):
        st.caption(limitation)
    with st.expander(tr('查看公式、逐項輸入與比較基準', 'View formulas, inputs and benchmarks')):
        st.json({key: result[key] for key in ("equations", "input_trace", "expectation_comparison") if key in result}, expanded=False)


def _price_result(packet):
    result = packet["result"]
    st.caption(tr('價格起點：', 'Starting price: ') + str(result.get("anchor_date")) + tr('；日曆日窗口；股票與基準使用共同收盤日。', ' · Calendar-day windows use common closing dates for the stock and benchmark.'))
    frame = pd.DataFrame(result["windows"])
    columns = [c for c in ["window_days", "status", "end_date", "stock_return_pct", "excess_benchmark_pp", "excess_sector_pp", "max_drawdown_pct"] if c in frame]
    st.dataframe(frame[columns].rename(columns={"window_days": "日曆日", "status": "成熟狀態", "end_date": "實際端點", "stock_return_pct": "股票變化 %",
        "excess_benchmark_pp": "相對大盤百分點", "excess_sector_pp": "相對行業百分點", "max_drawdown_pct": "最大收盤回撤 %"}), hide_index=True, alt=tr('股價與基準多窗口觀察', 'Stock and benchmark performance by window'))
    st.caption(tr('調整後收盤觀察不包含交易成本，也不能單獨證明原先業務推理或因果正確。', 'Adjusted closing prices exclude transaction costs and cannot establish the business thesis or causality on their own.'))


def _sync(store, case):
    try:
        receipt = sync_to_book(store, case["id"], case["version"])
        st.success(tr('研究與可核驗的覆盤已同步到《Earlywinter｜機構研究、圖表與成敗記憶》。', 'Research and verifiable reviews synced to the Earlywinter institutional research knowledge book.'))
        st.caption(tr('同一本書的研究索引已更新；原始記憶、理解與圖片保留。', "Updated the book's research index. Its original memories, interpretations and images have been retained."))
        return receipt
    except (ValueError, RuntimeError, AssertionError, OSError) as error:
        st.warning(tr('研究已保存在本機。書籍同步尚未完成，可在版本頁重試：', 'Research saved locally. Book sync is pending and can be retried on the versions page: ') + str(error))


def _show_sources(sources):
    for source in sources:
        with st.expander(source["title"]):
            public_time = source.get("original_publication_date") or source["published_at"]
            st.caption(tr('{0} · 公開 {1} · 可用 {2}', '{0} · Published {1} · Available {2}').format(source['id'], public_time, source.get('available_at', source['published_at'])))
            if source.get("timestamp_note"):
                st.caption(source["timestamp_note"])
            if source.get("captured_at"):
                st.caption(tr('本次擷取時間：', 'Retrieved: ') + source["captured_at"])
            st.caption(tr('原始事件：', 'Original event: ') + str(source.get("origin_id", "")))
            if source.get("url", "").startswith(("https://", "http://")):
                st.link_button(tr('查看原始來源', 'Open original source'), source["url"])
            st.text(source["text"])
            for attachment in source.get("attachments", []):
                path = Path(attachment["path"])
                if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                    st.image(str(path), caption=attachment.get("caption", tr('來源原圖', 'Original source image')),
                             alt=attachment.get("caption", tr('研究來源原圖', 'Original research source image')))
                st.caption(tr('圖片閱讀狀態：{0} · SHA256 {1}', 'Image review status: {0} · SHA256 {1}').format(attachment.get('review_status', 'unreviewed'), attachment['sha256']))


def _evidence(store, sector):
    st.subheader(tr('加入有時間與出處的證據', 'Add evidence with a timestamp and source'))
    st.caption(tr('正文、發布時間和原始事件會一起保存；同一公告的轉載請使用相同原始事件識別。', 'The source text, publication time and original event are saved together. Use the same event ID for republications of the same announcement.'))
    with st.form("cr_source_form"):
        title = st.text_input(tr('來源標題', 'Source title'), key="cr_source_title")
        url = st.text_input(tr('原始來源網址', 'Original source URL'), key="cr_source_url")
        published = st.text_input(tr('公開時間（含時區）', 'Publication time (with time zone)'), value=_now(), key="cr_source_published")
        origin = st.text_input(tr('原始事件識別（留空採用網址）', 'Original event ID (defaults to URL)'), key="cr_source_origin")
        entities = st.text_input(tr('公司／業務（逗號分隔）', 'Companies or businesses (comma-separated)'), key="cr_source_entities")
        text = st.text_area(tr('來源正文或已核對摘錄', 'Source text or verified excerpt'), height=200, key="cr_source_text")
        drivers = st.multiselect(tr('已核對的業務變量', 'Verified business variables'), list(infer_drivers("demand capacity capex cash flow traffic ticket inventory margin sales")), key="cr_source_drivers")
        picture = st.file_uploader(tr('來源圖片（保留原始檔案）', 'Source images (original files retained)'), type=["png", "jpg", "jpeg", "webp"], key="cr_source_image")
        caption = st.text_input(tr('圖片位置、單位與閱讀記錄', 'Image location, units and review notes'), key="cr_image_caption")
        inspected = st.checkbox(tr('我已逐圖核對座標、單位、期間與腳註', 'I checked the axes, units, periods and footnotes in every image'), key="cr_image_read")
        submitted = st.form_submit_button(tr('保存來源', 'Save source'), type="primary")
    if submitted:
        try:
            attachments = []
            if picture is not None:
                content = picture.getvalue()
                if len(content) > 20 * 1024 * 1024:
                    raise ValueError("圖片上限為 20 MB。")
                digest = hashlib.sha256(content).hexdigest()
                folder = research_path().parent / "research_evidence"
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / (digest + Path(picture.name).suffix.lower())
                if not path.exists():
                    path.write_bytes(content)
                attachments.append({"path": str(path), "sha256": digest, "caption": caption,
                                    "source_url": url, "review_status": "visually_reviewed" if inspected else "unreviewed"})
            saved = store.add_source({"title": title, "url": url, "published_at": published,
                "available_at": published, "origin_id": origin or url, "sector": sector,
                "entities": [s.strip() for s in entities.split(",") if s.strip()],
                "drivers": drivers or infer_drivers(text), "text": text, "attachments": attachments})
            st.success(tr('來源已保存：', 'Source saved: ') + saved["id"])
        except (ValueError, OSError) as error:
            _error(error)
    with st.expander(tr('從已有新聞選入', 'Select from existing news')):
        from early_winter_news.news_store import DEFAULT_DB_PATH
        rows = read_saved_news(DEFAULT_DB_PATH, sector)
        options = {s["id"]: s for s in rows}
        selected = st.multiselect(tr('選擇已保存的新聞', 'Select saved news'), list(options),
            format_func=lambda sid: options[sid]["title"], key="cr_inbox_selected")
        st.caption(tr('行業與變量先做初篩，請核對原始事件、轉載關係及正文。缺少帶時區發布時間的資料不會自動選入。', 'Sector and variables provide an initial filter. Verify the original event, republications and source text. Automatic selection requires a publication time with a time zone.'))
        if st.button(tr('加入所選新聞', 'Add selected news'), disabled=not selected, key="cr_import_news"):
            for sid in selected:
                try:
                    store.add_source(options[sid])
                except ValueError as error:
                    st.warning(options[sid]["title"] + "：" + str(error))
            st.success(tr('已處理所選新聞。', 'Selected news processed.'))
    _show_sources(store.list_sources(sector=sector))


def _model_editor(sector, sources, key, old=None):
    old = copy.deepcopy(old or {})
    kind = "ai_capacity" if sector == "ai_infrastructure" else "retail_sales"
    fields = AI_INPUTS if sector == "ai_infrastructure" else RETAIL_INPUTS
    a, b = st.columns(2)
    base_period = a.text_input(tr('基期（例如 FY2024Q3）', 'Base period (e.g. FY2024Q3)'), value=old.get("base_period", ""), key=key + "_base_period")
    period = b.text_input(tr('預測期間', 'Forecast period'), value=old.get("period", ""), key=key + "_period")
    st.caption(tr('金額以美元填寫；比例用小數（10%＝0.1）。假設必須寫明理由；已披露數據須填來源與逐字摘錄。', 'Enter amounts in US dollars and ratios as decimals (10% = 0.1). Explain assumptions and provide sources and verbatim excerpts for reported figures.'))
    data = []
    for name, (label, unit, default) in fields.items():
        item = old.get("inputs", {}).get(name, {})
        data.append({"變量": label, "數值": float(item.get("value", default)), "單位": unit,
                     "情境假設": item.get("assumption", True), "來源": ",".join(item.get("source_ids", [])),
                     "原文摘錄": item.get("evidence_quote", ""), "假設理由": item.get("reason", "")})
    edited = st.data_editor(pd.DataFrame(data), hide_index=True, disabled=["變量", "單位"],
        key=key + "_inputs", width="stretch", alt=tr('財務模型的數值、假設與來源', 'Financial model values, assumptions and sources'),
        column_config={"數值": st.column_config.NumberColumn(format="%.6f"),
                       "情境假設": st.column_config.CheckboxColumn()})
    with st.expander(tr('來源編號對照', 'Source ID reference')):
        for source in sources:
            st.text(source["id"] + " — " + source["title"])
    inputs = {}
    for (name, _), row in zip(fields.items(), edited.to_dict("records")):
        inputs[name] = {"value": row["數值"], "unit": row["單位"],
            "period": base_period if name in {"base_revenue", "exposed_share", "comparable_share", "base_gross_margin"} else period,
            "source_ids": [sid.strip() for sid in str(row["來源"]).split(",") if sid.strip()],
            "assumption": bool(row["情境假設"]), "reason": str(row["假設理由"]), "evidence_quote": str(row["原文摘錄"])}
    spec = {"kind": kind, "base_period": base_period, "period": period,
            "currency": "USD", "inputs": inputs, "scenarios": old.get("scenarios", [])}
    use_expectation = st.checkbox(tr('加入有來源的收入比較基準', 'Add a sourced revenue benchmark'), value=bool(old.get("expectation")), key=key + "_use_expectation")
    if use_expectation:
        exp = old.get("expectation", {})
        category = st.selectbox(tr('比較基準類型', 'Benchmark type'), ["company_guidance", "analyst_consensus", "scenario"],
            format_func=lambda x: {"company_guidance": tr('公司指引', 'Company guidance'), "analyst_consensus": tr('外部分析師共識', 'External analyst consensus'), "scenario": tr('自設情境', 'Custom scenario')}[x], key=key + "_exp_type")
        value = st.number_input(tr('比較收入（美元）', 'Benchmark revenue (USD)'), value=float(exp.get("value", 0)), key=key + "_exp_value")
        sid = st.selectbox(tr('比較基準來源', 'Benchmark source'), [s["id"] for s in sources],
            format_func=lambda x: next(s["title"] for s in sources if s["id"] == x), key=key + "_exp_source")
        quote = st.text_area(tr('比較基準原文', 'Original benchmark text'), value=exp.get("evidence_quote", ""), key=key + "_exp_quote")
        reason = st.text_input(tr('比較範圍與口徑', 'Benchmark scope and methodology'), value=exp.get("reason", ""), key=key + "_exp_reason")
        spec["expectation"] = {"metric": "revenue", "value": value, "unit": "USD", "period": period,
                               "source_ids": [sid], "source_type": category, "evidence_quote": quote, "reason": reason}
    return spec


def _compose(store, sector, seed=None, *, knowledge_options=None):
    seed = copy.deepcopy(seed or {})
    old_id = seed.get("id")
    key = "cr_draft_" + str(old_id or "new") + "_" + sector
    if old_id:
        key += "_v" + str(seed["version"])
    st.subheader(tr('建立可追蹤的研究卡', 'Create a research card to track') if not old_id else tr('追加研究版本', 'Add research version'))
    mode = st.selectbox(tr('記錄用途', 'Record purpose'), ["prospective", "historical_replay"],
        index=1 if seed.get("mode") == "historical_replay" else 0,
        format_func=lambda m: tr('事前研究（保存當下登記時間）', 'Prospective research (record current registration time)') if m == "prospective" else tr('歷史重播（開發與教學）', 'Historical replay (development and teaching)'), key=key + "_mode")
    as_of = st.text_input(tr('證據截止時間（含時區）', 'Evidence cutoff (with time zone)'), value=seed.get("as_of", _now()), key=key + "_asof")
    try:
        sources = store.list_sources(sector=sector, as_of=as_of)
    except ValueError as error:
        _error(error)
        return
    if not sources:
        st.info(tr('請先加入截止時間以前已公開的來源。', 'First add a source that was public by the evidence cutoff.'))
        return
    source_map = {s["id"]: s for s in sources}
    selected = st.multiselect(tr('本次證據', 'Evidence for this study'), list(source_map), default=[sid for sid in seed.get("source_ids", []) if sid in source_map],
        format_func=lambda sid: source_map[sid]["title"], key=key + "_sources")
    title = st.text_input(tr('研究題目', 'Research question'), value=seed.get("title", ""), key=key + "_title")
    hypothesis = st.text_area(tr('變化、傳導機制與受影響業務', 'Change, transmission mechanism and affected business'), value=seed.get("hypothesis", ""), key=key + "_hypothesis")
    counter = st.text_area(tr('最強的相反解釋', 'Strongest alternative explanation'), value=seed.get("counterargument", ""), key=key + "_counter")
    invalidation = st.text_area(tr('撤回或修正條件', 'Withdrawal or revision criteria'), value=seed.get("invalidation", ""), key=key + "_invalidation")
    default_deadline = date.fromisoformat(seed["deadline"]) if seed.get("deadline") else date.today() + timedelta(days=90)
    deadline = st.date_input(tr('驗證截止日期', 'Validation deadline'), value=default_deadline, key=key + "_deadline")
    status = st.selectbox(tr('研究狀態', 'Research status'), ["research_lead", "watch", "rejected"],
        format_func=lambda s: {"research_lead": tr('待核實線索', 'Lead to verify'), "watch": tr('持續觀察', 'Watching'), "rejected": tr('已放棄', 'Dropped')}[s], key=key + "_status")
    analyst = st.checkbox(tr('執行 William／牆街研究猿研究程序', 'Run the William / Wall Street Research Ape research process'), value=not old_id or seed.get("analyst_profile") == "william_ape_v2", key=key + "_analyst")
    analyst_ids = None
    if analyst:
        from early_winter.research_methods import method_catalog
        catalog = {m["id"]: m for m in method_catalog()}
        manual = st.checkbox(tr('指定本次方法', 'Specify methods for this study'), value=bool(seed.get("analyst_method_ids")), key=key + "_manual_methods")
        if manual:
            analyst_ids = st.multiselect(tr('選用方法', 'Selected methods'), list(catalog), default=seed.get("analyst_method_ids", list(catalog)),
                format_func=lambda mid: catalog[mid]["title"], key=key + "_methods")
    st.markdown(tr('**財務影響情境**', '**Financial impact scenarios**'))
    company = seed.get("company_model")
    with st.expander(tr('載入或修訂完整公司模型、預期基準與方法證據', 'Load or revise the full company model, expectations and method evidence')):
        st.caption(tr('可使用已保存案例匯出的結構；已披露數字需保留來源編號、逐字摘錄、期間與單位。所有結果會重新計算。', 'Use the structure exported from a saved case. Reported figures need source IDs, verbatim excerpts, periods and units. All results are recalculated.'))
        advanced = st.text_area(tr('研究輸入 JSON', 'Research inputs (JSON)'), value=_json({k: seed[k] for k in
            ("company_model", "expectations", "method_evidence", "research_brief", "peer_comparison") if k in seed}),
            key=key + "_advanced", height=180)
    try:
        extras = json.loads(advanced)
        if not isinstance(extras, dict):
            raise ValueError("研究輸入需為 JSON 物件。")
        company = extras.get("company_model")
    except (ValueError, TypeError) as error:
        _error(error)
        return
    model = None
    if company:
        analyst = True
        company = company_editor(company, key)
    else:
        model = _model_editor(sector, sources, key, seed.get("model", {}).get("spec"))
    st.markdown(tr('**事前驗證指標**', '**Prospective validation metrics**'))
    metrics = seed.get("metrics") or [{"target": "", "metric": "revenue", "operator": "gte", "value": 0.0, "unit": "USD", "period": ""}]
    metric_rows = [{"target": m.get("target", ""), "metric": m.get("metric", ""), "operator": m.get("operator", "gte"),
                    "value": float(m.get("value", m.get("low", 0))), "high": float(m.get("high", 0)),
                    "unit": m.get("unit", "USD"), "period": m.get("period", "")} for m in metrics]
    edited = st.data_editor(pd.DataFrame(metric_rows), num_rows="dynamic", hide_index=True, key=key + "_metrics",
        alt=tr('研究事前設定的驗證門檻', 'Validation thresholds registered in advance'), column_config={
            "target": tr('公司／業務', 'Company or business'), "metric": tr('指標名稱', 'Metric name'), "value": tr('門檻／下界', 'Threshold or lower bound'), "high": tr('上界', 'Upper bound'), "unit": tr('單位', 'Unit'), "period": tr('期間', 'Period'),
            "operator": st.column_config.SelectboxColumn(tr('判定', 'Operator'), options=["gte", "lte", "between"], required=True)})
    st.caption(tr('gte＝至少；lte＝不高於；between＝範圍內。門檻保存後不能改寫，後續修改會新增版本。', 'gte = at least, lte = at most, between = within range. Saved thresholds are locked. Changes create a new version.'))
    with st.container(horizontal=True):
        preview = st.button(tr('重算財務情境', 'Recalculate financial scenario'), key=key + "_calculate")
        submit = st.button(tr('保存研究版本並更新同一本書', 'Save research version and update the book'), key=key + "_save", type="primary", disabled=not selected)
    if preview or submit:
        try:
            selected_sources = [source_map[sid] for sid in selected]
            rows = []
            for m in edited.to_dict("records"):
                row = dict(m)
                if row["operator"] == "between":
                    row["low"] = row.pop("value")
                else:
                    row.pop("high", None)
                rows.append(row)
            payload = {"title": title, "sector": sector, "mode": mode, "as_of": as_of,
                "source_ids": selected, "hypothesis": hypothesis, "counterargument": counter,
                "invalidation": invalidation, "deadline": deadline.isoformat(), "metrics": rows,
                "method_ids": seed.get("method_ids", []), "status": status}
            if model:
                payload["model"] = model
                _model_result(calculate_model(model, selected_sources, as_of))
            if analyst:
                payload.update({k: extras[k] for k in ("expectations", "method_evidence", "research_brief", "peer_comparison") if k in extras})
                payload["analyst_profile"] = "william_ape_v2"
                if analyst_ids is not None:
                    payload["analyst_method_ids"] = analyst_ids
                if company:
                    payload["company_model"] = company
                payload = analyze_case(payload, selected_sources, **(knowledge_options or {}))
                from .rag_controls import research_receipt
                research_receipt(payload, knowledge_db_path=(knowledge_options or {}).get("knowledge_db_path", knowledge_path()))
                if company:
                    company_results(payload["company_model"], payload.get("expectations", []))
                if payload.get("peer_comparison"):
                    peer_results(payload["peer_comparison"])
                method_results(payload["analyst_methods"])
            if submit:
                if old_id:
                    payload["id"] = old_id
                    payload["expected_version"] = seed["version"]
                saved = register_case(store, payload, **(knowledge_options or {}))
                st.success(tr('已鎖定版本 {0}；登記時間 {1}。', 'Version {0} locked. Registered at {1}.').format(saved['version'], saved['created_at']))
                _sync(store, saved)
        except (ValueError, RuntimeError, AssertionError, OSError) as error:
            _error(error)


def _leads(store, sector, *, knowledge_options=None):
    cutoff = st.text_input(tr('掃描截止時間（含時區）', 'Scan cutoff (with time zone)'), value=_now(), key="cr_scan_asof_" + sector)
    scope = hashlib.sha256(json.dumps({"cutoff": cutoff, "knowledge": knowledge_options or {}},
                                    sort_keys=True, default=str).encode()).hexdigest()
    scope_key = "cr_candidate_scope_" + sector
    diagnostics_key = "cr_scan_diagnostics_" + sector
    if st.session_state.get(scope_key) != scope:
        st.session_state.pop("cr_candidates_" + sector, None)
        st.session_state.pop(diagnostics_key, None)
    if st.button(tr('連接已保存的新聞', 'Connect saved news'), key="cr_scan", type="primary"):
        try:
            diagnostics = {}
            st.session_state["cr_candidates_" + sector] = candidate_list(store, sector, cutoff,
                diagnostics=diagnostics, **(knowledge_options or {}))
            st.session_state[diagnostics_key] = diagnostics
            st.session_state[scope_key] = scope
        except ValueError as error:
            _error(error)
    st.caption(tr('以實體、業務變量和時間規則尋找線索，並按所選知識檢索方法與案例；語意相似和新聞連結都需要後續查證。', 'Find leads by entity, business variable and time, then retrieve methods and cases from the selected knowledge sources. Verify suggested links and semantic matches.'))
    if st.session_state.get(diagnostics_key):
        from .rag_controls import retrieval_receipt
        retrieval_receipt({"retrieval_diagnostics": st.session_state[diagnostics_key]})
    candidates = st.session_state.get("cr_candidates_" + sector, [])
    for i, item in enumerate(candidates):
        with st.container(border=True):
            st.markdown("**" + item["title"] + "**")
            st.text(item["hypothesis"])
            st.caption(item.get("counterargument", ""))
            st.caption(tr('證據：', 'Evidence: ') + "、".join(item["source_ids"]))
            if item.get("method_plan"):
                st.caption(tr('建議研究程序：', 'Suggested research steps: ') + "；".join(m.get("title", m["method_id"]) for m in item["method_plan"]["selected"]))
            from .rag_controls import research_receipt
            research_receipt(item, knowledge_db_path=(knowledge_options or {}).get("knowledge_db_path", knowledge_path()))
            if st.button(tr('帶入研究卡', 'Use in research card'), key=f"cr_take_{sector}_{i}"):
                prefix = "cr_draft_new_" + sector
                for state_key in list(st.session_state):
                    if state_key.startswith(prefix):
                        del st.session_state[state_key]
                st.session_state["cr_seed_" + sector] = {**item, "as_of": cutoff}
    _compose(store, sector, st.session_state.get("cr_seed_" + sector), knowledge_options=knowledge_options)


def _review(store, case):
    st.markdown(tr('**核對後續披露**', '**Check subsequent disclosures**'))
    # A value belongs to one exact registered version, never to a row index in
    # whichever company happens to be selected next.
    key = f"cr_review_{case['id']}_v{case['version']}"
    observed_at = st.text_input(tr('本次覆盤的證據截止時間', 'Evidence cutoff for this review'), value=_now(), key=key + "_asof")
    all_sources = store.list_sources(sector=case["sector"])
    source_map = {s["id"]: s for s in all_sources}
    observations = []
    for i, metric in enumerate(case["metrics"]):
        with st.container(border=True):
            st.text(f"{metric['target']} · {metric['metric']} · {metric['period']} · {metric['unit']}")
            supplied = st.checkbox(tr('已有這項指標的結果', 'A result is available for this metric'), key=f"{key}_available_{i}")
            if supplied:
                value = st.number_input(tr('公布的實際值', 'Reported actual value'), key=f"{key}_value_{i}", value=0.0)
                sid = st.selectbox(tr('結果來源', 'Result source'), list(source_map), format_func=lambda s: source_map[s]["title"], key=f"{key}_source_{i}")
                quote = st.text_area(tr('包含數值的原文摘錄', 'Verbatim excerpt containing the value'), key=f"{key}_quote_{i}")
                observations.append({"target": metric["target"], "metric": metric["metric"], "period": metric["period"],
                    "unit": metric["unit"], "value": value, "source_ids": [sid], "evidence_quote": quote})
    error_type = st.selectbox(tr('修正原因', 'Reason for revision'), ["none", "data", "mechanism", "magnitude", "timing", "expectations"],
        format_func=lambda s: {"none": tr('未確認錯誤／不適用', 'No confirmed error or not applicable'), "data": tr('資料錯', 'Data error'), "mechanism": tr('機制錯', 'Mechanism error'), "magnitude": tr('幅度錯', 'Magnitude error'), "timing": tr('時間錯', 'Timing error'), "expectations": tr('預期比較錯', 'Expectations comparison error')}[s], key=key + "_error")
    lesson = st.text_area(tr('有證據支持的收穫與適用限制', 'Evidence-backed lessons and limitations'), key=key + "_lesson")
    market_files = {}
    with st.expander(tr('加入股票、大盤與行業的價格觀察（選填）', 'Add stock, market and sector price observations (optional)')):
        st.caption(tr('上傳同口徑調整後收盤價CSV，欄位為 date（YYYY-MM-DD）及 close。系統按美股收盤時間核對7／21／90／180日曆日；價格表現與業務結果分開保存。', 'Upload comparable adjusted-close CSVs with date (YYYY-MM-DD) and close columns. The system checks 7, 21, 90 and 180 calendar days using US market closes. Price performance and business outcomes are recorded separately.'))
        for name, label in (("stock", "股票"), ("benchmark", "大盤基準"), ("sector_benchmark", "行業基準")):
            uploaded = st.file_uploader(label + tr('收盤價', ' closing prices'), type=["csv"], key=key + "_price_" + name)
            url = st.text_input(label + tr('資料來源網址', ' source URL'), key=key + "_price_url_" + name)
            market_files[name] = (uploaded, url)
    if st.button(tr('保存覆盤並更新同一本書', 'Save review and update the book'), type="primary", key=key + "_save"):
        try:
            price_evidence = None
            if any(item[0] is not None for item in market_files.values()):
                if not all(item[0] is not None for item in market_files.values()):
                    raise ValueError("股價比較需要股票、大盤和行業三份同口徑資料。")
                inputs = {name: price_csv_rows(pd.read_csv(item[0])) for name, item in market_files.items()}
                inputs["publication_date"] = datetime.fromisoformat(case["as_of"]).astimezone(ZoneInfo("America/New_York")).date().isoformat()
                price_evidence = {"inputs": inputs, "provenance": {name: {
                    "source_url": item[1], "filename": item[0].name,
                    "sha256": hashlib.sha256(item[0].getvalue()).hexdigest(), "captured_at": _now(),
                    "basis": "使用者提供的調整後收盤；下載版本可能含後續公司行動調整。"}
                    for name, item in market_files.items()}}
            result = review_case(store, case["id"], case["version"], observations=observations,
                                 observed_at=observed_at, lesson=lesson, error_type=error_type, price_evidence=price_evidence)
            st.success(tr('覆盤已追加；缺資料或尚未到期的項目會保留待定。', 'Review added. Items with missing data or future deadlines remain pending.'))
            st.json(result["evaluation"], expanded=False)
            if result.get("price_evaluation"):
                _price_result(result["price_evaluation"])
            _sync(store, case)
        except (ValueError, RuntimeError, AssertionError, OSError) as error:
            _error(error)


def _saved(store, sector, *, knowledge_options=None):
    cases = store.list_cases(sector=sector)
    if not cases:
        st.info(tr('尚未保存研究卡。先從研究線索建立一個有驗證期限的版本。', 'No research cards yet. Start from a research lead and set a validation deadline.'))
        return
    choices = {c["id"]: c for c in cases}
    selected = st.selectbox(tr('研究', 'Research'), list(choices), format_func=lambda x: choices[x]["title"], key="cr_saved_case")
    newest = choices[selected]
    version = st.selectbox(tr('保存版本', 'Saved version'), list(range(1, newest["version"] + 1)), index=newest["version"] - 1, key="cr_saved_version_" + selected)
    case = store.get_case(selected, version)
    from .rag_controls import research_receipt
    research_receipt(case, knowledge_db_path=(knowledge_options or {}).get("knowledge_db_path", knowledge_path()))
    st.caption((tr('歷史重播／開發案例', 'Historical replay / development case') if case["mode"] == "historical_replay" else tr('事前研究', 'Prospective research')) +
               tr(' · 登記 {0} · 證據截至 {1} · 驗證期限 {2}', ' · Registered {0} · Evidence as of {1} · Validation deadline {2}').format(case['created_at'], case['as_of'], case['deadline']))
    st.text(case["hypothesis"])
    st.text(tr('相反解釋：', 'Alternative explanation: ') + case["counterargument"])
    st.text(tr('撤回條件：', 'Withdrawal criteria: ') + case["invalidation"])
    if case.get("research_brief"):
        with st.expander(tr('研究推理、假設與待查項目', 'Research reasoning, assumptions and open questions')):
            st.json(case["research_brief"], expanded=True)
    if case.get("company_model"):
        for note in case.get("research_brief", {}).get("model_review_limits", []):
            st.info(note)
        company_results(case["company_model"], case.get("expectations", []))
    if case.get("peer_comparison"):
        peer_results(case["peer_comparison"])
    if case.get("analyst_methods"):
        with st.expander(tr('本次方法執行與證據缺口', 'Methods applied and evidence gaps'), expanded=True):
            method_results(case["analyst_methods"])
    if case.get("model"):
        with st.expander(tr('財務計算、情境與來源', 'Financial calculations, scenarios and sources')):
            _model_result(case["model"]["result"])
    st.dataframe(pd.DataFrame(case["metrics"]), hide_index=True, alt=tr('已鎖定的驗證指標', 'Locked validation metrics'))
    with st.expander(tr('原始證據與圖片', 'Original evidence and images')):
        _show_sources(case.get("source_snapshots", []))
    reviews = store.list_reviews(selected, version)
    for review in reviews:
        with st.expander(tr('覆盤 ', 'Review ') + review["observed_at"] + " · " + review["status"]):
            st.json(review.get("evaluation", review), expanded=False)
            st.text(review.get("lesson", ""))
            if review.get("price_evaluation"):
                _price_result(review["price_evaluation"])
    st.download_button(tr('下載完整研究與覆盤記錄', 'Download full research and review history'), _json(export_case(store, selected, version)),
                       file_name=f"research-{selected}-v{version}.json", mime="application/json", key="cr_export")
    if st.button(tr('重試同步同一本書', 'Retry book sync'), key="cr_retry_sync"):
        _sync(store, case)
    action = st.segmented_control(tr('版本操作', 'Version action'), ["覆盤", "追加版本"], format_func=lambda value: tr(value, {'覆盤': 'Review', '追加版本': 'Add version'}.get(value, value)), default="覆盤", key="cr_saved_action")
    if action == "追加版本":
        updated = copy.deepcopy(case)
        if updated["mode"] == "prospective":
            updated["as_of"] = _now()
        _compose(store, sector, updated, knowledge_options=knowledge_options)
    else:
        _review(store, case)


def render_cross_research(db_path=None):
    st.caption(tr('跨新聞線索 → 財務量化 → 保存事前版本 → 到期覆盤 → 更新同一本書', 'Connect news → quantify financial impact → save a prospective version → review outcomes → update the book'))
    sector = st.segmented_control(tr('研究行業', 'Research sector'), list(SECTORS), format_func=lambda code: tr(SECTORS[code], {"ai_infrastructure": "AI infrastructure", "consumer_retail": "Consumer retail"}[code]),
                                  default="ai_infrastructure", key="cr_sector") or "ai_infrastructure"
    view = st.segmented_control(tr('研究步驟', 'Research step'), ["研究線索", "證據與圖片", "版本與覆盤", "分析師方法"], format_func=lambda value: tr(value, {'研究線索': 'Research leads', '證據與圖片': 'Evidence and images', '版本與覆盤': 'Versions and reviews', '分析師方法': 'Analyst methods'}.get(value, value)), default="研究線索", key="cr_view")
    from .rag_controls import research_knowledge_choices
    knowledge_options = research_knowledge_choices(knowledge_path()) if view in ("研究線索", "版本與覆盤") else {}
    with ResearchStore(db_path or research_path()) as store:
        if view == "證據與圖片":
            _evidence(store, sector)
        elif view == "版本與覆盤":
            _saved(store, sector, knowledge_options=knowledge_options)
        elif view == "分析師方法":
            method_catalog_view()
        else:
            _leads(store, sector, knowledge_options=knowledge_options)
