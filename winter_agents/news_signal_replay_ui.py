"""Workbench view for archived news, research signals and hypothetical order intents."""
from datetime import date, datetime, timezone
from urllib.parse import quote

import streamlit as st

from . import chat_ui
from .chat_ui import tr
from .vibe_daily_ui import _public_link, _stamp


API = "/api/v1/news-signal-replay"
DEFAULT_DAY = date(2026, 11, 5)


def sector_evidence(rows):
    if not rows:
        return
    with st.expander(tr("板塊決策引用的新聞", "News cited in the sector decision")):
        link = tr("原文", "Source link")
        st.dataframe([
            {tr("標題", "Headline"): row.get("title"), tr("出處", "Publisher"): row.get("publisher") or row.get("source"),
             tr("可用時間", "First available"): _stamp(row.get("available_at")),
             link: _public_link(row.get("url"))} for row in rows],
            hide_index=True, column_config={link: st.column_config.LinkColumn(display_text=tr("開啟原文", "Open source"))},
            alt=tr("每篇板塊證據的標題、來源及可用時間", "Headlines, sources and availability times for the sector decision"))


def _schedule(schedule):
    if schedule.get("auto_managed"):
        from .auto_run_ui import managed_control_link
        managed_control_link("replay_auto_managed")
        return
    with st.expander(tr("每日 RSS 收集後的擬單設定", "Intent settings for daily RSS collection")):
        active = bool(schedule.get("enabled"))
        on, off = tr("已開啟", "on"), tr("已關閉", "off")
        st.caption(tr("每日研究", "Daily research") + " · " + (on if schedule.get("daily_enabled") else off)
                   + "　 /　 RSS · " + (on if schedule.get("feed_enabled") else off))
        st.caption(tr("Winter 運行時，「每日簡報」的每日研究和 RSS 收集都須開啟，才會按排程保存研究擬單。",
                      "While Winter is running, both daily research and RSS collection must be enabled in Daily briefs for scheduled intents to be saved."))
        if schedule.get("last_run_id"):
            st.text(tr("上次排程重播　", "Last scheduled replay  ") + str(schedule["last_run_id"]))
        if schedule.get("last_error"):
            st.warning(str(schedule["last_error"]))
        with st.form("news_signal_schedule"):
            selected = st.toggle(tr("隨每日 RSS 收集寫入擬單", "Save hypothetical intents after daily RSS collection"),
                                 value=active)
            apply = st.form_submit_button(tr("儲存設定", "Save settings"))
        if apply:
            chat_ui._api(API + "/schedule", {"enabled": selected})
            st.rerun()


def _session_window(item):
    """Use the proposal's archived exchange calendar, never today's wall clock."""
    if not item.get("intent"):
        return None
    session = item.get("market_session")
    valid = session.get("valid_before_expiry") if isinstance(session, dict) else None
    if valid is False:
        return "observation"
    if valid is True:
        return "regular"
    return "unknown"


def _record_view(records):
    if not records:
        st.info(tr("所選日期沒有可重播的新聞。", "No archived news was eligible in this period."))
        return
    def label(index):
        event = records[index]["event"]
        return " · ".join(str(item) for item in (event.get("symbol"), event.get("title") or event.get("event_id")) if item)

    windows = [_session_window(item) for item in records]
    labels = {
        None: "—",
        "regular": tr("涵蓋正常時段", "Regular session covered"),
        "observation": tr("僅供觀察", "Observation only"),
        "unknown": tr("時段未能核實", "Session unknown"),
    }
    if any(windows):
        st.caption(tr("擬單有效期", "Proposal windows") + "　·　" + "　·　".join(
            f"{labels[key]} {windows.count(key)}" for key in ("regular", "observation", "unknown")))
    table = []
    for item, window in zip(records, windows):
        event, strategy, risk = item["event"], item["strategy"], item["risk"]
        table.append({
            tr("標的", "Symbol"): event.get("symbol"),
            tr("擬單有效期", "Proposal window"): labels[window],
            tr("新聞", "News"): event.get("title"),
            tr("策略動作", "Strategy action"): _code(strategy.get("action")),
            tr("風控結果", "Risk decision"): _code(risk.get("status")),
            tr("預計股數", "Proposed shares"): risk.get("quantity"),
            tr("參考價（USD）", "Reference (USD)"): risk.get("entry_price"),
            tr("止損（USD）", "Stop (USD)"): risk.get("stop_loss"),
            tr("止盈（USD）", "Target (USD)"): risk.get("take_profit"),
        })
    st.dataframe(table, hide_index=True, alt=tr("新聞擬單的交易時段、策略判斷及歷史風控價位",
                                               "Proposal windows, strategy decisions and historical risk levels"))
    selected = st.selectbox(tr("核對一則新聞", "Inspect a news event"), range(len(records)), format_func=label)
    item = records[selected]
    event, strategy, risk = item["event"], item["strategy"], item["risk"]
    st.text(event.get("title") or event.get("event_id"))
    if windows[selected] == "observation":
        st.warning(tr("擬單在下一次正常開市前到期（含開市當刻），僅供觀察。",
                      "The proposal expires at or before the next regular open. Observation only."))
    elif windows[selected] == "unknown":
        st.caption(tr("未能核實交易所日曆，無法判斷擬單到期前是否涵蓋正常交易時段。",
                      "The exchange calendar could not be verified. Regular session coverage is unknown."))
    if expiry := (item.get("intent") or {}).get("expires_at"):
        st.caption(tr("擬單到期", "Proposal expiry") + " · " + _stamp(expiry))
    if report := event.get("research_report"):
        _research_card(report, risk)
    if (item.get("intent") or {}).get("side") == "sell" and risk.get("manager"):
        st.caption(tr("減持擬單只預留可出售的股數。若交易後仍持有股票，止損適用於剩餘持倉。",
                      "A reduction reserves available shares. Any residual long position carries the protective stop."))
    elif (item.get("intent") or {}).get("side") == "sell":
        st.caption(tr("賣出擬單只預留期初持股。平倉擬單沒有另設止盈止損，預計賣出款項尚未計入現金。",
                      "A sell intent reserves opening shares. It closes the position, so it has no exit targets and generates no cash proceeds."))
    session = item.get("market_session")
    if item.get("intent") and isinstance(session, dict):
        if session.get("state") in ("open", "closed"):
            session_name = (tr("正常交易時段內", "Regular session open") if session["state"] == "open" else
                            tr("正常交易時段外", "Outside regular session"))
            st.caption(tr("擬單建立時", "When proposed") + " · " + session_name)
        if session.get("next_open_at"):
            st.caption(tr("下一次正常開市", "Next regular open") + " · " + _stamp(session["next_open_at"]))
    st.caption(tr("發布", "Published") + " · " + str(event.get("published_at") or "—")
               + "　/　" + tr("可用時間", "First available") + " · " + str(event.get("available_at") or "—"))
    if event.get("event_type") == "weekly_sector_news":
        sector_evidence(event.get("evidence") or [])
    elif source := _public_link(event.get("url")):
        st.link_button(tr("核對新聞原文", "Open original source"), source, icon=":material/open_in_new:")
    if event.get("excerpt"):
        st.text(event["excerpt"])
    facts = [(tr("證據編號", "Evidence ID"), event.get("evidence_id")),
             (tr("事件類型", "Event type"), _code(event.get("event_type"))),
             (tr("報告期間", "Reporting period"), event.get("period")),
             (tr("已披露按年變動（%）", "Reported change YoY (%)"), event.get("observed_pct")),
             (tr("新聞判斷", "News decision"), _code(event.get("reason"))),
             (tr("本機主題標註", "Local topic annotation"), _code(event.get("model_status"))),
             (tr("標註詳情", "Annotation details"), _code(event.get("model_reason")) if event.get("model_status") in ("failed", "unavailable") else None),
             (tr("模型主題", "Model topic"), _code(event.get("topic"))),
             (tr("Qwen 工作指派", "Qwen routing action"), _code(event.get("workflow_action"))),
             (tr("指派狀態", "Routing status"), _code(event.get("workflow_status"))),
             (tr("指派依據", "Routing reason"), _code(event.get("workflow_reason"))),
             (tr("關聯資料編號", "Related evidence IDs"), " · ".join(event.get("related_evidence_ids") or [])),
             (tr("策略依據", "Strategy reason"), _code(strategy.get("reason"))),
             (tr("風控依據", "Risk reason"), _code(risk.get("reason"))),
             (tr("限制條件", "Sizing limits"), "、".join(_code(value) for value in risk.get("limit_reasons") or [])),
             (tr("行情交易日", "Price session"), risk.get("last_session")),
             (tr("行情檔案 SHA-256", "Price archive SHA-256"), (item.get("price_source") or {}).get("sha256")),
             (tr("擬單名義金額（USD）", "Intent notional (USD)"), risk.get("position_value")),
             (tr("估算所需現金（USD）", "Estimated cash required (USD)"), risk.get("estimated_cash_required")),
             (tr("擬單編號", "Intent ID"), (item.get("intent") or {}).get("id")),
             (tr("擬單到期時間（UTC）", "Intent expiry (UTC)"), (item.get("intent") or {}).get("expires_at"))]
    for field, value in facts:
        if value is not None and value != "":
            st.text(f"{field}　{value}")


def _research_card(report, risk):
    from .equity_etfs import FUND_SOURCES
    st.subheader(tr("投資分析部研究結論", "Investment analysis"), anchor=False)
    st.write(report["thesis"])
    facts = [
        (tr("策略判斷", "Strategy view"), _code(report.get("decision"))),
        (tr("證據級別", "Evidence grade"), _code(report.get("evidence_grade"))),
        (tr("研究期間", "Reporting period"), report.get("period")),
        (tr("檢視期限", "Review horizon"), report.get("horizon")),
        (tr("相關股票 ETF", "Related equity ETFs"), " / ".join(report.get("related_etfs") or [])),
        (tr("關聯依據", "Relationship"), report.get("relationship")),
        (tr("重新評估條件", "When to reassess"), report.get("invalidation")),
    ]
    for name, value in facts:
        if value:
            st.text(f"{name}　{value}")
    for ticker in report.get("related_etfs") or []:
        if ticker in FUND_SOURCES:
            st.link_button(tr(f"{ticker} 基金投資範圍", f"{ticker} fund mandate"), FUND_SOURCES[ticker])
    for concern in report.get("risks") or []:
        st.text(tr("風險　", "Risk  ") + concern)
    for row in report.get("contrary_evidence") or []:
        st.text(tr("相反證據　", "Contrary evidence  ") + str(row.get("excerpt") or row.get("title")))
    if receipt := risk.get("manager"):
        st.subheader(tr("風控經理決定", "Risk manager decision"), anchor=False)
        requested, final = receipt.get("requested_weight_pct"), receipt.get("final_weight_pct")
        requested_label = f"{requested:g}%" if requested is not None else "—"
        c1, c2 = st.columns(2)
        c1.metric(tr("經理目標倉位", "Manager target weight"), requested_label)
        c2.metric(tr("擬單後倉位", "Weight if filled"), f"{final:g}%" if final is not None else "—")
        st.write(receipt.get("rationale") or _code(risk["reason"]))
        if receipt.get("stop_atr_multiple") is not None:
            st.text(tr("經理選定止損距離　", "Manager stop distance  ") + f"{receipt['stop_atr_multiple']:g} × ATR(14)")
        if receipt.get("capacity_pct") is not None:
            st.text(tr("採用可交易股數的比例　", "Share of feasible quantity  ") + f"{receipt['capacity_pct']}%")
        data = receipt.get("inputs") or {}
        fields = [("current_weight_pct","原有持倉","Current weight"),
                  ("related_exposure_pct","同板塊其他曝險","Other sector exposure"),
                  ("maximum_feasible_weight_pct","本筆可行上限","Feasible ceiling"),
                  ("loss_budget_pct","單筆風險預算","Risk budget")]
        st.caption(" · ".join(tr(zh, en) + f" {data[key]:g}%" for key, zh, en in fields if data.get(key) is not None))
        if limits := receipt.get("binding_limits"):
            st.text(tr("決定股數的條件　", "Binding limits  ") + " / ".join(_code(v) for v in limits))


def show_managed_research():
    rows = chat_ui._api(API)["runs"]
    current = [r for r in rows if r.get("policy_version") == "news-intent-manager-v2"
               and (r["counts"]["events"] or (r.get("sector") or {}).get("status") == "hold")]
    if not current:
        st.info(tr("尚未有新版研究紀錄。自動運行或歷史重播完成後，可在這裡查看個股及 ETF 的逐筆判斷。",
                   "Stock and ETF decisions appear here after a managed automatic cycle or historical replay."))
        return
    key = st.selectbox(tr("研究批次", "Research run"), range(len(current)),
                       format_func=lambda i: f"{current[i]['start_date']} → {current[i]['end_date']} · {current[i]['id'][:15]}")
    run = chat_ui._api(API + "/" + quote(current[key]["id"], safe=""))
    if (run.get("sector") or {}).get("status") == "hold":
        from .auto_run_ui import _sector
        _sector(run)
    if run["records"]:
        _record_view(run["records"])


def _code(value):
    if not value:
        return ""
    labels = {"buy": ("買入", "Buy"), "sell": ("賣出", "Sell"), "hold": ("觀望", "Hold"),
              "no_action": ("無行動", "No action"), "blocked": ("已阻擋", "Blocked"),
              "approved": ("通過", "Approved"), "proposed": ("已擬單", "Proposed"),
              "not_applicable": ("不適用", "Not applicable"), "not_evaluated": ("未評估", "Not evaluated"),
              "earnings": ("業績與指引", "Earnings"), "company": ("公司消息", "Company"),
              "macro": ("宏觀經濟", "Macro"), "policy": ("政策", "Policy"), "industry": ("行業", "Industry"),
              "market": ("市場", "Markets"), "other": ("其他", "Other"),
              "completed": ("已完成", "Completed"), "failed": ("未完成", "Failed"),
              "unavailable": ("無法使用", "Unavailable"), "not_requested": ("未使用模型", "Model was off"),
              "invalid_labels": ("主題格式無效", "Invalid model output"),
              "unclassified": ("未符合事件規則", "Unclassified"),
              "monthly_net_sales_yoy": ("每月淨銷售額按年變動", "Monthly net sales YoY"),
              "weekly_sector_news": ("每週多來源板塊策略", "Weekly multi-source sector strategy"),
              "quarterly_revenue_yoy": ("季度營收按年變動", "Quarterly revenue YoY"),
              "verify_increase": ("核實增長", "Verify increase"), "verify_decrease": ("核實下降", "Verify decrease"),
              "request_evidence": ("需要補證", "Request evidence"), "monitor": ("繼續觀察", "Monitor"),
              "outside_72h": ("超過 72 小時", "Outside 72 hours"), "expired": ("已逾時", "Expired"),
              "pending_retry": ("等候重試", "Pending retry"),
              "local_model_unavailable": ("本機模型未完成分析", "Local model analysis incomplete"),
              "model_requested_observation_or_conflicting_direction": ("模型要求觀察或與數字方向有分歧", "Model requested observation or disagreed with the verified direction"),
              "no_qualified_event": ("沒有符合策略條件的公告", "No qualifying announcement"),
              "ambiguous_release_period": ("公告月份未能核實", "Ambiguous reporting period"),
              "uncertain_or_negated_evidence": ("原文包含預測、否定或不確定說法", "Forecast, negation or uncertainty in source"),
              "monthly_net_sales_not_verified": ("未能核實每月淨銷售額", "Could not verify monthly sales"),
              "reported_growth_disagrees_with_sales": ("增長率與銷售額不符", "Reported growth disagrees with the sales figures"),
              "stale_when_observed": ("新聞收錄時已超過策略時限", "News was stale when collected"),
              "inside_research_threshold": ("按年變動未達策略門檻", "Annual change below trigger threshold"),
              "verified_monthly_net_sales_threshold": ("已核實每月淨銷售額變動觸及門檻", "Verified monthly sales change triggered the rule"),
              "within_limits": ("符合風控限額", "Within risk limits"),
              "reduce_existing_long": ("減持已有的多頭持倉", "Reduce an existing long position"),
              "no_long_position": ("沒有可供減持的持倉", "No existing long position"),
              "zero_risk_capacity": ("可用風險額度不足一股", "Insufficient capacity for one share"),
              "evidence_outside_cutoff": ("證據於決策截止時尚未可用", "Evidence outside the decision cutoff"),
              "expired_evidence": ("證據已超過有效期", "Evidence expired"),
              "missing_session": ("缺少行情交易日資料", "Missing price session"),
              "stale_price": ("參考行情已逾時", "Stale price"),
              "outside_verified_calendar": ("日期超出已核對的交易所日曆", "Outside verified exchange calendar"),
              "no_enabled_event_rule": ("沒有適用的策略規則", "No applicable event rule"),
              "signal_evidence_mismatch": ("信號與證據不符", "Signal and evidence do not match"),
              "duplicate_event": ("同一事件已產生擬單", "An intent already exists for this event"),
              "outstanding_proposal_for_symbol": ("同一標的已有待處理擬單", "An intent for this symbol is outstanding"),
              "unpriced_opening_holding": ("無法估值期初持股", "Opening holding could not be valued"),
              "missing_evidence": ("缺少可核對原文", "Missing source evidence"),
              "insufficient_history": ("歷史行情不足", "Insufficient price history"),
              "risk_budget": ("單筆風險額度", "Risk budget"), "single_position": ("單一持倉上限", "Single-position limit"),
              "gross_exposure": ("總持倉上限", "Gross exposure limit"), "cash": ("可用現金", "Available cash"),
              "issuer_growth_threshold": ("發行人公布的按年變動觸及策略門檻", "Issuer-reported annual change triggered the rule"),
              "quarterly_revenue_yoy": ("季度營收按年變動", "Quarterly revenue YoY"),
              "quarterly_revenue_yoy_not_verified": ("未能核實季度營收按年變動", "Could not verify quarterly revenue change"),
              "verified_quarterly_revenue_threshold": ("已核實季度營收按年變動觸及門檻", "Verified quarterly revenue change triggered the rule"),
              "busy": ("模型忙碌", "Model busy"), "timeout": ("模型逾時", "Model timed out")}
    labels.update(issuer_reported_revenue_yoy=("已核實季度營收按年變動", "Verified quarterly revenue change"),
                  issuer_primary=("發行人直接披露", "Issuer disclosure"), corroborated_sector=("多來源直接佐證", "Direct sector corroboration"),
                  insufficient=("證據不足", "Insufficient evidence"), manager_target=("經理選定倉位", "Manager target"),
                  risk_manager_unavailable=("風控經理待重試", "Risk manager pending retry"),
                  pending=("待補資料或重試", "Pending data or retry"),
                  risk_manager_insufficient_research=("研究證據不足", "Insufficient research"))
    return tr(*labels[value.lower()]) if isinstance(value, str) and value.lower() in labels else str(value)


def show_replay():
    st.subheader(tr("歷史信號重播", "Historical signal replay"), anchor=False)
    st.caption(tr("用本機新聞及價格檔重建當時可得的信號。股數、止盈及止損均為研究擬單，成交數量為零。",
                  "Replay the information available from local news and price archives. Sizes, stops and targets are hypothetical. No orders are sent."))
    from .investment_research import STOCK_SYMBOLS
    from .news_sector_strategy import UNIVERSE
    from .equity_etfs import THEMATIC_PARENTS
    st.caption(tr("新版核對公司披露的季度營收和 Costco 月度銷售。策略部決定方向及止盈，本地 Qwen 風控經理決定股數和止損。每週 ETF 選擇可在自動運行中查看。",
                  "Managed replay checks issuer revenue and Costco monthly sales. Strategy sets direction and take-profit. The local Qwen risk manager sets size and stop. Automatic mode includes the weekly ETF decisions."))
    managed = st.toggle(tr("使用新版投資分析及風控經理", "Use managed research and sizing"), value=True,
                        key="managed_research_replay")
    now = datetime.now(timezone.utc).date()
    with st.form("news_signal_replay"):
        c1, c2 = st.columns(2)
        start = c1.date_input(tr("開始日期（UTC）", "Start date (UTC)"), value=DEFAULT_DAY, min_value=date(1970, 1, 1), max_value=now)
        end = c2.date_input(tr("結束日期（UTC）", "End date (UTC)"), value=DEFAULT_DAY, min_value=date(1970, 1, 1), max_value=now)
        capital = st.number_input(tr("起始假設現金（USD）", "Hypothetical opening cash (USD)"),
                                  min_value=0.01, max_value=1000000000.0, value=100000.0, format="%.2f")
        with st.expander(tr("起始持股（預設為零）", "Opening holding (defaults to zero)")):
            options = sorted((*STOCK_SYMBOLS, *UNIVERSE, *THEMATIC_PARENTS)) if managed else ["COST", "AAPL", "NVDA"]
            ticker = st.selectbox(tr("起始持倉標的", "Opening holding symbol"), options)
            shares = st.number_input(tr("起始持股數", "Opening shares"), min_value=0, max_value=10000000, value=0, step=1)
        model = st.checkbox(tr("用本機 Qwen 補充新聞主題", "Add local Qwen topic labels"), value=True, disabled=managed,
                            help=tr("本機 GPU 分批處理新聞。交易方向由公告規則計算。",
                                    "The local GPU processes news in batches. Announcement rules determine the signal direction."))
        submit = st.form_submit_button(tr("重播歷史新聞", "Replay archived news"), type="primary")
    if submit:
        if start > end:
            st.error(tr("開始日期須早於或等於結束日期。", "Start date must be on or before end date."))
        else:
            with st.spinner(tr("正在核對歷史來源及計算擬單…", "Checking archived sources and calculating intents…")):
                options = {"start_date": start.isoformat(), "end_date": end.isoformat(), "capital": capital, "use_model": model, "managed": managed}
                if shares:
                    options.update(opening_symbol=ticker, opening_shares=shares)
                result = chat_ui._api(API, options)
            st.session_state["news_signal_run"] = result["id"]
            st.session_state["news_signal_submitted_summary"] = {
                key: result[key] for key in ("id", "start_date", "end_date", "created_at")
            }
    history = chat_ui._api(API)
    _schedule(history["schedule"])
    _history(history["runs"], intents_only=False)


def show_intent_history():
    st.subheader(tr("新聞擬單紀錄", "News-driven proposed orders"), anchor=False)
    st.caption(tr("查看自動運行與歷史重播保存的擬單、新聞原文及行情日期。成交數量為零。",
                  "View proposed orders from automatic runs and historical replays with news sources and price sessions. Filled quantity is zero."))
    _history(chat_ui._api(API)["runs"], intents_only=True)


def _history(rows, *, intents_only):
    summaries = {item["id"]: item for item in rows}
    selection_key = "execution_news_run" if intents_only else "news_signal_run"
    request_key = "auto_requested_execution_run" if intents_only else "auto_requested_news_run"
    if requested := st.session_state.pop(request_key, None):
        if requested not in summaries:
            archived = chat_ui._api(API + "/" + quote(requested, safe=""))
            if archived:
                summaries[requested] = archived
        if requested in summaries:
            st.session_state[selection_key] = requested
    # Replaying identical inputs can return an existing run older than the recent history window.
    submitted = st.session_state.get("news_signal_submitted_summary")
    if submitted and not intents_only:
        summaries.setdefault(submitted["id"], submitted)
    if not summaries:
        st.info(tr("尚未保存重播紀錄。可在「新聞收集部 → 歷史信號重播」產生紀錄。",
                   "No replays saved yet. Open News collection → Historical signal replay to create a record."))
        return
    if st.session_state.get(selection_key) not in summaries:
        default = next(iter(summaries))
        if intents_only:
            default = next((key for key, row in summaries.items() if (row.get("counts") or {}).get("intents", 0)), default)
        st.session_state[selection_key] = default
    def summary_name(key):
        row = summaries[key]
        scope = tr("自動運行", "Automatic run") if row.get("scope") == "auto_run" else tr("歷史重播", "Historical replay")
        if row.get("scope") == "combined_news_backtest":
            scope = tr("板塊與個股同風控回測", "Sector and issuer backtest under common risk limits")
        if row.get("scope") == "managed_research_examples":
            scope = tr("股票與 ETF 研究驗證", "Stock and ETF research verification")
        return f"{scope} · {row['start_date']} → {row['end_date']} · {row.get('created_at', '')} · {key[:16]}"
    selected = st.selectbox(tr("已保存的運行紀錄", "Saved runs"), list(summaries),
                            format_func=summary_name, key=selection_key)
    run = chat_ui._api(API + "/" + quote(selected, safe=""))
    if run.get("scope") == "combined_news_backtest":
        st.caption(tr("此批是歷史擬單。股數按擬單當時的行情計算，回測另以開市價檢查可成交數量。",
                      "These are historical proposals. Quantity uses the reference price. The backtest checks tradable size again at the open."))
    if run.get("scope") == "managed_research_examples":
        st.caption(tr("此批為封存新聞與歷史行情的重建擬單。股數及參考價按該案例的假設帳戶計算。",
                      "This run reconstructs a historical proposal. Its size and reference price use this case's hypothetical account."))
    if missing := (run.get("coverage") or {}).get("missing_stores"):
        st.warning(tr("此次重播缺少資料庫　", "Archive stores missing in this replay  ") + "、".join(missing))
    counts = run["counts"]
    st.caption("　·　".join(f"{tr(zh, en)} {counts[key]}" for key, zh, en in (
        ("events", "事件", "Events"), ("signals", "信號", "Signals"), ("intents", "擬單", "Intents"),
        ("blocked", "風控阻擋", "Risk blocks"), ("no_action", "無行動", "No action"))))
    if counts.get("pending"):
        st.caption(tr("待補資料或重試", "Pending data or retry") + f"　{counts['pending']}")
    st.caption(tr("起始現金", "Starting cash") + f" US$ {run['capital']:,.2f}　 /　"
               + tr("截至窗口結束已預留（UTC）", "Reserved at window end (UTC)") + f" US$ {run['reserved_cash']:,.2f}　 /　"
               + tr("期末可用餘額", "Available at window end") + f" US$ {run['remaining_cash']:,.2f}")
    if run.get("opening_shares"):
        st.caption(tr("起始假設持股", "Hypothetical opening holding") + f" · {run['opening_symbol']} × {run['opening_shares']:,}")
    records = [item for item in run["records"] if item.get("intent")] if intents_only else run["records"]
    if intents_only and not records:
        st.info(tr("此輪沒有產生擬單。新聞收集部保存了逐則判斷原因。",
                   "This run produced no intents. Each event's decision is available in News collection."))
        return
    _record_view(records)
