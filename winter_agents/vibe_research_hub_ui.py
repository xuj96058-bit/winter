"""Research department pages. Every data fetch and ledger write follows an explicit UI action."""
from datetime import date, timedelta
import hashlib
import sqlite3
import zlib
import streamlit as st
from .chat_ui import tr
from . import vibe_research_hub as hub


def _call(fn,*args,**kwargs):
    try:
        return fn(*args,**kwargs)
    except (ValueError,RuntimeError,OSError,KeyError,IndexError,sqlite3.Error,zlib.error) as exc:
        st.error(tr("未完成操作 / ", "Operation unavailable / ")+str(exc)[:550])
        return None


def _run_label(record):
    names={"blend":tr("策略組合","Strategy blend"),"factor":tr("長期因子","Long-term factor"),
           "extended":tr("擴充因子","Extended factor"),"walk_forward":tr("樣本外驗證","Walk-forward validation")}
    factor=record.get("factor_id") or ", ".join(record.get("factor_ids",[]))
    return " · ".join(s for s in (names.get(record["archive"],record["archive"]),factor,
        f"{record['start']} – {record['end']}" if record.get("start") else "",record["id"][:18]) if s)


def _run_metrics(record):
    if not isinstance(record,dict) or not {"archive","return_pct","sessions","start","end","drawdown_pct"}<=record.keys():return
    rows=[{tr("驗證或交易期間","Evaluation or trading window"):f"{record['start']} – {record['end']}",
           tr("交易日數","Sessions"):record["sessions"],tr("扣費回報","Net return"):f"{record['return_pct']:+.2f}%",
           tr("最大回撤","Maximum drawdown"):f"{record['drawdown_pct']:.2f}%"}]
    if record["archive"]=="walk_forward":
        rows[0].update({tr("雙倍成本回報","Double-cost return"):f"{record['double_cost_return_pct']:+.2f}%",
                        tr("留出段回報","Holdout return"):f"{record['holdout_return_pct']:+.2f}%"})
        st.caption(tr("主結果連接各驗證段及最後留出段，回撤按收市淨值。","The main result chains the evaluation folds and final holdout. Drawdown uses closing NAV."))
    elif record["archive"]=="extended":
        rows[0][tr("每邊成本（基點）","One-way cost (bps)")]=record["fee_bps"]
    st.dataframe(rows,hide_index=True,alt=tr("研究版本的期間及扣費表現","Study version, window and after-cost performance"))


def _source_report():
    editions=_call(hub.archive_reports) or []
    labels={x["id"]:x["week_end"]+" · "+x["title"] for x in editions}
    selected=st.selectbox(tr("Winter 封存研報","Archived Winter report"),list(labels),format_func=labels.get,key="hub_report_pick")
    return _call(hub.archive_report,selected) if selected else None


def show_hypotheses():
    st.subheader(tr("研究假設與反證","Hypotheses and falsification"))
    with st.expander(tr("建立研究假設","Create hypothesis")):
        with st.form("hub_create"):
            title=st.text_input(tr("題目","Title"),max_chars=160)
            thesis=st.text_area(tr("可以檢驗的主張","Testable claim"))
            market=st.text_input(tr("研究範圍","Universe"))
            signal=st.text_input(tr("可觀察訊號","Observable signal"))
            rule=st.text_area(tr("甚麼結果會推翻假設？","Which result would falsify the claim?"))
            if st.form_submit_button(tr("保存假設","Save hypothesis")):
                result=_call(hub.change_hypothesis,"create",title=title,thesis=thesis,universe=market,signal=signal,rule=rule)
                if result:st.success(result["hypothesis_id"])
    items=_call(hub.hypotheses) or []
    if not items:
        st.caption(tr("建立第一個假設後，可以記錄證據及連結 Winter 的歷史回測。","Create a hypothesis to record evidence and link an archived Winter backtest."))
        return
    by={h["hypothesis_id"]:h for h in items}
    key=st.selectbox(tr("研究假設","Hypothesis"),list(by),format_func=lambda k:by[k]["title"],key="hub_hkey")
    h=by[key];st.write(h["thesis"]);st.caption(tr("反證條件 · ","Falsification criterion · ")+h["invalidation_notes"])
    labels=dict(zip(hub.STATUSES,[tr("探索","Exploring"),tr("測試","Testing"),tr("有證據支持","Supported"),tr("已否決","Rejected"),tr("監察","Monitoring")]))
    st.write(tr("狀態","Status"),labels[h["status"]])
    with st.form("hub_change_"+key):
        status=st.selectbox(tr("更新狀態","Update status"),hub.STATUSES,index=hub.STATUSES.index(h["status"]),format_func=labels.get)
        evidence=st.text_area(tr("證據、來源和判斷理由","Evidence, source, and reasoning"))
        if st.form_submit_button(tr("記錄判斷","Record assessment")) and _call(hub.change_hypothesis,"update",key=key,status=status,evidence=evidence):st.rerun()
    runs=_call(hub.backtests) or []
    if runs:
        byrun={r["id"]:r for r in runs}
        rid=st.selectbox(tr("已保存的回測","Saved backtests"),list(byrun),format_func=lambda k:_run_label(byrun[k]),key="hub_run_"+key)
        st.caption(tr("研究版本 · ","Research version · ")+rid)
        _run_metrics(byrun[rid])
        if st.button(tr("連結所選回測","Link selected backtest"),key="hub_link_"+key) and _call(hub.change_hypothesis,"link",key=key,backtest=rid):st.rerun()
    for card in h["run_cards"]:
        st.code(card["run_card_path"])
        _run_metrics(card["metrics"])
        st.json(card["metrics"],expanded=False)
    for fact in h["data_sources"]:st.text(fact)
    with st.expander(tr("假設修訂紀錄","Revision history")):
        st.json([r for r in hub.records("hypothesis_revision") if r["hypothesis_id"]==key],expanded=False)


def _handoff(audit):
    packet=audit["packet"]; caption=tr("抽查跟進","Audit follow-up")
    desc="\n".join(str(p["label"])+" · report "+str(p["reported_value"])+" "+p["unit"]+" · source "+str(p.get("fetched_value","—"))
                     +" · "+str(p.get("reference_date",""))+" "+str(p.get("fetched_source","—")) for p in audit["checks"])
    question=(caption+" · "+packet["title"]+" · "+audit["status"]+"\n"+desc+"\n"+audit["id"])[:3600]
    if packet["source_id"] and not packet["source_id"].startswith("research-report:"):
        def transfer():
            from . import chat_ui
            from urllib.parse import urlsplit
            try:
                if urlsplit(chat_ui.BASE).hostname!="127.0.0.1":raise ValueError("Local Winter service required")
                k="hub_review_thread_"+audit["id"]
                if k not in st.session_state:
                    st.session_state[k]=chat_ui._api("/api/v1/conversations",{"title":question[:65]})["id"]
                cid=st.session_state[k]
                chat_ui._api("/api/v1/jobs",dict(question=question,conversation_id=cid,route="a1",
                            request_id=hashlib.sha256(question.encode()).hexdigest(),
                            options=dict(report_id=packet["source_id"],allow_paid=False)))
                st.query_params["conversation"]=cid
                st.session_state.update(workspace="Agent 對話",agent_conversation_mode="A5",winter_agent_route="a1",
                                        winter_requested_edition=packet["source_id"])
            except (OSError,ValueError,KeyError) as exc:
                st.session_state["hub_handoff_problem"]=str(exc)[:320]
        st.button(tr("送交投資分析經理跟進","Send to the research manager"),on_click=transfer,key="hub_manager_"+audit["id"])
        if problem:=st.session_state.pop("hub_handoff_problem",None):st.error(problem)
    with st.expander(tr("跟進紀錄","Follow-up record")):st.text(question)


def show_audit(*, saved_report=None):
    st.subheader(tr("研報數字抽查","Research report figure audit"))
    mode = "saved" if saved_report else st.radio(tr("報告來源","Report source"),["archive","paste"],format_func=lambda v:tr("Winter 封存研報","Winter archive") if v=="archive" else tr("貼上報告","Paste report"),horizontal=True,key="hub_audit_mode")
    report=_source_report() if mode=="archive" else None
    if saved_report:
        title, text = saved_report["title"], saved_report["body"]
        source = f"research-report:{saved_report['id']}:v{saved_report['version']}"
        st.caption(f"{title} · v{saved_report['version']}")
    elif mode=="archive" and report:
        title,text,source=report["title"],report["markdown"],report["id"]
        st.caption(str(report["week_end"])+" · "+str(report["id"]))
    elif mode=="paste":
        title=st.text_input(tr("報告標題","Report title"),key="hub_title",max_chars=250)
        text=st.text_area(tr("報告內文（Markdown）","Report text (Markdown)"),key="hub_md",max_chars=300000)
        source=""
    else:return
    if st.button(tr("抽取並選樣","Extract and sample"),key="hub_extract"):
        packet=_call(hub.sample,text,title,source)
        if packet:st.session_state["hub_packet"]=packet
    packet=st.session_state.get("hub_packet",{})
    if packet and packet["report_sha256"]==hashlib.sha256(text.strip().encode()).hexdigest() and packet["source_id"]==source and packet["title"]==title.strip():
        st.caption(tr("可辨認數字／抽查數量","Recognized / sampled")+f" · {packet['total']} / {len(packet['sample'])}")
        if not packet["sample"]:st.info(tr("此報告未抽出可核對數字。","No verifiable numbers were extracted."))
        else:
            observations={}
            for p in packet["sample"]:
                k=(source + "_" if saved_report else "")+packet["report_sha256"][:14]+str(p["id"])
                with st.expander(str(p["label"])+" · "+str(p["reported_value"])+" "+p["unit"]):
                    st.text(p["raw_text"])
                    options={"pending":tr("仍待核對","Awaiting verification"),"external":tr("填入獨立來源","Enter source observation")}
                    if report and report.get("evidence"):options["archive"]=tr("從研報的封存市場證據核對","Use archived market evidence")
                    method=st.selectbox(tr("核對方式","Verification method"),list(options),format_func=options.get,key="hub_method_"+k)
                    if method=="archive":
                        evs=[e for e in report["evidence"] if e.get("source_url","").startswith("https://") and any(type(e.get(f)) in (int,float) for f in ("value","change","previous"))]
                        if evs:
                            names={e["id"]:e for e in evs}
                            a=names[st.selectbox(tr("核對指標","Reference metric"),list(names),format_func=lambda i:names[i]["label"]+" · "+i,key="hub_metric_"+k)]
                            f=st.selectbox(tr("來源欄位","Source field"),[i for i in ("value","change","previous") if type(a.get(i)) in (int,float)],key="hub_field_"+k)
                            d=a["start_date"] if f=="previous" else a["end_date"]
                            st.write(a[f],a.get("change_unit" if f=="change" else "unit"),d);st.text(a["source_url"])
                            if st.checkbox(tr("指標、日期和單位一致","Metric, date and units match"),key="hub_match_"+k):
                                observations[p["id"]]=dict(value=a[f],date=d,url=a["source_url"])
                    elif method=="external":
                        value=st.number_input(tr("來源數值（相同單位）","Source figure (same unit)"),value=None,key="hub_value_"+k)
                        url=st.text_input(tr("原始來源網址","Original source URL"),key="hub_source_"+k)
                        day=st.date_input(tr("數字屬於哪一天","Observation date"),max_value=date.today(),key="hub_date_"+k)
                        if value is not None:observations[p["id"]]=dict(value=value,url=url,date=day.isoformat())
            if st.button(tr("保存抽查結論","Save sampled verdict"),key="hub_verdict"):
                audit=_call(hub.audit,packet,observations)
                if audit:st.success(audit["status"])
    saved=_call(hub.records,"audit") or []
    if saved_report:
        saved = [item for item in saved if item.get("packet", {}).get("source_id") == source]
    if saved:
        by={r["id"]:r for r in saved}
        key=st.selectbox(tr("已保存的抽查","Saved audits"),list(by),format_func=lambda k:by[k]["packet"]["title"]+" · "+by[k]["status"]+" · "+k[-6:],key="hub_saved_audit")
        audit=by[key];st.write(tr("已核對／抽查","Verified / sampled"),f"{audit['checked']} / {audit['sampled']}")
        st.json(audit["upstream"],expanded=False);_handoff(audit)


def _present_data(packet):
    st.caption(tr("來源","Source")+" · "+str(packet.get("source","")))
    if "url" in packet:st.link_button(tr("查閱原文","Open source"),packet["url"])
    if "result" in packet:
        st.caption(tr("擷取時間","Retrieved")+" · "+packet["retrieved_at"])
        body=packet["result"].get("data",{})
        for field in ("observations","history","holdings","positions"):
            if isinstance(body.get(field),list) and body[field]:st.dataframe(body[field],hide_index=True)
        st.json(packet["result"],expanded=False)
    elif "observations" in packet:st.dataframe(packet["observations"],hide_index=True);st.caption(packet["vintage"])
    elif "positions" in packet:
        st.write(packet["manager"],packet["as_of"],tr("申報日","Filed"),packet["filing_date"])
        st.caption(tr("以下節錄兩項已披露持倉。","Excerpt of two disclosed positions."))
        st.dataframe(packet["positions"],hide_index=True)
    else:st.json(packet,expanded=True)


def show_data():
    st.subheader(tr("宏觀、機構持倉與中港資金","Macro, institutional holdings and Stock Connect"))
    kinds={"fred":"FRED","13f":tr("美國 13F 持倉","US 13F holdings"),"hkex":tr("滬港通及深港通歷史日報","Historical HKEX Stock Connect"),
           "north":tr("北向近期統計","Recent northbound activity"),"south":tr("南向近期統計","Recent southbound activity"),
           "stockflow":tr("中港個股資金流","China/HK stock flows")}
    kind=st.selectbox(tr("資料集","Dataset"),list(kinds),format_func=kinds.get,key="hub_feed")
    if kind in ("fred","13f","hkex"):
        with st.expander(tr("已核對的歷史樣本","Historical source example")):
            if st.button(tr("讀取歷史樣本","Read historical example"),key="hub_sample_"+kind):
                st.session_state["hub_ex_"+kind]=_call(hub.public_example,kind)
            if p:=st.session_state.get("hub_ex_"+kind):_present_data(p)
    with st.form("hub_public_"+kind):
        if kind=="fred":
            series=st.text_input("FRED series ID","DGS10",max_chars=40).strip().upper()
            start=st.date_input(tr("觀察期起點","Observation start"),date.today()-timedelta(days=90),max_value=date.today())
            end=st.date_input(tr("觀察期終點","Observation end"),max_value=date.today())
            args=dict(series=series,start=start.isoformat(),end=end.isoformat())
            st.caption(tr("公開 CSV 反映擷取時的修訂值。歷史觀察日與當時公布的數值可能不同。","Public CSV observations use the vintage available at retrieval. Values can be revised."))
        elif kind=="13f":
            args=dict(manager=st.text_input(tr("機構名稱或 CIK","Manager name or CIK"),"0001759760"),quarter=st.text_input(tr("季度","Quarter"),"2026Q3"))
            st.caption(tr("按季度及最新可查申報查詢，包含可能在季度結束後公布的修訂。","Quarterly lookup uses filings and amendments available at retrieval."))
        elif kind=="hkex":
            args=dict(date=st.date_input(tr("港交所交易日","HKEX trading date"),date(2026,6,2),max_value=date.today()).isoformat())
            st.caption(tr("北向顯示人民幣成交額；南向以港元計算買入額減賣出額。","Northbound activity uses CNY turnover. Southbound net buying is HKD purchases less sales."))
        else:
            args=dict(days=st.number_input(tr("日數","Lookback days"),1,60,5))
            if kind=="stockflow":args["code"]=st.text_input(tr("市場代碼","Exchange-qualified symbol"),"600519.SH")
        if st.form_submit_button(tr("向公開來源查詢並保存","Fetch public data and save capture")):
            packet=_call(hub.capture,kind,**args)
            if packet:st.success(tr("已保存","Saved")+" · "+packet["id"][:22])
    saved=[r for r in (_call(hub.records,"public_data") or []) if r["kind_name"]==kind]
    if saved:
        by={r["id"]:r for r in saved}
        key=st.selectbox(tr("已保存查詢","Saved captures"),list(by),format_func=lambda k:by[k]["retrieved_at"][:19]+" · "+str(by[k]["query"]),key="hub_capture_"+kind)
        _present_data(by[key])

def show_events():
    from . import vibe_daily_store,sector_history_archive as sectors
    st.subheader(tr("公告後的板塊相對回報","Announcement-window sector-relative returns"))
    st.caption(tr("以公布後第一個收市及其後兩個交易日計算。盤中公布當日的收市對收市回報亦包含公布前的交易。同期其他消息可能影響價格。","Uses the first US close after publication and the following two closes. A same-day close-to-close return includes trading before an intraday release. Other news can affect the window."))
    modes={"example":tr("Honeywell 8-K 歷史例子","Honeywell 8-K example"),"brief":tr("新聞部每日簡報","News department brief"),"manual":tr("輸入公告","Enter announcement")}
    mode=st.radio(tr("事件來源","Event source"),list(modes),format_func=modes.get,horizontal=True,key="hub_event_mode")
    bid=eid=""; asset_hint="HON";benchmark_hint="XLI";second=None
    if mode=="example":
        title="Honeywell · Form 8-K";url="https://www.sec.gov/Archives/edgar/data/773840/000077384026000084/0000773840-26-000084-index.htm";stamp="2026-06-29T06:41:22-04:00"
        second=dict(url="https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2026-399",date="2026-06-10",
                    note="Nasdaq Corporate Actions Alert #399, issued June 10 and subsequently updated, confirms June 29 ex-distribution, spin-off and reverse-split terms.")
        st.warning(tr("Honeywell 同日分拆及合股。計算只涵蓋供應商調整後的 HON 股價相對板塊的變化。股東總回報須另行重建合股後的 HON、獲派的 HONA 股份及零碎股現金。", "Honeywell separated its aerospace business and effected a reverse split. This result uses the provider-adjusted HON price relative to the sector. Shareholder total return requires reconstructing the surviving HON position, distributed HONA shares and any cash in lieu."))
        st.link_button(tr("第二來源 · Nasdaq 公司行動通知","Second source · Nasdaq corporate action notice"),second["url"])
    elif mode=="brief":
        briefs={b["id"]:b for b in vibe_daily_store.history()}
        if not briefs:
            st.info(tr("暫無簡報，請先在新聞部保存。","Save a brief in the news department first."));return
        bid=st.selectbox(tr("簡報","Brief"),list(briefs),format_func=lambda i:briefs[i]["day"]+" · "+i[-7:],key="hub_ebrief")
        items={x["id"]:x for x in vibe_daily_store.load(bid).get("evidence",[]) if x.get("publication_precision") not in ("day","date","day_only") and x.get("published_at") and x.get("url","").startswith("https://")}
        if not items:st.info(tr("這份簡報沒有同時具來源網址與公布時間的事件。","No source in this brief has a usable URL and publication timestamp."));return
        eid=st.selectbox(tr("新聞或公告","News or filing"),list(items),format_func=lambda i:items[i]["title"],key="hub_eitem_"+bid)
        it=items[eid];title,url,stamp=it["title"],it["url"],it["published_at"]
        matched=it.get("matches",[])
        if matched:asset_hint=matched[0].get("symbol","HON");benchmark_hint=matched[0].get("sector_etf","XLI")
    else:
        title=st.text_input(tr("事件名稱","Event name"),key="hub_etitle")
        url=st.text_input(tr("公告來源（HTTPS）","Source announcement (HTTPS)"),key="hub_eurl")
        stamp=st.text_input(tr("公布時間（含時區）","Publication time with UTC offset"),placeholder="2026-06-29T06:41:22-04:00",key="hub_etime")
    if mode!="manual":
        st.write(title,stamp);st.link_button(tr("查看原文","Open original source"),url)
    if mode!="example" and st.checkbox(tr("附第二發布者的核對紀錄","Attach a corroborating source from a second publisher"),key="hub_event_second_"+mode):
        s_url=st.text_input(tr("第二來源網址","Second source URL"),key="hub_event_surl")
        s_day=st.date_input(tr("第二來源公布日","Second source publication date"),max_value=date.today(),key="hub_event_sdate")
        note=st.text_input(tr("該來源確認或質疑甚麼？","What does this source confirm or dispute?"),key="hub_event_snote")
        second=dict(url=s_url,date=s_day.isoformat(),note=note)
    names=_call(hub.event_symbols) or []
    if not names:st.info(tr("沒有已封存股票行情。","No archived equity market data."));return
    cols=st.columns(2)
    asset=cols[0].selectbox(tr("研究標的","Asset"),names,index=names.index(asset_hint) if asset_hint in names else 0,key="hub_event_asset_"+mode+eid)
    benchmark=cols[1].selectbox(tr("板塊基準","Sector benchmark"),sectors.SYMBOLS,index=sectors.SYMBOLS.index(benchmark_hint) if benchmark_hint in sectors.SYMBOLS else 4,key="hub_event_bmark_"+mode+eid)
    end=st.date_input(tr("行情截止日","Market data cutoff"),value=date.today(),max_value=date.today(),key="hub_event_cut")
    if st.button(tr("執行事件研究","Run event study"),key="hub_run_event"):
        if _call(hub.study_event,title,url,stamp,asset,benchmark,cutoff=end.isoformat(),brief_id=bid,evidence_id=eid,corroboration=second):st.success(tr("已保存事件研究","Event study saved"))
    results=_call(hub.records,"event") or []
    if results:
        by={p["id"]:p for p in results}
        yes=st.selectbox(tr("已保存的事件研究","Saved event studies"),list(by),format_func=lambda k:by[k]["asset"]+" · "+by[k]["first_session"]+" · "+by[k]["title"],key="hub_events_saved")
        p=by[yes];st.metric(tr("三日累計異常回報","Three-session cumulative abnormal return"),f"{p['car_pct']:+.2f}%")
        st.dataframe([{"Date":d,tr("相對板塊回報 (%)","Sector-relative return (%)"):value} for d,value in zip(p["sessions"],p["abnormal_pct"])],hide_index=True)
        st.caption(p["asset"]+" / "+p["benchmark"]+" · "+p["published_at"]);st.link_button(tr("事件原文","Event source"),p["url"])
        if p["asset"]=="HON" and p["first_session"]=="2026-06-29":
            st.warning(tr("分拆日的 HON 股價指標只追蹤一家公司的調整股價；完整股東回報仍須還原分派。","This separation-day measure follows the adjusted HON series. Reconstructing shareholder return requires the distributed shares."))
        follow=p.get("corroboration")
        if follow:
            st.caption(follow["date"]+" · "+follow["note"]);st.link_button(tr("查閱第二來源","Read corroborating source"),follow["url"])
        else:
            st.caption(tr("此紀錄的第二來源仍待核對。","Corroborating evidence remains open for this record."))
        def send_event():
            from . import chat_ui
            from urllib.parse import urlsplit
            try:
                if urlsplit(chat_ui.BASE).hostname!="127.0.0.1":raise ValueError("Local Winter service required")
                field="hub_evt_thread_"+p["id"]
                if field not in st.session_state:
                    st.session_state[field]=chat_ui._api("/api/v1/conversations",{"title":p["title"][:65]})["id"]
                cid=st.session_state[field]
                question=(tr("請研究這次公司公告、核對披露及第二來源，並標出未有證據的解釋。","Research this announcement, check the disclosure and corroboration, and identify unsupported interpretations.")
                          +" "+p["asset"]+" · "+p["title"]+" · "+p["published_at"]+"\n"+p["url"]+"\n"+((follow["url"]+" "+follow["note"]) if follow else "Secondary source pending")
                          +"\n"+tr("三個交易日相對板塊的 CAR","Three-session sector-relative CAR")+" "+f"{p['car_pct']:+.3f}% · "+p["id"])
                chat_ui._api("/api/v1/jobs",dict(question=question,conversation_id=cid,route="a1",as_of=p["cutoff"],
                            options=dict(allow_paid=False,research_mode="archive"),request_id=hashlib.sha256(question.encode()).hexdigest()))
                st.query_params["conversation"]=cid
                st.session_state.update(workspace="Agent 對話",agent_conversation_mode="A5",winter_agent_route="a1")
            except (OSError,ValueError,KeyError) as exc:st.session_state["hub_event_job_error"]=str(exc)[:320]
        st.button(tr("送交公司研究跟進","Send event to company research"),on_click=send_event,key="hub_evt_job_"+p["id"])
        if msg:=st.session_state.pop("hub_event_job_error",None):st.error(msg)



