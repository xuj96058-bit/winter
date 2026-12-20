"""Strategy department results and management of local research libraries."""
import sqlite3
from urllib.parse import quote

import streamlit as st

from . import chat_ui, department_ui, factor_idea_drafts, strategy_library, vibe_factors, vibe_reports
from .chat_ui import tr
from .factor_guide import guides

INTRADAY_RESEARCH = True


def _notice(message):
    st.session_state["strategy_library_notice"] = message
    st.rerun()


def _membership(kind, identifier, removed):
    label = tr("重新加入", "Restore to library") if removed else tr("從庫中移除", "Remove from library")
    if st.button(label, key=f"dept-{kind}-membership-{identifier}",
                 type="secondary" if removed else "tertiary",
                 help=tr("可以在「已移除」重新加入，歷次研究和帳本都會保留。",
                         "You can restore this item under Removed. Prior research and ledgers are preserved."),
                 icon=":material/restore:" if removed else ":material/remove_circle_outline:"):
        strategy_library.set_available(kind, identifier, removed)
        _notice(tr("已重新加入。", "Restored to the library.") if removed else tr("已從庫中移除。", "Removed from the library."))


def _filter(kind):
    key = "strategydept-scope-" + kind
    st.session_state.setdefault(key, "active")
    return st.segmented_control(tr("清單範圍", "Show items"), ["active", "removed"],
                                required=True, key=key, label_visibility="collapsed",
                                format_func=lambda x: tr("使用中", "In library") if x == "active" else tr("已移除", "Removed"))


def _factors():
    from collections import Counter
    from .vibe_tools_ui import SERIES, THEMES, _label, _matches

    with st.container(horizontal=True, vertical_alignment="center"):
        scope = _filter("factor")
        search = tr("搜尋代碼、名稱或概念", "Search by ID, name or concept")
        query = st.text_input(search, type="search", placeholder=search, label_visibility="collapsed",
                              key="dept-factor-search").strip()
    removed = strategy_library.removed("factor")
    entries = [entry for entry in vibe_factors.catalog()
               if (entry["id"] in removed) == (scope == "removed")]
    if not entries:
        st.info(tr("此清單暫時沒有因子。", "There are no factors in this list."))
        return

    theme_counts = Counter(theme for entry in entries for theme in entry["theme"])
    themes = {key: tr(THEMES.get(key, key), key.replace("_", " ").title())
              for key, _ in theme_counts.most_common()}
    theme_options = {"all": tr("全部", "All") + f" ({len(entries)})",
                     **{key: f"{label} ({theme_counts[key]})" for key, label in themes.items()}}
    theme = st.pills(tr("因子用途", "Factor theme"), list(theme_options), format_func=theme_options.get,
                     key="dept-factor-theme", wrap=True)
    series_counts = Counter(entry["zoo"] for entry in entries if theme in (None, "all") or theme in entry["theme"])
    series = {"all": tr("全部系列", "All series")}
    for key, count in sorted(series_counts.items()):
        series[key] = f"{tr(*SERIES.get(key, (key, key)))} ({count})"
    with st.container(horizontal=True, vertical_alignment="bottom"):
        group = st.selectbox(tr("因子系列", "Factor series"), list(series), format_func=series.get,
                             key="dept-factor-series")
        if scope == "active" and theme is None and group == "all" and not query:
            st.caption(tr("選擇用途、系列或輸入關鍵字以查看因子。", "Choose a theme or series, or search for a factor."))
            return
        matches = {entry["id"]: entry for entry in entries
                   if (theme in (None, "all") or theme in entry["theme"])
                   and (group == "all" or entry["zoo"] == group) and _matches(entry, query)}
        if not matches:
            st.info(tr("沒有符合條件的因子。", "No matching factors."))
            return
        selected = st.selectbox(tr(f"因子（{len(matches)}）", f"Factors ({len(matches)})"), list(matches),
                                format_func=lambda key:_label(matches[key]), key="dept-factor-id")
    meta = matches[selected]
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown("**" + _label(meta) + "**", width="stretch")
            _membership("factor", selected, selected in removed)
        st.caption(" · ".join([tr(*SERIES.get(meta["zoo"], (meta["zoo"], meta["zoo"]))),
                               *(themes[key] for key in meta["theme"])]))
        st.caption(tr("最低預熱交易日數", "Minimum warm-up sessions") + f" · {meta['min_warmup_bars']}　"
                   + tr("所需欄位", "Required inputs") + " · " + ", ".join(sorted(vibe_factors.required_fields(meta))))
        if guide := guides().get(selected):
            st.write(guide.measure)
            st.caption(guide.reading)
        if missing := vibe_factors.missing_inputs(meta):
            st.warning(tr("標準行情缺少", "Standard panel lacks") + " · " + ", ".join(missing))
        if meta.get("formula_latex"):
            with st.expander(tr("因子公式", "Factor formula")):
                st.code(meta["formula_latex"], language=None, wrap_lines=True)


def _strategy_items():
    versions = chat_ui._api(department_ui.API)["versions"]
    items = {r["id"]:(tr("回測版本", "Backtested version"), department_ui._version_label(r), r) for r in versions}
    for r in vibe_reports.history():
        label = f"{r['factor_id']} · {r['scenario']} · {r['start']} – {r['end']}"
        items[r["id"]] = (tr("因子策略", "Factor strategy"), label, r)
    for r in factor_idea_drafts.history():
        items[r["id"]] = (tr("因子草稿", "Factor draft"), r["idea"], r)
    by_draft = {}
    for version in versions:
        if draft_id := version.get("draft_job_id"):
            by_draft.setdefault(draft_id, []).append(version["id"])
    results = chat_ui._api("/api/v1/research/assistant-results?department=strategy")
    for result in reversed(results):
        draft_id = result.get("library_draft_id")
        if not draft_id:
            continue
        origin = dict(source_job_id=result["id"], conversation_id=result["conversation_id"],
                      source_question=result["question"], topic=result["topic"])
        if draft_id in by_draft or draft_id.startswith("FD-"):
            for key in by_draft.get(draft_id, [draft_id]):
                if key in items:
                    kind, label, row = items[key]
                    if not row.get("source_job_id"):
                        items[key] = (kind, label, {**row, **origin})
        elif draft_id == result["id"]:
            revision = result.get("draft_revision")
            kind = tr("助手草稿", "Assistant draft") + (f" v{revision}" if revision else "")
            row = dict(result, **origin, assistant_draft=True)
            items[draft_id] = (kind, result["question"], row)
    return dict(sorted(items.items(), key=lambda item: item[1][2].get("created_at") or "", reverse=True))


def _visible_draft(identifier):
    try:
        job = chat_ui._api("/api/v1/jobs/" + quote(identifier, safe=""))
    except ValueError as exc:
        return dict(type="source_unavailable", summary=str(exc))
    return ((job or {}).get("result") or {}).get("strategy_draft") or {}


def resolve_strategy_record(identifier, record):
    if original := record.get("draft_job_id"):
        # A saved result points back to its source rules. Reapply the same source
        # projection as chat before offering those rules for a fresh backtest.
        draft = _visible_draft(original)
        if draft.get("type") != "strategy_draft" or draft.get("draft_job_id") != original:
            message = draft.get("summary") or tr("這個版本的原始草稿目前無法讀取。", "The source draft for this version is unavailable.")
            return {**{k:v for k,v in record.items() if k in ("id","conversation_id","source_job_id","topic")},
                    "backtest_unavailable":message}
    if not record.get("assistant_draft"):
        return record
    draft = _visible_draft(identifier)
    resolved = dict(record, assistant_artifact=draft)
    if (draft.get("type") != "strategy_draft" or draft.get("draft_job_id") != identifier
            or draft.get("status") != "ready" or not isinstance(draft.get("spec"), dict)):
        return resolved
    from . import portfolio_draft, strategy_rules
    spec = draft["spec"]
    try:
        if spec.get("kind") == portfolio_draft.METHOD:
            validated = portfolio_draft.validate_spec(spec)
            resolved.update(method=portfolio_draft.METHOD, symbol="US sector ETFs", target_pct=100, rule_spec=validated)
        elif {"symbol", "entry", "exit"} <= spec.keys():
            validated = strategy_rules.validate_spec(spec)
            resolved.update(method="custom_rules_v1", symbol=validated["symbol"], target_pct=validated["target_pct"], rule_spec=validated)
    except ValueError as exc:
        resolved["backtest_unavailable"] = str(exc)
    return resolved


def open_library_item(identifier):
    from early_winter.workbench.navigation import navigate_main
    navigate_main("策略開發部")
    st.session_state.update({"department-strategy-section":"strategies", "dept-requested-strategy":identifier})


def _new_strategy_chat():
    from early_winter.workbench.navigation import HOME, navigate_main
    navigate_main(HOME)
    st.query_params.pop("conversation", None)
    for key in ("winter_followup_result", "winter_followup_archive", "winter_pending"):
        st.session_state.pop(key, None)


def _open_draft(identifier, idea):
    from .strategy_idea_ui import stage_idea
    stage_idea(idea, identifier)


def _strategies():
    from .department_backtest_runner import supports
    from .department_backtest_ui import stage_run
    from .results_ui import _continue
    library = _strategy_items()
    removed = strategy_library.removed("strategy")
    if requested := st.session_state.pop("dept-requested-strategy", None):
        target = requested if requested in library else next(
            (key for key, (_, _, row) in library.items() if row.get("draft_job_id") == requested), None)
        if target:
            st.session_state.update({"strategydept-scope-strategy":"removed" if target in removed else "active",
                                     "dept-strategy-search":"", "dept-strategy-id":target})
    with st.container(horizontal=True, vertical_alignment="center"):
        scope = _filter("strategy")
        search = tr("搜尋策略", "Search strategies")
        query = st.text_input(search, type="search", key="dept-strategy-search",
                              label_visibility="collapsed", placeholder=search).strip().casefold()
        st.button(tr("到助手描述新策略", "Describe a new strategy to the assistant"), on_click=_new_strategy_chat,
                  key="dept-new-strategy-chat", icon=":material/chat:")
    items = {key:row for key,row in library.items() if (key in removed) == (scope == "removed")
             and query in " ".join([key, *row[:2], row[2].get("source_question", ""), row[2].get("topic", "")]).casefold()}
    if not items:
        st.info(tr("沒有符合條件的策略。", "No matching strategies."))
        return
    selected = st.selectbox(tr(f"策略（{len(items)}）", f"Strategies ({len(items)})"), list(items),
                            format_func=lambda k: " · ".join([items[k][0], items[k][1][:90], k[-8:]]), key="dept-strategy-id")
    kind, label, record = items[selected]
    record = resolve_strategy_record(selected, record)
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.badge(kind, color="gray" if selected in removed else "blue")
            st.caption(selected)
        st.write(label)
        if message := record.get("backtest_unavailable"):
            st.info(message)
        if record.get("assistant_draft"):
            draft = record["assistant_artifact"]
            if draft.get("visual_source_job_id"):
                st.info(tr("這是依原圖文分析整理的研究草稿。選「回原對話繼續」即可修改市場、標的或進出場條件。",
                           "Use Continue in the original chat to revise the market, symbols or rules for this document draft."))
                if selected not in removed:
                    from .strategy_rsi.navigation import draft_button
                    draft_button(draft,"library-"+selected)
                    from .intraday_ui import panel
                    panel(draft, "a3-library-"+selected)
            elif draft.get("design_status") == "awaiting_event_data":
                st.info(tr("等候歷史事件資料及事件回測工具。", "Awaiting historical event data and an event-study runner."))
            elif draft.get("status") == "clarify":
                st.info(tr("待補充策略條件，可回原對話繼續。", "The strategy needs more detail. Continue in the original chat."))
            elif draft.get("draft_source") == "qlib_scenarios":
                st.info(tr("這個版本使用 Qlib 多情境比較，可在原對話核對並執行。", "Review and run this Qlib scenario comparison in its original chat."))
            if body := draft.get("markdown") or draft.get("message") or draft.get("summary"):
                st.markdown(body)
        elif selected.startswith("FD-"):
            draft = factor_idea_drafts.load(selected)
            for question in draft["questions"]:
                st.warning(question)
            if factors := draft["spec"].get("factors"):
                st.dataframe([{tr("因子", "Factor"):f["id"], tr("權重 %", "Weight %"):f["weight_pct"],
                               tr("排名方向", "Ranking direction"):tr("高分優先", "Highest first") if f["direction"] == "strongest" else tr("低分優先", "Lowest first")}
                              for f in factors], hide_index=True, alt=tr("策略的因子與權重", "Strategy factors and weights"))
            if selected not in removed:
                st.button(tr("開啟草稿與歷史驗證", "Open draft and historical validation"), on_click=_open_draft,
                          args=(selected, draft["idea"]), key="dept-open-draft")
        elif selected.startswith("VF-"):
            report = vibe_reports.load(selected)
            metrics = report["factor"]["metrics"]
            with st.container(horizontal=True):
                st.metric(tr("扣費回報", "Net return"), f"{metrics['return_pct']:+.2f}%")
                st.metric(tr("最大回撤", "Maximum drawdown"), f"{metrics['max_drawdown_pct']:.2f}%")
        elif not record.get("backtest_unavailable"):
            _version_performance(record)
        if record.get("source_job_id"):
            st.caption(tr("原對話", "Source conversation") + " · " + record["topic"])
        with st.container(horizontal=True, vertical_alignment="center"):
            if selected not in removed and supports(selected, record):
                st.button(tr("設定回測", "Set up backtest"), key="dept-strategy-run", type="primary",
                          icon=":material/timeline:", on_click=stage_run, args=(selected,))
            if record.get("source_job_id"):
                st.button(tr("回原對話繼續", "Continue in the original chat"), key="dept-strategy-source",
                          on_click=_continue, args=(record["conversation_id"], record["source_job_id"]))
            _membership("strategy", selected, selected in removed)


def _version_performance(record):
    # The version label already includes the method, revision, target and review state.
    st.caption(tr("回測期間", "Backtest period") + f" · {record.get('start') or '—'} – {record.get('end') or '—'}")
    with st.container(horizontal=True):
        holdout = record.get("holdout_return_pct")
        st.metric(tr("留出期回報", "Holdout return"), "—" if holdout is None else f"{holdout:+.2f}%")
        if record.get("full_return_pct") is not None:
            st.metric(tr("全期回報", "Full return"), f"{record['full_return_pct']:+.2f}%")
        st.metric(tr("最差回撤", "Worst drawdown"), f"{record['worst_drawdown_pct']:.2f}%")
    with st.expander(tr("所選版本的歷史表現", "Historical version performance")):
        st.dataframe(department_ui._version_rows([record]), hide_index=True,
                     alt=tr("所選版本的歷史表現", "Historical version performance"))


def _metric_rows(detail):
    groups = []
    if metrics := detail.get("metrics"):
        books = metrics if any(isinstance(v,dict) for v in metrics.values()) else {"strategy":metrics}
        groups.append((detail, "", books))
    for period in detail.get("periods", []):
        groups.extend((period, cost, books) for cost, books in period["scenarios"].items())
    for scenario in detail.get("scenarios", []):
        groups.append((scenario, scenario.get("name", ""), scenario["strategies"]))
    names = {"strategy":tr("所選策略", "Selected strategy"), "factor":tr("所選因子", "Selected factor"), "blend":tr("因子組合", "Factor blend"),
             "original":tr("原有規則", "Original rule"), "equal_hold":tr("等權持有", "Equal-weight hold"),
             "equal":tr("等權組合", "Equal-weight portfolio"), "momentum":tr("動能基準", "Momentum benchmark")}
    rows = []
    for period, cost, books in groups:
        for name, metrics in books.items():
            if not isinstance(metrics, dict) or "return_pct" not in metrics:
                continue
            rows.append({tr("期間", "Period"):" – ".join(str(period[k]) for k in ("start","end") if period.get(k)),
                         tr("情境", "Scenario"):{"base":tr("一般成本","Base cost"), "double":tr("雙倍成本","Double cost")}.get(cost,cost),
                         tr("組合", "Portfolio"):names.get(name,name), tr("扣費回報 %", "Net return %"):metrics["return_pct"],
                         tr("最大回撤 %", "Max drawdown %"):metrics.get("max_drawdown_pct"),
                         tr("成交筆數", "Fills"):metrics.get("trade_count")})
    return rows


def _backtests():
    from .department_backtest_ui import show_backtests
    show_backtests(_strategy_items, _metric_rows)


def show_strategy_department():
    # The library can be opened by a running desktop that predates document drafts.
    from .visual_strategy_ui import refresh
    refresh()
    from .strategy_rsi.navigation import restore
    restore()
    sections = {"research":tr("研究成果", "Research results"), "backtests":tr("回測結果", "Backtest results"),
                "strategy_rsi":tr("自主研究", "Strategy RSI"),
                "continuous":tr("長期研究", "Continuous research"),
                "strategies":tr("策略庫", "Strategy library"), "factors":tr("因子庫", "Factor library"),
                "intraday":tr("多週期回測", "Intraday lab"), "quant":tr("量化研究室", "Quant lab"), "evidence":tr("投研驗證中心","Research validation")}
    st.session_state.setdefault("department-strategy-section", "research")
    section = st.segmented_control(tr("策略開發工作", "Strategy development"), list(sections), required=True,
                                   format_func=sections.get, key="department-strategy-section", label_visibility="collapsed")
    if notice := st.session_state.pop("strategy_library_notice", None):
        st.success(notice)
    try:
        if section == "research":
            from .results_ui import show_department_results
            show_department_results("strategy")
        elif section == "strategy_rsi":
            from .strategy_rsi.ui import show
            show()
        elif section == "continuous":
            from .continuous.ui import show
            show()
        elif section == "backtests":
            st.markdown(tr("[重播歷史新聞信號](?view=news-signal-replay)",
                           "[Replay historical news signals](?view=news-signal-replay)"))
            _backtests()
        elif section == "intraday":
            from .intraday_ui import show
            show()
        elif section == "quant":
            from . import quant_ui
            quant_ui.show()
        elif section == "evidence":
            from .evidence_ui import render
            from runtime import storage_root
            render(st,storage_root())
        elif section == "strategies":
            _strategies()
        else:
            _factors()
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        st.error(str(exc))
