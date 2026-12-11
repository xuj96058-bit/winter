"""Compare date windows and per-side trading costs for the Qlib sector portfolio."""
from datetime import date, datetime

import streamlit as st

from . import chat_ui
from .chat_ui import tr
from .qlib_ranking import book_keys, normalize_strategy


API = "/api/v1/departments/qlib-scenarios"
MODEL = "qlib_comparison_workspace"
EDIT = "qlib_cmp_edit"
FIELDS = ("name", "start_date", "end_date", "commission_bps", "slippage_bps")


def _presets(meta):
    first, last = meta["first_trade_date"], meta["last_date"]
    windows = [("full", tr("全期", "Full period"), first, last, 5)]
    split = meta["split_second_start"]
    if split:
        weeks = meta["rebalance_dates"].index(split)
        rest = len(meta["rebalance_dates"]) - weeks
        windows.extend([
            ("first", tr(f"前 {weeks} 週", f"First {weeks} weeks"), first, meta["split_first_end"], 5),
            ("last", tr(f"後 {rest} 週", f"Last {rest} weeks"), split, last, 5),
        ])
    windows.append(("double", tr("全期雙倍成本", "Full period, double costs"), first, last, 10))
    return {key: dict(name=name, start_date=start, end_date=end, commission_bps=fee, slippage_bps=fee)
            for key, name, start, end, fee in windows}


def _inputs(row):
    spec = {f: row[f] for f in FIELDS}
    if row.get("strategy"):
        spec["strategy"] = dict(row["strategy"])
    return spec


def _add(model, row):
    key = model["next_id"]
    model["next_id"] += 1
    model["rows"][key] = _inputs(row)
    return key


def _restore(model, result):
    model["rows"].clear()
    for row in result["scenarios"]:
        _add(model, row)
    model["result"] = result
    st.session_state[EDIT] = next(iter(model["rows"]))


def _add_preset(presets):
    model = st.session_state[MODEL]
    row = dict(presets[st.session_state["qlib_cmp_preset"]])
    names = {r["name"].strip().casefold() for r in model["rows"].values()}
    name = row["name"]
    n = 2
    while row["name"].casefold() in names:
        row["name"] = f"{name} ({n})"
        n += 1
    st.session_state[EDIT] = _add(model, row)


def _remove():
    rows = st.session_state[MODEL]["rows"]
    rows.pop(st.session_state[EDIT])
    st.session_state[EDIT] = next(iter(rows))


def _change(row_id, field, widget):
    value = st.session_state[widget]
    if isinstance(value, date):
        value = value.isoformat()
    st.session_state[MODEL]["rows"][row_id][field] = value


def _editor(model, meta, presets):
    rows = model["rows"]
    a, b = st.columns([3, 1], vertical_alignment="bottom")
    names = {i:r["name"].strip() or tr("未命名", "Untitled") for i,r in rows.items()}
    def label(i):
        return names[i] if list(names.values()).count(names[i]) == 1 else f"{names[i]} (#{i})"
    row_id = a.selectbox(tr("編輯測試設定", "Scenario to edit"), list(rows), key=EDIT,
                         format_func=label)
    b.button(tr("移除設定", "Remove scenario"), key="qlib_cmp_remove", on_click=_remove,
             disabled=len(rows) < 2, icon=":material/remove:")
    row = rows[row_id]
    def params(field):
        key = f"qlib_cmp_{row_id}_{field}"
        return dict(key=key, on_change=_change, args=(row_id, field, key))
    st.text_input(tr("測試名稱", "Scenario name"), row["name"], **params("name"))
    dates = {k:date.fromisoformat(row[k]) if row[k] else None for k in ("start_date", "end_date")}
    endpoints = [d for d in dates.values() if d is not None]
    low = meta["history_start"] if row.get("strategy") else meta["first_trade_date"]
    high = meta["last_date"]
    bounds = dict(min_value=min([date.fromisoformat(low), *endpoints]), max_value=max([date.fromisoformat(high), *endpoints]))
    st.caption(_rule_text(row) + " · " + tr(f"可選日期 {low} 至 {high}。在累積足夠行情後，於指定時段內首個調倉日開市建倉。",
                  f"Available dates: {low} to {high}. Enter at the first scheduled open in the range with sufficient lookback history."))
    start, end = st.columns(2)
    start.date_input(tr("回測開始日", "Start date"), value=dates["start_date"],
                     **bounds, **params("start_date"))
    end.date_input(tr("回測結束日", "End date"), value=dates["end_date"],
                   **bounds, **params("end_date"))
    fees, slip = st.columns(2)
    fees.number_input(tr("單邊佣金（基點）", "Commission per side (bps)"), 0.0, 100.0,
                      None if row["commission_bps"] is None else float(row["commission_bps"]), step=0.5, **params("commission_bps"))
    slip.number_input(tr("單邊滑價（基點）", "Slippage per side (bps)"), 0.0, 100.0,
                      None if row["slippage_bps"] is None else float(row["slippage_bps"]), step=0.5, **params("slippage_bps"))
    a, b = st.columns([3, 1], vertical_alignment="bottom")
    a.selectbox(tr("新增測試範本", "Preset to add"), list(presets),
                format_func=lambda k: presets[k]["name"], key="qlib_cmp_preset")
    b.button(tr("加入設定", "Add scenario"), key="qlib_cmp_add", icon=":material/add:",
             on_click=_add_preset, args=(presets,), disabled=len(rows) >= 8)


def _period(a, b):
    return f"{a or '…'} – {b or '…'}"


def _cost(row):
    return f"{row['commission_bps']:g} / {row['slippage_bps']:g}"


def _rule_text(row):
    rule = normalize_strategy(row.get("strategy"))
    period = tr("每月", "Monthly") if rule["rebalance"] == "monthly" else tr("每週", "Weekly")
    direction = tr("最弱", "weakest") if rule["rank_direction"] == "weakest" else tr("最強", "strongest")
    days, count = rule["lookback_sessions"], rule["top_k"]
    return tr(f"{period}按 {days} 個交易日的價格升幅，等權持有{direction} {count} 隻",
              f"{period}, equal weight in the {count} {direction} ETFs by {days}-session price return")


def _books(row):
    rule = row.get("strategy")
    ranked, hold, balanced = book_keys(rule)
    label = tr("每週前三名", "Weekly top three") if not rule else tr("選定排名策略", "Selected ranking rule")
    monthly = rule and rule["rebalance"] == "monthly"
    return {ranked: label, hold: tr("11 隻期初等權持有", "All eleven, buy and hold"),
            balanced: tr("11 隻每月等權", "All eleven, monthly equal weight") if monthly else tr("11 隻每週等權", "All eleven, weekly equal weight")}


def _results(result):
    rows = result["scenarios"]
    custom = any(row.get("strategy") for row in rows)
    summary = []
    for row in rows:
        entry = {tr("情境", "Scenario"): row["name"]}
        if custom:
            entry[tr("排名規則", "Ranking rule")] = _rule_text(row)
        books = _books(row)
        labels = (tr("排名策略", "Ranked portfolio"), tr("11 隻期初等權持有", "All eleven, buy and hold"),
                  tr("11 隻同期調倉等權", "All eleven, matched rebalance")) if custom else books.values()
        entry.update({label: f"{row['strategies'][key]['metrics']['return_pct']:+.2f}%" for key, label in zip(books, labels)})
        spread_label = tr("策略對期初持有（百分點）", "Strategy vs hold (pp)") if custom else tr("前三名對期初持有（百分點）", "Top three vs hold (pp)")
        entry[spread_label] = f"{row['spread_vs_hold_pp']:+.2f}"
        summary.append(entry)
    st.subheader(tr("扣成本回報比較", "Net return comparison"), anchor=False)
    st.dataframe(summary, hide_index=True, alt=tr("各期間和成本設定的扣成本回報", "Net returns by period and cost settings"))
    names = {row["name"]:row for row in rows}
    selected = st.selectbox(tr("檢視組合明細", "Portfolio details for"), list(names), key="qlib_cmp_detail")
    row = names[selected]
    books = _books(row)
    st.caption(_rule_text(row))
    effective = _period(row["start"], row["end"])
    st.caption(tr(f"實際回測 {effective} · {row['sessions']} 個交易日 · {row['decisions']} 次排名 · 單邊佣金 / 滑價 {_cost(row)} 基點",
                  f"Effective period {effective} · {row['sessions']} sessions · {row['decisions']} rankings · Per-side commission / slippage {_cost(row)} bps"))
    if (row["start_date"], row["end_date"]) != (row["start"], row["end"]):
        requested = _period(row["start_date"], row["end_date"])
        st.caption(tr(f"指定時段 {requested}。首筆建倉與期末估值按實際交易日計算。",
                      f"Requested period {requested}. The entry and closing valuation use eligible trading sessions."))
    table = []
    for key, label in books.items():
        m = row["strategies"][key]["metrics"]
        table.append({tr("組合", "Portfolio"):label, tr("期末淨值（美元）", "Final NAV (USD)"):f"{m['ending_nav']:,.2f}",
                      tr("最大回撤", "Max drawdown"):f"{m['max_drawdown_pct']:.2f}%",
                      tr("佣金與滑價（美元）", "Fees and slippage (USD)"):f"{m['total_cost']:,.2f}",
                      tr("成交筆數", "Fills"):m["trade_count"]})
    st.dataframe(table, hide_index=True, alt=tr("所選情境的淨值、回撤和成本", "Portfolio values, drawdowns and costs in the selected scenario"))
    import pandas as pd
    nav = pd.DataFrame({label:{d["date"]:d["nav"] for d in row["strategies"][key]["nav"]}
                        for key, label in books.items()}).rename_axis("date").reset_index()
    st.line_chart(nav, x="date", y=list(books.values()), y_label=tr("淨值（美元）", "NAV (USD)"),
                  alt=tr("所選情境下三個組合的每日淨值", "Daily portfolio values in the selected scenario"))
    from .vibe_ranking_ui import show_ranking
    show_ranking(result, row=row, key=f"vibe-comparison-{result.get('id', 'current')}-{list(names).index(selected)}")
    from .gs_quant_ui import show_risk
    show_risk(result, row=row, key=f"gs-comparison-{result.get('id', 'current')}-{list(names).index(selected)}")


def _saved_label(record):
    stamp = datetime.fromisoformat(record["created_at"].replace("Z", "+00:00")).astimezone()
    return stamp.strftime("%Y-%m-%d %H:%M:%S") + " · " + " / ".join(record["scenario_names"])


def _discuss_comparison(comparison_id):
    from .department_ui import _open_backtest_chat
    chats = st.session_state.setdefault("qlib_comparison_chats", {})
    try:
        if comparison_id not in chats:
            question = tr(f"查看已保存的 Qlib 比較 {comparison_id}，各情境的扣成本回報是多少？",
                          f"Show the saved Qlib comparison {comparison_id} and its net returns.")
            cid = chat_ui._api("/api/v1/conversations", {
                "title": tr("Qlib · 討論已保存的比較", "Qlib · Saved comparison")})["id"]
            chats[comparison_id] = {"id": cid, "question": question, "language": chat_ui.output_language(), "sent": False}
        chat = chats[comparison_id]
        if not chat["sent"]:
            chat_ui._api("/api/v1/jobs", {"conversation_id": chat["id"], "question": chat["question"],
                        "request_id": "open-saved-comparison", "options": {"allow_paid": False, "output_language": chat["language"]}})
            chat["sent"] = True
        st.query_params.pop("comparison", None)
        st.query_params.pop("view", None)
        _open_backtest_chat(chat["id"])
    except (ValueError, OSError) as exc:
        st.error(str(exc))


def show_scenarios():
    st.subheader(tr("Qlib 分段與成本比較", "Qlib period and cost comparison"), anchor=False)
    st.caption(tr("每個情境各以 100,000 美元起步。交易成本按單邊計算，1 基點 = 0.01%。可在助手對話更改排名策略，再從這裡查看或重跑。",
                  "Each scenario starts with USD 100,000. Trading costs apply per side and 1 bp equals 0.01%. Change the ranking rule in the assistant, then review or rerun it here."))
    try:
        meta = chat_ui._api(API + "/metadata")
        saved = {r["id"]: r for r in chat_ui._api(API)}
        presets = _presets(meta)
        linked = st.query_params.get("comparison") if st.query_params.get("view") == "qlib-scenarios" else None
        if linked and linked not in saved:
            st.error(tr("找不到連結指定的比較紀錄。", "The comparison in this link could not be found."))
            return
        if MODEL not in st.session_state:
            model = {"rows": {}, "next_id": 1, "result": None}
            if saved:
                _restore(model, chat_ui._api(API + "/" + (linked or next(iter(saved)))))
                model["linked"] = linked
            else:
                for row in presets.values():
                    _add(model, row)
            st.session_state[MODEL] = model
        model = st.session_state[MODEL]
        if linked and linked != model.get("linked"):
            _restore(model, chat_ui._api(API + "/" + linked))
        model["linked"] = linked
        if saved:
            with st.expander(tr("已儲存的比較", "Saved comparisons")):
                labels = {i:_saved_label(record) for i,record in saved.items()}
                if len(set(labels.values())) < len(labels):
                    labels = {i:f"{label} · {i}" for i,label in labels.items()}
                selected = st.selectbox(tr("選擇比較紀錄", "Saved comparison"), list(saved),
                                        format_func=labels.get, key="qlib_cmp_history")
                if st.button(tr("載入這次比較", "Load comparison"), key="qlib_cmp_load"):
                    _restore(model, chat_ui._api(API + "/" + selected))
        _editor(model, meta, presets)
        specs = [dict(r, name=r["name"].strip()) for r in model["rows"].values()]
        include_rules = any(r.get("strategy") for r in specs)
        st.dataframe([{tr("待測情境", "Scenarios to run"): r["name"],
                       **({tr("排名規則", "Ranking rule"): _rule_text(r)} if include_rules else {}),
                       tr("指定時段", "Requested period"): _period(r["start_date"], r["end_date"]),
                       tr("單邊佣金（基點）", "Commission per side (bps)"): r["commission_bps"],
                       tr("單邊滑價（基點）", "Slippage per side (bps)"): r["slippage_bps"]} for r in specs],
                     hide_index=True, alt=tr("將要比較的時段與交易成本", "Date windows and trading costs selected for comparison"))
        outside = [r["name"] for r in specs if r["start_date"] and r["end_date"]
                   and (r["start_date"] < (meta["history_start"] if r.get("strategy") else meta["first_trade_date"])
                        or r["end_date"] > meta["last_date"])]
        if outside:
            st.warning(tr("這些情境超出目前本機行情範圍，請調整日期後重跑。", "Adjust the dates to rerun scenarios outside the current archive.") + " " + " / ".join(outside))
        if st.button(tr("執行並比較", "Run comparison"), key="qlib_cmp_run", type="primary",
                     disabled=bool(outside), icon=":material/play_arrow:"):
            with st.spinner(tr("正在執行本機 Qlib 回測…", "Running local Qlib backtests…")):
                model["result"] = chat_ui._api(API, {"scenarios": specs})
            st.rerun()
        result = model.get("result")
        if result and specs == [_inputs(r) for r in result["scenarios"]]:
            _results(result)
            if result.get("id"):
                st.button(tr("向助手查詢這次比較", "Ask the assistant about this comparison"),
                          key="discuss-qlib-comparison", icon=":material/chat:", on_click=_discuss_comparison,
                          args=(result["id"],))
        elif result:
            st.caption(tr("設定已更改。點選「執行並比較」查看這組設定的結果。",
                          "The settings have changed. Run the comparison to see results for this setup."))
    except (ValueError, OSError) as exc:
        st.error(str(exc))
