"""Native workbench inspection of saved experiments and knowledge provenance."""
from __future__ import annotations

from early_winter.workbench.i18n import tr
from .knowledge_market_labels import display_label

from datetime import date
import math

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st

from .charts import style_figure


TABLE_NAMES = {"holdings": "持倉", "decisions": "決策", "fills": "成交"}
COLUMN_NAMES = {
    "date": "日期", "code": "標的", "side": "方向", "quantity": "數量",
    "close": "收盤價", "w": "持倉權重", "value": "市值", "phase": "階段",
    "fold_id": "驗證分段", "candidate_id": "候選版本", "price": "成交價",
    "signed_notional": "成交金額", "cost": "成本", "action": "動作", "reason": "原因",
    "signal_date": "信號日期", "signal_candidate_id": "信號候選版本", "time_et": "美東時間",
    "nav": "淨值", "cash": "現金", "actual_gross": "實際曝險", "drawdown": "回撤",
    "multiplier": "倍率", "target_gross": "目標曝險", "scheduled_review": "定期檢視",
    "training_cutoff": "訓練截止日", "combination_score": "組合分數",
}
NUMERIC_COLUMNS = {"quantity", "close", "w", "value", "price", "signed_notional", "cost",
                   "nav", "cash", "actual_gross", "drawdown", "multiplier", "target_gross", "combination_score"}


def _number(value, percent=False):
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(numeric):
        return "—"
    return f"{numeric:.2%}" if percent else f"{numeric:,.2f}"


def selection_interval(event, allowed_dates):
    """Accept only dates that came from this chart, including point/box selections."""
    allowed = set(allowed_dates)
    selected = []
    for point in event.get("selection", {}).get("points", []):
        raw = point.get("customdata", point.get("x"))
        if isinstance(raw, (list, tuple)):
            raw = raw[0] if raw else None
        candidate = str(raw)[:10]
        if candidate in allowed:
            selected.append(candidate)
    return (date.fromisoformat(min(selected)), date.fromisoformat(max(selected))) if selected else None


def _set_range(start, end):
    st.session_state["ew_trace_start"] = start
    st.session_state["ew_trace_end"] = end


def _chart_selected(key, allowed_dates):
    interval = selection_interval(st.session_state.get(key, {}), allowed_dates)
    if interval:
        _set_range(*interval)


def _figure(points, selection="points"):
    dates = [point["date"] for point in points]
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=.08,
                        row_heights=[.65, .35])
    for row, field, label, color, scale in (
        (1, "equity", tr("帳戶淨值", "Account NAV"), "#205C4B", 1),
        (2, "drawdown", tr("距歷史前高回撤", "Drawdown from historical peak"), "#B66A36", 100),
    ):
        fig.add_trace(go.Scatter(
            x=dates, y=[point[field] * scale for point in points], customdata=dates,
            mode="lines+markers", name=label, line=dict(color=color, width=2),
            marker=dict(size=5, opacity=.2), fill="tozeroy" if row == 2 else None,
            hovertemplate="%{x}<br>%{y:,.2f}" + ("%" if row == 2 else "") + "<extra>%{fullData.name}</extra>",
        ), row=row, col=1)
    style_figure(fig, height=430)
    # Streamlit switches Plotly's clickmode to "event" in box/lasso drag mode.
    # Ordinary scatter clicks then emit no selection. Keep point inspection in
    # pan mode, and expose box selection as an explicit native control.
    fig.update_layout(clickmode="event+select", dragmode="select" if selection == "box" else "pan",
                      hovermode="closest", selectdirection="h")
    fig.update_yaxes(title_text="淨值", row=1, col=1)
    fig.update_yaxes(title_text=tr("回撤 %", "Drawdown %"), row=2, col=1)
    return fig


def _show_rows(rows, title):
    if not rows:
        st.info(tr(f"此區間沒有{title}紀錄。", f'No {title} records in this period.'))
        return
    frame = pd.DataFrame(rows)
    for name in NUMERIC_COLUMNS.intersection(frame.columns):
        frame[name] = pd.to_numeric(frame[name], errors="coerce")
    configuration = {name: st.column_config.NumberColumn(display_label(COLUMN_NAMES.get(name, name)), format="%.6f")
                     if name in NUMERIC_COLUMNS else display_label(COLUMN_NAMES.get(name, name)) for name in frame.columns}
    st.dataframe(frame, hide_index=True, column_config=configuration, width="stretch",
                 height=min(440, 38 + 35 * len(frame)), alt=tr(f"所選回撤區間的{title}紀錄", f'{title} records for the selected drawdown window'))


def _show_research(detail):
    st.subheader(tr("原始研究依據", "Original research evidence"), anchor=False)
    st.caption(tr("候選生成時保存的研究記憶，不等同於每筆交易的原因。只有明確引用的記憶會標示為已引用。", "These are memories saved during candidate generation. Only explicit citations are marked. They do not explain each trade."))
    sources = detail.get("provenance", [])
    if not sources:
        st.info(tr("此實驗沒有保存可辨識的記憶來源關係；保留原始數值，不推測當時使用了哪些知識。", "This experiment contains no identifiable links to source memories. Its original values remain available."))
    else:
        choices = list(range(len(sources)))
        selected = st.selectbox(tr("檢查研究記憶", "Inspect research memories"), choices, key="ew_trace_research_" + detail["id"],
                                format_func=lambda i: f"{sources[i].get('label', '研究記憶')} · " +
                                (tr("候選已引用", "Cited by candidate") if sources[i].get("reference_type") == "used_in" else tr("當時可用，未見引用", "Available at the time, no citation found")))
        source = sources[selected]
        with st.container(border=True):
            st.caption(tr(f"候選 {source.get('candidate_id', '—')} · 第 {source.get('round', '—')} 輪 · {source.get('arm', '')}", f"Candidate {source.get('candidate_id', '—')} · Round {source.get('round', '—')} · {source.get('arm', '')}"))
            st.text(source.get("raw") or tr("此記憶未保存原文。", "Original memory text was not saved."))
            st.caption(tr(f"封存來源：{source.get('source_path', '')} · {source.get('locator', '')}", f"Archived source: {source.get('source_path', '')} · {source.get('locator', '')}"))
            if source.get("card"):
                with st.expander(tr("查看當時的記憶卡", "View archived memory card")):
                    st.json(source["card"])
    outcomes = detail.get("evidence", [])
    if outcomes:
        with st.expander(tr("實驗結果與後續記憶更新", "Experiment results and subsequent memory updates")):
            for outcome in outcomes:
                st.text(tr(f"候選 {outcome.get('candidate_id', '—')} · 狀態 {outcome.get('status', '—')}", f"Candidate {outcome.get('candidate_id', '—')} · Status {outcome.get('status', '—')}"))
                if outcome.get("hypothesis"):
                    st.text(outcome["hypothesis"])
                if outcome.get("assessment"):
                    st.json(outcome["assessment"])
                feedback = outcome.get("feedback_memories", [])
                if feedback:
                    for memory in feedback:
                        st.caption(tr(f"後續第 {memory.get('round', '—')} 輪 · 記憶 {memory.get('memory_id', '—')}", f"Later round {memory.get('round', '—')} · Memory {memory.get('memory_id', '—')}"))
                        st.text(memory.get("raw") or tr("未保存原文", "Original text unavailable"))
                        if memory.get("card"):
                            st.json(memory["card"])
                elif outcome.get("generated_memory_ids"):
                    st.caption(tr("已保存回饋記憶識別，但沒有後續文字快照：", "Feedback memory ID saved without a later text snapshot: ") + ", ".join(map(str, outcome["generated_memory_ids"])))
                else:
                    st.caption(tr("此結果未保存後續記憶更新。", "No subsequent memory update was saved."))


def _show_knowledge(store, identifier, navigate):
    st.subheader(tr("後續關聯的知識證據", "Knowledge evidence linked later"), anchor=False)
    st.caption(tr("這些是事後補充的證據註記，不代表該實驗當時曾使用這條記憶。", "These later annotations do not establish that the memory was used in the original experiment."))
    evidence = store.experiment_evidence(identifier)
    if not evidence:
        st.info(tr("尚未關聯知識證據。可以從記憶追溯頁，將實驗結果附到對應記憶。", "No knowledge evidence linked yet. Attach experiment results from Memory provenance."))
        st.button(tr("前往記憶追溯", "Go to memory provenance"), on_click=navigate, args=("記憶追溯",), key="ew_trace_memories")
        return
    # One selected evidence avoids rendering hundreds of controls for large libraries.
    index = st.selectbox(tr("檢查知識證據", "Inspect knowledge evidence"), list(range(len(evidence))),
                         format_func=lambda i: tr(f"記憶 #{evidence[i]['note_id']} · ", f"Memory #{evidence[i]['note_id']} · ") +
                         (tr("來源已刪除", "Source deleted") if evidence[i].get("deleted_at") else
                          {"support": tr("提供支持", "Supporting evidence"), "counter": tr("提供反例", "Counterexample"), "inconclusive": tr("證據不足", "Insufficient evidence")}.get(evidence[i]["verdict"], tr("證據註記", "Evidence note"))),
                         key="ew_trace_evidence_" + identifier)
    item = evidence[index]
    memory = item["memory"]
    with st.container(border=True):
        if item.get("deleted_at") or memory.get("status") == "deleted":
            st.warning(tr("來源已刪除。相關記憶及說明已清除，歷史實驗數值仍保留。", "Source deleted. Related memories and notes were cleared. Historical experiment values remain available."))
        else:
            st.text(item.get("summary", ""))
            st.caption(tr("關聯記憶", "Linked memory"))
            st.text(memory.get("text", ""))
        st.button(tr("查看這條記憶", "View this memory"), key="ew_trace_memory_" + str(item["id"]),
                  on_click=navigate, args=("記憶追溯",), kwargs={"ew_memory_id": memory["id"]})
        for source in memory.get("sources", []):
            removed = source.get("status") == "deleted"
            label = "來源已刪除" if removed else source.get("title") or "原文來源"
            st.button(tr("查看來源：", "View source: ") + label, key="ew_trace_source_" + str(item["id"]) + "_" + source["id"],
                      on_click=navigate, args=("知識庫",),
                      kwargs={"ew_source_id": source["id"], "ew_memory_id": memory["id"]})


def show_trace(catalog, store, navigate, selected_experiment=None):
    """Render the additional trace page without replacing any original workspace."""
    st.caption(tr("從保存的帳戶曲線反查持倉、決策、成交、策略版本與研究依據。此頁只讀取既有實驗。", "Trace holdings, decisions, fills, strategy versions and research evidence from saved equity curves."))
    try:
        entries = catalog.list_experiments()
    except (OSError, ValueError) as error:
        st.error(tr("無法讀取已保存的實驗：", "Could not read saved experiments: ") + str(error))
        return
    if not entries:
        st.info(tr("尚無可供反查的帳戶曲線。知識庫與其他工作區仍可使用。", "No saved account equity curves are available to trace. Other workspaces remain available."))
        return
    lookup = {entry["id"]: entry for entry in entries}
    if st.session_state.get("ew_trace_id") not in lookup:
        preferred = str(selected_experiment or "").rstrip("/")
        st.session_state["ew_trace_id"] = next((item for item in (preferred, preferred + "/primary") if item in lookup), entries[0]["id"])
    identifier = st.selectbox(tr("反查帳戶實驗", "Account experiment"), list(lookup), format_func=lambda value: lookup[value]["label"], key="ew_trace_id")
    if identifier not in lookup:
        st.error(tr("請選擇已保存的帳戶實驗。", "Choose a saved account experiment."))
        return
    try:
        detail = catalog.detail(identifier)
    except (OSError, ValueError) as error:
        st.error(tr("無法讀取這份實驗：", "Could not read this experiment: ") + str(error))
        return
    metrics = detail["metrics"]
    with st.container(horizontal=True):
        st.metric(tr("完整曲線累計報酬", "Full-period cumulative return"), _number(metrics["total_return"], True), border=True)
        st.metric(tr("完整曲線最大回撤", "Full-period maximum drawdown"), _number(metrics["max_drawdown"], True), border=True)
        st.metric(tr("期末淨值", "Ending NAV"), _number(metrics["ending_equity"]), border=True)
        st.metric(tr("保存交易日", "Recorded trading days"), str(metrics["sessions"]), border=True)
    st.caption(tr("以上為完整保存區間，可能包含暖機期；不等同於原總覽的驗證期指標。", "These figures cover the full saved period, which may include warm-up days. The original overview reports the validation period separately."))
    if detail.get("reported_metrics"):
        with st.expander(tr("原實驗保存的驗證期指標", "Archived validation-period metrics")):
            st.caption(tr("沿用原始驗證區間，與上方完整曲線的統計範圍分開。", "These figures use the original validation period. Full-curve statistics use the entire saved period."))
            st.json(detail["reported_metrics"])
    points = detail["curve"]
    worst = min(points, key=lambda point: point["drawdown"])
    default_range = date.fromisoformat(worst["peak_date"]), date.fromisoformat(worst["date"])
    if st.session_state.get("_ew_trace_range_id") != identifier:
        _set_range(*default_range)
        st.session_state["_ew_trace_range_id"] = identifier
    for key, default in zip(("ew_trace_start", "ew_trace_end"), default_range):
        st.session_state.setdefault(key, default)
    st.subheader(tr("淨值與回撤", "Equity and drawdown"), anchor=False)
    mode = st.segmented_control(tr("圖表操作", "Chart interaction"), ["points", "box"], default="points", required=True,
                                format_func=lambda value: tr("點選單日", "Select a day") if value == "points" else tr("框選區間", "Select a range"),
                                key="ew_trace_chart_mode")
    mode = mode if mode in ("points", "box") else "points"
    chart_key = "ew_trace_chart_" + identifier + "_" + mode
    st.plotly_chart(_figure(points, mode), key=chart_key, on_select=lambda: _chart_selected(chart_key, [p["date"] for p in points]),
                    selection_mode=mode, width="stretch", config={"scrollZoom": False, "displaylogo": False,
                    "modeBarButtonsToRemove": ["pan2d", "zoom2d", "select2d", "lasso2d"]},
                    alt=tr("保存帳戶淨值與相對歷史前高的回撤；點選交易日或框選區間可反查紀錄", "Saved account equity and drawdown from the historical peak. Select a day or range to inspect the underlying records."))
    st.caption(tr("選擇「點選單日」後點擊曲線上的資料點，或切換「框選區間」後拖曳。也可直接指定日期；日期變更後即更新下方紀錄。", "Choose Select a day and click a point, or choose Select a range and drag. You can also enter dates directly."))
    with st.container(horizontal=True, vertical_alignment="bottom"):
        first = st.date_input(tr("開始日期", "Start date"), key="ew_trace_start", min_value=date.fromisoformat(detail["period_start"]), max_value=date.fromisoformat(detail["period_end"]))
        last = st.date_input(tr("結束日期", "End date"), key="ew_trace_end", min_value=date.fromisoformat(detail["period_start"]), max_value=date.fromisoformat(detail["period_end"]))
        st.button(tr("最大回撤區間", "Maximum drawdown window"), key="ew_trace_worst", on_click=_set_range, args=default_range)
    if first is None or last is None or first > last:
        st.error(tr("開始日期不能晚於結束日期，且起訖日期皆須填寫。", "Enter both dates. Choose an end date on or after the start date."))
        return
    try:
        result = catalog.inspect(identifier, first.isoformat(), last.isoformat())
    except (OSError, ValueError) as error:
        st.warning(str(error))
        return
    interval, drawdown = result["interval"], result["drawdown"]
    st.subheader(tr("區間紀錄", "Window records"), anchor=False)
    st.caption(tr(f"{interval['start']} → {interval['end']} · {interval['sessions']} 個交易日", f"{interval['start']} → {interval['end']} · {interval['sessions']} trading days"))
    with st.container(horizontal=True):
        st.metric(tr("區間報酬", "Window return"), _number(interval["total_return"], True), border=True)
        st.metric(tr("區間最深回撤", "Deepest drawdown in window"), _number(drawdown["minimum"], True), border=True)
        st.metric(tr("對應歷史前高", "Historical peak"), drawdown["peak_date"], border=True)
    st.caption(tr("回撤相對完整帳戶曲線的歷史前高計算；前高可能早於所選區間。區間報酬以區間前一交易日淨值為起點（如有保存）。", "Drawdown is measured from the full account curve's prior peak. Window return uses the previous trading day's equity where available."))
    st.text(tr("此區間實際候選版本：", "Candidates used in this window: ") + ("、".join(result["interval_candidate_ids"]) or tr("封存未記錄", "Not recorded in archive")))
    table = st.segmented_control(tr("區間明細", "Window details"), list(TABLE_NAMES), format_func=lambda value: f"{display_label(TABLE_NAMES[value])}（{result['table_counts'][value]}）",
                                 default="holdings", key="ew_trace_table")
    if table in TABLE_NAMES:
        if not result["available"][table]:
            st.warning(display_label(TABLE_NAMES[table]) + tr("明細未包含在此封存檔案，無法補推。", " details are unavailable in this archive."))
        else:
            _show_rows(result[table], display_label(TABLE_NAMES[table]))
            if result["table_truncated"][table]:
                st.caption(tr(f"共有 {result['table_counts'][table]} 筆，顯示前 {len(result[table])} 筆；縮小日期範圍可查看其他紀錄。", f"Showing the first {len(result[table])} of {result['table_counts'][table]} records. Narrow the date range to see others."))
        if table == "decisions" and result.get("preceding_signal_decisions"):
            with st.expander(tr("區間成交所對應的較早信號日決策", "Earlier signal-day decisions behind fills in this window")):
                st.caption(tr("這些決策發生在所選區間之前，按成交保存的 signal_date 追溯。", "These decisions precede the window. They were traced using the signal_date saved with each fill."))
                _show_rows(result["preceding_signal_decisions"], tr("信號日決策", "Signal-day decisions"))
    with st.expander(tr("策略版本與資料範圍說明", "Strategy version and data coverage")):
        st.caption(tr("完整保存區間的策略識別；此區間實際候選版本已列於上方。", "Strategy identifiers for the full saved period. Candidates used in this window are listed above."))
        st.json(result["strategy_version"])
        for note in result.get("notes", []):
            st.text(note)
    st.divider()
    _show_research(detail)
    st.divider()
    _show_knowledge(store, identifier, navigate)
