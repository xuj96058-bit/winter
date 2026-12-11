"""Read and hand off archive-backed daily research in Winter's three departments."""
from datetime import date, datetime, timedelta, timezone
import ipaddress
import sqlite3
from urllib.parse import urlsplit

import streamlit as st

from .chat_ui import tr


def _topic(value):
    labels = {"earnings": ("業績與指引", "Earnings and guidance"), "company": ("公司動態", "Company"),
              "macro": ("宏觀數據", "Macro"), "policy": ("政策與監管", "Policy"),
              "industry": ("行業發展", "Industry"), "market": ("市場價格", "Markets"),
              "other": ("其他／未確定", "Other / uncertain")}
    return tr(*labels.get(value, ("未分類", "Unclassified")))


_HK = timezone(timedelta(hours=8))
_PAGES = {"news": "每日簡報", "analysis": "投資分析", "strategy": "策略待辦"}


def _service():
    from . import vibe_daily
    return vibe_daily


def _stamp(value):
    if not value:
        return "—"
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            return stamp.astimezone(_HK).strftime("%Y-%m-%d %H:%M HKT")
    except (TypeError, ValueError, OverflowError):
        pass
    return str(value)


def _public_link(value):
    if not isinstance(value, str) or any(ord(c) < 33 or c in '\\<>"' for c in value):
        return None
    try:
        p = urlsplit(value)
        host = p.hostname or ""
        if (p.scheme.lower() not in ("https", "http") or p.username is not None or p.password is not None
                or not host or "." not in host or host.endswith((".localhost", ".local", ".internal"))
                or host.rstrip(".").lower() == "localhost"):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            pass
        if p.port not in (None, 80, 443):
            return None
        return value
    except ValueError:
        return None


def _mode(value):
    return {"point_in_time": tr("當時已收錄", "Available at cutoff"),
            "retrospective": tr("事後回顧", "Retrospective")}.get(value, value)


def _goto(department, brief_id, evidence_id=None):
    st.session_state.update(workspace=_PAGES[department], vibe_daily_requested_id=brief_id)
    if evidence_id:
        st.session_state["vd_requested_source"] = evidence_id
    if department == "analysis":
        st.session_state["vibe_daily_open_" + department] = True


def _open_factor(factor_id, brief_id, sector_etf):
    st.session_state.update(workspace="Vibe 因子研究", winter_factor_request=factor_id,
                            vibe_factor_return_brief=brief_id,
                            vibe_daily_factor_origin=dict(brief_id=brief_id, sector_etf=sector_etf, factor_id=factor_id))


def _open_completed(factor_report, brief_id):
    st.session_state.pop("vibe_daily_factor_origin", None)
    st.session_state.pop("winter_factor_request", None)
    st.session_state.update(workspace="Vibe 因子研究", vibe_factor_return_brief=brief_id,
                            zoo_view="history", zoo_history_id=factor_report)


def _counts(report):
    return len(report.get("evidence", [])), len(report.get("candidates", []))


def _summary(report):
    n, c = _counts(report)
    day = report["day"]
    st.subheader(tr(f"{day} 研究簡報", f"Research brief for {day}"), anchor=False)
    st.caption(_mode(report["mode"]) + " · " + tr("研究截止 ", "Research cutoff ") + _stamp(report["as_of"])
               + " · " + tr(f"來源 {n} 則 · 候選標的 {c} 個", f"{n} sources · {c} candidates"))
    st.caption(tr("快報使用截至建立時間的七日新聞。" if report.get("cutoff_kind") == "now" else "每日簡報涵蓋截至早上八時的七日新聞。",
                  "This snapshot uses the seven days through its creation time." if report.get("cutoff_kind") == "now" else
                  "This daily brief covers the seven days through 08:00 Hong Kong time."))
    if report["mode"] == "retrospective":
        st.warning(tr("事後回顧可引用截止時間後才收錄的資料。這份簡報不能用來證明當時可做的決策。",
                      "This retrospective can include sources archived after cutoff. It cannot establish what was known for a decision at the time."))
    coverage = report.get("coverage") or {}
    if missing := coverage.get("missing_stores"):
        st.warning(tr("部分封存來源未能讀取。", "Some archives were unavailable."))
        st.text(" · ".join(map(str, missing)))
    if not n:
        st.info(tr("這個時段的本機封存沒有可引用的資料，因此沒有產生候選標的。可以選其他日期，或在新聞收集部更新公開來源供之後研究使用。",
                   "No eligible source was available in this archive window. No candidates were produced. Choose another day, or refresh public sources in News collection for future briefs."))


def _evidence(report):
    evidence = report.get("evidence", [])
    if not evidence:
        return
    items = {e["id"]: e for e in evidence}
    requested = st.session_state.pop("vd_requested_source", None)
    key = "vd_evidence_" + report["id"]
    if requested in items:
        st.session_state[key] = requested
    def label(i):
        e = items[i]
        return " · ".join(str(v) for v in (e.get("publication_date"), e.get("publisher"), e["title"]) if v)
    st.subheader(tr("逐則核對新聞來源", "Inspect the sources"), anchor=False)
    source_id = st.selectbox(tr("選擇新聞或公告", "Select a news item or filing"), list(items), key=key, format_func=label)
    item = items[source_id]
    with st.container(border=True):
        st.text(item["title"])
        label = next((entry for entry in (report.get("model") or {}).get("labels", [])
                      if entry.get("evidence_id") == source_id), None)
        if label:
            st.badge(tr("本機模型分類 · ", "Local model topic · ") + _topic(label.get("topic")), color="blue")
            service = _service()
            manual = service.reviewed(report["id"]).get(source_id)
            if manual:
                st.badge(tr("人工覆核 · ", "Reviewed topic · ") + _topic(manual), color="green")
            if st.toggle(tr("覆核這則分類", "Review this classification"), key="vd_edit_"+report["id"]+source_id):
                options = ["keep", "earnings", "company", "macro", "policy", "industry", "market", "other"]
                choices = {v: _topic(v) for v in options}
                choices["keep"] = tr("沿用模型分類", "Keep model label")
                chosen = st.selectbox(tr("人工確認的類別", "Reviewed topic"), options,
                    index=options.index(manual) if manual in options else 0,
                    key="vd_choice_"+report["id"]+source_id,
                    format_func=choices.get)
                if st.button(tr("保存覆核", "Save review"), key="vd_save_review_"+report["id"]+source_id):
                    service.review_topic(report["id"], source_id, None if chosen=="keep" else chosen)
                    st.rerun()
                st.caption(tr("覆核獨立保存在本機，原始分類仍可查看，亦不會自動訓練模型。",
                              "The local review preserves the original label and does not retrain the model."))
        date_only = item.get("publication_precision") in ("day", "date", "day_only")
        published = (item.get("publication_date") or "—") if date_only else _stamp(item.get("published_at"))
        st.caption(tr("公布 ", "Published ") + published + " · " + tr("本機收錄 ", "Archived ") + _stamp(item.get("available_at")))
        if item.get("captured_after_cutoff"):
            st.warning(tr("這個來源在研究截止時間後才收錄。", "This source entered the archive after the research cutoff."))
        if excerpt := item.get("excerpt"):
            st.text(excerpt)
        if item.get("matches"):
            matches = [{tr("標的", "Symbol"): m.get("symbol", ""), tr("文中線索", "Matched text"): m.get("term", ""),
                        tr("板塊參照", "Sector proxy"): m.get("sector_etf") or "—"} for m in item["matches"]]
            st.dataframe(matches, hide_index=True, alt=tr("來源中的公司或 ETF 線索", "Companies and ETFs matched in this source"))
        if url := _public_link(item.get("url")):
            st.link_button(tr("在新分頁查看原文", "Read original source in a new tab"), url,
                           icon=":material/open_in_new:", key=key + "_url")
        st.caption(tr("封存紀錄 ", "Archive record ") + str(item.get("reference") or source_id))


def _candidate(report):
    rows = report.get("analysis") or []
    if not rows:
        if report.get("evidence"):
            st.info(tr("尚未建立可追查至來源的公司研究問題。", "No company research question could be linked to the available evidence."))
        return
    st.subheader(tr("投資分析部待核對", "Questions for investment analysis"), anchor=False)
    idx = st.selectbox(tr("選擇候選標的", "Select a research candidate"), range(len(rows)),
                       format_func=lambda i: str(rows[i].get("symbol", "—")),
                       key="vd_candidate_" + report["id"])
    item = rows[idx]
    st.text(tr(item["question"], item.get("question_en") or item["question"]))
    if sector := item.get("sector_etf"):
        st.caption(tr(f"{sector} 是板塊參照。實際持股和價格影響仍需另行核實。",
                      f"{sector} is a sector proxy. Its holdings and any price impact require separate evidence."))
    _source_handoff(report, item, "analysis")


def _source_handoff(report, item, kind):
    refs = set(item.get("evidence_ids") or [])
    links = [e for e in report.get("evidence", []) if e["id"] in refs]
    if not links:
        st.warning(tr("沒有可核對的來源。", "No linked source is available."))
        return
    key = "vd_ref_" + kind + report["id"]
    picked = st.selectbox(tr("支持這個問題的來源", "Sources behind this question"), list(range(len(links))),
                          key=key, format_func=lambda i: links[i]["title"])
    st.button(tr("到新聞收集部核對原文", "Check this source in News collection"), key=key+"_open",
              on_click=_goto, args=("news", report["id"], links[picked]["id"]), icon=":material/article:")


def _strategy(report):
    rows = report.get("strategy") or []
    if not rows:
        if report.get("evidence"):
            st.info(tr("這份簡報沒有可交給因子研究的問題。", "This brief has no question ready for factor research."))
        return
    st.subheader(tr("策略開發部可研究的問題", "Questions for strategy development"), anchor=False)
    idx = st.selectbox(tr("選擇研究問題", "Select a research question"), range(len(rows)),
                       format_func=lambda i: " · ".join(str(v) for v in (rows[i].get("sector_etf"),
                                                                        rows[i].get("factor_id")) if v),
                       key="vd_strategy_" + report["id"])
    row = rows[idx]
    st.text(tr(row["question"], row.get("question_en") or row["question"]))
    _source_handoff(report, row, "strategy")
    if code := row.get("factor_id"):
        st.button(tr("在因子庫查看公式", "Inspect the formula in Alpha Zoo"), on_click=_open_factor,
                  args=(code, report["id"], row["sector_etf"]),
                  key="vd_factor_" + report["id"], icon=":material/analytics:")
    st.caption(tr("開啟因子頁後，可在原有 11 隻 ETF 上比較整套規則。新聞提供研究題目。這個回測未檢驗新聞是否導致價格變動。",
                  "From the catalog, test the rule across all 11 ETFs. The news motivates the question. This comparison does not test whether the news caused a price move."))
    receipts = _service().linked(report["id"])
    if receipts:
        st.subheader(tr("從這份簡報完成的因子比較", "Factor comparisons run from this brief"), anchor=False)
        receipt = st.selectbox(tr("選擇已完成的比較", "Select a completed comparison"), range(len(receipts)),
                               format_func=lambda i: " · ".join((receipts[i]["sector"], _stamp(receipts[i]["created"]),
                                                                 receipts[i]["factor_report"][:16])),
                               key="vd_receipts_" + report["id"])
        st.button(tr("查看已保存的回測結果", "Open saved backtest results"), key="vd_receipt_open_"+report["id"],
                  on_click=_open_completed, args=(receipts[receipt]["factor_report"], report["id"]), icon=":material/monitoring:")


def _market_context(report):
    items = report.get("market_context") or []
    if not items:
        return
    st.subheader(tr("板塊 ETF 行情背景", "Sector ETF market context"), anchor=False)
    st.caption(tr("使用封存行情。下表的資料日可能早於新聞，不能據此推斷新聞對價格的影響。",
                  "Prices are archived and may predate the news. These numbers cannot establish a price response to a news item."))
    stale = [str(r["symbol"]) + " · " + str(r.get("last_session") or "—") for r in items
             if r["status"] == "stale" or (r.get("days_old") is not None and r["days_old"] > 4)]
    if stale:
        st.warning(tr("行情距截止時間超過四個曆日。", "These last sessions precede cutoff by more than four calendar days.") +
                   " " + ", ".join(stale))
    def number(v, fmt):
        return format(v, fmt) if isinstance(v, (int, float)) else "—"
    names = {"available": tr("可用", "Available"), "unavailable": tr("缺少可用資料", "Unavailable"),
             "stale": tr("過往行情", "Stale")}
    st.dataframe([{"ETF": r["symbol"], tr("資料日", "Last session"): r.get("last_session") or "—",
                   tr("行情狀態", "Data status"): names.get(r["status"], r["status"]),
                   tr("收市價（美元）", "Close (USD)"): number(r.get("close"), ",.2f"),
                   tr("五日升跌（%）", "Five-session change (%)"): number(r.get("change_5_sessions_pct"), "+.2f"),
                   tr("成交量／前20日均量", "Volume / prior 20-session mean"): number(r.get("volume_to_prior20"), ".2f")}
                  for r in items], hide_index=True, alt=tr("相關板塊 ETF 的封存行情與可用時間",
                                                         "Archived prices and availability of the relevant sector ETFs"))
    for r in items:
        if r.get("reason") and r["status"] == "unavailable":
            st.text(str(r["symbol"]) + " · " + str(r["reason"]))


def _audit(report):
    stamp = report.get("model") or {}
    status = stamp.get("status", "not_requested")
    routes = {"completed": tr("本機模型已完成", "Local model completed"),
              "not_requested": tr("本輪使用本機規則", "Local rules used"),
              "unavailable": tr("本機模型未就緒", "Local model unavailable"),
              "no_evidence": tr("沒有資料交給模型", "No evidence for the model"),
              "failed": tr("本機模型未完成", "Local model did not complete")}
    st.caption(routes.get(status, status) + " · " + tr("雲端預算 US$0", "Cloud budget US$0"))
    if not st.toggle(tr("查看模型分工與紀錄", "Inspect model use and record details"), key="vd_audit_"+report["id"]):
        return
    with st.container(border=True):
        if stamp.get("model"):
            st.text(stamp["model"])
        if status == "completed" and stamp.get("summary"):
            st.text(stamp["summary"])
        if stamp.get("labels"):
            titles = {e["id"]: e["title"] for e in report["evidence"]}
            st.dataframe([{tr("新聞標題", "Headline"): titles.get(v.get("evidence_id"), v.get("evidence_id")),
                           tr("模型分類", "Model topic"): _topic(v.get("topic"))}
                          for v in stamp["labels"]], hide_index=True,
                         alt=tr("每則新聞的本機模型分類", "Local model topic for each headline"))
            if stamp.get("eligible_count") is not None:
                counts = (len(stamp["labels"]), stamp["eligible_count"])
                st.caption(tr("本機模型已分類 %d / %d 則來源。" % counts,
                              "The local model classified %d of %d eligible sources." % counts))
        if status in ("failed", "unavailable") and stamp.get("reason"):
            reasons = {"busy": tr("本機模型正在處理另一份研究。原文與配對已保存，可稍後再分類。",
                                  "The local model was busy. Sources and matches were saved. Classification can be retried later."),
                       "timeout": tr("本機模型超時，研究來源已保存。", "Local inference timed out. The sources were saved.")}
            st.text(reasons.get(stamp["reason"], stamp["reason"]))
        st.info(tr("跨文件判斷及矛盾證據分析仍待深入研究。這份簡報沒有呼叫付費雲端模型。",
                   "Cross-document judgments and conflicting evidence still need deeper review. No paid cloud model ran for this brief."))
        tasks = (report.get("cloud") or {}).get("tasks") or []
        if tasks:
            states = {"needs_second_source": tr("欠缺獨立發布者佐證", "Needs an independent publisher"),
                      "blocked_budget": tr("零預算，未呼叫雲端", "Zero budget. Cloud not run")}
            st.dataframe([{tr("標的", "Symbol"): task.get("symbol", ""),
                           tr("待研究問題", "Open question"): tr(task["question"], task.get("question_en") or task["question"]),
                           tr("狀態", "Status"): states.get(task.get("state"), task.get("state")),
                           tr("來源數", "Sources"): len(task.get("evidence_ids", []))} for task in tasks],
                         hide_index=True, alt=tr("尚待第二來源或深入分析的研究問題", "Open questions awaiting corroboration or deeper analysis"))
        upstream = report.get("upstream") or {}
        if upstream.get("verified") and upstream.get("version"):
            st.caption(tr("已核對本機上游套件 ", "Verified installed upstream package ") +
                       f"{upstream.get('name', 'Vibe-Trading')} {upstream['version']}")
        st.caption(tr("紀錄編號", "Record ID") + " · " + report["id"])


def _read(service, records, department):
    if not records:
        st.info(tr("尚未有已保存的簡報。前往新聞收集部建立第一份。", "No saved brief yet. Create the first one in News collection."))
        if department != "news":
            st.button(tr("開啟新聞收集部", "Open News collection"), key="vd_empty_nav_"+department,
                      on_click=_goto, args=("news", None))
        return
    labels = {r["id"]: (f"{_stamp(r['as_of'])}" if r.get("cutoff_kind") == "now" and r.get("as_of") else r["day"]) +
              f" · {_mode(r['mode'])} · " +
              tr(f"{r['evidence_count']} 則", f"{r['evidence_count']} sources") + f" · {r['id'][:14]}"
              for r in records}
    requested = st.session_state.pop("vibe_daily_requested_id", None)
    key = "vd_saved_" + department
    if requested and requested not in labels:
        # Also allow a handoff to an older immutable record beyond the history list.
        old = service.load(requested)
        if old and old.get("id") == requested:
            labels[requested] = f"{old['day']} · {_mode(old['mode'])} · {requested[:14]}"
    if requested in labels:
        st.session_state[key] = requested
    selected = st.selectbox(tr("已保存的簡報", "Saved research briefs"), list(labels),
                            key=key, format_func=labels.get)
    report = service.load(selected)
    _summary(report)
    if department == "news":
        _evidence(report)
    elif department == "analysis":
        _candidate(report)
    else:
        _strategy(report)
    if department in ("analysis", "strategy"):
        _market_context(report)
    if len(report.get("evidence", [])) >= 2:
        from .vibe_source_review_ui import open_brief
        st.button(tr("選來源做跨文件複核", "Compare selected sources"), key="vd_review_" + department,
                  on_click=open_brief, args=(selected,))
    with st.container(horizontal=True):
        for dept, zh, en in (("news", "查看新聞來源", "View news sources"),
                             ("analysis", "查看投資分析問題", "View analysis questions"),
                             ("strategy", "查看策略研究問題", "View strategy questions")):
            if department != dept:
                st.button(tr(zh, en), key="vd_nav_" + department + dept, on_click=_goto,
                          args=(dept, selected), icon=":material/arrow_forward:")
    _audit(report)


def _new(service, status):
    today = date.fromisoformat(status["today"])
    hour = status.get("cutoff_hour", 8)
    now = datetime.now(_HK)
    latest = (date.fromisoformat(status["latest_due"]) if status.get("latest_due") else
              today - timedelta(days=1) if now.date() == today and now.hour < hour else today)
    if newest := status.get("latest_available_at"):
        st.caption(tr("封存庫最近收錄 ", "Latest archive intake ") + _stamp(newest))
    with st.form("vd_new_form"):
        day = st.date_input(tr("簡報日期（香港）", "Brief date (Hong Kong)"), value=latest, max_value=latest,
                            min_value=date(2000, 1, 1), key="vd_run_day")
        modes = {k: _mode(k) for k in ("point_in_time", "retrospective")}
        mode = st.segmented_control(tr("資料可用時間", "Source availability"), list(modes),
                                    format_func=modes.get, default="point_in_time", required=True, key="vd_mode")
        st.caption(tr(f"按香港時間 {hour:02d}:00 截止。「當時已收錄」只用截止前已公布並收錄的資料。「事後回顧」可包含較後收錄的歷史原文。",
                      f"Cutoff is {hour:02d}:00 Hong Kong time. The default uses material published and archived by cutoff. Retrospective review can include later captures."))
        m = status.get("model") or {}
        ready = bool(m.get("available"))
        use_model = st.checkbox(tr("讓本機模型分類新聞", "Classify sources with the local model"), disabled=not ready,
                                key="vd_use_model", value=False)
        if ready:
            st.caption(tr("可用本機模型 ", "Available local model ") + str(m.get("model", "")))
        else:
            st.caption(tr("本機模型未就緒，仍可用規則整理來源。雲端預算為零。",
                          "Local rules can organize the sources while the local model is unavailable. The cloud budget is zero."))
        go = st.form_submit_button(tr("建立並保存每日簡報", "Build and save daily brief"), type="primary",
                                   icon=":material/article:", key="vd_build")
        st.caption(tr("剛更新的新聞可能晚於今天八時。用現在的時間建立快報，可查看最新收錄的來源。快報固定採用當時可用資料。",
                      "Newly refreshed news may have arrived after 08:00. Build a current snapshot for the latest sources available now. It always uses point-in-time evidence."))
        instant = st.form_submit_button(tr("按現在時間產生快報", "Build a snapshot as of now"), key="vd_now",
                                        icon=":material/update:")
    if (go and day is not None) or instant:
        with st.spinner(tr("正在核對封存來源及資料時點…", "Checking archived sources and availability…")):
            report = (service.run_now(use_model=bool(ready and use_model)) if instant else
                      service.run(day.isoformat(), mode=mode, use_model=bool(ready and use_model)))
        st.session_state["vibe_daily_requested_id"] = report["id"]
        st.rerun()


def _legacy_schedule_settings(service, status):
    with st.form("vd_schedule_form"):
        enabled = st.checkbox(tr("Winter 運行時自動補做每日研究", "Catch up on daily research while Winter runs"),
                              value=status["enabled"], key="vd_sched_enabled")
        feeds = st.checkbox(tr("自動研究時更新公開 RSS", "Refresh public RSS during scheduled research"),
                            value=status["feed_enabled"], key="vd_sched_feeds")
        ready = bool((status.get("model") or {}).get("available"))
        model = st.checkbox(tr("自動研究時使用本機模型分類", "Use local model topics during scheduled research"),
                            value=bool(ready and status.get("model_enabled")), disabled=not ready, key="vd_sched_model")
        st.caption(tr("首次啟用從最近一期開始，之後最多補做最近七日。只用本機規則或已選用的本機模型。電腦關機或 Winter 關閉時不會更新來源，亦不會補下任何訂單。",
                      "First activation starts with the latest due brief. Later catch-up covers at most seven days, using local rules and the optional local model. With Winter closed or the computer off, feeds cannot refresh and no missed order is submitted."))
        save = st.form_submit_button(tr("保存每日研究設定", "Save daily research settings"), key="vd_save_settings",
                                     icon=":material/save:")
    if save:
        service.set_settings(bool(enabled), feed_enabled=bool(enabled and feeds),
                             model_enabled=bool(enabled and ready and model))
        status = service.status()
        st.success(tr("每日研究設定已保存。", "Daily research settings saved."))
    return status


def _settings(service, status):
    if status.get("auto_managed"):
        from .auto_run_ui import managed_control_link
        managed_control_link("vd_auto_managed")
    else:
        status = _legacy_schedule_settings(service, status)
    if status.get("enabled") and status.get("next_day"):
        st.caption(tr("下一個每日截止日 ", "Next daily cutoff date ") + str(status["next_day"]))
    if status.get("skipped_days"):
        st.caption(tr("已超出補做範圍的日期數 ", "Dates skipped outside the catch-up window ") + str(status["skipped_days"]))
    if status.get("last_result"):
        st.button(tr("查看上次排程簡報", "Open last scheduled brief"), key="vd_last_scheduled",
                  on_click=_goto, args=("news", status["last_result"]))
    if status.get("last_error"):
        st.warning(tr("上次排程未完成。", "The last scheduled run did not finish."))
        st.text(str(status["last_error"]))
    st.subheader(tr("手動更新公開新聞", "Refresh public news"), anchor=False)
    st.caption(tr("按下更新才會連線到已設定的免費公開 RSS。新資料會記下實際收錄時間。",
                  "Refresh connects to the configured free public feeds. New records retain their actual intake time."))
    if st.button(tr("更新公開 RSS", "Refresh public RSS"), key="vd_refresh", icon=":material/refresh:"):
        st.session_state.pop("vd_refresh_result", None)
        with st.spinner(tr("正在更新公開來源…", "Refreshing public sources…")):
            r = service.refresh_feeds()
        st.session_state["vd_refresh_result"] = r
    if result := st.session_state.get("vd_refresh_result"):
        added = result.get("added", 0)
        st.caption(tr(f"這次更新新增 {added} 則。", f"This refresh added {added} items."))
        for feed in result.get("sources", []):
            if feed.get("status") == "ok":
                st.text(str(feed["name"]) + " · " + tr(f"新增 {feed.get('added', 0)} 則", f"{feed.get('added', 0)} added"))
            else:
                st.warning(str(feed["name"]) + " · " + tr("來源未能更新", "Feed unavailable"))
                if feed.get("reason"):
                    st.text(feed["reason"])


def daily_entry(department):
    if department not in ("news", "analysis"):
        raise ValueError("Expected a news or analysis department")
    if st.toggle(tr("開啟每日研究簡報", "Open daily research briefs"), key="vibe_daily_open_"+department):
        show_daily(department=department)


def show_daily(*, department="news"):
    if department not in _PAGES:
        raise ValueError("Unsupported daily research department")
    st.subheader(tr("每日研究", "Daily research"), anchor=False)
    st.caption(tr("從有日期的封存新聞追查公司及板塊，保留可重開的研究紀錄。這裡不會更改策略或交易。",
                  "Follow companies and sectors from dated news sources. Saved briefs can be reopened across departments. Research here cannot change a strategy or place an order."))
    try:
        service = _service()
        records = service.history()
        if department == "news":
            options = {"read": tr("已保存簡報", "Saved briefs"), "create": tr("建立簡報", "Create brief"),
                       "settings": tr("來源與排程", "Sources and schedule")}
            if st.session_state.get("vibe_daily_requested_id"):
                st.session_state["vd_news_view"] = "read"
            st.session_state.setdefault("vd_news_view", "read" if records else "create")
            mode = st.segmented_control(tr("每日研究工具", "Daily research tools"), list(options), key="vd_news_view",
                                        format_func=options.get, required=True)
            if mode == "create":
                _new(service, service.status())
                return
            if mode == "settings":
                _settings(service, service.status())
                return
        _read(service, records, department)
    except (OSError, ValueError, RuntimeError, KeyError, sqlite3.Error) as exc:
        st.error(tr("未能完成這項每日研究操作。", "The daily research action could not be completed."))
        st.text(str(exc))
