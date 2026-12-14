"""Department views for long-history research. No simulation, authorization, or brokerage interfaces."""
import sqlite3
import zlib
import streamlit as st

from .chat_ui import tr
from . import strategy_comparison_ui as compare

ERRORS = (ValueError, RuntimeError, OSError, KeyError, TypeError, sqlite3.Error, zlib.error)
STRATEGIES = {k: compare.BOOKS[k] for k in ("high52w", "momentum20")}
DIRECTIONS = {"strongest": ("由高至低", "Highest first"), "weakest": ("由低至高", "Lowest first")}


def stage_risk(study):
    st.session_state.update(workspace="長期風控複核", long_risk_source=study)


def stage_factor(factor_id):
    st.session_state.update(workspace="長期因子比較", long_factor_staged=factor_id)


def _status(status):
    return {"exceeded": tr("超過回撤限額", "Drawdown limit exceeded"),
            "within_limit": tr("回撤在限額內", "Drawdown within limit")}[status]


def _risk_history(reviews):
    from . import long_risk_review as risk
    st.subheader(tr("已保存的長期複核", "Saved long-term reviews"), anchor=False)
    if not reviews:
        st.info(tr("未有長期複核。完成上方的研究複核後，這裡會保存結果。", "There are no long-term reviews yet. Saved reviews will appear here."))
        return
    choices = {r["id"]: f"{tr(*STRATEGIES[r['strategy_key']])} · {_status(r['status'])} · {r['created_at']} · {r['id'][-8:]}" for r in reviews}
    if choice := st.session_state.pop("long_risk_show_id", None):
        if choice in choices:
            st.session_state["long_risk_history_id"] = choice
    key = st.selectbox(tr("選擇複核紀錄", "Review record"), list(choices), format_func=choices.get, key="long_risk_history_id")
    result = risk.load(key)
    limit = result["limit_pct"]
    f1, f2 = result["full_base_drawdown_pct"], result["full_double_drawdown_pct"]
    verdict = _status(result["status"])
    message = tr(f"全期最大回撤為 {f1:.2f}%（一般成本）及 {f2:.2f}%（雙倍成本）。研究限額為 {limit:g}%。",
                 f"Full-period maximum drawdown was {f1:.2f}% at standard costs and {f2:.2f}% at double costs. The research limit is {limit:g}%.")
    (st.warning if result["status"] == "exceeded" else st.info)(message, title=verdict)
    for old in result["legacy"]:
        st.caption(tr(f"原有研究 {old['start']} 至 {old['end']}，共 {old['sessions']} 個交易日，最大回撤 {old['drawdown_pct']:.2f}%。原研究與舊審查均保留。",
                      f"Original study {old['start']} to {old['end']}, {old['sessions']} sessions, maximum drawdown {old['drawdown_pct']:.2f}%. The original study and earlier reviews are preserved."))
    st.dataframe([{tr("回測期間", "Study dates"): f"{r['start']} – {r['end']}", tr("成本情境", "Cost scenario"): tr(*compare.CASES[r["case"]]),
                   tr("交易日", "Sessions"): r["sessions"], tr("扣費回報", "Net return"): f"{r['return_pct']:+.2f}%",
                   tr("最大回撤", "Max drawdown"): f"{r['drawdown_pct']:.2f}%",
                   tr("高峰", "Peak"): (tr("期初", "Initial capital") if r["peak_at_initial"] else r["peak_date"]),
                   tr("谷底", "Trough"): r["trough_date"],
                   tr("限額檢查", "Limit test"): _status("exceeded" if r["exceeds"] else "within_limit")}
                  for r in result["rows"]], hide_index=True, alt=tr("六個期間及兩種成本的回撤複核", "Drawdown review for six periods and two cost scenarios"))
    with st.expander(tr("核對策略版本與原研究", "Trace strategy version and original studies")):
        st.text(tr("複核紀錄", "Review ID") + " · " + result["id"])
        st.text(tr("因子", "Factor") + " · " + result["factor_id"])
        st.text(tr("策略規則 SHA-256", "Rule SHA-256") + " · " + result["rule_sha256"])
        st.text(tr("行情清單 SHA-256", "Price manifest SHA-256") + " · " + result["source_sha256"])
        st.write(tr("以下是同一策略對應的原有因子研究。這次複核另存新紀錄，原研究與過往決定仍然保留。",
                    "These original factor studies belong to the same rule. This review is a separate record. Previous evidence and decisions are preserved."))
        for record in result["legacy"]:
            st.text(f"{record['factor_id']} · {record['start']} – {record['end']} · {record['report_id']}")
        ids = list(dict.fromkeys((r["label"], r["comparison_id"]) for r in result["rows"]))
        for label, rid in ids:
            st.text(label + " · " + rid)


def show_risk():
    if st.toggle(tr("模型風險覆核 · 六組行情驗證","Model review · six market workflows"), key="risk-six"):
        from .evidence_six_report import controls
        from runtime import storage_root
        controls(st,storage_root())
        return
    from .vibe_strategy_hub_ui import show_validation_risk_history
    with st.expander(tr("中文策略樣本外風控紀錄","Walk-forward risk reviews for strategy drafts")):
        show_validation_risk_history()
    from . import long_risk_review as risk
    st.subheader(tr("按長期回測重新審查", "Reassess using long-term backtests"), anchor=False)
    st.caption(tr("風控部核對固定版本的全期與五個對照期間，兩種成本均使用 10% 最大回撤限額。複核只保存研究結論，不開立帳戶或執行交易。",
                  "Risk control checks the full window and five comparison windows against a 10% maximum drawdown limit under both cost scenarios. Reviews save research conclusions without opening an account or executing trades."))
    try:
        reports = sorted(compare._history(), key=lambda r: -r["sessions"])
        if reports:
            index = {r["id"]: r for r in reports}
            staged = st.session_state.get("long_risk_source")
            if staged and staged not in index:
                st.error(tr("轉交的比較紀錄已無法查閱，請返回策略比較重新選擇。", "The submitted study is unavailable. Return to Strategy comparison and select it again."))
            else:
                selected = index[staged or reports[0]["id"]]
                st.caption(tr("來源比較", "Source comparison") + f" · {selected['start']} – {selected['end']} · {selected['id'][-12:]}")
                name = st.segmented_control(tr("選擇複核策略", "Strategy to review"), list(STRATEGIES),
                                            required=True, default="high52w", key="long_risk_strategy", format_func=lambda k: tr(*STRATEGIES[k]))
                if st.button(tr("執行並保存風控複核", "Run and save risk review"), key="long_risk_run", type="primary", icon=":material/policy:"):
                    with st.spinner(tr("核對策略與六份比較紀錄…", "Checking the rule and six comparison records…")):
                        r = risk.review(selected["id"], name)
                    st.session_state["long_risk_show_id"] = r["id"]
                    st.success(tr("複核已保存，相同證據沿用同一份紀錄。", "Review saved. Identical evidence resolves to the same review record."))
        else:
            st.info(tr("未找到原有策略的長期比較，不能建立新複核。", "No long-term strategy comparison is available for a new review."))
        _risk_history(risk.history())
    except ERRORS as exc:
        st.error(tr("無法完成長期風控複核。", "Could not complete the long-term risk review."))
        st.caption(str(exc))
    from . import qqq_study_ui
    qqq_study_ui.show_risk_history()


@st.cache_data(max_entries=2, ttl=120, show_spinner=False)
def _factor_bundle(key):
    from .long_factor_research import load
    return load(key)


def _factor_label(bundle):
    fid = bundle["factor_id"]
    title = (tr("20 日收市價波動", "20-session closing-price volatility") + f" ({fid})"
             if fid == "qlib158_std20" else fid)
    return title + " · " + tr(*DIRECTIONS[bundle["direction"]])


def _matched(a,b):
    def context(x):
        return (x["source"]["sha256"], x["protocol"]["initial_cash"],
                [(p["control_comparison_id"], p["requested_start"], p["requested_end"], p["start"], p["end"], p["sessions"],
                  [(p["scenarios"][k]["commission_bps"],p["scenarios"][k]["slippage_bps"]) for k in compare.CASES])
                 for p in x["periods"]])
    return len(a["periods"]) == len(b["periods"]) == 6 and context(a)==context(b)


def _factor_history():
    from . import long_factor_research as research
    records = research.history()
    if not records:
        st.info(tr("尚未保存長期因子研究。在「執行比較」選擇因子即可開始。", "No long-term factor studies yet. Choose a factor under Run comparison to start."))
        return
    choices = {r["id"]: _factor_label(r) + " · " + r["id"][-8:] for r in records}
    key = st.selectbox(tr("已保存的長期因子研究", "Saved long-term factor study"), list(choices), format_func=choices.get, key="long_factor_history_id")
    b = _factor_bundle(key)
    periods = b["periods"]
    periods_idx = {p["control_comparison_id"]:p for p in periods}
    selected = st.selectbox(tr("研究期間", "Study window"), list(periods_idx), key="long_factor_period_"+key,
                            format_func=lambda i:f"{periods_idx[i]['start']} – {periods_idx[i]['end']} · {periods_idx[i]['sessions']} "+tr("個交易日","sessions"))
    period = dict(periods_idx[selected], protocol=b["protocol"], id=key+"_"+selected)
    name = _factor_label(b)
    labels = {"factor": (name, name), **{k:compare.BOOKS[k] for k in ("momentum20","equal_hold")}}
    st.caption(tr("所選因子", "Selected factor") + " · " + name)
    if len(records)>1:
        other = st.selectbox(tr("並列另一份已保存的因子研究（選填）","Compare another saved factor study (optional)"),
                             [i for i in choices if i!=key], index=None, format_func=choices.get, key="long_factor_peer_"+key,
                             placeholder=tr("只比較目前因子與基準","Compare the selected factor with its benchmarks"))
        if other:
            peer = _factor_bundle(other)
            if _matched(b, peer):
                peer_period = next(p for p in peer["periods"] if p["control_comparison_id"]==selected)
                # Work with new mappings; never change cached evidence.
                period["scenarios"]={k:dict(s,books=dict(s["books"],second_factor=peer_period["scenarios"][k]["books"]["factor"]))
                                     for k,s in period["scenarios"].items()}
                peer_name=_factor_label(peer)
                if peer_name==name:
                    peer_name += " · " + other[-8:]
                labels={"factor":(name,name),"second_factor":(peer_name,peer_name),**{k:compare.BOOKS[k] for k in ("momentum20","equal_hold")}}
                st.caption(tr("兩份研究的行情、六段期間、成本與基準均相符，共用一組基準。","The two studies share the same source, six windows, costs and benchmark records."))
            else:
                st.warning(tr("兩份研究的行情、期間、成本或基準紀錄不同，不能並列。下表只顯示目前因子與基準。","The source, windows, costs or benchmark records differ. The table shows only the selected factor and its benchmarks."))
    compare._summary(period, labels)
    case = st.segmented_control(tr("查看成本情境", "Inspect cost scenario"), list(compare.CASES), required=True, default="base",
                                format_func=lambda k: tr(*compare.CASES[k]), key="long_factor_case")
    compare._curve(period, case, labels)
    day = compare._inspect(period, case, labels)
    if day:
        record = next((r for r in period["rankings"] if r["trade_date"] == day), None)
        if record:
            with st.expander(tr("查看所選日期的因子排名", "Inspect factor scores for the selected date") + " · " + name):
                st.caption(tr("訊號收市日", "Signal close") + " · " + record["signal_date"])
                st.dataframe([{"ETF":r["symbol"],tr("因子分數","Factor score"):r["score"]} for r in record["ranking"]],
                             hide_index=True, alt=tr("訊號收市日全部 11 隻 ETF 的因子排名", "All 11 ETFs ranked at the signal close"))
    with st.expander(tr("核對行情與比較條件", "Check source and comparison rules")):
        st.text(tr("行情來源", "Source") + f" · {b['source']['label']} · {b['source']['start']} – {b['source']['end']}")
        st.text(tr("行情清單 SHA-256", "Price manifest SHA-256") + " · " + b["source"]["sha256"])
        st.text(tr("同期基準比較", "Matched benchmark comparison") + " · "+selected)
        st.text(tr("因子研究紀錄", "Factor study ID")+" · "+key)
        st.caption(tr("每期每組由 100,000 美元開始，收市排名後在下一交易日開市等權買入前三名。基準為 20 日動能及期初等權持有 11 隻 ETF。股息另計、不再投入，期末按收市價計值。",
                      "Each portfolio starts each period at USD 100,000. The top three at the weekly close are traded at equal weights at the next session open. Benchmarks are 20-day momentum and an initial equal-weight hold of all 11 ETFs. Dividends accrue separately and positions are marked at the final close."))


def _factor_run(prefill):
    from . import long_factor_research as research
    from . import vibe_tools_ui as zoo
    with st.spinner(tr("讀取本機因子庫…", "Reading the local factor library…")):
        metas = zoo._catalog()
    if not metas:
        st.info(tr("找不到本機因子庫。", "The local factor catalog is unavailable."))
        return
    if prefill:
        st.session_state.pop("long_factor_pick",None)
        st.session_state["long_factor_filter"] = False
        st.session_state["long_factor_search"] = ""
    with st.container(horizontal=True, vertical_alignment="bottom"):
        query = st.text_input(tr("搜尋因子名稱或代碼", "Search factor name or ID"), key="long_factor_search", max_chars=100, type="search")
        available = st.toggle(tr("只看行情欄位齊全的因子", "Show only factors with available fields"), value=True, key="long_factor_filter")
    items = {m["id"]:m for m in metas if zoo._matches(m,query) and (not available or research.eligibility(m)["eligible"])}
    if not items:
        st.info(tr("找不到符合條件的因子。可放寬篩選或修改搜尋。", "No matching factors. Broaden the filters or edit the search."))
        return
    if prefill in items:
        st.session_state["long_factor_pick"] = prefill
    order = sorted(items, key=lambda k:(k!="qlib158_std20",k))
    id_ = st.selectbox(tr("選擇長期比較因子", "Factor for long-term comparison"), order,
                       format_func=lambda k:zoo._label(items[k]), key="long_factor_pick")
    meta = items[id_]
    zoo.show_guide(id_)
    eligibility = research.eligibility(meta)
    if not eligibility["eligible"]:
        st.warning(tr("這個因子的長期行情欄位不足。", "The long-history archive does not cover this factor.")+" "+", ".join(eligibility["missing"]))
        return
    if id_ == "qlib158_std20":
        st.caption(tr("這個因子把過去 20 個交易日收市價的標準差除以當日收市價；選「由低至高」會取相對波動最低的三隻 ETF。",
                      "This factor divides the standard deviation of 20 closing prices by the current close. Lowest first selects the three ETFs with the lowest relative volatility."))
    st.caption(tr("所需欄位", "Required fields")+" · "+", ".join(meta["columns_required"])+
               tr(f" · 至少 {meta['min_warmup_bars']} 個預熱交易日", f" · Minimum {meta['min_warmup_bars']} warm-up sessions"))
    with st.expander(tr("因子公式", "Factor formula")):
        st.code(meta.get("formula_latex") or id_, language=None, wrap_lines=True)
    order_by = st.segmented_control(tr("因子排名方向", "Factor ranking direction"),list(DIRECTIONS),
                                    default="weakest" if id_=="qlib158_std20" else "strongest", required=True,
                                    key="long_factor_direction_"+id_, format_func=lambda k:tr(*DIRECTIONS[k]))
    st.caption(tr("沿用全期、四個分段及原有四週。佣金與滑價各為 0.05%，雙倍成本各為 0.10%。若預熱資料不足、排名日缺分或 11 隻全部同分，整份研究停止，不會縮短期間。",
                  "Uses the full window, four subperiods and the original four weeks. Commission and slippage are each 0.05% or each 0.10%. Insufficient warm-up, missing scores or an entirely tied ranking stop the study without shortening its windows."))
    if st.button(tr("執行並保存六段因子比較","Run and save six-window comparison"), key="long_factor_run", type="primary", icon=":material/analytics:"):
        with st.spinner(tr("正在核對行情、逐週計算因子並保存六段比較…", "Checking history, calculating weekly scores and saving six comparison windows…")):
            saved = research.run(id_, direction=order_by)
        st.session_state["long_factor_completed"] = saved["id"]
        st.rerun()


def show_factors():
    st.subheader(tr("長期行情與因子庫", "Factor library and long-term prices"), anchor=False)
    st.caption(tr("本機研究使用相同的 11 隻板塊 ETF、六段期間及兩種成本。查看或執行因子比較都不會更新模擬帳戶。", "Local research uses the same 11 sector ETFs, six windows and two cost assumptions. Viewing or running comparisons does not update a paper account."))
    staged = st.session_state.pop("long_factor_staged",None)
    saved = st.session_state.pop("long_factor_completed",None)
    if saved:
        st.session_state.update(long_factor_mode="history", long_factor_history_id=saved)
        st.success(tr("六段研究已保存，相同規則與行情沿用同一份結果。", "All six windows are saved. An identical rule and source reuse the same study."))
    elif staged:
        st.session_state["long_factor_mode"] = "run"
    modes = {"history":tr("已保存的研究","Saved studies"),"run":tr("執行比較","Run comparison")}
    mode = st.segmented_control(tr("因子研究工作", "Factor research task"),list(modes),key="long_factor_mode",required=True,
                                default="history",format_func=modes.get)
    try:
        if mode == "run":
            _factor_run(staged)
        else:
            _factor_history()
    except ERRORS as exc:
        st.error(tr("這次無法完成長期因子比較。", "The long-term factor comparison could not be completed."))
        st.caption(str(exc))
