"""Sector research workspace. Rendering never starts paid analysis."""
from __future__ import annotations

from early_winter.workbench.i18n import output_language, tr

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import traceback
from urllib.parse import urlsplit
import uuid

import streamlit as st

from ..sector_service import ROOT


def _record_run_failure(run_dir, error, *, stage, budget=None):
    """Keep diagnostic locations without persisting exception text or secrets."""
    from .research_api import write_json

    known = {
        "required_investment_context_exceeds_budget":
            "本輪必要研究資料超過單次模型的資料容量上限；請縮小研究範圍或檢查資料整理。這是資料容量限制，並非美元費用上限。",
    }
    code = str(error) if str(error) in known else "unexpected_error"
    receipt = {"status": "failed", "stage": stage, "error_type": type(error).__name__,
        "error_code": code, "recorded_at": datetime.now(timezone.utc).isoformat(),
        "frames": [{"file": Path(frame.filename).name, "function": frame.name, "line": frame.lineno}
            for frame in traceback.extract_tb(error.__traceback__)]}
    try:
        receipt["budget"] = budget.summary() if budget is not None else None
    except Exception:
        receipt["budget"] = None
    try:
        write_json(run_dir / "error.json", receipt)
        saved = True
    except Exception:
        saved = False
    message = known.get(code, "研究未完成。錯誤類型：" + type(error).__name__)
    if receipt["budget"] is not None and receipt["budget"]["requests"] == 0:
        message += " 本輪尚未送出研究模型請求。"
    message += " 本輪不會自動重送。"
    message += " 診斷紀錄：" + run_dir.name if saved else " 診斷紀錄未能寫入。"
    return message


_ANSWER_FIELDS = ("summary", "scope", "horizon", "no_opportunity_reason")
_RECOMMENDATION_FIELDS = ("rank", "direction", "instrument", "action", "reason", "comparison",
    "key_evidence", "counterargument", "invalidation", "entry_condition", "review_at")
_SOURCE_FIELDS = ("id", "title", "url", "available_at", "published_at", "publication_status")
_ACTIONS = {"enter_probe": "分階段開始參與", "enter": "現在適合參與", "add": "增加配置",
    "hold": "維持", "trim": "減少配置", "exit": "退出", "avoid": "目前避開", "wait": "等待指定條件"}
_LEGACY_PUBLIC_FIELDS = ("case_id", "version", "title", "sector", "direction", "status", "as_of",
    "hypothesis", "mechanism", "invalidation", "rank", "proxy", "investment_view", "action",
    "action_reason", "comparison", "vehicle_reason", "support", "counterarguments", "pricing",
    "conditions", "review_at", "scope_notice")


def _public_legacy_case(case):
    return {key: case[key] for key in _LEGACY_PUBLIC_FIELDS if key in case}


def _public_agent_result(result):
    """The view has an explicit public contract, never a tool/method trace."""
    answer = result.get("answer") or {}
    public = {"status": result.get("status", "incomplete"),
        "answer": {key: answer.get(key, "") for key in _ANSWER_FIELDS},
        "sources": [{key: source[key] for key in _SOURCE_FIELDS if key in source}
            for source in result.get("sources", []) if isinstance(source, dict)]}
    public["answer"]["recommendations"] = [
        {key: item[key] for key in _RECOMMENDATION_FIELDS if key in item}
        for item in answer.get("recommendations", []) if isinstance(item, dict)]
    # An unfinished investigation must not look like a completed recommendation.
    if public["status"] != "completed":
        public["answer"] = {}
        public["sources"] = []
        if isinstance(result.get("reason"), str):
            public["reason"] = result["reason"]
    return public


def _render_agent_result(result):
    if result.get("question"):
        st.caption(tr('研究問題：', 'Research question: ') + result["question"])
    if result.get("completed_at"):
        st.caption(tr('研究時間：', 'Research time: ') + result["completed_at"])
    if result.get("status") != "completed":
        st.warning(tr('本輪研究未完成，尚未形成可交付的投資判斷。', 'Research is incomplete. An investment assessment is not yet available.') + str(result.get("reason", "")))
        return
    answer = result.get("answer") or {}
    st.markdown(answer.get("summary", ""))
    scope = " · ".join(str(answer[key]) for key in ("scope", "horizon") if answer.get(key))
    if scope:
        st.caption(scope)
    recommendations = answer.get("recommendations", [])
    if not recommendations and answer.get("no_opportunity_reason"):
        st.write(answer["no_opportunity_reason"])
    cited = set()
    for item in recommendations:
        with st.container(border=True):
            rank = item.get("rank", "—")
            title = " · ".join(str(item.get(key)) for key in ("direction", "instrument") if item.get(key))
            st.markdown(f"**{rank}. {title}**")
            st.markdown(tr('**目前判斷：', '**Current assessment: ') + _ACTIONS.get(item.get("action"), str(item.get("action", ""))) + "**")
            for key, label in (("reason", "主要依據"), ("comparison", "優先考慮的理由"),
                ("counterargument", tr('主要風險', 'Main risk')), ("invalidation", tr('改判條件', 'Revision criteria')), ("entry_condition", tr('參與條件', 'Entry conditions'))):
                if item.get(key):
                    st.write(label + "：" + str(item[key]))
            review_date = item.get("review_at") or tr("待確認", "To be confirmed")
            st.caption(tr('下次覆核：', 'Next review: ') + str(review_date))
            cited.update(value for value in item.get("key_evidence", []) if isinstance(value, str))
            if item.get("action") in _ACTIONS and item.get("instrument"):
                from .position_ui import render_position_sizing
                identity = json.dumps([result.get("completed_at"), result.get("question"), item],
                                      sort_keys=True, ensure_ascii=False)
                render_position_sizing(key="a1_" + sha256(identity.encode()).hexdigest()[:20], recommendation=item)
    sources = [source for source in result.get("sources", []) if not cited or source.get("id") in cited]
    if sources:
        with st.expander(tr('參考資料', 'References')):
            for source in sources:
                title = str(source.get("title") or "參考來源")
                url = source.get("url")
                if isinstance(url, str) and urlsplit(url).scheme in {"https", "http"}:
                    st.link_button(title, url)
                else:
                    st.write(title)
                if source.get("published_at") or source.get("available_at"):
                    st.caption(" · ".join(label + str(source[key]) for key, label in
                        (("published_at", tr('發布：', 'Published: ')), ("available_at", tr('取得：', 'Retrieved: '))) if source.get(key)))


def _saved_agent_results(directory, knowledge):
    """Read only the compact public snapshots; never load model transcripts."""
    if not directory.is_dir():
        return []
    from ..investment_agent import load_public_result
    paths = sorted(directory.glob("*/result.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    results = []
    for path in paths[:30]:
        try:
            if path.stat().st_size > 200_000:
                continue
            raw = load_public_result(path, knowledge_db=knowledge)
            if not raw:
                continue
            public = _public_agent_result(raw)
            public.update({key: raw[key] for key in ("question", "completed_at") if isinstance(raw.get(key), str)})
            results.append((path.parent.name, public))
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return results


def _render_agent_launch(provider_id, model, api_key, ready, *, database, knowledge):
    from ..yahoo_mcp import get_yahoo_mcp_status
    from .research_api import Budget, RATES

    st.write(tr('提出你想研究的投資問題，Earlywinter 會自行查證資料、比較候選，給出有排序及改判條件的投資判斷。', 'Enter an investment question. Earlywinter will check the evidence, compare candidates and rank its conclusions with conditions for revision.'))
    yahoo_ready = get_yahoo_mcp_status().get("available", False)
    supported = provider_id == "openai" and model in RATES
    enabled = bool(ready and supported and knowledge.is_file() and yahoo_ready)
    if supported:
        st.caption(tr(f"本輪投資研究模型為 {model}。", f"This investment research run will use {model}."))
    if not enabled:
        st.info(tr('需要已配置的研究模型、記憶知識庫及 Yahoo 財經連線，才能開始研究。', 'Configure a research model, knowledge base and Yahoo Finance connection to start.'))
    with st.form("sector_agent_form"):
        st.session_state.setdefault("sector_agent_question", tr('你覺得最近有甚麼好的投資方向？', 'Which investment opportunities look promising now?'))
        question = st.text_area(tr('你想研究甚麼？', 'What would you like to research?'),
            placeholder=tr('可以指定市場、期限或關心的方向；標的由 Earlywinter 按研究需要選擇。', 'Specify a market, timeframe or area of interest. Earlywinter selects instruments that fit the question.'),
            max_chars=2000, key="sector_agent_question")
        cap = st.number_input(tr('本輪模型費用上限（美元）', 'Model spending limit for this run (USD)'), min_value=0.1, max_value=15.0,
            value=3.0, step=0.1, key="sector_budget")
        submitted = st.form_submit_button(tr('開始研究', 'Start research'), type="primary", disabled=not enabled, key="sector_run")
    if submitted and enabled:
        if not isinstance(question, str) or not 1 <= len(question.strip()) <= 2000:
            st.error(tr('請輸入 1 至 2,000 字的研究問題。', 'Enter a research question of 1–2,000 characters.'))
            return
        if not isinstance(cap, (int, float)) or not 0.1 <= cap <= 15.0:
            st.error(tr('本輪費用上限須介於 0.1 至 15 美元。', 'The spending limit must be between US$0.10 and US$15.'))
            return
        st.session_state.pop("sector_agent_last_run", None)
        run_dir = database.parent / "investment_agent_runs" / uuid.uuid4().hex
        budget = None
        try:
            from ..investment_agent import run_investment_research
            from ..investment_agent_model import ResponsesInvestmentAgentModel
            with st.status(tr('正在研究投資方向', 'Researching investment opportunities'), expanded=False) as status:
                budget = Budget(run_dir / "budget.json", max_usd=float(cap), max_requests=40, timeout_seconds=1800)
                channel = ResponsesInvestmentAgentModel(api_key, budget, run_dir / "requests", model=model)
                result = run_investment_research(question.strip(), model=channel, knowledge_db=knowledge,
                    records_dir=run_dir, max_steps=40, max_tool_calls=60, timeout_seconds=1800,
                    output_language=output_language())
                public = _public_agent_result(result)
                public.update(question=question.strip(), completed_at=datetime.now(timezone.utc).isoformat())
                st.session_state["sector_agent_last_run"] = {**public, "budget": budget.summary(), "result_path": str(run_dir / "result.json")}
                if public["status"] == "completed":
                    status.update(label=tr('研究完成', 'Research complete'), state="complete")
                else:
                    status.update(label=tr('本輪研究未完成', 'Research incomplete'), state="error")
        except Exception as exc:
            st.error(_record_run_failure(run_dir, exc, stage="research", budget=budget))
    last = st.session_state.get("sector_agent_last_run")
    if last:
        if not submitted and last.get("status") == "completed" and last.get("result_path"):
            from ..investment_agent import load_public_result
            if not load_public_result(Path(last["result_path"]), knowledge_db=knowledge):
                st.session_state.pop("sector_agent_last_run", None)
                st.info(tr('這份研究所依據的記憶已變更或結果無法讀取，請重新發起研究。', 'The underlying knowledge has changed or the results are unavailable. Start a new research run.'))
                return
        _render_agent_result(last)
        if last.get("budget"):
            st.caption(tr('本輪模型費用保守估算 US${0}', 'Estimated upper bound on model cost: US${0}').format(f"{last['budget']['estimated_upper_usd']:.4f}"))


def render_sector_opportunities(provider_id, model, api_key, ready):
    from ..sector_opportunities import OpportunityStore

    st.subheader(tr('發現機會', 'Discover opportunities'))
    st.caption(tr('研究投資方向、比較機會，給出明確判斷並保留改判條件。', 'Compare investment opportunities and record a conclusion and the conditions that would change it.'))
    database = Path(os.environ.get("EARLY_WINTER_SECTOR_DB", str(ROOT / "memory_training/private/sector_opportunities.sqlite3")))
    knowledge = Path(os.environ.get("EARLY_WINTER_KNOWLEDGE_DB", str(ROOT / "memory_training/private/knowledge.db")))
    st.session_state.setdefault("sector_view", "啟動研究")
    view = st.segmented_control(tr('查看', 'View'), ["啟動研究", "機會與追蹤", "倉位試算"], format_func=lambda value: tr(value, {'啟動研究': 'Start research', '機會與追蹤': 'Opportunities and tracking', '倉位試算': 'Position sizing'}.get(value, value)), key="sector_view")
    if view == "倉位試算":
        from .position_ui import render_position_sizing
        render_position_sizing(key="sector_manual")
        return
    if view == "啟動研究":
        from .weekly_bridge import render_weekly_opportunities
        render_weekly_opportunities()
        _render_agent_launch(provider_id, model, api_key, ready, database=database, knowledge=knowledge)
        return
    saved = _saved_agent_results(database.parent / "investment_agent_runs", knowledge)
    if saved:
        lookup = dict(saved)
        selected = st.selectbox(tr('已保存的投資研究', 'Saved investment research'), list(lookup),
            format_func=lambda value: lookup[value].get("question", tr('投資研究', 'Investment research')) + " · " + lookup[value].get("completed_at", "")[:16],
            key="sector_agent_history")
        _render_agent_result(lookup[selected])
    if not database.is_file():
        if not saved:
            st.info(tr('尚未有研究紀錄。到「啟動研究」提出你的投資問題。', 'No research yet. Open Start research and enter an investment question.'))
        return
    with OpportunityStore(database) as store:
        cases = store.latest()
        all_reviews = []
        if not cases:
            st.info(tr('尚未形成研究候選；覆核紀錄會保留資料缺口。', 'No candidates yet. Reviews will record any gaps in the data.'))
        for case in cases:
            with st.container(border=True):
                st.markdown("**" + case.get("title", case["sector"]) + "**")
                st.caption(f"{case['sector']} · {case.get('direction', 'observe')} · {case.get('status', '')} · {case.get('as_of', '')[:10]}")
                st.write(case.get("hypothesis", ""))
                if case.get("research_profile") == "investment_v2":
                    actions = {"enter_probe":tr('分階段開始配置', 'Stage entry'), "enter":tr('開始配置', 'Initiate position'), "add":tr('增加配置', 'Increase allocation'),
                        "hold":tr('維持', 'Hold'), "trim":tr('減少配置', 'Reduce allocation'), "exit":tr('退出', 'Exit'), "avoid":tr('迴避', 'Avoid'), "wait":tr('等待指定條件', 'Wait for conditions')}
                    views = {"bullish":tr('偏多', 'Bullish'), "bearish":tr('偏空', 'Bearish'), "neutral":tr('中性', 'Neutral'), "unknown":tr('方向未明', 'Unclear')}
                    rank_label = tr('本輪局部排序', 'Rank within this subset') if case.get("evaluation_scope") else tr('本輪比較排序', 'Comparative rank')
                    st.write(f"{rank_label} {case.get('rank','—')} · {case.get('proxy','')} · {views.get(case.get('investment_view'), tr('未記錄', 'Unrecorded'))}")
                    st.write(tr('目前建議：', 'Current recommendation: ') + actions.get(case.get("action"), case.get("action", "")))
                    st.write(tr('建議理由：', 'Rationale: ') + case.get("action_reason", ""))
                    if case.get("scope_notice"):
                        st.caption(case["scope_notice"])
                    st.write(tr('候選取捨：', 'Candidate comparison: ') + case.get("comparison", ""))
                    st.write(tr('工具匹配：', 'Instrument fit: ') + case.get("vehicle_reason", ""))
                    if case.get("actionability_reasons"):
                        labels = {"entry_conditions_not_met":tr('入場條件尚未滿足', 'Entry conditions not met'), "current_instrument_price_missing":tr('缺少有效工具價格', 'Instrument price unavailable'),
                            "vehicle_mapping_incomplete":tr('投資工具匹配待完成', 'Instrument mapping incomplete'), "theme_exposure_not_matched":tr('工具曝險未匹配主題', 'Instrument exposure mismatches the theme'),
                            "exposure_evidence_incomplete":tr('受益範圍仍待補證', 'Beneficiary exposure needs further evidence'), "invalidation_triggered":tr('論點失效條件已觸發', 'Thesis invalidation triggered')}
                        st.caption(tr('影響行動的條件：', 'Conditions affecting the decision: ') + "；".join(labels.get(r,r) for r in case["actionability_reasons"]))
                    from ..sector_conditions import condition_history
                    with st.expander(tr('條件與觸發紀錄', 'Conditions and trigger history')):
                        checks = condition_history(store,case["case_id"])
                        current_checks = [r for r in checks if r["version"] == case["version"]]
                        results = current_checks[-1]["condition_results"] if current_checks else case.get("condition_results", [])
                        condition_map = {c["id"]:c for c in case.get("conditions", [])}
                        statuses = {"met":tr('已滿足', 'Met'), "unmet":tr('未滿足', 'Unmet'), "unknown":tr('資料不足', 'Insufficient data'), "expired":tr('已到期', 'Expired')}
                        if results:
                            st.table([{tr('條件', 'Condition'):condition_map.get(r["condition_id"],{}).get("description",r["condition_id"]),
                                tr('狀態', 'Status'):statuses.get(r["status"],r["status"]),
                                tr('最近數值', 'Latest value'):str((r.get("observation") or {}).get("value","—"))} for r in results],
                                alt=tr('目前推薦的入場、催化及失效條件', 'Entry conditions, catalysts and invalidation criteria for the current recommendation'))
                        st.json({"conditions":case.get("conditions",[]), "checks":checks})
                if case.get("fundamental_direction"):
                    directions = {"improving": tr('改善', 'Improving'), "deteriorating": tr('轉弱', 'Deteriorating'), "mixed": tr('正反因素並存', 'Mixed'), "unclear": tr('尚未明確', 'Unclear')}
                    confidence = case.get("confidence", {})
                    levels = {"low": tr('低', 'Low'), "moderate": tr('中等', 'Moderate'), "high": tr('高', 'High')}
                    st.write(tr('基本面方向：', 'Fundamental outlook: ') + directions.get(case["fundamental_direction"], case["fundamental_direction"]))
                    st.write(tr('主要情境：', 'Base case: ') + case.get("main_scenario", {}).get("explanation", ""))
                    st.write(tr('替代情境：', 'Alternative case: ') + case.get("alternative_scenario", {}).get("explanation", ""))
                    st.write(tr('信心：', 'Confidence: ') + levels.get(confidence.get("level"), tr('未記錄', 'Unrecorded')) + "；" + confidence.get("reason", ""))
                    st.write(tr('操作條件：', 'Action conditions: ') + case.get("action_condition", ""))
                    st.caption(tr('下次覆核時間：', 'Next review: ') + case.get("review_at", ""))
                st.write(tr('傳導機制：', 'Transmission mechanism: ') + case.get("mechanism", ""))
                st.write(tr('撤銷條件：', 'Invalidation criteria: ') + case.get("invalidation", ""))
                with st.expander(tr('證據與建議修訂', 'Evidence and recommendation history')):
                    st.json({key: case.get(key) for key in ("support", "counterarguments", "pricing")})
                    identifier = case.get("case_id") or case.get("id")
                    if identifier:
                        reviews = store.reviews(identifier)
                        all_reviews.extend(reviews)
                        st.json({"versions": [_public_legacy_case(row) for row in store.history(identifier)],
                            "reviews": [{key: row[key] for key in ("case_id", "version", "review_kind", "lesson", "outcome", "sources")
                                if key in row} for row in reviews]})
        cycles = store.cycles()
        postmortems = [p for cycle in cycles for p in cycle.get("postmortems", [])]
        if postmortems:
            with st.expander(tr('到期覆核', 'Due for review')):
                for review in postmortems[-6:]:
                    st.write(review["assessment"])
        public_reviews = [{key: row[key] for key in ("case_id", "version", "review_kind", "lesson", "outcome", "sources")
            if key in row} for row in all_reviews]
        st.download_button(tr('下載建議與覆核紀錄', 'Download recommendations and reviews'), json.dumps({"cases": [_public_legacy_case(row) for row in cases],
            "reviews": public_reviews}, ensure_ascii=False, indent=2),
                           file_name="Earlywinter_sector_research.json", mime="application/json")
