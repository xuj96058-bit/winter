"""Native workbench inspection of saved experiments and knowledge provenance."""
from __future__ import annotations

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
        (1, "equity", "帳戶淨值", "#205C4B", 1),
        (2, "drawdown", "距歷史前高回撤", "#B66A36", 100),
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
    fig.update_yaxes(title_text="回撤 %", row=2, col=1)
    return fig


def _show_rows(rows, title):
    if not rows:
        st.info(f"此區間沒有{title}紀錄。")
        return
    frame = pd.DataFrame(rows)
    for name in NUMERIC_COLUMNS.intersection(frame.columns):
        frame[name] = pd.to_numeric(frame[name], errors="coerce")
    configuration = {name: st.column_config.NumberColumn(COLUMN_NAMES.get(name, name), format="%.6f")
                     if name in NUMERIC_COLUMNS else COLUMN_NAMES.get(name, name) for name in frame.columns}
    st.dataframe(frame, hide_index=True, column_config=configuration, width="stretch",
                 height=min(440, 38 + 35 * len(frame)), alt=f"所選回撤區間的{title}紀錄")


def _show_research(detail):
    st.subheader("原始研究依據", anchor=False)
    st.caption("候選生成時保存的研究記憶，不等同於每筆交易的原因。只有明確引用的記憶會標示為已引用。")
    sources = detail.get("provenance", [])
    if not sources:
        st.info("此實驗沒有保存可辨識的記憶來源關係；保留原始數值，不推測當時使用了哪些知識。")
    else:
        choices = list(range(len(sources)))
        selected = st.selectbox("檢查研究記憶", choices, key="ew_trace_research_" + detail["id"],
                                format_func=lambda i: f"{sources[i].get('label', '研究記憶')} · " +
                                ("候選已引用" if sources[i].get("reference_type") == "used_in" else "當時可用，未見引用"))
        source = sources[selected]
        with st.container(border=True):
            st.caption(f"候選 {source.get('candidate_id', '—')} · 第 {source.get('round', '—')} 輪 · {source.get('arm', '')}")
            st.text(source.get("raw") or "此記憶未保存原文。")
            st.caption(f"封存來源：{source.get('source_path', '')} · {source.get('locator', '')}")
            if source.get("card"):
                with st.expander("查看當時的記憶卡"):
                    st.json(source["card"])
    outcomes = detail.get("evidence", [])
    if outcomes:
        with st.expander("實驗結果與後續記憶更新"):
            for outcome in outcomes:
                st.text(f"候選 {outcome.get('candidate_id', '—')} · 狀態 {outcome.get('status', '—')}")
                if outcome.get("hypothesis"):
                    st.text(outcome["hypothesis"])
                if outcome.get("assessment"):
                    st.json(outcome["assessment"])
                feedback = outcome.get("feedback_memories", [])
                if feedback:
                    for memory in feedback:
                        st.caption(f"後續第 {memory.get('round', '—')} 輪 · 記憶 {memory.get('memory_id', '—')}")
                        st.text(memory.get("raw") or "未保存原文")
                        if memory.get("card"):
                            st.json(memory["card"])
                elif outcome.get("generated_memory_ids"):
                    st.caption("已保存回饋記憶識別，但沒有後續文字快照：" + ", ".join(map(str, outcome["generated_memory_ids"])))
                else:
                    st.caption("此結果未保存後續記憶更新。")


def _show_knowledge(store, identifier, navigate):
    st.subheader("後續關聯的知識證據", anchor=False)
    st.caption("這些是事後補充的證據註記，不代表該實驗當時曾使用這條記憶。")
    evidence = store.experiment_evidence(identifier)
    if not evidence:
        st.info("尚未關聯知識證據。可以從記憶追溯頁，將實驗結果附到對應記憶。")
        st.button("前往記憶追溯", on_click=navigate, args=("記憶追溯",), key="ew_trace_memories")
        return
    # One selected evidence avoids rendering hundreds of controls for large libraries.
    index = st.selectbox("檢查知識證據", list(range(len(evidence))),
                         format_func=lambda i: f"記憶 #{evidence[i]['note_id']} · " +
                         ("來源已刪除" if evidence[i].get("deleted_at") else
                          {"support": "提供支持", "counter": "提供反例", "inconclusive": "證據不足"}.get(evidence[i]["verdict"], "證據註記")),
                         key="ew_trace_evidence_" + identifier)
    item = evidence[index]
    memory = item["memory"]
    with st.container(border=True):
        if item.get("deleted_at") or memory.get("status") == "deleted":
            st.warning("來源已刪除。相關記憶及說明已清除，歷史實驗數值仍保留。")
        else:
            st.text(item.get("summary", ""))
            st.caption("關聯記憶")
            st.text(memory.get("text", ""))
        st.button("查看這條記憶", key="ew_trace_memory_" + str(item["id"]),
                  on_click=navigate, args=("記憶追溯",), kwargs={"ew_memory_id": memory["id"]})
        for source in memory.get("sources", []):
            removed = source.get("status") == "deleted"
            label = "來源已刪除" if removed else source.get("title") or "原文來源"
            st.button("查看來源：" + label, key="ew_trace_source_" + str(item["id"]) + "_" + source["id"],
                      on_click=navigate, args=("知識庫",),
                      kwargs={"ew_source_id": source["id"], "ew_memory_id": memory["id"]})


def show_trace(catalog, store, navigate, selected_experiment=None):
    """Render the additional trace page without replacing any original workspace."""
    st.caption("從保存的帳戶曲線反查持倉、決策、成交、策略版本與研究依據。此頁只讀取既有實驗。")
    try:
        entries = catalog.list_experiments()
    except (OSError, ValueError) as error:
        st.error("無法讀取已保存的實驗：" + str(error))
        return
    if not entries:
        st.info("尚無可供反查的帳戶曲線。知識庫與其他工作區仍可使用。")
        return
    lookup = {entry["id"]: entry for entry in entries}
    if st.session_state.get("ew_trace_id") not in lookup:
        preferred = str(selected_experiment or "").rstrip("/")
        st.session_state["ew_trace_id"] = next((item for item in (preferred, preferred + "/primary") if item in lookup), entries[0]["id"])
    identifier = st.selectbox("反查帳戶實驗", list(lookup), format_func=lambda value: lookup[value]["label"], key="ew_trace_id")
    if identifier not in lookup:
        st.error("請選擇已保存的帳戶實驗。")
        return
    try:
        detail = catalog.detail(identifier)
    except (OSError, ValueError) as error:
        st.error("無法讀取這份實驗：" + str(error))
        return
    metrics = detail["metrics"]
    with st.container(horizontal=True):
        st.metric("完整曲線累計報酬", _number(metrics["total_return"], True), border=True)
        st.metric("完整曲線最大回撤", _number(metrics["max_drawdown"], True), border=True)
        st.metric("期末淨值", _number(metrics["ending_equity"]), border=True)
        st.metric("保存交易日", str(metrics["sessions"]), border=True)
    st.caption("以上為完整保存區間，可能包含暖機期；不等同於原總覽的驗證期指標。")
    if detail.get("reported_metrics"):
        with st.expander("原實驗保存的驗證期指標"):
            st.caption("沿用原始驗證區間，與上方完整曲線的統計範圍分開。")
            st.json(detail["reported_metrics"])
    points = detail["curve"]
    worst = min(points, key=lambda point: point["drawdown"])
    default_range = date.fromisoformat(worst["peak_date"]), date.fromisoformat(worst["date"])
    if st.session_state.get("_ew_trace_range_id") != identifier:
        _set_range(*default_range)
        st.session_state["_ew_trace_range_id"] = identifier
    for key, default in zip(("ew_trace_start", "ew_trace_end"), default_range):
        st.session_state.setdefault(key, default)
    st.subheader("淨值與回撤", anchor=False)
    mode = st.segmented_control("圖表操作", ["points", "box"], default="points", required=True,
                                format_func=lambda value: "點選單日" if value == "points" else "框選區間",
                                key="ew_trace_chart_mode")
    mode = mode if mode in ("points", "box") else "points"
    chart_key = "ew_trace_chart_" + identifier + "_" + mode
    st.plotly_chart(_figure(points, mode), key=chart_key, on_select=lambda: _chart_selected(chart_key, [p["date"] for p in points]),
                    selection_mode=mode, width="stretch", config={"scrollZoom": False, "displaylogo": False,
                    "modeBarButtonsToRemove": ["pan2d", "zoom2d", "select2d", "lasso2d"]},
                    alt="保存帳戶淨值與相對歷史前高的回撤；點選交易日或框選區間可反查紀錄")
    st.caption("選擇「點選單日」後點擊曲線上的資料點，或切換「框選區間」後拖曳。也可直接指定日期；日期變更後即更新下方紀錄。")
    with st.container(horizontal=True, vertical_alignment="bottom"):
        first = st.date_input("開始日期", key="ew_trace_start", min_value=date.fromisoformat(detail["period_start"]), max_value=date.fromisoformat(detail["period_end"]))
        last = st.date_input("結束日期", key="ew_trace_end", min_value=date.fromisoformat(detail["period_start"]), max_value=date.fromisoformat(detail["period_end"]))
        st.button("最大回撤區間", key="ew_trace_worst", on_click=_set_range, args=default_range)
    if first is None or last is None or first > last:
        st.error("開始日期不能晚於結束日期，且起訖日期皆須填寫。")
        return
    try:
        result = catalog.inspect(identifier, first.isoformat(), last.isoformat())
    except (OSError, ValueError) as error:
        st.warning(str(error))
        return
    interval, drawdown = result["interval"], result["drawdown"]
    st.subheader("區間紀錄", anchor=False)
    st.caption(f"{interval['start']} → {interval['end']} · {interval['sessions']} 個交易日")
    with st.container(horizontal=True):
        st.metric("區間報酬", _number(interval["total_return"], True), border=True)
        st.metric("區間最深回撤", _number(drawdown["minimum"], True), border=True)
        st.metric("對應歷史前高", drawdown["peak_date"], border=True)
    st.caption("回撤相對完整帳戶曲線的歷史前高計算；前高可能早於所選區間。區間報酬以區間前一交易日淨值為起點（如有保存）。")
    st.text("此區間實際候選版本：" + ("、".join(result["interval_candidate_ids"]) or "封存未記錄"))
    table = st.segmented_control("區間明細", list(TABLE_NAMES), format_func=lambda value: f"{TABLE_NAMES[value]}（{result['table_counts'][value]}）",
                                 default="holdings", key="ew_trace_table")
    if table in TABLE_NAMES:
        if not result["available"][table]:
            st.warning(TABLE_NAMES[table] + "明細未包含在此封存檔案，無法補推。")
        else:
            _show_rows(result[table], TABLE_NAMES[table])
            if result["table_truncated"][table]:
                st.caption(f"共有 {result['table_counts'][table]} 筆，顯示前 {len(result[table])} 筆；縮小日期範圍可查看其他紀錄。")
        if table == "decisions" and result.get("preceding_signal_decisions"):
            with st.expander("區間成交所對應的較早信號日決策"):
                st.caption("這些決策發生在所選區間之前，按成交保存的 signal_date 追溯。")
                _show_rows(result["preceding_signal_decisions"], "信號日決策")
    with st.expander("策略版本與資料範圍說明"):
        st.caption("完整保存區間的策略識別；此區間實際候選版本已列於上方。")
        st.json(result["strategy_version"])
        for note in result.get("notes", []):
            st.text(note)
    st.divider()
    _show_research(detail)
    st.divider()
    _show_knowledge(store, identifier, navigate)
