"""News pages extracted from the original application without changing workflows."""
from __future__ import annotations

from .ui_language import catalog_label, output_language, tr
import streamlit as st
from .analyzer import analyze_news
from .analysis_errors import analysis_error_message
from .report import DAILY_TOPIC, DAILY_TOPIC_EN, generate_daily_report, generate_daily_essay, load_report_events
from .feeds import load_sources
from .news_store import NewsStore
from .rss_pipeline import collect_sources, collect_sec, analyze_pending
from .sec_universe import FeedFetchError, SecConfigError, refresh_universe
from .investat_pipeline import collect_investat
from .research_ui import render_research_tab, _generation_progress
from .research_progress import run_generation
from .research_store import ResearchStore
from .workbench_ui import render_investat_filters, render_source_operations


def render_sources(*, provider_id, selected_model, effective_api_key,
                   analysis_available, effective_investat_token, sec_contact=""):
    language = output_language()
    def analyze_for_session(text):
        analysis = analyze_news(text, model=selected_model, api_key=effective_api_key,
                                provider=provider_id, output_language=language)
        return {**analysis.model_dump(), "output_language": language}
    st.subheader(tr('全球財經新聞', 'Global financial news'))
    st.caption(tr('抓取公開 RSS／Atom、金管局公告及勾選的 Investat，先存本機。內容可能僅有摘要或片段；抓取不使用 LLM 額度。', 'Collect public RSS and Atom feeds, HKMA announcements and selected Investat items into the local library. Some sources supply only excerpts. Collection uses no model credits.'))
    available = [source for source in load_sources() if source.enabled]
    labels = {source.id: catalog_label(source.name) for source in available}
    public_defaults = list(labels)
    labels["investat"] = tr('Investat／機構研究', 'Investat / institutional research')
    selected = st.multiselect(tr('新聞來源', 'News sources'), list(labels), default=public_defaults,
                              format_func=lambda identifier: labels[identifier], key="news_sources", persist_state="session")
    if "investat" in selected and not effective_investat_token:
        st.info(tr('請在左側填入 Investat MCP token；其餘來源仍可抓取。', 'Enter an Investat MCP token to use Investat. Other sources remain available.'))
    investat_limit = st.number_input(tr('每次抓取 Investat 文章數', 'Investat articles per fetch'), min_value=1, max_value=50,
                                     value=20, step=1, disabled="investat" not in selected, key="news_investat_limit", persist_state="session")
    investat_filters = render_investat_filters(effective_investat_token, "investat" in selected)
    if st.button(tr('抓取最新新聞', 'Fetch latest news'), disabled=not selected):
        with st.spinner(tr('抓取新聞中…', 'Fetching news…')), NewsStore() as inbox:
            outcome = collect_sources([s for s in available if s.id in selected], inbox)
            if "investat" in selected:
                investat_outcome = collect_investat(inbox, token=effective_investat_token,
                                                    limit=int(investat_limit), **investat_filters)
                for counter in ("added", "updated", "duplicates"):
                    outcome[counter] += investat_outcome[counter]
                outcome["sources"].extend(investat_outcome["sources"])
            if outcome["sources"] and all(item["status"] == "error" for item in outcome["sources"]):
                st.warning(tr('未取得新聞；請查看下方來源錯誤。', 'No news received. Check the source errors below.'))
            else:
                st.success(tr('新增 {0} 則，更新 {1} 則，重複 {2} 則', 'Added {0}, updated {1}, duplicates {2}').format(outcome['added'], outcome['updated'], outcome['duplicates']))
            for item in outcome["sources"]:
                if item["status"] in {"error", "partial"}:
                    st.warning(f"{item['name']}：{item.get('error') or '部分文章僅取得摘要或片段；可重新抓取。'}")
                elif item["id"] == "investat":
                    st.caption(tr('Investat 抓取完成。', 'Investat collection complete.') if item["status"] == "ok" else tr('Investat 暫無可取得的文章。', 'No Investat articles available.'))
    if st.button(tr('AI 分析待處理新聞（最多 5 則）', 'Analyze pending news with AI (up to 5 items)'), disabled=not analysis_available):
        with st.spinner(tr('分析中，將使用你設定的 LLM API…', 'Analyzing with your configured model API…')), NewsStore() as inbox:
            outcome = analyze_pending(
                inbox, limit=5, analyzer=analyze_for_session,
                config_version=f"v1:{provider_id}:{selected_model}:{language}",
            )
            st.info(tr('完成 {0} 則；失敗 {1} 則。只有標題的項目暫不分析。', 'Completed {0}, failed {1}. Headline-only items were skipped.').format(outcome['analyzed'], outcome['failed']))
    st.caption(tr('SEC 公告追蹤標普 500＋納斯達克 100，需在本頁填寫 SEC 聯絡資訊。申報通知不等於財報全文。', 'SEC alerts cover the S&P 500 and Nasdaq-100. Enter your SEC contact details here to fetch filing notices.'))
    if st.button(tr('更新 SEC 追蹤名單', 'Update SEC watchlist')):
        with st.spinner(tr('更新成分股及 SEC 公司識別碼…', 'Updating index members and SEC company identifiers…')):
            try:
                universe = refresh_universe(user_agent=sec_contact or None)
                st.success(tr('追蹤 {0} 個股票代碼／{1} 家公司', 'Tracking {0} symbols across {1} companies').format(universe['counts']['symbols'], universe['counts']['companies']))
            except (SecConfigError, FeedFetchError) as exc:
                st.warning(str(exc))
    if st.button(tr('抓取 SEC 最新公告', 'Fetch latest SEC filings')):
        with st.spinner(tr('按公司及申報類型篩選 SEC 公告…', 'Filtering SEC filings by company and form…')), NewsStore() as inbox:
            outcome = collect_sec(inbox, user_agent=sec_contact or None)
            st.info(tr('新增 {0} 則 SEC 申報通知', 'Added {0} SEC filing notices').format(outcome['added']))
            for item in outcome["sources"]:
                if item["status"] in {"error", "partial"}:
                    st.warning(item.get("error") or "；".join(item.get("warnings", [])))
    with NewsStore() as inbox:
        counts = inbox.stats()
    render_source_operations(load_sources(), investat_token=effective_investat_token)
    st.caption(tr('新聞庫 {0} 則，已分析 {1} 則。', 'The library has {0} articles, including {1} analyzed.').format(counts['total'], counts['analyzed']))
    st.button(tr("查看最新新聞與公告", "Read the latest news and announcements"), key="sources_open_latest",
              on_click=st.session_state.update, args=({"main_navigation": "實時新聞"},))


def render_reports(*, provider_id, selected_model, effective_api_key,
                   analysis_available, effective_investat_token):
    with st.expander(tr('每日綜述', 'Daily overview'), key="daily_overview", on_change="rerun") as daily_panel:
        if daily_panel.open:
            st.subheader(tr('今日市場論說', "Today's market commentary"))
            st.caption(tr('按香港日期選材，合併重複事件，以新聞為論據形成論點、反證及可驗證的觀察。', 'Select articles by Hong Kong date, group duplicate events and build an argument with counterevidence and testable observations.'))
            if st.button(tr('生成議論文日報', 'Generate daily market commentary'), disabled=not analysis_available, key="daily_essay_generate"):
                bar = st.progress(0.0, text=tr('準備今日市場論說', "Preparing today's market commentary"))
                initial_daily = None
                language = output_language()
                topic = tr(DAILY_TOPIC, DAILY_TOPIC_EN)

                def save_daily_initial(draft):
                    nonlocal initial_daily
                    day = draft["metadata"]["daily_selection"]["hong_kong_date"]
                    with ResearchStore() as store:
                        initial_daily = store.create_report(topic=topic,
                            title=draft["title"], body=draft["body"], sources=draft.get("sources", []),
                            provider=provider_id, model=selected_model, as_of=day, metadata=draft["metadata"])
                    st.session_state["daily_essay"] = draft
                    st.session_state["daily_essay_report_id"] = initial_daily["id"]
                    return initial_daily["id"]

                try:
                    draft = run_generation(lambda **kwargs: generate_daily_essay(api_key=effective_api_key,
                        provider=provider_id, model=selected_model, output_language=language, **kwargs),
                        lambda stage,size,elapsed: _generation_progress(bar,stage,size,elapsed),
                        on_artifact=save_daily_initial, timeout=720)
                    if initial_daily is not None:
                        with ResearchStore() as store:
                            store.save_review(initial_daily["id"], title=draft["title"], body=draft["body"],
                                expected_version=initial_daily["version"], metadata=draft["metadata"], note=tr("議論文日報審稿", "Reviewed daily commentary"))
                    st.session_state["daily_essay"] = draft
                    bar.progress(1.0, text=tr('日報已生成並保存至報告庫', 'Daily report generated and saved to the library'))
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
                st.download_button(tr('下載議論文日報', 'Download daily commentary'), daily["body"].encode("utf-8"),
                                   file_name="daily-essay.md", mime="text/markdown")
            st.caption(tr('今日已分析事件摘要', "Today's analyzed events"))
            with st.container():
                min_conf = st.slider(tr('最低置信度', 'Minimum confidence'), 0.5, 1.0, 0.7, 0.05, key="news_daily_min_confidence", persist_state="session")
                if st.button(tr('生成日報', 'Generate daily report')):
                    report = generate_daily_report(min_conf, output_language=output_language())
                    st.markdown(report)
            st.caption(tr('目前庫中共 {0} 則已分析記錄', '{0} analyzed records in the library').format(len(load_report_events())))

    render_research_tab(provider=provider_id, model=selected_model, api_key=effective_api_key,
                        investat_token=effective_investat_token, analysis_available=analysis_available)
