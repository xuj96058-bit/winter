"""Configure a replay of a library strategy and organize saved results."""
from datetime import date
from urllib.parse import quote

import streamlit as st

from . import backtest_collections as collections
from . import chat_ui, strategy_library
from .chat_ui import tr


ARCHIVES = "/api/v1/research/archives"
PANEL = "dept-backtest-panel"
KIND = "dept-backtest-kind"
RECORD = "dept-backtest-id"
STRATEGY = "dept-backtest-strategy"
TRASH = "trash"


def stage_run(identifier=None):
    st.session_state["department-strategy-section"] = "backtests"
    st.session_state[PANEL] = "run"
    st.session_state["dept-backtest-destination"] = st.session_state.get(KIND) if identifier is None else None
    if identifier:
        st.session_state[STRATEGY] = identifier


def _browse(message=None, *, category=None, record=None):
    # Apply the new selection before its widgets are rendered on the next run.
    st.session_state["dept-backtest-next"] = (category, record)
    st.session_state[PANEL] = "browse"
    if message:
        st.session_state["strategy_library_notice"] = message
    st.rerun()


def _open(panel, target=None):
    st.session_state[PANEL] = panel
    st.session_state["dept-backtest-action-target"] = target


def _category_names(categories):
    return {**categories, collections.UNCATEGORIZED: tr("未分類", "Uncategorized")}


def _category_actions(action, kind, categories, sources, assignments, deleted):
    if action == "add-category":
        with st.form("dept-backtest-new-category"):
            name = st.text_input(tr("新類別名稱", "New category name"), max_chars=60)
            if st.form_submit_button(tr("儲存類別", "Save category")):
                created = collections.add_category(name, sources)
                _browse(tr("已新增回測類別。", "Backtest category added."), category=created)
    elif action == "delete-category" and kind in categories and st.session_state.get("dept-backtest-action-target") == kind:
        with st.container(border=True):
            count = sum(cat == kind and key not in deleted for key, cat in assignments.items())
            st.write(tr(f"刪除「{categories[kind]}」後，當中的 {count} 筆現有紀錄會移到「未分類」。",
                        f'Deleting “{categories[kind]}” moves its {count} current records to Uncategorized.'))
            if st.button(tr("確認刪除類別", "Confirm category deletion"), key="dept-confirm-delete-category-" + kind):
                collections.delete_category(kind, sources)
                _browse(tr("已刪除類別。", "Category deleted."), category=collections.UNCATEGORIZED)
    else:
        return False
    st.button(tr("取消", "Cancel"), key="dept-cancel-category", on_click=_open, args=("browse",))
    return True


def _run_form(items_fn, categories, sources, default_category):
    from . import department_backtest_runner as runner
    from .strategy_department_page import resolve_strategy_record

    st.subheader(tr("新增策略回測", "New strategy backtest"), anchor=False)
    st.button(tr("返回回測紀錄", "Back to results"), key="dept-backtest-close-run", on_click=_open, args=("browse",))
    removed = strategy_library.removed("strategy")
    active = {key: value for key, value in items_fn().items() if key not in removed}
    items = {key: value for key, value in active.items()
             if value[2].get("draft_configurable") or runner.supports(key, value[2])}
    if not items:
        st.info(tr("策略庫目前沒有可直接回測的策略。可在助手補齊買賣規則，或到「策略庫 → 已移除」重新加入已有策略。",
                   "Complete a strategy’s trading rules in the assistant, or restore one under Strategy library → Removed."))
        return
    if len(active) != len(items):
        remaining = len(active) - len(items)
        st.caption(tr(f"有 {len(items)} 個策略可設定回測。其餘 {remaining} 個項目可在策略庫查看草稿條件或專屬回測。",
                      f"{len(items)} strategies support this form. Open the other {remaining} items in the library for draft requirements or specialist replays."))
    if st.session_state.get(STRATEGY) not in items:
        st.session_state.pop(STRATEGY, None)
    key = st.selectbox(tr("選擇策略", "Select strategy"), list(items), key=STRATEGY,
                       format_func=lambda k: f"{items[k][1][:95]} · {k[-8:]}")
    record = resolve_strategy_record(key, items[key][2])
    options = {d["id"]: d for d in runner.datasets(key, record)}
    if not options:
        st.info(record.get("backtest_unavailable") or runner.unavailable_reason(key, record))
        return
    dataset = st.selectbox(tr("歷史資料集", "Historical dataset"), list(options), key="dept-run-dataset-" + key,
                           format_func=lambda d: tr(options[d]["label"], options[d]["label_en"]))
    info = options[dataset]
    first, last = (date.fromisoformat(info[k]) for k in ("start", "end"))
    st.caption(tr(f"可選回測日期　{first} 至 {last}", f"Available backtest dates　{first} to {last}"))
    if info.get("note"):
        st.info(tr(info["note"], info.get("note_en", info["note"])))
    dest_names = _category_names(categories)
    dest_names = {"": tr("按回測來源分類", "File by result type"), **dest_names}
    with st.form("dept-configured-backtest-" + key + "-" + dataset):
        left, right = st.columns(2)
        start = left.date_input(tr("開始日期", "Start date"), value=date.fromisoformat(info.get("default_start") or str(first)),
                                min_value=first, max_value=last, format="YYYY-MM-DD")
        end = right.date_input(tr("結束日期", "End date"), value=date.fromisoformat(info.get("default_end") or str(last)),
                               min_value=first, max_value=last, format="YYYY-MM-DD")
        cash = st.number_input(tr("初始資金（美元）", "Initial capital (USD)"), min_value=0.01,
                               value=float((record.get("rule_spec") or {}).get("initial_cash", 100000.0)), step=1000.0, format="%.2f")
        left, right = st.columns(2)
        fee = left.number_input(tr("單邊佣金（基點）", "Commission per side (bps)"), min_value=0.0, max_value=100.0,
                                value=float((record.get("rule_spec") or {}).get("commission_bps", 5.0)), step=0.5)
        slip = right.number_input(tr("單邊滑價（基點）", "Slippage per side (bps)"), min_value=0.0, max_value=100.0,
                                  value=float((record.get("rule_spec") or {}).get("slippage_bps", 5.0)), step=0.5)
        st.caption(tr("1 基點 = 0.01%。例如 5 基點佣金，每成交 10,000 美元收取 5 美元。",
                      "1 bp = 0.01%. At 5 bps, a USD 10,000 fill incurs USD 5 in commission."))
        dest = st.selectbox(tr("儲存至類別", "Save to category"), list(dest_names),
                            index=list(dest_names).index(default_category) if default_category in dest_names else 0,
                            format_func=dest_names.get)
        submitted = st.form_submit_button(tr("執行並儲存回測", "Run and save backtest"), type="primary")
    if submitted:
        if start > end:
            st.error(tr("開始日期必須早於或等於結束日期。", "The start date must be on or before the end date."))
            return
        # Archive titles should identify the rule without copying a private chat question into a result header.
        title = (tr("助手策略", "Assistant strategy") + " · " + record["symbol"] + " · " + key[-8:]
                 if record.get("assistant_draft") else items[key][1][:160])
        with st.spinner(tr("正在按所選條件回測…", "Running the selected strategy…")):
            identifier = runner.run(key, record, dataset_id=dataset, start=start.isoformat(), end=end.isoformat(),
                                    initial_cash=cash, commission_bps=fee, slippage_bps=slip, title=title)
        collections.file_record(identifier, dest or None, sources, new_run=True)
        _browse(tr("回測已完成並儲存。", "Backtest completed and saved."), category="", record=identifier)


def _record_actions(action, row, category, categories, sources):
    identifier = row["id"]
    if st.session_state.get("dept-backtest-action-target") != identifier:
        return False
    if action == "delete-record":
        st.write(tr(f"將「{row['title']}」移到「已刪除」？你可以在那裏還原這筆回測。",
                    f'Move “{row["title"]}” to Deleted? You can restore it there.'))
        if st.button(tr("確認刪除紀錄", "Confirm record deletion"), key="dept-confirm-delete-record-" + identifier):
            collections.set_deleted(identifier, True)
            _browse(tr("回測紀錄已移到「已刪除」。", "Backtest moved to Deleted."))
    elif action == "move-record":
        names = _category_names(categories)
        dest = st.selectbox(tr("目標類別", "Destination category"), list(names),
                            index=list(names).index(category), format_func=names.get)
        if st.button(tr("儲存分類", "Save category assignment")):
            collections.file_record(identifier, dest, sources)
            _browse(tr("已更新紀錄的類別。", "Backtest category updated."), category=dest, record=identifier)
    else:
        return False
    st.button(tr("取消", "Cancel"), key="dept-cancel-record", on_click=_open, args=("browse",))
    return True


def _detail(identifier, metric_rows):
    from .results_ui import _continue_archive
    record = chat_ui._api(ARCHIVES + "/" + quote(identifier, safe=""))
    if not record or record.get("id") != identifier:
        st.warning(tr("這個回測版本目前無法讀取。", "This backtest version is unavailable."))
        return
    detail = record["detail"]
    st.subheader(record["title"], anchor=False)
    if settings := detail.get("settings"):
        st.write(tr("初始資金", "Initial capital") + f"　USD {settings['initial_cash']:,.2f}　·　"
                 + tr("單邊佣金", "Commission per side") + f"　{settings['commission_bps']:g} bps　·　"
                 + tr("單邊滑價", "Slippage per side") + f"　{settings['slippage_bps']:g} bps")
        st.caption(tr("資料集", "Dataset") + f"　{settings.get('dataset_label', settings['dataset_id'])}　·　"
                   + tr("要求期間", "Requested period") + f"　{settings['start']} – {settings['end']}")
        if settings.get("note"):
            st.caption(tr(settings["note"], settings.get("note_en", settings["note"])))
        metrics = detail.get("metrics", {})
        with st.container(horizontal=True):
            for label, value in (
                (tr("期末資產淨值", "Ending NAV"), metrics.get("final_nav", metrics.get("ending_nav"))),
                (tr("實付佣金", "Commission paid"), metrics.get("commission", metrics.get("total_commission"))),
                (tr("滑價成本", "Slippage cost"), metrics.get("slippage_cost", metrics.get("total_slippage"))),
            ):
                if value is not None:
                    st.metric(label, f"USD {value:,.2f}")
    if rows := metric_rows(detail):
        st.dataframe(rows, hide_index=True, alt=tr("回測期間、扣費回報與最大回撤", "Backtest windows, net returns and drawdowns"))
    if detail.get("settings") and detail.get("strategy_id"):
        st.caption(tr("核對既有規則、時點及成交，再重跑雙倍成本。重現結果不代表通過樣本外驗證。",
                      "Replay the rule, timing and fills with a double-cost control. Reproduction does not prove out-of-sample validity."))
        if st.button(tr("獨立覆核這次回測", "Audit this backtest"),key="quant-recheck-"+identifier):
            from . import quant_configured
            with st.spinner(tr("正在重播封存規則","Replaying the archived rule")):
                audit = quant_configured.review(identifier)
            status = audit["status"]
            if status == "matched":
                st.success(tr("原始回測已重現","Original backtest matched"))
            else:
                st.warning(tr("證據有限或核對未通過","Insufficient or mismatched evidence"))
            st.json(audit)
    if detail.get("markdown"):
        st.markdown(detail["markdown"])
    with st.expander(tr("規則與完整封存數據", "Rules and archived figures"), on_change="rerun") as expanded:
        if expanded.open:
            st.json(detail, expanded=False)
    st.button(tr("從這次回測追問助手", "Ask the assistant about this backtest"), on_click=_continue_archive,
              args=(record,), key="dept-backtest-ask")


def show_backtests(items_fn, metric_rows):
    if st.toggle(tr("比較研究基準及壓力測試", "Compare research controls and stress tests"),
                 key="dept-quant-controls", help=tr("保留回測清單，查看五套固定策略的驗收結果。",
                    "Keep the archive and inspect the five predefined studies.")):
        from . import quant_ui
        quant_ui.show()
        return
    records = [r for r in chat_ui._api(ARCHIVES) if r["department"] == "策略開發部"]
    sources = {r["kind"] for r in records}
    categories, assignments, deleted = collections.index(records)
    names = {"": tr("全部回測", "All backtests"), **_category_names(categories), TRASH: tr("已刪除", "Deleted")}
    if pending := st.session_state.pop("dept-backtest-next", None):
        category, record_id = pending
        if category is not None:
            st.session_state[KIND] = category
        if record_id and record_id not in assignments:
            st.warning(tr("所選紀錄無法在目前的資料權限下開啟。", "The selected result is unavailable under the current source permissions."))
            st.button(tr("返回回測紀錄", "Back to results"), on_click=_open, args=("browse",))
            return
        if record_id:
            st.session_state[RECORD] = record_id
    action = st.session_state.get(PANEL, "browse")
    if action == "run":
        _run_form(items_fn, categories, sources, st.session_state.get("dept-backtest-destination"))
        return
    if st.session_state.get(KIND) not in names:
        st.session_state.pop(KIND, None)
    kind = st.selectbox(tr("回測類別", "Backtest category"), list(names), format_func=names.get, key=KIND,
                        on_change=_open, args=("browse",))
    with st.container(horizontal=True):
        st.button(tr("新增類別", "Add category"), key="dept-add-category", on_click=_open, args=("add-category",))
        st.button(tr("刪除類別", "Delete category"), key="dept-delete-category", on_click=_open,
                  args=("delete-category", kind), disabled=kind not in categories)
    if _category_actions(action, kind, categories, sources, assignments, deleted):
        return
    choices = {r["id"]: r for r in records if (r["id"] in deleted) == (kind == TRASH)
               and (kind in ("", TRASH) or assignments[r["id"]] == kind)}
    if st.session_state.get(RECORD) not in choices:
        st.session_state.pop(RECORD, None)
    identifier = st.selectbox(tr("回測紀錄", "Backtest record"), list(choices), key=RECORD,
                              format_func=lambda k: " · ".join(str(choices[k][field]) for field in ("title", "as_of")
                                                               if choices[k].get(field)) + " · " + k[-8:],
                              on_change=_open, args=("browse",), placeholder=tr("尚無紀錄", "No records"))
    with st.container(horizontal=True):
        st.button(tr("新增回測", "New backtest"), key="dept-add-record", type="primary", on_click=stage_run)
        if kind == TRASH:
            if st.button(tr("還原紀錄", "Restore record"), disabled=not identifier):
                collections.set_deleted(identifier, False)
                _browse(tr("已還原回測紀錄。", "Backtest restored."), category="", record=identifier)
        else:
            st.button(tr("變更類別", "Move to category"), on_click=_open, args=("move-record", identifier), disabled=not identifier)
            st.button(tr("刪除紀錄", "Delete record"), key="dept-delete-record", on_click=_open,
                      args=("delete-record", identifier), disabled=not identifier)
    if not identifier:
        return
    if not _record_actions(action, choices[identifier], assignments[identifier], categories, sources):
        _detail(identifier, metric_rows)
