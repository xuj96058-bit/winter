"""Department views over the collection worker, news inbox and paper risk reviews."""
from datetime import time
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep
from types import SimpleNamespace

import streamlit as st

from .chat_ui import tr
from engine.modules.news.early_winter_news.ui_language import catalog_label


def _section(label, choices, key):
    st.session_state.setdefault(key, next(iter(choices)))
    return st.segmented_control(label, list(choices), required=True,
                                format_func=choices.get, key=key, label_visibility="collapsed")


def _source_schedules():
    from early_winter_news.feeds import load_sources
    from early_winter_news.news_store import NewsStore
    from early_winter_news.scheduler import configure_schedule, list_schedules

    feeds = {source.id: source for source in load_sources()}
    names = {key: catalog_label(feed.name) for key, feed in feeds.items()}
    names.update(investat=tr("Investat 機構研究", "Investat institutional research"), sec=tr("SEC 公司公告", "SEC company filings"))
    with NewsStore() as store:
        schedules = {row["source_id"]: row for row in list_schedules(store)}
        source = st.selectbox(tr("新聞來源", "News source"), list(names), format_func=names.get,
                              key="news_department_source")
        if source in feeds:
            st.caption(feeds[source].url)
        saved = schedules.get(source, {})
        with st.form("news_department_schedule_" + source):
            enabled = st.checkbox(tr("啟用定時收集", "Enable scheduled collection"), value=bool(saved.get("enabled")))
            interval = st.number_input(tr("每隔多少分鐘收集", "Collection interval in minutes"),
                                       min_value=1, max_value=525600, value=int(saved.get("interval_minutes", 60)))
            save = st.form_submit_button(tr("儲存來源排程", "Save source schedule"))
        if save:
            schedules[source] = configure_schedule(store, source, interval, enabled=enabled, owner_managed=True)
            st.success(tr("已儲存此來源的收集排程。", "Collection schedule saved."))
    st.caption(tr("在「Telegram 與推送」啟動新聞服務後，已啟用的來源會按各自間隔收集。",
                  "Start the news service under Telegram and delivery to collect enabled sources at their saved intervals."))
    if schedules:
        rows = [{tr("來源", "Source"): names.get(key, key), tr("啟用", "Enabled"): row["enabled"],
                 tr("間隔（分鐘）", "Minutes"): row["interval_minutes"],
                 tr("下次收集（UTC）", "Next collection (UTC)"): row.get("next_run_at") if row["enabled"] else None,
                 tr("上次結果", "Last outcome"): row.get("last_status")} for key, row in schedules.items()]
        st.dataframe(rows, hide_index=True, alt=tr("各來源的收集排程和執行結果", "Source schedules and collection outcomes"))


def _archive():
    from early_winter_news.delivery_settings import current
    from early_winter_news.news_store import NewsStore
    from early_winter_news.telegram_ui import render_telegram_feed
    from early_winter_news.workbench_ui import render_article

    channel = _section(tr("新聞庫", "News archive"), {"news": tr("新聞與公告", "News and filings"),
                        "channel": tr("Telegram 頻道消息", "Telegram posts")}, "news_department_archive_kind")
    if channel == "channel":
        source = current()["source"]
        if source and source.lstrip("-").isdigit():
            render_telegram_feed(config=SimpleNamespace(chat_id=int(source)), auto_start=False)
        else:
            st.info(tr("在「Telegram 與推送」設定接收頻道，即可查看該頻道已收錄的消息。",
                       "Choose a receiving channel under Telegram and delivery to read its saved posts."))
        return
    query = st.text_input(tr("搜尋已收錄新聞", "Search saved news"), key="news_department_search")
    with NewsStore() as store:
        first = store.search_articles(query=query, limit=10)
        if not first["total"]:
            st.info(tr("沒有符合條件的新聞。", "No matching news items."))
            return
        pages = (first["total"] + 9) // 10
        key = "news_department_archive_page"
        if st.session_state.get("news_department_previous_search") != query:
            st.session_state["news_department_previous_search"] = query
            st.session_state.pop(key, None)
        page = st.number_input(tr("新聞頁碼", "News page"), min_value=1, max_value=pages, key=key)
        result = first if page == 1 else store.search_articles(query=query, limit=10, offset=(page-1)*10)
    st.caption(tr(f"共 {first['total']} 則 · 第 {page} / {pages} 頁", f"{first['total']} items · Page {page} of {pages}"))
    for article in result["items"]:
        render_article(article, key_prefix="news_department_article")


def _start_news(settings, delivery, receiver_token, sender_token):
    from early_winter_news import env
    from early_winter_news.news_service import service_running
    from early_winter_news.notifications import NotificationConfig
    from early_winter_news.telegram_source import TelegramConfig

    worker_env = os.environ.copy()
    if settings["source"]:
        receiver = receiver_token.strip() or worker_env.get("TELEGRAM_BOT_TOKEN", "")
        TelegramConfig(receiver, int(settings["source"]))
        worker_env["TELEGRAM_BOT_TOKEN"] = receiver
    if delivery:
        if not settings["destination"]:
            raise ValueError(tr("請先儲存推送目的頻道。", "Save a delivery channel first."))
        sender = sender_token.strip() or worker_env.get("TELEGRAM_NOTIFY_BOT_TOKEN", "")
        NotificationConfig(sender, int(settings["destination"]))
        worker_env.update(TELEGRAM_NOTIFY_BOT_TOKEN=sender, TELEGRAM_NOTIFY_ENABLED="1")
    engine = Path(__file__).resolve().parents[1] / "engine"
    worker = subprocess.Popen([sys.executable, str(engine / "scripts" / "run_news.py"), "news_service",
                               "--worker" if delivery else "--collect-only", "--department"],
                              cwd=engine, env=worker_env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    deadline = monotonic() + 6
    while monotonic() < deadline and worker.poll() is None:
        if service_running():
            Thread(target=worker.wait, daemon=True, name="news-worker-exit").start()
            return
        sleep(0.1)
    if not service_running():
        if worker.poll() is None:
            worker.terminate()
            worker.wait()
        raise ValueError(tr("新聞服務尚未啟動，請檢查 Bot 連線並重新整理狀態。",
                            "The news service has not started. Check the bot connection and refresh its status."))


def _telegram():
    from early_winter_news import delivery_settings
    from early_winter_news.feeds import load_sources
    from early_winter_news.news_store import NewsStore
    from early_winter_news.news_service import read_status, request_stop, service_running
    from early_winter_news.notifications import feed_subscriptions, save_feed_subscriptions
    saved = delivery_settings.current()
    if "nd_delivery_mode" not in st.session_state:
        st.session_state["nd_loaded_settings"] = saved
    running = service_running()
    modes = {"immediate": tr("即時推送", "Send immediately"), "window": tr("每日指定時段", "Daily delivery window"),
             "paused": tr("暫停推送", "Pause delivery")}
    st.caption(tr("啟用推送服務後，會依設定時段傳送新收錄的 Telegram 消息、已排程的 Investat 文章及你選取的公開來源。",
                  "With delivery running, new Telegram posts, scheduled Investat articles and selected public feeds are sent during the configured hours."))
    with st.form("news_department_telegram_settings"):
        source = st.text_input(tr("Telegram 接收頻道 ID", "Telegram receiving channel ID"), value=saved["source"],
                               disabled=running, placeholder="-100…", key="nd_source_chat")
        dest = st.text_input(tr("Telegram 推送目的頻道 ID", "Telegram delivery channel ID"), value=saved["destination"],
                             disabled=running, placeholder="-100…", key="nd_destination_chat")
        mode = st.selectbox(tr("推送方式", "Delivery mode"), list(modes), index=list(modes).index(saved["mode"]),
                            format_func=modes.get, key="nd_delivery_mode")
        start = st.time_input(tr("每日時段開始（香港時間）", "Daily window start (Hong Kong time)"),
                              time(*divmod(saved["start"],60)), step=60)
        end = st.time_input(tr("每日時段結束（香港時間）", "Daily window end (Hong Kong time)"),
                            time(*divmod(saved["end"],60)), step=60)
        apply = st.form_submit_button(tr("儲存頻道與推送設定", "Save channels and delivery settings"))
    if apply:
        if (source, dest) != (saved["source"], saved["destination"]) and service_running():
            raise ValueError(tr("請先停止新聞服務，再更改頻道。", "Stop the news service before changing channels."))
        saved = delivery_settings.save(source, dest, mode, start.hour*60+start.minute, end.hour*60+end.minute,
                                       expected=st.session_state["nd_loaded_settings"])
        st.session_state["nd_loaded_settings"] = saved
        st.success(tr("已儲存頻道與推送時段。", "Channels and delivery hours saved."))
    names = {feed.id: catalog_label(feed.name) for feed in load_sources()}
    names["sec"] = tr("SEC 公司公告", "SEC filings")
    with NewsStore() as store:
        subscriptions = feed_subscriptions(store.connection)
        if "nd_feed_push" not in st.session_state:
            st.session_state["nd_loaded_feeds"] = subscriptions
        with st.form("nd_feed_push_settings"):
            selected = st.multiselect(tr("推送哪些公開新聞來源", "Public feeds to deliver"), list(names),
                                      default=[k for k in subscriptions if k in names], format_func=names.get, key="nd_feed_push")
            save_feeds = st.form_submit_button(tr("儲存推送來源", "Save delivery sources"))
        if save_feeds:
            save_feed_subscriptions(store.connection, selected, allowed=names, expected=st.session_state["nd_loaded_feeds"])
            st.session_state["nd_loaded_feeds"] = selected
            st.success(tr("已儲存推送來源。服務會從新收錄的文章開始推送。", "Delivery sources saved. Delivery begins with newly collected articles."))
    st.subheader(tr("新聞服務", "News service"), anchor=False)
    if running:
        status = read_status()
        st.write(tr("正在執行 · 更改頻道前請先停止服務。", "Running · Stop the service before changing channels."))
        if status.get("workers"):
            st.dataframe([{tr("工作", "Worker"): name, tr("最近狀態", "Last status"): value.get("status")}
                          for name, value in status["workers"].items() if isinstance(value,dict)], hide_index=True,
                         alt=tr("新聞服務各項工作最近狀態", "Latest status of each news worker"))
        if st.button(tr("停止新聞服務", "Stop news service"), key="nd_stop_worker"):
            request_stop()
            st.info(tr("已要求服務停止，請重新整理狀態。", "Stop requested. Refresh to check the service state."))
    else:
        st.write(tr("目前已停止。", "Stopped."))
        with st.form("nd_start_service"):
            delivery = st.checkbox(tr("收集期間啟用 Telegram 推送", "Enable Telegram delivery during collection"),
                                   value=False)
            receive_token = st.text_input(tr("接收 Bot token（已在本機設定可留空）", "Receiving bot token (optional if configured locally)"),
                                          type="password", key="nd_receiving_bot")
            send_token = st.text_input(tr("推送 Bot token（已在本機設定可留空）", "Sending bot token (optional if configured locally)"),
                                       type="password", key="nd_sending_bot")
            start_worker = st.form_submit_button(tr("啟動新聞服務", "Start news service"))
        if start_worker:
            _start_news(saved, delivery, receive_token, send_token)
            st.rerun()
    st.button(tr("重新整理服務狀態", "Refresh service status"), key="nd_refresh_service")


def show_news_department():
    sections = {"sources": tr("來源與排程", "Sources and schedules"), "events": tr("每日事件", "Daily events"),
                "archive": tr("收集結果", "Collected news"),
                "telegram": tr("Telegram 與推送", "Telegram and delivery"), "briefs": tr("每日簡報", "Daily briefs"),
                "replay": tr("歷史信號重播", "Historical signal replay"), "intents": tr("新聞擬單紀錄", "News order proposals")}
    page = _section(tr("新聞收集部檢視", "News collection view"), sections, "news_department_section")
    try:
        if page == "sources":
            _source_schedules()
        elif page == "events":
            from .daily_news_ui import show_daily_events
            show_daily_events()
        elif page == "archive":
            _archive()
        elif page == "telegram":
            _telegram()
        elif page == "replay":
            from .news_signal_replay_ui import show_replay
            show_replay()
        elif page == "intents":
            from .news_signal_replay_ui import show_intent_history
            show_intent_history()
        else:
            from .vibe_daily_ui import show_daily
            show_daily(department="news")
    except (ValueError, sqlite3.Error, OSError) as exc:
        st.error(str(exc))


def show_risk_department():
    from . import vibe_paper_risk, vibe_paper_ui
    sections = {"limits": tr("風控限額", "Risk limits"), "reviews": tr("策略審查", "Strategy reviews"),
                "etf": tr("ETF 情境試算", "ETF scenarios"),
                "manager": tr("經理逐筆審議", "Manager decisions"),
                "long": tr("長期風控複核", "Long-term review"), "watch": tr("因子監測", "Factor monitoring")}
    page = _section(tr("風控部檢視", "Risk department view"), sections, "risk_department_section")
    try:
        if page == "limits":
            current = vibe_paper_risk.default_limits()
            if "vp_limit_max_capital_usd_default" not in st.session_state:
                st.session_state["risk_department_loaded"] = current
            st.subheader(tr("本機模擬策略的預設限額", "Default limits for local paper strategies"), anchor=False)
            st.caption(tr("新提案使用這組限額。到「策略審查」可檢查個別提案的數值及修改待審版本。",
                          "New proposals use these limits. Open Strategy reviews to inspect a proposal or revise the limits for its review."))
            with st.form("risk_department_defaults"):
                values = vibe_paper_ui.risk_limit_inputs(current, "default")
                save = st.form_submit_button(tr("儲存風控限額", "Save risk limits"), type="primary")
            if save:
                st.session_state["risk_department_loaded"] = vibe_paper_risk.save_default_limits(
                    values, st.session_state["risk_department_loaded"])
                st.success(tr("風控限額已儲存，新提案會套用這組數值。", "Risk limits saved for new proposals."))
        elif page == "etf":
            from .etf_scenario_ui import show_scenario
            show_scenario()
        elif page == "reviews":
            vibe_paper_ui.show_desk(department="risk", section="review")
        elif page == "manager":
            from .news_signal_replay_ui import show_managed_research
            show_managed_research()
        elif page == "long":
            from .long_research_ui import show_risk
            st.markdown(tr("[查看歷史新聞信號的風控計算](?view=news-signal-replay)",
                           "[Review risk calculations for historical news signals](?view=news-signal-replay)"))
            show_risk()
        else:
            from .vibe_decay_watch_ui import show_watch
            show_watch()
    except (ValueError, sqlite3.Error, OSError) as exc:
        st.error(str(exc))
