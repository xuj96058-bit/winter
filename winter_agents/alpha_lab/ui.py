"""Local research console. Rendering never reads prices, fits a model or starts a job."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import re
import sqlite3

import streamlit as st

from . import insights, protocol

STATES = {
    "idle": "待命", "queued": "已排隊", "running": "研究中", "stopping": "正在停止",
    "completed": "已完成", "failed": "未完成", "stopped": "已停止",
}
ACTIVE = {"queued", "running", "stopping"}
MODES = {"daily": "日線選股", "breakout": "五分鐘突破"}
TREES = {"lightgbm": "LightGBM", "xgboost": "XGBoost"}
POLICIES = {"standard": "標準", "buffer": "淨回報門檻與冷卻", "regime": "按市場狀態暫停", "combined": "兩項並用"}
EXTRAS = {"30m": "30 分鐘", "5m": "5 分鐘", "1m": "1 分鐘",
          "xbrl": "財務指標", "form4": "內部人交易", "13f": "機構申報",
          "factors": "擴展因子", "minute_audit": "首分鐘成交核對"}
FILTERS = {
    "momentum": "20 日動量為正才通過公式。",
    "reversion": "過去 5 日回報為負才通過公式。",
    "liquidity": "Amihud 非流動性與 DFA 持續性經標準化及雙曲正切變換，相加為正才通過公式。",
    "discovery": "主要版本直接評分所有合資格事件。另用 Amihud 與 DFA 公式組作比較。",
}
_TABLES = {
    "us_history": "歷史日線", "us_universe": "歷史指數成分", "us_sessions": "交易日曆",
    "us_sip_30m": "SIP 三十分鐘", "us_sip_5m": "SIP 五分鐘", "us_sip_1m": "SIP 一分鐘",
    "xbrl_metrics": "財務指標", "form4": "內部人交易", "reports13f": "13F 申報",
    "holdings13f": "13F 持倉紀錄", "checks13f": "13F 申報核對", "cusip_reference": "CUSIP 對照",
    "us_30m_checks": "三十分鐘行情核對", "us_intraday_checks": "盤中行情核對",
}
_DEFAULT = protocol.DEFAULTS
_ERRORS = (ValueError, OSError, sqlite3.Error, ImportError, RuntimeError)
_SENSITIVE = re.compile(r"sk-|https?://|[\\<>]|bearer |password|token|api[_ -]?key|authorization|\]\(", re.I)


def clean(message, default="無法顯示詳細資料。"):
    if not isinstance(message, str) or not message.strip() or _SENSITIVE.search(message):
        return default
    return " ".join(message.split())[:320]


def _local_time(value):
    hk = timezone(timedelta(hours=8))
    try:
        stamp = (datetime.fromisoformat(value) if isinstance(value, str)
                 else datetime.fromtimestamp(value, hk))
        return stamp.astimezone(hk).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OverflowError, OSError):
        return "—"


def _api():
    from . import service
    return service


def _error(exc):
    note = "未能核對本機研究服務。請重新整理並檢查資料目錄。"
    st.error(clean(str(exc), note) if isinstance(exc, ValueError) else note)


@st.fragment(run_every="5s")
def _watch(run_id):
    if st.session_state.get("cr_page", "alpha") != "alpha":
        return
    try:
        api = _api()
        data = api.status()
        state = data["state"]
        if state not in ACTIVE or data.get("active_id") != run_id:
            st.rerun()
        with st.container(border=True, gap="small"):
            st.progress(max(0., min(1., float(data["progress"]))),
                        text=clean(data.get("message"), STATES[state]))
            with st.container(horizontal=True, vertical_alignment="center"):
                if st.button("停止本次研究", key="alpha_stop_" + str(run_id), icon=":material/stop:",
                             disabled=state == "stopping" or not run_id):
                    api.stop(expected_id=run_id)
                    st.rerun()
                st.caption("每 5 秒更新。停止後保留已使用樣本的登記。")
    except _ERRORS as exc:
        _error(exc)


def _sources(status):
    tables = status.get("inventory", {}).get("tables", {})
    rows = [{"資料": label, "原始筆數": tables[name].get("rows"),
             "最早日期": tables[name].get("start"), "最遲日期": tables[name].get("end")}
            for name, label in _TABLES.items() if name in tables]
    if rows:
        st.dataframe(rows, hide_index=True, alt="金融數據中心各表的整體筆數及日期範圍",
                     column_config={"原始筆數": st.column_config.NumberColumn(format="localized")})
        st.caption("各表的股票、日期及時段可能重疊。開發用量只計入本輪實際選取及通過檢查的紀錄。")
    else:
        st.info("找不到本機金融數據中心的資料清單。已儲存的研究仍可查閱。")
    st.markdown("**本機估計模型**")
    available = set(status.get("available_models", []))
    with st.container(horizontal=True):
        for name in ("ridge", "elastic", "lightgbm", "xgboost"):
            present = name in available
            st.badge(insights.MODELS[name] + ("　可用" if present else "　未偵測到"),
                     color="blue" if present else "gray")
    st.caption("研究期間按美股交易日曆切分。可用日期以所選資料的實際覆蓋及樣本登記為準。")


def policy_label(cfg):
    policy = cfg.get("policy", "standard")
    label = POLICIES[policy]
    if policy in ("buffer", "combined"):
        label += f"（{cfg['buffer_bps']} 基點）"
    return label


def _rules(defaults, daily, horizon):
    policy = st.pills("入場規則", list(POLICIES), required=True, default=defaults["policy"],
                      format_func=POLICIES.get, key="alpha_policy")
    threshold = _DEFAULT["buffer_bps"]
    if policy in ("buffer", "combined"):
        threshold = st.number_input("預測淨回報門檻（基點）", 0, 100, defaults["buffer_bps"],
                                    key="alpha_buffer", width=240)
        cooldown = (f"同股賣出後冷卻 {max(1, min(5, horizon // 2))} 個交易日。" if daily else
                    "同股賣出後當日不再入場。")
        st.caption(f"模型的預測回報扣除成本後須高於 {threshold} 基點。{cooldown}沒有回報預測的對照只套用冷卻期。")
    if policy in ("regime", "combined"):
        st.caption("市場同時偏弱及高波動，或無足夠資料判斷狀態時，暫停新開倉。")
    return policy, threshold


def _launch(status):
    from ..lab_data_sources import sessions
    defaults = st.session_state.get("alpha_defaults", _DEFAULT)
    with st.container(horizontal=True, gap="large"):
        mode = st.segmented_control("研究方式", list(MODES), format_func=MODES.get, required=True,
                                    default=defaults["mode"], key="alpha_mode")
        model = st.segmented_control("主模型", list(TREES), format_func=TREES.get, required=True,
                                     default=defaults["model"], key="alpha_model",
                                     help="開跑前指定用哪一組模型判定結果。其餘模型保留作對照。")
    from_agenda = st.checkbox("首輪參考已儲存的長期研究課題", value=defaults["use_agenda"],
                              key="alpha_agenda", help="只讀取現有課題的結構化欄位，不會向雲端發出請求。")
    theory = defaults["hypothesis"] if from_agenda else st.pills(
        "首輪假設", list(insights.THEORIES), format_func=insights.THEORIES.get,
        required=True, default=defaults["hypothesis"], key="alpha_theory")
    daily = mode == "daily"
    max_symbols = 1024 if daily else 128
    tables = status.get("inventory", {}).get("tables", {})
    if not daily:
        if any(name not in tables for name in ("us_sip_5m", "us_intraday_checks")):
            st.warning("缺少五分鐘報價或盤中行情核對表，暫時無法研究五分鐘突破。")
            return
        st.caption("每半小時檢查一次已完成的五分鐘線，與之前 12 根的最高價比較。")
    lo = date(2005, 1, 3) if daily else date(2016, 1, 4)
    hi = date.today()
    for name in ["us_history", "us_universe"] + ([] if daily else ["us_sip_5m", "us_intraday_checks"]):
        meta = tables.get(name, {})
        lo = max(lo, date.fromisoformat(meta.get("start") or lo.isoformat()))
        hi = min(hi, date.fromisoformat(meta.get("end") or hi.isoformat()))
    if hi <= lo:
        st.warning("所選行情的共同日期不足，請查閱資料來源。")
        return
    first = max(lo, min(hi, date.fromisoformat(defaults["start"])))
    last = min(hi, max(first, date.fromisoformat(defaults["end"])))
    with st.container(horizontal=True, vertical_alignment="bottom"):
        start = st.date_input("研究起日", first, min_value=lo, max_value=hi,
                              key="alpha_start_" + mode, format="YYYY-MM-DD")
        end = st.date_input("研究迄日", last, min_value=lo, max_value=hi,
                            key="alpha_end_" + mode, format="YYYY-MM-DD")
        limit = st.number_input("股票數上限", 8, max_symbols, min(defaults["limit"], max_symbols),
                                key="alpha_limit_" + mode)
    fresh = st.checkbox("只選從未在本時段用過的股票", value=defaults["fresh_only"], key="alpha_fresh")
    if fresh:
        st.caption("連暖機歷史及其他研究部門的舊紀錄一起核對。首輪選股後，各輪沿用同一批股票。"
                   "相同時段另開研究會改選股票，股票可能不足。日期仍然重疊，不能視為獨立驗證。")
    horizon = (st.segmented_control("持有期（交易日）", [1, 5, 10, 20], required=True,
                                    default=defaults["horizon"], key="alpha_horizon") if daily else 5)
    policy, threshold = _rules(defaults, daily, horizon)
    evaluation = dict(mode=mode, horizon=horizon, model=model, policy=policy, buffer_bps=threshold)
    plan = insights.agenda(dict(evaluation, hypothesis="momentum" if from_agenda else theory))
    with st.container(border=True, gap="xsmall"):
        if from_agenda:
            st.caption("從已儲存的研究課題選取可對應的動量、反轉或流動性條件。沒有合適課題時不會啟動。")
            plan["question"] = f"通過既有課題所對應的公式門檻後，再用 {TREES[model]} 篩選能否改善扣費回報？"
        st.markdown("**首輪對照**　·　" + plan["contrast"])
        st.text(plan["question"])
        st.caption(("" if from_agenda else FILTERS[theory]) + plan["experiment"] + plan["falsifier"])
    with st.expander("補充資料、成本與滾動驗證", icon=":material/tune:", key="alpha_advanced"):
        allowed = [k for k in EXTRAS if k != "minute_audit" or not daily]
        chosen = st.pills("補充資料與核對", allowed, format_func=EXTRAS.get, selection_mode="multi",
                          default=[k for k in defaults["extras"] if k in allowed], key="alpha_extras")
        extras = [k for k in allowed if k in chosen]
        st.caption("大股票池加入分鐘線及申報資料會增加運算時間。五分鐘突破已使用五分鐘報價模擬成交。")
        if "factors" in extras:
            st.caption("保留原有特徵，再用已有資料計算擴展因子。每段重新檢查資料覆蓋和重複程度。")
        if "minute_audit" in extras:
            if "us_sip_1m" in tables:
                st.caption("用每個五分鐘區間的首分鐘核對模擬成交。無法核對的交易結果會隔離。")
            else:
                st.warning("找不到一分鐘行情。這次研究無法核對實際成交價，只能作開發診斷。")
        if "xbrl" in extras:
            st.caption("財務指標的公司清單可能帶有事後選樣偏差。模型一旦採用，結果只供探索。")
        a, b, c = st.columns(3)
        cost = a.number_input("來回成本（基點）", 0, 200, defaults["cost_bps"], key="alpha_cost",
                              help="20 基點代表買入及賣出合計 0.20%，是回測假設。")
        top = b.number_input("持倉數上限", 1, 20, defaults["top_k"], key="alpha_top")
        rounds = c.number_input("自主研究輪數", 1, 4, defaults["rounds"], key="alpha_rounds")
        a, b = st.columns(2)
        train = a.number_input("首段訓練交易日", 80, 1260, defaults["train_days"], key="alpha_train")
        folds = b.number_input("向前測試段數", 2, 6, defaults["folds"], key="alpha_folds")
        st.caption("後續輪次按開發結果改動一項研究設定。重用同一批資料不能當作新的獨立驗證。")
    details = f"{rounds} 輪　·　來回成本 {cost} 基點　·　最多持有 {top} 隻　·　{folds} 段向前測試"
    st.caption(details + ("　·　" + "、".join(EXTRAS[k] for k in extras) if extras else ""))
    minimum = train + folds * max(20, 2 + horizon)
    days = sum(1 for _ in sessions("XNYS", start, end)) if start and end and start < end else 0
    valid = days >= minimum and top <= limit
    if not valid:
        st.warning(f"已選 {days} 個交易日，最少需要 {minimum} 日。持倉數也不可超過股票數上限。")
    else:
        st.caption(f"已選 {days:,} 個交易日。啟動後會登記實際使用的股票與時段，"
                   "包括暖機資料。停止後也不能回復為未見樣本。")
        if days * limit > 4_000_000:
            st.warning("若實際股票數乘以交易日超過 400 萬，這輪研究將無法執行。可先降低股票上限。")
    if st.button("開始本機研究", key="alpha_run", icon=":material/play_arrow:",
                 type="primary", disabled=not valid):
        cfg = dict(evaluation, start=start.isoformat(), end=end.isoformat(), hypothesis=theory,
                   cost_bps=cost, top_k=top, limit=limit, rounds=rounds, extras=extras,
                   train_days=train, folds=folds, use_agenda=from_agenda, fresh_only=fresh)
        run_id = _api().start(cfg)
        st.session_state["alpha_pending"] = run_id
        st.session_state.pop("alpha_defaults", None)
        st.rerun()


def _prepare(config, follow):
    # Copy only editable controls, never carry over a background run or cloud settings.
    values = {k: config.get(k, v) for k, v in _DEFAULT.items()}
    values.update({k: follow[k] for k in ("hypothesis", "horizon", "model", "policy") if k in follow})
    st.session_state["alpha_defaults"] = dict(values, rounds=1, use_agenda=False)
    st.session_state["alpha_view"] = "新研究"


def _validate(report):
    if report.get("kind") != "development" or (report.get("gate") or {}).get("passed") is not True:
        return
    if report.get("validated_by"):
        st.caption("此研究已登記獨立驗證。請到研究紀錄查看，不能重複開啟同一組樣本。")
        return
    rid = report["id"]
    with st.expander("一次性獨立驗證", icon=":material/lock:", key="alpha_validation_" + rid):
        cfg = report["config"]
        st.text(insights.agenda(cfg)["contrast"] + "　·　" + policy_label(cfg))
        st.text("先用開發期資料重估已指定的兩個版本，再檢查開發期結束後的 126 個交易日。"
                "只在有足夠未使用樣本時執行，不能重選模型或反覆測試。")
        st.caption("驗證結果不會用於自動選題、調參、升級策略或下單。")
        confirmed = st.checkbox("我明白開啟後會永久登記樣本用途，不能撤銷。", key="alpha_confirm_" + rid)
        if st.button("開始獨立驗證", icon=":material/lock_open:", disabled=not confirmed,
                     key="alpha_validate_" + rid):
            st.session_state["alpha_pending"] = _api().validate(rid)
            st.rerun()


def _verified_rounds(final):
    """Anchor every read-only snapshot to the already verified, completed report."""
    from . import registry
    rid = registry.check_id(final["id"])
    summaries = final["rounds"]
    invalid = "研究輪次、指紋或預先登記不符，已停止顯示這份紀錄。"
    if not 2 <= len(summaries) <= 4:
        raise ValueError(invalid)
    with registry.db() as con:
        rows = con.execute("""SELECT s.n, s.signature, s.body, p.signature AS seal, p.body AS plan
                              FROM stages s LEFT JOIN protocols p USING(id,n)
                              WHERE s.id=? ORDER BY s.n LIMIT 5""", (rid,)).fetchall()
    if len(rows) != len(summaries) or rows[-1]["signature"] != final["signature"]:
        raise ValueError(invalid)
    snapshots = []
    try:
        for n, row in enumerate(rows, 1):
            data, registration = json.loads(row["body"]), json.loads(row["plan"])
            cfg, agenda = data["config"], data["agenda"]
            item = summaries[n - 1]
            if (row["n"] != n or protocol.digest(data) != row["signature"]
                    or protocol.digest(registration) != row["seal"] or data["protocol_hash"] != row["seal"]
                    or data["id"] != rid or registration["id"] != rid or data["kind"] != "development"
                    or data["state"] != "completed" or data["rounds"] != summaries[:n]
                    or registration["config"] != cfg or registration["agenda"] != agenda
                    or registration.get("seal") != final["registration"].get("seal")
                    or any(cfg[k] != item[k] for k in ("hypothesis", "horizon"))
                    or any(cfg[k] != item[k] for k in ("model", "policy") if k in item)
                    or any(agenda[k] != item[k] for k in ("primary", "control"))):
                raise ValueError(invalid)
            snapshots.append(data)
    except (TypeError, ValueError, KeyError, AttributeError):
        raise ValueError(invalid) from None
    # Retain the service's live validation lock on the final report only.
    snapshots[-1] = final
    return snapshots


def _exchange(doc):
    from ..continuous import alpha_exchange
    if not alpha_exchange.usable(doc) or doc.get("engine")!=protocol.engine_hash():
        return
    if not alpha_exchange.options(doc):
        return
    with st.expander("離線 AI 提案", icon=":material/psychology:", key="alpha_ai_"+doc["id"]):
        st.caption("可將下列摘要複製給 AI，請它選擇一項反證實驗。摘要只含開發線索及可選方法，"
                   "不含股票名稱、原始報價、回報數值或驗證資料。Winter 不會自動傳送內容。")
        brief=alpha_exchange.brief(doc)
        st.code(json.dumps(brief,ensure_ascii=False,indent=2),language="json",wrap_lines=True)
        reply=st.text_area("貼上 AI 回傳的 JSON",max_chars=512,key="alpha_reply_"+doc["id"],
                           placeholder='{"source":"…","action":"…"}')
        if not reply.strip():
            return
        try:
            plan=alpha_exchange.preview(doc,reply)
        except ValueError as exc:
            st.warning(clean(str(exc)))
            return
        st.markdown("**提案預覽**")
        st.text(plan["agenda"]["contrast"] + "　·　" + policy_label(plan["config"]))
        st.text(plan["label"]+"。"+plan["agenda"]["experiment"]+plan["agenda"]["falsifier"])
        st.caption("只改一個研究條件，沿用原開發時段、已登記股票及成本，累計搜尋次數。"
                   "按下按鈕才會登記本機研究。")
        if st.button("登記提案並在本機研究一輪",icon=":material/science:",key="alpha_try_"+doc["id"]):
            st.session_state["alpha_pending"]=alpha_exchange.submit(doc["id"],reply)
            st.rerun()


def _review(history, may_run):
    from . import ui_report
    if not history:
        st.caption("暫無已結束的機器學習研究。")
        return
    options = {row["id"]: (f"{_local_time(row.get('created'))}　·　"
                           f"{clean(row.get('title'), '本機研究')}　·　"
                           f"{STATES.get(row.get('state'), '待核對')}　·　{row['id'][-6:]}")
               for row in history}
    selection = st.selectbox("研究紀錄（香港時間）", list(options), format_func=options.get,
                             key="alpha_record")
    chosen = next(row for row in history if row["id"] == selection)
    complete = chosen["state"] == "completed"
    if not complete:
        st.text(clean(chosen.get("message"), "這次研究沒有完成。"))
    if not complete and not chosen.get("readable"):
        return
    report = _api().report(selection)
    if not report or report.get("state") != chosen["state"] or report.get("id") != selection:
        st.warning("本機找不到相符的完整研究報告，請重新整理。")
        return
    if str(report.get("kind", "")).startswith("fusion_"):
        if complete:
            from ..fusion_research.ui import view
            view(report)
        return
    if report.get("kind") in ("position_review", "rights_review"):
        if complete:
            from ..position_review import console as position_view
            from .. import portfolio_viewer
            portfolio_viewer.coverage(report)
            position_view.show(report)
        return
    if report.get("kind") == "regime_review":
        if complete:
            from ..regime_review import console as regime_view
            from .. import portfolio_viewer
            portfolio_viewer.coverage(report)
            regime_view.show(report)
        return
    if report.get("kind") == "portfolio_research":
        from ..phase11 import console as portfolio_view
        if complete:
            from .. import portfolio_viewer
            portfolio_viewer.coverage(report)
            portfolio_view.show(report)
            from ..regime_review import console as regime_view
            regime_view.related(report, history)
            from ..position_review import console as position_view
            position_view.related(report, history)
        else:
            st.warning("組合研究尚未完整結案，不能採用部分績效。")
        return
    if report.get("kind") == "settlement_review":
        from ..settlement_review import console as audit_view
        if complete:
            audit_view.render(report)
            from .. import settlement_risk
            settlement_risk.render(report)
        return
    if report.get("kind") == "selection_study":
        from .phase10 import console
        if complete:
            from ..settlement_review import console as audit_view
            audit_view.pointer(report)
            console.show(report)
        else:
            st.warning("此選股驗證沒有完整結案。")
        return
    if not complete:
        st.caption("下方只顯示中斷前最後一個完整輪次，不能用作獨立驗證。")
    snapshots = []
    current = report
    if (complete and report.get("kind") == "development" and "signature" in report
            and len(report.get("rounds", [])) > 1):
        snapshots = _verified_rounds(report)
        last = len(snapshots)
        labels = {i: f"第 {i} 輪　·　{insights.THEORIES[r['config']['hypothesis']]}"
                     + ("　·　最終結果" if i == last else "")
                  for i, r in enumerate(snapshots, 1)}
        index = st.segmented_control("查看研究輪次", list(labels), required=True, default=last,
                                     format_func=labels.get, key="alpha_round_" + selection)
        current = snapshots[index - 1]
        if index != last:
            st.info(f"正在查閱第 {index} 輪原始紀錄。第 {last} 輪仍為最終結果，歷史輪次只供查閱，"
                    "不能開啟獨立驗證或填入下一題。")
    actionable = may_run and complete and current is report
    legacy = bool(current.get("version") and (current["version"] != protocol.VERSION or
                                             current.get("engine") != protocol.engine_hash()))
    if legacy:
        st.info("這是舊版研究，保留當時的模擬和判斷規則。請查閱新版研究以核對修訂後的結果。")
        actionable = False
    ui_report.show(current, _prepare if actionable else None, snapshots=snapshots, legacy=legacy)
    if actionable:
        _validate(report)
        _exchange(report)


def render():
    try:
        status = _api().status()
        state, ready = status["state"], status.get("ready", False)
        running = state in ACTIVE
        history = [r for r in status.get("history", []) if r.get("state") not in ACTIVE]
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            st.subheader("Phase 11 · 多股票機器學習", anchor=False, width="content")
            st.badge(STATES.get(state, "待核對"), icon=":material/adjust:",
                     color="blue" if running else "orange" if state == "failed" else "gray")
        st.caption("本機歷史研究　·　不使用付費 API　·　不發送訂單　·　開發結果不等於實盤表現")
        if running:
            _watch(status.get("active_id"))
        else:
            if not ready or state in ("failed", "stopped"):
                st.warning(clean(status.get("message"), "請核對資料來源與本機模型。"))
            pending = st.session_state.pop("alpha_pending", None)
            if pending and any(r["id"] == pending for r in history):
                st.session_state["alpha_record"] = pending
                st.session_state["alpha_view"] = "研究紀錄"
        choices = ([] if running or not ready else ["新研究", "選股驗證", "組合研究"]) + (["研究紀錄"] if history else []) + ["資料來源"]
        if st.session_state.get("alpha_view") not in choices:
            st.session_state["alpha_view"] = "研究紀錄" if history else choices[0]
        view = st.segmented_control("機器學習工作區", choices, required=True, key="alpha_view",
                                    label_visibility="collapsed")
        if view == "新研究":
            _launch(status)
        elif view == "選股驗證":
            from .phase10 import console
            console.launch(status)
        elif view == "組合研究":
            from ..phase11 import console as portfolio_view
            from .. import portfolio_viewer
            portfolio_viewer.download()
            portfolio_view.launch(status)
        elif view == "研究紀錄":
            _review(history, ready and not running)
        else:
            _sources(status)
    except _ERRORS as exc:
        _error(exc)
