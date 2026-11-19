"""News pages extracted from the original application without changing workflows."""
from __future__ import annotations
import streamlit as st
from .analyzer import analyze_news
from .analysis_errors import analysis_error_message
from .report import generate_daily_report, generate_daily_essay, load_report_events
from .feeds import load_sources
from .news_store import NewsStore
from .rss_pipeline import collect_sources, collect_sec, analyze_pending
from .sec_universe import FeedFetchError, SecConfigError, refresh_universe
from .investat_pipeline import collect_investat
from .research_ui import render_research_tab, _generation_progress
from .research_progress import run_generation
from .research_store import ResearchStore
from .workbench_ui import render_investat_filters, render_source_operations, render_article


def render_sources(*, provider_id, selected_model, effective_api_key,
                   analysis_available, effective_investat_token, sec_contact=""):
    def analyze_for_session(text):
        return analyze_news(text, model=selected_model, api_key=effective_api_key,
                            provider=provider_id)
    st.subheader("全球財經新聞")
    st.caption("抓取公開 RSS／Atom、金管局公告及勾選的 Investat，先存本機。內容可能僅有摘要或片段；抓取不使用 LLM 額度。")
    available = [source for source in load_sources() if source.enabled]
    labels = {source.id: source.name for source in available}
    public_defaults = list(labels)
    labels["investat"] = "Investat／機構研究"
    selected = st.multiselect("新聞來源", list(labels), default=public_defaults,
                              format_func=lambda identifier: labels[identifier], key="news_sources", persist_state="session")
    if "investat" in selected and not effective_investat_token:
        st.info("請在左側填入 Investat MCP token；其餘來源仍可抓取。")
    investat_limit = st.number_input("每次抓取 Investat 文章數", min_value=1, max_value=50,
                                     value=20, step=1, disabled="investat" not in selected, key="news_investat_limit", persist_state="session")
    investat_filters = render_investat_filters(effective_investat_token, "investat" in selected)
    if st.button("抓取最新新聞", disabled=not selected):
        with st.spinner("抓取新聞中…"), NewsStore() as inbox:
            outcome = collect_sources([s for s in available if s.id in selected], inbox)
            if "investat" in selected:
                investat_outcome = collect_investat(inbox, token=effective_investat_token,
                                                    limit=int(investat_limit), **investat_filters)
                for counter in ("added", "updated", "duplicates"):
                    outcome[counter] += investat_outcome[counter]
                outcome["sources"].extend(investat_outcome["sources"])
            if outcome["sources"] and all(item["status"] == "error" for item in outcome["sources"]):
                st.warning("未取得新聞；請查看下方來源錯誤。")
            else:
                st.success(f"新增 {outcome['added']} 則，更新 {outcome['updated']} 則，重複 {outcome['duplicates']} 則")
            for item in outcome["sources"]:
                if item["status"] in {"error", "partial"}:
                    st.warning(f"{item['name']}：{item.get('error') or '部分文章僅取得摘要或片段；可重新抓取。'}")
                elif item["id"] == "investat":
                    st.caption("Investat 抓取完成。" if item["status"] == "ok" else "Investat 暫無可取得的文章。")
    if st.button("AI 分析待處理新聞（最多 5 則）", disabled=not analysis_available):
        with st.spinner("分析中，將使用你設定的 LLM API…"), NewsStore() as inbox:
            outcome = analyze_pending(inbox, limit=5, analyzer=analyze_for_session)
            st.info(f"完成 {outcome['analyzed']} 則；失敗 {outcome['failed']} 則。只有標題的項目暫不分析。")
    st.caption("SEC 公告追蹤標普 500＋納斯達克 100，需在本頁填寫 SEC 聯絡資訊。申報通知不等於財報全文。")
    if st.button("更新 SEC 追蹤名單"):
        with st.spinner("更新成分股及 SEC 公司識別碼…"):
            try:
                universe = refresh_universe(user_agent=sec_contact or None)
                st.success(f"追蹤 {universe['counts']['symbols']} 個股票代碼／{universe['counts']['companies']} 家公司")
            except (SecConfigError, FeedFetchError) as exc:
                st.warning(str(exc))
    if st.button("抓取 SEC 最新公告"):
        with st.spinner("按公司及申報類型篩選 SEC 公告…"), NewsStore() as inbox:
            outcome = collect_sec(inbox, user_agent=sec_contact or None)
            st.info(f"新增 {outcome['added']} 則 SEC 申報通知")
            for item in outcome["sources"]:
                if item["status"] in {"error", "partial"}:
                    st.warning(item.get("error") or "；".join(item.get("warnings", [])))
    with NewsStore() as inbox:
        counts = inbox.stats()
        articles = inbox.search_articles(limit=10)["items"]
    render_source_operations(load_sources(), investat_token=effective_investat_token)
    st.caption(f"新聞庫 {counts['total']} 則，已分析 {counts['analyzed']} 則。以下預覽最新 10 則；完整搜尋與分頁請前往「研究閱讀」。")
    for item in articles:
        render_article(item)


def render_reports(*, provider_id, selected_model, effective_api_key,
                   analysis_available, effective_investat_token):
    with st.expander("每日綜述", key="daily_overview", on_change="rerun") as daily_panel:
        if daily_panel.open:
            st.subheader("今日市場論說")
            st.caption("按香港日期選材，合併重複事件，以新聞為論據形成論點、反證及可驗證的觀察。")
            if st.button("生成議論文日報", disabled=not analysis_available, key="daily_essay_generate"):
                bar = st.progress(0.0, text="準備今日市場論說")
                initial_daily = None

                def save_daily_initial(draft):
                    nonlocal initial_daily
                    day = draft["metadata"]["daily_selection"]["hong_kong_date"]
                    with ResearchStore() as store:
                        initial_daily = store.create_report(topic="今日金融市場的重要變化與影響",
                            title=draft["title"], body=draft["body"], sources=draft.get("sources", []),
                            provider=provider_id, model=selected_model, as_of=day, metadata=draft["metadata"])
                    st.session_state["daily_essay"] = draft
                    st.session_state["daily_essay_report_id"] = initial_daily["id"]
                    return initial_daily["id"]

                try:
                    draft = run_generation(lambda **kwargs: generate_daily_essay(api_key=effective_api_key,
                        provider=provider_id, model=selected_model, **kwargs),
                        lambda stage,size,elapsed: _generation_progress(bar,stage,size,elapsed),
                        on_artifact=save_daily_initial, timeout=720)
                    if initial_daily is not None:
                        with ResearchStore() as store:
                            store.save_review(initial_daily["id"], title=draft["title"], body=draft["body"],
                                expected_version=initial_daily["version"], metadata=draft["metadata"], note="議論文日報審稿")
                    st.session_state["daily_essay"] = draft
                    bar.progress(1.0, text="日報已生成並保存至報告庫")
                except Exception as exc:
                    bar.empty()
                    st.error(analysis_error_message(exc))
            daily_report_id = st.session_state.get("daily_essay_report_id")
            if daily_report_id:
                with ResearchStore() as store:
                    saved_daily = store.get_report(daily_report_id)
                if saved_daily is None:
                    st.session_state.pop("daily_essay", None)
                    st.session_state.pop("daily_essay_report_id", None)
                else:
                    # Always show the saved version after edits in the report editor.
                    st.session_state["daily_essay"] = saved_daily
            daily = st.session_state.get("daily_essay")
            if daily:
                st.markdown(daily["body"])
                st.download_button("下載議論文日報", daily["body"].encode("utf-8"),
                                   file_name="daily-essay.md", mime="text/markdown")
            st.caption("今日已分析事件摘要")
            with st.container():
                min_conf = st.slider("最低置信度", 0.5, 1.0, 0.7, 0.05, key="news_daily_min_confidence", persist_state="session")
                if st.button("生成日報"):
                    report = generate_daily_report(min_conf)
                    st.markdown(report)
            st.caption(f"目前庫中共 {len(load_report_events())} 則已分析記錄")

    render_research_tab(provider=provider_id, model=selected_model, api_key=effective_api_key,
                        investat_token=effective_investat_token, analysis_available=analysis_available)
