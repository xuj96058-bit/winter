"""Research drafts, source preview and user-owned revision editing."""
from __future__ import annotations

from .ui_language import catalog_label, output_language, tr

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re

import streamlit as st

from .analysis_errors import analysis_error_message
from .feeds import load_sources
from .investat_pipeline import collect_investat
from .llm_providers import provider_environment_key
from .news_store import NewsStore
from .research import ResearchError, filter_articles, prepare_evidence, prepare_sources
from .research_workflow import ResearchEvidenceError, generate_research_workflow
from .research_quality import build_research_brief, rank_articles
from .research_analysis import extract_research_observations
from .research_evidence import CATALOG, collect_evidence
from .research_progress import run_generation
from .research_export import ResearchExportError, export_html, export_markdown, export_pdf
from .research_store import ResearchConflictError, ResearchStore, ResearchStoreError
from .rss_pipeline import collect_sources


def _safe_message(error):
    if isinstance(error, (ResearchError, ResearchEvidenceError, ResearchStoreError, ResearchExportError)):
        return str(error)
    return analysis_error_message(error)


def _origins(article):
    return {article.get("source_id"), *(item.get("source_id") for item in article.get("sources", []))}


def _flash(message):
    st.session_state["research_flash"] = message


def _select_articles(identifiers):
    st.session_state["research_article_ids"] = identifiers


def _clear_search_key():
    st.session_state["research_search_api_key"] = ""


def _research_context_options(*, provider, api_key, report_mode):
    """Read-only options; requests happen only inside the generate button."""
    options = {"search_enabled": False, "search_api_key": "", "include_x": False,
               "max_search_rounds": 1, "max_search_turns": 2, "previous_research": None}
    if report_mode != "argumentative":
        st.caption(tr('主動補證與延續上次判斷適用於「議論文式研究報告」；切換模式後可設定。', 'Switch to the argumentative report mode to enable evidence search and follow up on an earlier assessment.'))
        return options, True
    with st.container(border=True):
        st.markdown(tr('**研究背景與補證**', '**Research background and additional evidence**'))
        try:
            with ResearchStore() as store:
                reports = store.list_reports(limit=100)
                selected_id = st.session_state.get("research_previous_report", "")
                if selected_id and not any(item["id"] == selected_id for item in reports):
                    previous = store.get_report(selected_id)
                    if previous:
                        reports.append(previous)
            records = {report["id"]: report for report in reports}
            if st.session_state.get("research_previous_report", "") not in {"", *records}:
                st.session_state["research_previous_report"] = ""
            previous_id = st.selectbox(tr('延續哪一份研究', 'Follow up on a study'), ["", *records],
                key="research_previous_report",
                format_func=lambda identifier: tr('不延續既有研究', 'Start without a previous study') if not identifier else
                    f"{records[identifier]['title']}｜v{records[identifier]['version']}｜{records[identifier]['as_of']}",
                help=tr('選擇最近保存的研究，讓新報告比較哪些判斷維持或改變；不會覆蓋原報告。', 'Select a recent study to compare which conclusions changed. The previous report is preserved.'), persist_state="session")
            if previous_id:
                previous = records[previous_id]
                body = previous["body"]
                options["previous_research"] = {
                    "id": previous["id"], "title": previous["title"], "body": body[:12000],
                    "version": previous["version"], "as_of": previous["as_of"],
                    "updated_at": previous["updated_at"], "body_truncated": len(body) > 12000,
                }
                st.caption(tr('上次報告只作為待重新檢驗的判斷；本次選材仍是主要證據，舊引用不會自動視為本次來源。', "Earlier conclusions will be retested against this run's evidence. Old citations must be checked again."))
                with st.expander(tr('預覽上次保存的判斷', 'Preview the previous assessment')):
                    st.text(body[:12000])
                    if len(body) > 12000:
                        st.caption(tr('僅帶入前 12,000 字；可另選較聚焦的研究作為背景。', 'Only the first 12,000 characters are included. Select a more focused study if necessary.'))
        except ResearchStoreError as error:
            st.error(_safe_message(error))
        enabled = st.checkbox(tr('缺證據時主動搜尋補充資料', 'Search for additional evidence when gaps appear'), value=False, key="research_search_enabled", persist_state="session")
        options["search_enabled"] = enabled
        if enabled:
            if provider == "xai":
                options["search_api_key"] = api_key
                st.caption(tr('補證使用左側的 xAI / Grok API key。', 'Evidence search uses the xAI / Grok API key in the sidebar.'))
            else:
                key = st.text_input(tr('補證專用 xAI API key', 'xAI API key for additional evidence'), type="password", key="research_search_api_key",
                    help=tr('只用於 xAI 搜尋並保留在本頁工作階段；不使用其他服務商的 key，不寫入報告。', "Used only for xAI search in this session. Other providers' keys are kept separate. The key is excluded from the report."), persist_state="session")
                st.button(tr('清除補證 key', 'Clear evidence search key'), key="research_clear_search_key", on_click=_clear_search_key,
                          disabled=not key)
                options["search_api_key"] = key.strip() or provider_environment_key("xai")
                if not key.strip() and options["search_api_key"]:
                    st.caption(tr('補證使用本機設定的 XAI_API_KEY。', 'Evidence search uses the local XAI_API_KEY.'))
            options["include_x"] = st.checkbox(tr('同時搜尋 X 快訊', 'Also search breaking news on X'), value=False, key="research_search_x", persist_state="session")
            options["max_search_rounds"] = st.number_input(tr('最多補證輪數', 'Maximum evidence-search rounds'), min_value=1, max_value=2,
                value=1, step=1, key="research_search_rounds", persist_state="session")
            options["max_search_turns"] = st.number_input(tr('每輪最多搜尋回合', 'Maximum searches per round'), min_value=1, max_value=2,
                value=2, step=1, key="research_search_turns", persist_state="session")
            st.caption(tr('只在生成報告時按缺口搜尋；每輪另有一次論點重整。搜尋回合與輸出長度有限制，但不是固定金額上限；推理用量及 X 貼文取回量另計。結果會保存實際回報用量。', 'Generation searches for specific evidence gaps and revisits the thesis each round. Limits apply to search rounds and output length. Reasoning and X retrieval are billed separately. Reported usage is saved.'))
            st.caption(tr('搜尋內容是附引用的模型整理，不能替代原始公告核對；找不到資料時會保留缺口。', 'Search produces cited summaries. Verify original announcements. Missing evidence will be recorded.'))
            if not options["search_api_key"]:
                st.info(tr('請提供 xAI API key，或關閉主動補證後生成報告。', 'Provide an xAI API key or turn off evidence search to generate the report.'))
                return options, False
    return options, True


def _generation_progress(bar, stage, received_chars=0, elapsed=0):
    steps = {
        "preparing": (0.05, tr("5/5 核對研究資料與寫作範圍", '5/5 Checking research material and scope')),
        "retrieving": (0.08, tr("讀取相關原文與公開補證資料", 'Reading source documents and additional evidence')),
        "organizing": (0.15, tr("整理可追溯數據", 'Organizing traceable data')),
        "planning": (0.25, tr("根據證據規劃論點與反證", 'Planning arguments and counterevidence')),
        "searching": (0.28, tr("針對缺失證據搜尋原始來源", 'Searching original sources for missing evidence')),
        "writing": (0.45, tr(f"撰寫議論文（已收到{received_chars:,}個字元）", f'Drafting the report ({received_chars:,} characters received)')),
        "revising": (0.78, tr("按審稿意見修正論證", 'Revising the argument after review')),
        "requesting": (0.15, tr("5/5 等待AI初稿", '5/5 Waiting for the first draft')),
        "receiving": (0.35, tr(f"5/5 接收初稿（已收到{received_chars:,}個字元）", f'5/5 Receiving draft ({received_chars:,} characters)')),
        "validating": (0.40, tr("5/5 核對正文與來源清單", '5/5 Checking the text and citations')),
        "saving_initial": (0.45, tr("5/5 保存初稿", '5/5 Saving the initial draft')),
        "reviewing": (0.65, tr(f"5/5 實質審稿：核對證據、比較與結論（已收到{received_chars:,}個字元）", f'5/5 Reviewing evidence, comparisons and conclusions ({received_chars:,} characters received)')),
        "ready": (0.85, tr("5/5 準備保存審稿結果", '5/5 Preparing to save the review')),
        "saving": (0.95, tr("5/5 保存審稿版本", '5/5 Saving the reviewed version')),
        "saved": (1.0, tr("5/5 報告已保存", '5/5 Report saved')),
    }
    value, label = steps.get(stage, steps["requesting"])
    bar.progress(value, text=tr('{0} · 已用{1}秒', '{0} · {1}s elapsed').format(label, int(elapsed)))


def _remember_editor(report_id, title_key, body_key, base_key):
    # Detached state survives Streamlit's cleanup of widgets for another report.
    st.session_state.setdefault("research_editor_drafts", {})[report_id] = {
        "title": st.session_state.get(title_key, ""),
        "body": st.session_state.get(body_key, ""),
        "base": st.session_state[base_key],
    }


def _sources_preview(sources):
    labels = {"rss": "RSS新聞", "investat": "Investat研究", "official": "公開核對資料",
              "manual": "手動證據", "search": "模型搜尋摘要（未獨立核實）"}
    for source in sources:
        with st.expander(f"[{source['id']}] {source['title']}"):
            st.caption(tr('來源類型：{0} · 內容範圍：{1} · 發布日：{2}', 'Source type: {0} · Coverage: {1} · Published: {2}').format(labels.get(source.get('source_type'), '補充資料'), source.get('content_scope', '補充資料'), source.get('publication_date') or source.get('published_at') or tr('未知', 'Unknown')))
            st.caption(tr('資料觀測期：{0} · 擷取日：{1}', 'Observation period: {0} · Retrieved: {1}').format(source.get('observation_date') or '原文未明確提供', source.get('retrieved_at') or source.get('retrieved_date') or tr('未知', 'Unknown')))
            st.write(source.get("content", ""))
            if source.get("url"):
                st.link_button(tr('來源原文（{0}）', 'Source text ({0})').format(source['id']), source["url"])


def _source_fingerprint(source):
    """Bind an observation to content rather than a reusable S-number."""
    fields = ("article_id", "title", "publisher", "url", "publication_date", "observation_date", "content")
    payload = {field: source.get(field) for field in fields}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _bound_observations(sources, observations):
    by_id = {source["id"]: source for source in sources}
    accepted, stale = [], 0
    for row in observations:
        source = by_id.get(row.get("source_id")) if isinstance(row, dict) else None
        if source is None or row.get("source_fingerprint") != _source_fingerprint(source):
            stale += 1
            continue
        accepted.append({key: value for key, value in row.items() if key != "source_fingerprint"})
    return accepted, stale


def _merge_evidence(existing, added):
    """A failed refresh must not discard previously fetched documents."""
    records = {}
    for item in [*existing, *added]:
        marker = item.get("title") or item.get("url")
        records[marker] = item
    return list(records.values())


def _prepare_selection(by_id, chosen_ids, evidence):
    sources = prepare_sources([by_id[key] for key in chosen_ids]) if chosen_ids else []
    return prepare_evidence(sources, evidence) if evidence else sources


def _research_brief(topic, sources, as_of):
    rows, stale = _bound_observations(sources, st.session_state.get("research_observations", []))
    brief = build_research_brief(topic, sources, observations=rows, as_of=as_of)
    return brief, stale


def _requirements_checklist(brief):
    labels = {"fulfilled": "已具備", "candidate": "待提取與核對", "missing": "缺少"}
    st.caption(tr('證據規格：{0}。來源提到主題只算候選；須有可追溯的數值、單位、觀測期與口徑才計為齊備。', 'Evidence requirements: {0}. Topic mentions are candidates. Complete evidence needs traceable values, units, observation periods and definitions.').format(catalog_label(brief['profile']['label'])))
    for item in brief["requirements"]:
        source_ids = "、".join(f"[{value}]" for value in item.get("source_ids", []))
        st.write(f"{catalog_label(labels.get(item['status'], item['status']))} · {catalog_label(item['label'])} {source_ids}")
        st.caption(catalog_label(item.get("reason", "")))


def _fetch_supplements(keys):
    with st.spinner(tr('讀取選定網頁及PDF摘錄…', 'Reading the selected web pages and PDF excerpts…')):
        outcome = collect_evidence(keys)
    st.session_state["research_official_evidence"] = _merge_evidence(
        st.session_state.get("research_official_evidence", []), outcome["evidence"])
    st.session_state["research_evidence_status"] = outcome["sources"]
    st.session_state["research_pending_evidence_keys"] = list(keys)
    _flash(f"取得{len(outcome['evidence'])}份補充資料；已保留先前成功取得的資料，請核對內容及觀測期。")
    st.rerun()


def _remember_observations(sources, rows):
    source_map = {source["id"]: source for source in sources}
    records = {}
    for row in [*st.session_state.get("research_observations", []), *[
            {**row, "source_fingerprint": _source_fingerprint(source_map[row["source_id"]])}
            for row in rows if row.get("source_id") in source_map]]:
        marker = tuple(row.get(key) for key in ("source_fingerprint", "source_id", "requirement_id",
                       "metric", "unit", "period", "scope", "group"))
        records[marker] = row
    st.session_state["research_observations"] = list(records.values())


def _preparation_context(topic, sources):
    return (topic, tuple((source["id"], _source_fingerprint(source)) for source in sources))


def _warning_message(warning):
    return warning.get("message", "資料仍需核對。") if isinstance(warning, dict) else str(warning)


def _organize_data(*, topic, sources, as_of, brief, provider, model, api_key, analysis_available):
    st.markdown(tr('**4．整理數據與比較**', '**4. Organize data and comparisons**'))
    st.caption(tr('AI可先提取原文觀測值；程式再核對連續原文、數值、單位、觀測期與統計口徑，僅比較口徑一致的數據。通過錨點檢查仍需核對原始來源。', 'AI can extract candidate observations. The workbench checks continuous source text, values, units, periods and definitions before comparing like-for-like figures. Verify accepted observations against the original source.'))
    if st.button(tr('AI整理證據與數據', 'Organize evidence and data with AI'), key="research_organize_data",
                 disabled=not analysis_available or not sources or not topic.strip()):
        bar = st.progress(0.0, text=tr('4/5 準備整理來源中的數據', '4/5 Preparing to extract figures from sources'))

        def update(stage, received_chars, elapsed):
            labels = {"preparing": tr("準備數據提取", 'Preparing data extraction'), "requesting": tr("等待AI提取觀測值", 'Waiting for the extracted observations'),
                      "receiving": tr(f"接收觀測值（{received_chars:,}個字元）", f'Receiving observations ({received_chars:,} characters)'), "validating": tr("核對原文並計算可比變化", 'Checking source text and computing comparable changes')}
            bar.progress(0.8 if stage == "validating" else 0.4,
                         text=tr('4/5 {0} · 已用{1}秒', '4/5 {0} · {1}s elapsed').format(labels.get(stage, '整理數據'), int(elapsed)))

        try:
            language = output_language()
            result = run_generation(
                lambda **kwargs: extract_research_observations(topic, sources, api_key=api_key, provider=provider,
                    model=model, as_of=as_of, output_language=language, **kwargs), update, timeout=180)
            _remember_observations(sources, result["observations"])
            st.session_state["research_preparation"] = {
                "context": _preparation_context(topic, sources), "summary": result.get("preparation", {}),
                "warnings": result.get("warnings", [])}
            _flash("數據整理完成；請核對表格與原文，並補充尚缺的必要證據。")
            st.rerun()
        except Exception as error:
            bar.empty()
            st.error(_safe_message(error))
    preparation = st.session_state.get("research_preparation", {})
    if preparation.get("context") == _preparation_context(topic, sources):
        summary = preparation.get("summary", {})
        st.caption(tr('上次AI整理：建議{0}筆，通過原文錨點檢查{1}筆；尚未人工驗證。', 'Last AI run: {0} suggestions, {1} passed source-text checks. Manual verification is pending.').format(summary.get('suggested_count', 0), summary.get('accepted_count', 0)))
        for warning in preparation.get("warnings", []):
            st.warning(_warning_message(warning))
    with st.expander(tr('手動整理或補充一筆觀測值', 'Manually add an observation')):
        st.caption(tr('逐字貼上包含指標、數字、單位、範圍和期間的連續原文；指標、單位、範圍及分組名稱均使用原文用詞。觀測期可來自來源的觀測日期欄位，不能用發布日或擷取日代替。', "Paste a continuous verbatim excerpt containing the metric, value, unit, scope and period. Use the source's terminology for metrics, units, scope and groups. Use the observation date, distinct from publication or retrieval."))
        source_map = {source["id"]: source for source in sources}
        requirements = {item["id"]: catalog_label(item["label"]) for item in brief["requirements"]
                        if item["id"] != "historical_comparison"}
        with st.container(key="research_add_observation", border=True):
            source_id = st.selectbox(tr('引用來源', 'Cited source'), list(source_map), key="research_observation_source",
                format_func=lambda key: f"[{key}] {source_map[key]['title']}", disabled=not sources, persist_state="session")
            requirement = st.selectbox(tr('對應必要證據', 'Evidence requirement'), list(requirements), key="research_observation_requirement",
                                      format_func=lambda key: requirements[key], persist_state="session")
            metric = st.text_input(tr('指標（原文名稱）', 'Metric (original wording)'), key="research_observation_metric", persist_state="session")
            value = st.text_input(tr('數值（十進制，不含單位或千分位）', 'Value (decimal, without units or thousands separators)'), key="research_observation_value", persist_state="session")
            unit = st.text_input(tr('單位（原文用詞）', 'Unit (original wording)'), key="research_observation_unit", persist_state="session")
            period = st.text_input(tr('觀測期（YYYY-MM-DD、YYYY-MM或YYYYQn）', 'Observation period (YYYY-MM-DD, YYYY-MM or YYYYQn)'), key="research_observation_period", persist_state="session")
            scope = st.text_input(tr('統計範圍／分母／樣本（原文用詞）', 'Scope, denominator or sample (original wording)'), key="research_observation_scope", persist_state="session")
            group = st.text_input(tr('比較分組（可選，使用原文用詞）', 'Comparison group (optional, original wording)'), key="research_observation_group", persist_state="session")
            excerpt = st.text_area(tr('逐字原文摘錄', 'Verbatim source excerpt'), height=110, key="research_observation_excerpt", persist_state="session")
            if st.button(tr('核對並加入觀測值', 'Check and add observation'), disabled=not sources):
                row = {"source_id": source_id, "requirement_id": requirement, "metric": metric, "value": value,
                       "unit": unit, "period": period, "scope": scope, "evidence_text": excerpt}
                if group.strip():
                    row["group"] = group
                checked = build_research_brief(topic, sources, observations=[row], as_of=as_of)
                if checked["observations"]:
                    _remember_observations(sources, checked["observations"])
                    _flash("已加入通過原文錨點檢查的觀測值；來源與統計口徑仍需人工核對。")
                    st.rerun()
                else:
                    for warning in checked["warnings"]:
                        st.warning(_warning_message(warning))
                    if not checked["warnings"]:
                        st.warning(tr('觀測值未通過檢查，請補齊數值、單位、期間、口徑及逐字原文。', 'Observation failed validation. Check its value, unit, period, definition and verbatim source excerpt.'))
    if st.button(tr('清除已整理觀測值', 'Clear extracted observations'), key="research_clear_observations",
                 disabled=not st.session_state.get("research_observations")):
        st.session_state["research_observations"] = []
        st.session_state.pop("research_preparation", None)
        st.rerun()
    brief, stale = _research_brief(topic, sources, as_of)
    if stale:
        st.warning(tr('{0}筆觀測值所引用的來源已改變或未選入，已排除，請按本次來源重新整理；來源編號不能沿用為新證據。', "Excluded {0} observations because their sources changed or were omitted. Rebuild using this run's sources. Old source IDs cannot be reused as new evidence.").format(stale))
    for warning in brief.get("warnings", []):
        st.warning(_warning_message(warning))
    if brief["observations"]:
        st.caption(tr('通過原文錨點檢查的數據（可在來源預覽逐字核對）', 'Data passing source-text checks (compare with source previews)'))
        st.dataframe([{ "引用": f"[{row['source_id']}]", "證據項目": row["requirement_id"],
                        "指標": row["metric"], "數值": row["value"], "單位": row["unit"],
                        "觀測期": row["period"], "統計範圍": row["scope"], "分組": row.get("group", ""),
                        "原文摘錄": row["evidence_text"]} for row in brief["observations"]], hide_index=True)
    else:
        st.info(tr('尚無通過原文錨點檢查的觀測值。可先按「AI整理證據與數據」，再手動補齊缺口。', 'No observations have passed source checks. Use Organize evidence and data with AI, then fill remaining gaps manually.'))
    if brief["comparisons"]:
        st.caption(tr('同指標、單位、範圍與分組的期間比較；百分比指標的絕對變化以百分點表示，相對變化另列。算式及引用隨報告保存。', 'Periods are compared only for matching metrics, units, scopes and groups. Percentage-point differences and relative changes are shown separately. Calculations and citations are saved with the report.'))
        st.dataframe([{"指標": row["metric"], "單位": row["unit"], "統計範圍": row["scope"],
                       "分組": row.get("group", ""), "起期": row["from_period"], "起值": row["from_value"],
                       "迄期": row["to_period"], "迄值": row["to_value"], "變化（原單位／百分點）": row["change"],
                       "相對變化（%）": row.get("percent_change"), "算式": row["formula"],
                       "引用": "、".join(f"[{key}]" for key in row["source_ids"])}
                      for row in brief["comparisons"]], hide_index=True)
    else:
        st.caption(tr('目前沒有可比期間；補充同指標、同單位和同統計範圍的另一觀測期後，才會計算變化。', 'No comparable periods yet. Add another observation with the same metric, units and scope to calculate the change.'))
    return brief


def _generate(*, provider, model, api_key, investat_token, analysis_available):
    today = datetime.now(timezone(timedelta(hours=8))).date()
    pending_articles = st.session_state.pop("research_pending_article_ids", None)
    if pending_articles is not None:
        selected = st.session_state.get("research_article_ids", [])
        st.session_state["research_article_ids"] = list(dict.fromkeys([*selected, *map(str, pending_articles)]))[:30]
        imported = st.session_state.get("research_imported_article_ids", [])
        st.session_state["research_imported_article_ids"] = list(dict.fromkeys([*imported, *map(str, pending_articles)]))
    pending = st.session_state.pop("research_pending_evidence_keys", None)
    if pending is not None:
        st.session_state["research_use_evidence"] = True
        selected = st.session_state.get("research_official_keys", [])
        st.session_state["research_official_keys"] = list(dict.fromkeys([*selected, *pending]))
    st.markdown(tr('**1．按主題篩選來源**', '**1. Filter sources by topic**'))
    topic = st.text_input(tr('研究主題', 'Research topic'), value=tr('行業擁擠度與美股槓桿集中度', 'Sector crowding and leverage concentration in US equities'), key="research_topic", persist_state="session")
    left, right = st.columns(2)
    start = left.date_input(tr('新聞起始日期', 'News start date'), value=today - timedelta(days=30), key="research_start", persist_state="session")
    end = right.date_input(tr('新聞結束日期', 'News end date'), value=today, key="research_end", persist_state="session")
    keywords = st.text_input(tr('補充選材關鍵字（逗號分隔）', 'Additional keywords (comma-separated)'), value="", key="research_keywords", persist_state="session")
    available = [source for source in load_sources() if source.enabled]
    names = {source.id: catalog_label(source.name) for source in available}
    names["investat"] = tr('Investat／機構研究', 'Investat / institutional research')
    defaults = [source.id for source in available] + (["investat"] if investat_token else [])
    selected_sources = st.multiselect(tr('本次新聞來源', 'News sources for this report'), list(names), default=defaults,
                                     format_func=lambda value: names[value], key="research_news_sources", persist_state="session")
    if "investat" in selected_sources and not investat_token:
        st.info(tr('Investat需要左側的獨立MCP token；已登入瀏覽器不會自動授權本機應用。', 'Investat requires its own MCP token. Browser login does not authorize the local app.'))
    limit = st.number_input(tr('本次抓取Investat篇數', 'Investat articles to fetch'), min_value=1, max_value=50, value=50, step=1,
                            key="research_investat_limit", disabled="investat" not in selected_sources, persist_state="session")
    investat_filters = {}
    if "investat" in selected_sources:
        with st.expander(tr('Investat 抓取條件（可留空）', 'Investat filters (optional)')):
            for field, label in (("search", tr('Investat 關鍵字', 'Investat keywords')), ("ticker", tr('Investat 股票代碼', 'Investat ticker')),
                                 ("institution", tr('Investat 機構', 'Investat institution'))):
                value = st.text_input(label, key=f"research_investat_{field}", persist_state="session").strip()
                if value:
                    investat_filters[field] = value
    if st.button(tr('抓取所選新聞來源', 'Fetch selected news sources'), key="research_collect", disabled=not selected_sources):
        with st.spinner(tr('抓取RSS與Investat新聞…', 'Fetching RSS and Investat news…')), NewsStore() as inbox:
            outcome = collect_sources([source for source in available if source.id in selected_sources], inbox)
            statuses = outcome["sources"]
            if "investat" in selected_sources:
                result = collect_investat(inbox, token=investat_token, limit=int(limit), **investat_filters)
                statuses += result["sources"]
            st.session_state["research_collection_status"] = statuses
        st.session_state.pop("research_article_ids", None)
    for status in st.session_state.get("research_collection_status", []):
        if status["status"] in {"error", "partial"}:
            st.warning(f"{status['name']}：{status.get('error') or '部分內容只有摘要或片段。'}")
    st.caption(tr('只使用你配置中的新聞來源，不會自動新增RSS。抓取不調用AI；新聞庫與報告庫均保存在本機data目錄。', 'Collection uses your configured feeds and consumes no AI calls. Both the news and report libraries are stored in the local data directory.'))
    with NewsStore() as inbox:
        all_articles = inbox.export_articles()
    articles = all_articles
    articles = [item for item in articles if _origins(item) & set(selected_sources)]
    include_unknown = st.checkbox(tr('包括發布日期未知的新聞', 'Include articles with unknown publication dates'), value=False, key="research_unknown_dates", persist_state="session")
    try:
        filtered = filter_articles(articles, start_date=start, end_date=end)
        if include_unknown:
            filtered += filter_articles([item for item in articles if not item.get("published_at")])
    except ResearchError as error:
        st.warning(str(error))
        filtered = []
    ranked = rank_articles([item for item in filtered if item.get("content_scope") not in {"title_only", "filing_notice"}
                           and (item.get("content") or item.get("summary"))], topic, keywords=keywords, include_unrelated=True)
    show_all = st.checkbox(tr('顯示日期範圍內所有可用新聞（包括主題不匹配者）', 'Show all available news in this range, including other topics'), value=False,
                           key="research_show_all_articles", persist_state="session")
    suggestions = [item for item in ranked if item["score"] > 0]
    visible = ranked if show_all else suggestions
    pages = max(1, (len(visible) + 199) // 200)
    if st.session_state.get("research_candidate_page", 1) > pages:
        st.session_state["research_candidate_page"] = pages
    page = int(st.number_input(tr('候選頁碼（每頁200篇）', 'Candidate page (200 articles per page)'), min_value=1, max_value=pages, value=1,
                               step=1, key="research_candidate_page", persist_state="session"))
    usable = [item["article"] for item in visible[(page - 1) * 200:page * 200]]
    suggested_ids = [str(item["article"]["id"]) for item in suggestions[:8]]
    st.caption(tr('候選按研究主題與補充關鍵字排序；推薦分數代表內容相關性，不代表證據已足夠。', 'Candidates are ranked by topic and keywords. Scores indicate topical relevance. Check the evidence separately.'))
    for recommendation in suggestions[:8]:
        reason = "；".join(recommendation.get("reasons", []))
        st.caption(tr('推薦｜{0}｜{1}', 'Recommended | {0} | {1}').format(recommendation['article']['title'], reason))
    by_id = {str(item["id"]): item for item in usable}
    all_candidates = {str(item["article"]["id"]): item["article"] for item in visible}
    previous = st.session_state.get("research_article_ids", suggested_ids)
    imported = set(st.session_state.get("research_imported_article_ids", [])) & set(previous)
    imported_articles = {str(item["id"]): item for item in all_articles if str(item["id"]) in imported
                         and item.get("content_scope") not in {"title_only", "filing_notice"}
                         and (item.get("content") or item.get("summary"))}
    outside = set(imported_articles) - set(all_candidates)
    all_candidates.update(imported_articles)
    st.session_state["research_imported_article_ids"] = list(imported_articles)
    for key in previous:
        if key in all_candidates:
            by_id.setdefault(key, all_candidates[key])
    if outside:
        st.info(tr('另外保留從研究閱讀送來的{0}篇選材，位於目前篩選範圍外；可在選材清單取消。', 'Keeping {0} articles sent from Research reader outside the current filters. Remove them in the selection list if needed.').format(len(outside)))
    if "research_article_ids" in st.session_state:
        previous = st.session_state["research_article_ids"]
        valid = [key for key in previous if key in by_id]
        if valid != previous:
            st.session_state["research_article_ids"] = valid
    pick, clear = st.columns(2)
    pick.button(tr('選取最多8篇主題候選', 'Select up to 8 topic matches'), key="research_select_articles", disabled=not suggested_ids,
                on_click=_select_articles, args=(suggested_ids,))
    clear.button(tr('清除選材', 'Clear selected material'), key="research_clear_articles", disabled=not st.session_state.get("research_article_ids"),
                 on_click=_select_articles, args=([],))
    chosen_ids = st.multiselect(tr('確認報告選材（最多30篇）', 'Confirm report material (up to 30 articles)'), list(by_id),
                               default=None if "research_article_ids" in st.session_state else suggested_ids,
                               format_func=lambda key: f"{by_id[key].get('published_at') or '日期未知'}｜{by_id[key]['title']}",
                               key="research_article_ids", max_selections=30, persist_state="session")
    st.caption(tr('找到{0}篇可用候選，第{1}/{2}頁顯示{3}篇；主題匹配共{4}篇。換頁保留已選材料。僅標題及申報通知不作研究正文。沒有結果時可調整日期或關鍵字，或開啟顯示全部。', 'Found {0} candidates. Page {1} of {2} shows {3}, with {4} topic matches overall. Selections persist across pages. Headline-only items and filing alerts are excluded from report text. Adjust dates or keywords, or show all news to broaden results.').format(len(visible), page, pages, len(usable), len(suggestions)))

    st.markdown(tr('**2．檢查必要證據是否齊全**', '**2. Check required evidence**'))
    topic_defaults = build_research_brief(topic, [], as_of=today.isoformat())["recommended_catalog_keys"]
    current_official_keys = st.session_state.get("research_official_keys", topic_defaults)
    evidence = []
    if st.session_state.get("research_use_evidence", False):
        evidence = [item for item in st.session_state.get("research_official_evidence", [])
                    if item.get("title") in {CATALOG[key][0] for key in current_official_keys if key in CATALOG}]
        evidence += st.session_state.get("research_manual_evidence", [])
    try:
        sources = _prepare_selection(by_id, chosen_ids, evidence)
    except ResearchError as error:
        st.warning(str(error))
        sources = []
    brief, _ = _research_brief(topic, sources, today.isoformat())
    _requirements_checklist(brief)

    st.markdown(tr('**3．補充資料**', '**3. Add supporting material**'))
    recommended_keys = [key for key in brief["recommended_catalog_keys"] if key in CATALOG]
    if recommended_keys:
        st.caption(tr('依缺口建議：', 'Suggested for evidence gaps: ') + tr("、", ", ").join(catalog_label(CATALOG[key][0]) for key in recommended_keys))
    if st.button(tr('按缺口讀取建議公開資料', 'Fetch suggested public sources for gaps'), key="research_fetch_recommended", disabled=not recommended_keys):
        _fetch_supplements(recommended_keys)
    extra = st.checkbox(tr('加入公開核對資料或手動證據', 'Add public reference data or manual evidence'), value=False, key="research_use_evidence", persist_state="session")
    evidence = []
    if extra:
        st.caption(tr('補充來源與新聞分開標示。自動摘錄方便核對，並不等於數字已經過人工驗證。', 'Supplemental sources and news are labeled separately. Automatically extracted text still requires verification.'))
        official_keys = st.multiselect(tr('公開資料', 'Public data'), list(CATALOG),
                                      default=None if "research_official_keys" in st.session_state else topic_defaults,
                                      format_func=lambda key: catalog_label(CATALOG[key][0]), key="research_official_keys", persist_state="session")
        if st.button(tr('讀取公開核對資料', 'Read public reference data'), key="research_fetch_evidence", disabled=not official_keys):
            _fetch_supplements(official_keys)
        evidence += [item for item in st.session_state.get("research_official_evidence", [])
                     if item.get("title") in {CATALOG[key][0] for key in official_keys}]
        with st.expander(tr('手動加入資料、圖表數字或原文摘錄', 'Manually add data, chart values or source excerpts')):
            with st.container(key="research_add_evidence", border=True):
                title = st.text_input(tr('證據標題', 'Evidence title'), key="research_manual_evidence_title", persist_state="session")
                publisher = st.text_input(tr('機構或作者', 'Institution or author'), key="research_manual_evidence_publisher", persist_state="session")
                url = st.text_input(tr('原文連結（可留空）', 'Original URL (optional)'), key="research_manual_evidence_url", persist_state="session")
                published = st.text_input(tr('發布日期（未知可留空）', 'Publication date (leave blank if unknown)'), key="research_manual_evidence_published", persist_state="session")
                observed = st.text_input(tr('數據觀測日期或期間', 'Observation date or period'), key="research_manual_evidence_observed", persist_state="session")
                content = st.text_area(tr('證據正文、數字與單位', 'Evidence text, figures and units'), height=180, key="research_manual_evidence_content", persist_state="session")
                if st.button(tr('加入補充證據', 'Add supporting evidence')):
                    if title.strip() and content.strip():
                        item = {"title": title, "publisher": publisher, "url": url,
                                "publication_date": published, "observation_date": observed,
                                "content": content, "source_type": "manual"}
                        st.session_state.setdefault("research_manual_evidence", []).append(item)
                        _flash("已加入本次證據；請在數據整理步驟提取可追溯的觀測值。")
                        st.rerun()
                    else:
                        st.warning(tr('請提供標題與正文。', 'Provide a title and source text.'))
            if st.button(tr('清除手動補充證據', 'Clear manual evidence'), key="research_clear_evidence"):
                st.session_state["research_manual_evidence"] = []
                st.rerun()
        evidence += st.session_state.get("research_manual_evidence", [])
    for status in st.session_state.get("research_evidence_status", []):
        if status["status"] == "error":
            st.warning(tr('{0}：{1}；先前成功取得的資料已保留。', '{0}: {1}. Previously retrieved data was retained.').format(status['name'], status['error']))
    try:
        sources = _prepare_selection(by_id, chosen_ids, evidence)
    except ResearchError as error:
        st.warning(str(error))
        sources = []
    counts = {kind: sum(source.get("source_type") == kind for source in sources)
              for kind in ("rss", "investat", "official", "manual")}
    st.caption(tr('本次送給AI：RSS新聞{0}篇 · Investat研究{1}篇 · 公開核對資料{2}份 · 手動證據{3}份。', 'Sending to AI: {0} RSS articles · {1} Investat studies · {2} public references · {3} manual evidence items.').format(counts['rss'], counts['investat'], counts['official'], counts['manual']))
    if sources and not counts["rss"] and not counts["investat"]:
        st.info(tr('本次只使用公開核對資料或手動證據，尚未選入RSS／Investat新聞。若希望結合新聞分析，請先選取上方的報告選材。', 'Only public references or manual evidence are selected. Select report material above to include RSS or Investat news.'))
    with st.expander(tr('預覽即將送給AI的資料（{0}個來源）', 'Preview materials for AI ({0} sources)').format(len(sources)), expanded=False):
        _sources_preview(sources)
    brief = _organize_data(topic=topic, sources=sources, as_of=today.isoformat(), brief=brief,
        provider=provider, model=model, api_key=api_key, analysis_available=analysis_available)
    st.markdown(tr('**5．寫作及實質審稿**', '**5. Draft and review**'))
    report_label = st.radio(tr('報告模式', 'Report mode'), ["議論文式研究報告（建議）", "完整研究報告（建議）", "資料缺口簡報"], format_func=lambda value: tr(value, {'議論文式研究報告（建議）': 'Argumentative research report (recommended)', '完整研究報告（建議）': 'Full research report (recommended)', '資料缺口簡報': 'Evidence gap brief'}.get(value, value)), key="research_report_mode",
                            help=tr('議論文模式會補讀相關原文、先規劃論點再撰稿與審查；資料不足會縮小結論。原有模式仍可使用。', 'Argumentative reports read relevant sources, plan a thesis, draft and review. Insufficient evidence narrows the conclusions. Other modes are available.'), persist_state="session")
    report_mode = "argumentative" if report_label == "議論文式研究報告（建議）" else ("gap" if report_label == "資料缺口簡報" else "research")
    missing = [catalog_label(item["label"]) for item in brief["requirements"] if item["id"] in brief["missing_required"]]
    if brief["ready"]:
        st.success(tr('必要證據已具備可追溯觀測值，可進入寫作與實質審稿；結論仍須審查原始資料與適用範圍。', 'Required evidence has traceable observations. Proceed to drafting and review, then verify the sources and scope of the conclusions.'))
    elif report_mode == "research":
        st.warning(tr('完整研究報告尚缺：', 'Evidence still needed for a full report: ') + "、".join(missing) + tr('。請回到補充資料及數據整理，或明確選擇「資料缺口簡報」。', '. Add supporting material and organize the data, or select Evidence gap brief.'))
    elif report_mode == "gap":
        st.info(tr('本次將保存為「資料缺口簡報」；尚缺：', 'This will be saved as an evidence gap brief. Missing evidence: ') + "、".join(missing) + tr('。正文會限制結論，並列出補充資料步驟。', '. Conclusions will be limited and follow-up steps listed.'))
    else:
        st.info(tr('生成時會讀取相關原文及建議公開資料，再決定可支持的論點。缺少直接證據的主張會縮小或列為待驗證假說。', 'Generation reads the relevant source text and suggested public data before forming a thesis. Claims without direct evidence are narrowed or marked as hypotheses.'))
    instructions = st.text_area(tr('寫作要求（可選）', 'Writing instructions (optional)'), placeholder=tr('例如：區分持倉與資金流；突出相反證據；列出下一步觀察指標。', 'e.g. Distinguish holdings from flows, highlight counterevidence and list indicators to watch.'), height=90,
                                key="research_instructions", persist_state="session")
    context_options, context_ready = _research_context_options(
        provider=provider, api_key=api_key, report_mode=report_mode)
    if report_mode == "argumentative":
        st.caption(tr('議論文模式依序規劃論點、撰稿、實質審稿；需要時整理數據及進行一次修訂，基礎流程最多5次AI調用，主動補證與論點重整另計。以選材準確、證據充分、判斷有用、讀起來清楚作為審查標準。', 'Argumentative reports plan the thesis, draft and review. Optional data extraction and one revision bring the base workflow to at most five AI calls. Evidence searches and thesis updates are additional. Review covers relevance, evidence, conclusions and readability.'))
    else:
        st.caption(tr('數據整理通常調用1次AI；寫作並保存初稿，再獨立實質審稿，通常另調用2次AI。全文仍可修改和匯出。', 'Data organization usually uses one AI call. Drafting and independent review typically use two more. The full text can be edited and exported.'))
    st.caption(tr('生成使用左側選定的{0}／{1}，會調用其API。內容不足時保留資料缺口，不會自動補造數字或圖表。', 'Generation uses the selected {0} / {1} API. Missing evidence is recorded. Figures and charts require supporting data.').format(provider, model))
    if not sources:
        st.info(tr('請先在「確認報告選材」選擇新聞，可點「選取最多8篇主題候選」；也可加入補充證據。預覽至少有1個來源後才能生成。', 'Select news under Confirm report material or choose up to eight matches. You can also add evidence. Generation requires at least one source in the preview.'))
    if not analysis_available:
        st.info(tr('請在左側輸入所選AI服務商的API key並按Enter，並確認模型設定有效，才能生成報告。', "Enter the selected provider's API key, press Enter and check the model settings before generating a report."))
    if not topic.strip():
        st.info(tr('請先填寫研究主題，才能生成報告。', 'Enter a research topic to generate a report.'))
    button_label = {
        "argumentative": tr("生成並保存議論文報告", "Generate and save argumentative report"),
        "gap": tr("生成並保存資料缺口簡報", "Generate and save evidence gap brief"),
        "research": tr("生成並保存完整研究報告", "Generate and save full research report"),
    }[report_mode]
    if st.button(button_label, type="primary", key="research_generate",
                 disabled=not analysis_available or not context_ready or not sources or not topic.strip() or (report_mode == "research" and not brief["ready"])):
        bar = st.progress(0.0, text=tr('5/5 準備寫作與實質審稿', '5/5 Preparing to write and review'))
        wait_limit = 720 if report_mode == "argumentative" else 360
        st.caption(tr('本次整體等待上限為{0}秒。初稿會先保存，審稿失敗仍可繼續編輯。', 'The overall timeout is {0}s. The draft is saved before review and remains editable if review fails.').format(wait_limit))
        initial = None
        try:
            elapsed = 0

            def update(stage, received_chars, seconds):
                nonlocal elapsed
                elapsed = seconds
                _generation_progress(bar, stage, received_chars, elapsed)

            def metadata_for(draft):
                return {**draft.get("metadata", {}), "source_count": len(sources),
                        "report_mode": report_mode, "research_brief": draft.get("metadata", {}).get("research_brief", brief),
                        "selection": {"start": start.isoformat(), "end": end.isoformat(), "keywords": keywords,
                                      "source_ids": selected_sources},
                        "coverage": {"news": len(chosen_ids), "evidence": len(evidence)}}

            def save_writer(draft):
                nonlocal initial, sources
                sources = draft.get("sources", sources)
                _generation_progress(bar, "saving_initial", elapsed=elapsed)
                with ResearchStore() as store:
                    initial = store.create_report(topic=topic, title=draft["title"], body=draft["body"], sources=sources,
                        provider=provider, model=model, as_of=today.isoformat(), metadata=metadata_for(draft))
                st.session_state["research_active_report"] = initial["id"]
                st.success(tr('初稿已保存，正在獨立審稿。', 'Draft saved. Independent review in progress.'))
                return initial["id"]

            language = output_language()
            draft = run_generation(
                lambda **kwargs: generate_research_workflow(topic, sources, api_key=api_key, provider=provider,
                    model=model, as_of=today.isoformat(), instructions=instructions, output_language=language,
                    research_brief=brief, report_mode=report_mode,
                    writing_style="argumentative" if report_mode == "argumentative" else "legacy",
                    **context_options, **kwargs),
                update, on_artifact=save_writer, timeout=wait_limit)
            if initial is None:
                save_writer(draft)
            _generation_progress(bar, "saving", elapsed=elapsed)
            conflict = False
            with ResearchStore() as store:
                try:
                    saved = store.save_review(initial["id"], title=draft["title"], body=draft["body"],
                        expected_version=initial["version"], metadata=metadata_for(draft), note=tr("AI獨立審稿結果", "Independent AI review"))
                except ResearchConflictError:
                    # Another page may already be editing the saved initial draft.
                    # Keep that text and save the review as a separate suggestion.
                    conflict = True
                    suggestion_metadata = {**metadata_for(draft), "parent_report_id": initial["id"]}
                    if suggestion_metadata.get("review_status") in {"reviewed", "needs_review"}:
                        suggestion_metadata["reviewed_version"] = 1
                    saved = store.create_report(topic=topic, title=draft["title"] + tr("（審稿建議）", " (review suggestion)"), body=draft["body"],
                        sources=sources, provider=provider, model=model, as_of=today.isoformat(),
                        metadata=suggestion_metadata)
            _generation_progress(bar, "saved", elapsed=elapsed)
            st.session_state["research_active_report"] = initial["id"] if conflict else saved["id"]
            if conflict:
                _flash(tr("你的修改已保留；AI審稿結果另存為「審稿建議」，可在報告清單選取比較。", 'Your changes were saved. Open the separate review suggestion in the report library to compare it.'))
            elif draft.get("metadata", {}).get("review_status") == "review_failed":
                _flash(tr("初稿已保存；獨立審稿未完成，可直接修改與匯出。", 'The initial draft was saved. Review did not finish. You can edit or export the draft.'))
            else:
                _flash(tr("初稿與審稿版本均已保存；請在「報告庫與編輯」核對、修改和匯出。", 'The draft and reviewed version were saved. Open the report library to check, edit or export them.'))
            st.session_state["pending_report_display"] = saved["id"]
            st.rerun()
        except Exception as error:
            bar.empty()
            st.error(_safe_message(error))
            if initial is not None:
                try:
                    with ResearchStore() as store:
                        store.save_review(initial["id"], title=initial["title"], body=initial["body"],
                            expected_version=initial["version"], metadata={"workflow_stage": "review_failed",
                                "review_status": "review_failed", "review_error": _safe_message(error)},
                            note=tr("審稿未完成；初稿保留", "Review incomplete. Initial draft retained."))
                except ResearchConflictError:
                    pass
                except ResearchStoreError as save_error:
                    st.error(_safe_message(save_error))
                st.warning(tr('初稿已保存，審稿未完成；可到「報告庫與編輯」修改或匯出。', 'Draft saved. Review did not finish. Edit or export it from Report library and editor.'))


def _import_report():
    with st.expander(tr('匯入已有報告（JSON或Markdown）', 'Import existing report (JSON or Markdown)')):
        upload = st.file_uploader(tr('選擇報告檔案', 'Choose report file'), type=["json", "md"], key="research_import_file")
        if st.button(tr('匯入報告', 'Import report'), key="research_import", disabled=upload is None):
            try:
                raw = upload.getvalue()
                if len(raw) > 2 * 1024 * 1024:
                    raise ValueError()
                text = raw.decode("utf-8-sig")
                item = json.loads(text) if upload.name.lower().endswith(".json") else {"body": text}
                if not isinstance(item, dict) or not isinstance(item.get("body"), str) or not item["body"].strip():
                    raise ValueError()
                title = item.get("title") or Path(upload.name).stem
                if not isinstance(title, str):
                    raise ValueError()
                as_of = item.get("as_of") or datetime.now(timezone(timedelta(hours=8))).date().isoformat()
                with ResearchStore() as store:
                    saved = store.create_report(topic=str(item.get("topic") or title), title=title, body=item["body"],
                                                sources=item.get("sources", []), provider="import", model="", as_of=as_of,
                                                metadata={"report_scope": "imported"})
                st.session_state["research_active_report"] = saved["id"]
                _flash("已匯入為可編輯報告，原始內容會保留。")
                st.session_state["pending_report_display"] = saved["id"]
                st.rerun()
            except Exception:
                st.error(tr('無法匯入；請使用有效UTF-8 Markdown，或含title、body及可選sources的JSON報告。', 'Import failed. Use valid UTF-8 Markdown or a JSON report containing title, body and optional sources.'))


def _library():
    _import_report()
    with ResearchStore() as store:
        reports = store.list_reports()
        # The gallery searches the complete library. An explicitly opened
        # historical report must remain editable beyond the latest 100 entries.
        active = st.session_state.get("research_active_report")
        if active and not any(report["id"] == active for report in reports):
            historical = store.get_report(active)
            if historical is not None:
                reports.insert(0, historical)
    if not reports:
        st.info(tr('尚未保存研究報告；可先生成草稿或匯入已有報告。', 'No saved research reports. Generate a draft or import an existing report.'))
        return
    records = {item["id"]: item for item in reports}
    if st.session_state.get("research_active_report") not in records:
        st.session_state["research_active_report"] = reports[0]["id"]
    selected = st.selectbox(tr('選擇報告', 'Select report'), list(records),
                            format_func=lambda key: f"{records[key]['title']}｜v{records[key]['version']}｜{records[key]['as_of']}",
                            key="research_active_report", persist_state="session")
    report = records[selected]
    base_key, title_key, body_key = (f"research_editor_{name}_{selected}" for name in ("base", "title", "body"))
    drafts = st.session_state.setdefault("research_editor_drafts", {})
    draft = drafts.setdefault(selected, {"base": report["version"], "title": report["title"], "body": report["body"]})
    if base_key not in st.session_state:
        st.session_state[base_key] = draft["base"]
    if title_key not in st.session_state:
        st.session_state[title_key] = draft["title"]
    if body_key not in st.session_state:
        st.session_state[body_key] = draft["body"]
    if st.button(tr('載入最新保存版本', 'Load latest saved version'), key="research_reload_editor"):
        st.session_state[base_key] = report["version"]
        st.session_state[title_key] = report["title"]
        st.session_state[body_key] = report["body"]
        _remember_editor(selected, title_key, body_key, base_key)
    if st.session_state[base_key] != report["version"]:
        st.warning(tr('其他頁面已保存新版本。你的編輯仍保留；先複製需要的文字，再載入最新版本合併修改。', 'Another page saved a newer version. Your edits are retained. Copy the text you need before loading the latest version to merge changes.'))
    st.caption(tr('已保存版本v{0} · {1}／{2} · 修改不會調用AI或覆蓋原始草稿。', 'Saved v{0} · {1} / {2} · Manual edits preserve the original draft and make no AI calls.').format(report['version'], report['provider'], report['model']))
    metadata = report.get("metadata", {})
    if metadata.get("report_mode") == "gap":
        st.warning(tr('報告模式：資料缺口簡報。必要證據尚未齊備，不可視為完整研究結論；修改標題或正文不會改變此保存狀態。', "Report mode: evidence gap brief. Required evidence is incomplete. Editing the text or title preserves the report's status."))
    elif metadata.get("report_mode") == "research":
        st.caption(tr('報告模式：完整研究報告；必要證據通過原文錨點檢查，仍須人工核對來源及結論。', 'Report mode: full research report. Required evidence passed source-text checks. Verify the sources and conclusions manually.'))
    saved_brief = metadata.get("research_brief")
    if isinstance(saved_brief, dict) and saved_brief.get("requirements"):
        with st.expander(tr('本次必要證據、數據與比較', 'Required evidence, data and comparisons')):
            _requirements_checklist(saved_brief)
            st.caption(tr('保存觀測值{0}筆；可比變化{1}組。', 'Saved {0} observations and {1} comparable changes.').format(len(saved_brief.get('observations', [])), len(saved_brief.get('comparisons', []))))
            st.json({"observations": saved_brief.get("observations", []), "comparisons": saved_brief.get("comparisons", [])})
    status = metadata.get("review_status")
    reviewed_version = metadata.get("reviewed_version")
    if not isinstance(status, str):
        status = None
    if not isinstance(reviewed_version, int) or isinstance(reviewed_version, bool) or reviewed_version < 1:
        reviewed_version = None
    if status:
        if reviewed_version and reviewed_version != report["version"]:
            st.info(tr('AI審稿基於v{0}；目前v{1}包含後續修改，仍由你核對。', 'AI review covers v{0}. v{1} includes subsequent edits for you to verify.').format(reviewed_version, report['version']))
        else:
            st.info({"pending": tr("初稿已保存，尚待獨立審稿。", 'Initial draft saved. Independent review is pending.'), "draft": tr("初稿已保存，尚待獨立審稿。", 'Initial draft saved. Independent review is pending.'),
                "reviewed": tr("已完成AI獨立審稿；尚未人工核實，全文可自由修改。", 'AI review complete. You can edit the text and verify the findings.'),
                "needs_review": tr("此稿有待核對項目，全文仍可自由修改和匯出。", 'Some items need verification. You can edit and export the draft.'),
                "review_failed": tr("獨立審稿未完成；初稿已保留，可自由修改和匯出。", 'Review did not finish. The initial draft remains available to edit or export.')}.get(status, tr('草稿待核對。', 'Draft awaiting verification.')))
        with st.expander(tr('獨立審稿結果與待核對項目', 'Independent review and open items'), expanded=status in {"needs_review", "review_failed"}):
            if metadata.get("review_summary"):
                st.text(metadata["review_summary"])
            if metadata.get("review_error"):
                st.text(metadata["review_error"])
            for issue in [*metadata.get("validation_warnings", []), *metadata.get("review_findings", [])][:40]:
                st.text(issue.get("message", "") if isinstance(issue, dict) else str(issue))
    if metadata.get("parent_report_id"):
        st.caption(tr('此稿是另存的審稿建議；原報告中的人工修改已保留。', 'This is a separate copy of the review suggestions. Manual edits to the original report are preserved.'))
    previous_summary = metadata.get("previous_research_summary")
    research_change = metadata.get("research_change")
    evidence_search = metadata.get("evidence_search")
    if isinstance(previous_summary, dict) and previous_summary:
        with st.expander(tr('與上次研究的判斷比較', 'Compare with the previous assessment'), expanded=True):
            st.caption(tr('延續：{0}｜v{1}｜{2}', 'Following up on {0} | v{1} | {2}').format(previous_summary.get('title', '先前研究'), previous_summary.get('version', tr('未知', 'Unknown')), previous_summary.get('as_of', tr('未知', 'Unknown'))))
            if isinstance(research_change, dict):
                labels = {"maintain": tr("維持", 'Maintained'), "strengthen": tr("加強", 'Strengthened'), "weaken": tr("削弱", 'Weakened'),
                          "reverse": tr("推翻", 'Reversed'), "insufficient": tr("資料不足，暫不改判", 'Insufficient evidence for a change')}
                change_status = research_change.get("status")
                st.write(tr('本次判斷：', 'Current assessment: ') + (labels.get(change_status, tr('尚未完成比較', 'Comparison pending'))
                                        if isinstance(change_status, str) else tr('尚未完成比較', 'Comparison pending')))
                for key, label in (("new_information", tr("新增資訊", 'New information')), ("reason", tr("改判依據", 'Reason for the assessment'))):
                    item = research_change.get(key)
                    if isinstance(item, dict):
                        st.text(label + "：" + str(item.get("text", "")))
                        identifiers = item.get("source_ids", [])
                        if isinstance(identifiers, list):
                            st.caption(tr('本次來源：', 'Current sources: ') + "、".join(str(value) for value in identifiers[:40]))
            else:
                st.info(tr('已帶入先前判斷；本次尚未產生有效比較，請核對正文及審稿紀錄。', 'The earlier assessment was included. A valid comparison is not yet available. Check the article and review history.'))
    if isinstance(evidence_search, dict) and evidence_search.get("enabled"):
        with st.expander(tr('主動補證結果與用量', 'Evidence search results and usage')):
            st.caption(tr('用量以服務商回傳數值為準；未回傳代表未知。搜尋摘要仍需對照原文。', 'Usage figures come from the provider. Missing figures are unknown. Check search summaries against the original text.'))
            rounds = evidence_search.get("rounds", [])
            for row in (rounds[:2] if isinstance(rounds, list) else []):
                if not isinstance(row, dict):
                    continue
                st.text(tr('第 {0} 輪：{1}', 'Round {0}: {1}').format(row.get('round', '?'), row.get('message') or row.get('status', tr('未知', 'Unknown'))))
                st.json({"source_ids": row.get("source_ids", []), "usage": row.get("usage", {})})
            search_warnings = evidence_search.get("warnings", [])
            for warning in (search_warnings[:10] if isinstance(search_warnings, list) else []):
                st.text(str(warning))
    if report.get("metadata", {}).get("citation_repaired"):
        st.caption(tr('生成時已經過一次AI引用修正；仍請核對正文與來源是否相符。', 'AI already revised citations once during generation. Check the report against its sources.'))
    for warning in report.get("metadata", {}).get("review_warnings", []):
        st.warning(warning)
    with st.expander(tr('歷史版本與還原', 'Version history and restore')):
        with ResearchStore() as store:
            revisions = store.list_revisions(selected)
        choices = {item["id"]: item for item in revisions}
        revision_id = st.selectbox(tr('歷史版本', 'Historical version'), list(choices), key=f"research_revision_{selected}",
                                   format_func=lambda key: f"v{choices[key]['version']}｜{choices[key]['created_at']}｜{choices[key]['note']}", persist_state="session")
        st.text(choices[revision_id]["body"])
        if st.button(tr('還原為新的保存版本', 'Restore as a new saved version'), key=f"research_restore_{selected}"):
            try:
                with ResearchStore() as store:
                    restored = store.restore_revision(selected, revision_id, expected_version=report["version"])
                st.session_state[base_key] = restored["version"]
                st.session_state[title_key] = restored["title"]
                st.session_state[body_key] = restored["body"]
                _remember_editor(selected, title_key, body_key, base_key)
                _flash("已新增還原版本；所有舊版本仍保留。")
                st.rerun()
            except ResearchStoreError as error:
                st.error(str(error))
    editor_args = (selected, title_key, body_key, base_key)
    title = st.text_input(tr('報告標題', 'Report title'), key=title_key, on_change=_remember_editor, args=editor_args, persist_state="session")
    body = st.text_area(tr('報告全文（Markdown，可完全修改）', 'Report text (editable Markdown)'), height=520, key=body_key,
                        on_change=_remember_editor, args=editor_args, persist_state="session")
    note = st.text_input(tr('本次修改說明（可留空）', 'Revision note (optional)'), key=f"research_edit_note_{selected}", persist_state="session")
    if st.button(tr('保存我的修改', 'Save my edits'), type="primary", key="research_save_edit"):
        try:
            with ResearchStore() as store:
                saved = store.save_revision(selected, title=title, body=body,
                                            expected_version=st.session_state[base_key], note=note)
            st.session_state[base_key] = saved["version"]
            _remember_editor(selected, title_key, body_key, base_key)
            _flash(f"已保存v{saved['version']}；原始AI草稿和歷史版本均保留。")
            st.rerun()
        except ResearchStoreError as error:
            st.error(str(error))
    with st.expander(tr('預覽已保存版本', 'Preview saved version'), expanded=True):
        from .chartbook_ui import render_report_body
        render_report_body(report["body"])
    with st.expander(tr('原始AI草稿與來源快照', 'Original AI draft and source snapshots')):
        st.text(report["original_body"])
        st.json(report["sources"])
    st.caption(tr('下載的是已保存版本。編輯器中的未保存文字不會自動替換匯出內容。JSON可在另一份news中匯入；data目錄請自行備份。', 'Downloads use the saved version. Save editor changes first to include them. JSON can be imported into another instance. Back up the data directory separately.'))
    base = f"research-{selected}-v{report['version']}"
    cols = st.columns(4)
    cols[0].download_button(tr('下載Markdown', 'Download Markdown'), export_markdown(report), file_name=base + ".md", mime="text/markdown", key="research_download_md")
    cols[1].download_button(tr('下載HTML', 'Download HTML'), export_html(report), file_name=base + ".html", mime="text/html", key="research_download_html")
    cols[2].download_button(tr('下載可匯入JSON', 'Download importable JSON'), json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"),
                            file_name=base + ".json", mime="application/json", key="research_download_json")
    if st.button(tr('準備PDF下載', 'Prepare PDF download'), key="research_prepare_pdf"):
        try:
            st.session_state["research_pdf"] = {"id": selected, "version": report["version"], "data": export_pdf(report)}
        except ResearchExportError as error:
            st.error(str(error))
    pdf = st.session_state.get("research_pdf", {})
    if pdf.get("id") == selected and pdf.get("version") == report["version"]:
        cols[3].download_button(tr('下載PDF', 'Download PDF'), pdf["data"], file_name=base + ".pdf", mime="application/pdf", key="research_download_pdf")


def render_research_tab(*, provider, model, api_key, investat_token, analysis_available):
    st.subheader(tr('研究報告', 'Research reports'))
    st.caption(tr('按主題篩選來源 → 檢查必要證據 → 補充資料 → 整理數據與比較 → 寫作及實質審稿', 'Filter sources by topic → check evidence → add supporting material → compare data → write and review'))
    message = st.session_state.pop("research_flash", None)
    if message:
        st.success(message)
    views = (("生成新報告", "Generate new report"), ("報告庫與編輯", "Report library and editor"))
    selected_view = st.session_state.get("research_report_view")
    for names in views:
        if selected_view in names and selected_view != tr(*names):
            st.session_state["research_report_view"] = tr(*names)
            break
    generate, library = st.tabs([tr(*names) for names in views],
                               key="research_report_view", on_change="rerun")
    with generate:
        _generate(provider=provider, model=model, api_key=api_key, investat_token=investat_token,
                  analysis_available=analysis_available)
    with library:
        try:
            _library()
        except Exception as error:
            st.error(_safe_message(error))
