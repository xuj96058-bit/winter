"""Review an immutable proposal, confirm its exact rules and only then run historical research."""
import sqlite3
import zlib
import pandas as pd
import streamlit as st
from .chat_ui import tr


NEW = "__new_idea__"
ERRORS = (ValueError, RuntimeError, OSError, KeyError, TypeError, sqlite3.Error, zlib.error)
ENTRY = {"open_plus_5m": ("美東 09:35，以該五分鐘 K 線開市價計算", "09:35 New York, using the open of that five-minute bar"),
         "open_plus_30m": ("美東 10:00，開市半小時後，以該五分鐘 K 線開市價計算", "10:00 New York, 30 minutes after the session opens, using the open of that five-minute bar"),
         "session_open": ("美東 09:30 開市價", "09:30 New York session opening price")}
EXIT = {"close_minus_5m": ("正常交易日美東 15:55，以該五分鐘 K 線開市價計算", "15:55 New York on a normal session, using the open of that five-minute bar"),
        "session_close": ("正常交易日美東 16:00 收市價", "16:00 New York closing price on a normal session"),
        "next_rebalance": ("下次調倉按新排名調整，期末按收市價計值", "Reallocate at the next rebalance and mark remaining holdings at the final close")}
FREQ = {"daily": ("每日", "Daily"), "weekly": ("每週", "Weekly"), "monthly": ("每月", "Monthly")}
DIR = {"strongest": ("高分優先", "Highest first"), "weakest": ("低分優先", "Lowest first")}
BOOKS = {"blend": ("因子組合", "Factor blend"), "momentum": ("20 日動能", "20-session momentum"),
         "equal": ("全池等權", "Entire pool, equal weight")}
POOLS = {"qqq_holdings": ("QQQ 持股", "QQQ holdings"), "custom": ("自訂美股", "Custom U.S. stocks"),
         "sector": ("11 隻行業 ETF", "11 sector ETFs")}


def stage_idea(text, draft_id=None, *, pool_kind=None, symbols=None):
    """Chat may stage an idea or navigate to a saved draft without writing or confirming anything."""
    st.session_state.update(workspace="中文策略草稿", factor_idea_stage=(text, draft_id, pool_kind, symbols))


def _label(options,key):
    return tr(*options[key]) if key in options else str(key)


def _rows(data,alt):
    if data:
        st.dataframe(data,hide_index=True,alt=alt)


def _pool(spec):
    # Saved versions predating stock research always used sector ETFs.
    return spec.get("pool_kind","sector")


def _symbols_text(symbols):
    return symbols if isinstance(symbols,str) else ", ".join(symbols or [])


def _snapshot(kind, universe, info):
    n=len(universe)
    if kind=="qqq_holdings":
        st.caption(tr("QQQ 持股日期","QQQ holdings as of")+f" · {info.get('as_of','—')} · {info.get('source','—')}")
        st.caption(tr("按這一天的固定持股名單回測，無法還原各交易日的持股變動，可能有倖存者偏差。全池等權的回報也會與 QQQ 基金本身不同。",
                      "The fixed snapshot cannot reproduce changes in historical membership and may introduce survivorship bias. An equally weighted pool also differs from the QQQ fund."))
    title=_label(POOLS,kind)+" · "+tr(f"查看全部 {n} 個代碼",f"Inspect all {n} tickers")
    with st.expander(title,on_change="rerun") as roster:
        if roster.open and info.get("names"):
            _rows([{tr("代碼","Ticker"):sym,tr("發行人","Issuer"):info["names"].get(sym,"")} for sym in universe],title)
        else:
            st.text(_symbols_text(universe))
        if info.get("url"):
            st.text(info["url"])


def _controls(spec):
    n,size=spec["top_k"],len(spec["universe"])
    if spec["mode"]=="day_trade":
        st.caption(tr(f"同期基準為 20 日動能前 {n} 隻及全池 {size} 隻等權。三組採用相同交易時間、資金及成本。",
                      f"Controls select the top {n} by 20-session momentum or hold all {size} at equal weight. All portfolios match timing, capital and costs."))
    else:
        st.caption(tr(f"20 日動能基準每次選 {n} 隻，調倉頻率相同。全池基準在期初等權買入 {size} 隻後持有至期末。",
                      f"The 20-session momentum control selects {n} with matching rebalances. The full-pool control buys all {size} at equal weight and holds to the end."))
    if n==size:
        st.warning(tr("每次都選入全池，因子組合與兩個基準會持有相同標的，無法檢驗排名的選股效果。",
                      "Selecting the whole pool gives the blend and both controls the same holdings. This study cannot test stock selection by rank."))
    periods=spec.get("periods",[])
    if _pool(spec)=="qqq_holdings" and periods and spec.get("pool_info",{}).get("as_of","")>periods[0]["end"]:
        st.caption(tr("持股名單的日期晚於回測期末，選股範圍含有事後資訊。","The holdings snapshot postdates the study window. Universe selection uses hindsight."))
    data=spec.get("market_info") or {}
    if data:
        warmup=data["warmup_sessions"]
        missing=data["missing_count"]
        zero=data["zero_volume_bars"]
        st.caption(tr(f"日線預熱 {warmup} 個交易日。全池缺少 {missing} 根五分鐘 K 線，另有 {zero} 根記錄的成交量為零。",
                      f"Daily warm-up covers {warmup} sessions. Across the pool {missing} five-minute bars are missing and {zero} show zero volume."))
        if missing or zero:
            st.warning(tr("持倉期間如有 K 線缺失或成交量為零，三組都會略過該估值時點，回撤可能偏低。",
                          "While positions are open, all three portfolios skip marks with missing or zero-volume bars. This may understate drawdown."))
        blocked=[time for time,invalid in data.get("blocked_entries",{}).items() if invalid]
        if blocked:
            times=", ".join(sorted(blocked))
            st.caption(tr(f"美東 {times} 在部分股票或交易日沒有可用的成交記錄，此股票池不能在這些時點入場。",
                          f"Some stocks or sessions have no usable trades at {times} New York time. These entry times are unavailable for the whole pool."))


def _has_sources(spec):
    src=spec.get("sources",{})
    kind=_pool(spec)
    if kind=="sector":
        return src.get("daily") and (spec["mode"]!="day_trade" or src.get("intraday"))
    return kind in POOLS and src.get("market") and (kind!="qqq_holdings" or src.get("holdings"))


def _sources(spec):
    periods=spec.get("periods",[])
    if periods:
        title=tr("回測期間", "Research windows")
        with st.expander(f"{title} · {len(periods)}"):
            _rows([{tr("期間","Window"):r["label"], tr("預定起日","Requested start"):r["start"],
                    tr("預定迄日","Requested end"):r["end"]} for r in periods],title)
            for k,v in spec.get("sources",{}).items():
                st.text(f"{k} SHA-256 · {v}")


def _describe(draft):
    st.caption(tr("草稿編號","Draft ID")+" · "+draft["id"])
    if draft.get("questions"):
        st.warning(tr("請補充下列條件，再生成草稿。", "Clarify these conditions before generating a new draft."))
        for q in draft["questions"]: st.write("• "+str(q))
    spec=draft.get("spec") or {}
    if not spec.get("factors"):
        return False
    n=spec.get("top_k")
    size=len(spec.get("universe") or [])
    if type(n) is not int or not 1<=n<=size:
        if not draft.get("questions"):
            st.warning(tr(f"請將選股數量設為 1 至 {size} 隻，再生成草稿。",f"Choose between 1 and {size} symbols and generate a new draft."))
        return False
    intraday=spec.get("mode")=="day_trade"
    st.subheader(tr("日內交易草稿","Day-trade draft") if intraday else tr("持倉輪動草稿","Rotation draft"),anchor=False)
    st.caption(tr("系統按描述中的主題挑選本機因子。下列比重用來合成排名，入選標的會等權配置。",
                  "The local proposal maps themes in the idea to catalog factors. The weights combine their rankings. The selected holdings receive equal allocations."))
    _rows([{tr("因子","Factor"):f.get("name") or f["id"], tr("代碼","ID"):f["factor_id"],
            tr("組合比重","Score weight"):f"{f['weight_pct']:g}%",tr("排名方向","Ranking direction"):_label(DIR,f["direction"]),
            tr("選用原因","Reason"):f.get("reason","")} for f in spec["factors"]],tr("因子組合、排名方向及權重","Selected factors, ranking directions and weights"))
    asset=tr("行業 ETF ","sector ETFs") if _pool(spec)=="sector" else tr("股票","stocks") if _pool(spec)=="qqq_holdings" else tr("標的","symbols")
    st.write(tr(f"每次從 {size} 隻{asset}選 {n} 隻，各佔股票部位的 {100/n:.2f}%。",
                f"Select {n} of {size} {asset}, each with {100/n:.2f}% of the equity allocation."))
    st.write(tr("調倉頻率","Rebalance frequency")+" · "+_label(FREQ,spec["frequency"]))
    st.write(tr("訊號","Signal")+" · "+tr("使用前一交易日收市時可得的資料，按有利方向排列各因子分數，再按權重合成。",
                                           "Use data through the prior session close, rank each factor in its chosen direction, and combine its ranks by weight."))
    st.write(tr("入場","Entry")+" · "+_label(ENTRY,spec["entry"]))
    st.write(tr("出場","Exit")+" · "+_label(EXIT,spec["exit"]))
    st.caption(tr("每組本金","Capital per portfolio")+f" · USD {spec['capital']:,.0f} · "+
               tr("一般佣金及滑價各 0.05%，雙倍成本各 0.10%。","Commission and slippage are each 0.05% at standard cost and each 0.10% at double cost."))
    _controls(spec)
    if intraday:
        st.info(tr("因子只讀取截至前一日收市的日線。五分鐘行情用來計算當日進出場價格與持倉期間的風險。當日平倉，隔夜持倉為零。提早收市時會跟隨交易所收市時間。",
                   "Factors use daily bars through the previous close. Five-minute bars supply entry and exit prices and intraday marks. Positions close on the same day. Exit times follow the exchange schedule on early closes."))
        st.caption(tr("開市／收市採相應五分鐘 K 線的首筆／末筆記錄價格，再計佣金和滑價。沒有真實買賣盤報價、成交深度或競價成交保證。",
                      "Opening and closing references use the corresponding bar’s first or last recorded price before costs. Bid/ask quotes, order-book depth and auction fills are unavailable."))
        if spec.get("periods"):
            window=spec["periods"][0]
            count=tr(f"{spec['sessions']} 個交易日 · ",f"{spec['sessions']} sessions · ") if spec.get("sessions") else ""
            st.caption(tr("日內研究區間","Intraday study dates")+f" · {window['start']} – {window['end']} · "+count+
                       tr("只涵蓋這段短期樣本，無法檢驗多年表現。","This short sample cannot establish multi-year performance."))
    else:
        st.caption(tr("各對照期間的三組都由共同起始日建倉。其後按上述頻率調倉。",
                      "All three portfolios start at the common opening date of each window. Later rebalances follow the selected schedule."))
    if not _has_sources(spec):
        st.warning(tr("草稿未綁定全部所需資料。補齊股票池和行情後請重新生成草稿。","Required data sources are missing. Generate the draft again once the pool and prices are available."))
    if draft.get("assumptions"):
        with st.expander(tr("查看預設條件與解讀","Inspect defaults and interpretation"),expanded=True):
            for note in draft["assumptions"]: st.write("• "+str(note))
    _sources(spec)
    return True


def _stock_input(draft):
    spec=draft["spec"] if draft else {}
    kind=st.segmented_control(tr("股票池","Universe"),list(POOLS),key="idea_pool",required=True,
                              format_func=lambda v:_label(POOLS,v))
    symbols=None
    if kind=="custom":
        st.session_state.setdefault("idea_symbols",_symbols_text(spec.get("universe")) if _pool(spec)=="custom" else "")
        symbols=st.text_area(tr("美股代碼，以逗號或空格分隔（最多 150 個）","U.S. tickers, separated by commas or spaces (up to 150)"),
                             key="idea_symbols",placeholder="AAPL, AMZN, MSFT, NVDA",height=78)
    if draft and kind==_pool(spec) and (symbols is None or symbols==_symbols_text(spec["universe"])):
        _snapshot(kind,spec["universe"],spec.get("pool_info",{}))
    elif kind=="qqq_holdings":
        from . import qqq_holdings
        if not draft and st.button(tr("更新 QQQ 成分股名單","Update QQQ holdings"),key="idea_refresh",type="tertiary",icon=":material/refresh:",
                                   help=tr("向 Invesco 查詢。舊草稿保留原有名單。","Fetch holdings from Invesco. Saved drafts keep their original lists.")):
            try:
                with st.spinner(tr("正在查詢 Invesco…","Requesting holdings from Invesco…")):
                    qqq_holdings.refresh()
            except ERRORS as e:
                st.warning(tr("更新失敗，請核對下方本機名單的日期。","Update failed. Check the local snapshot date below."))
                st.caption(str(e))
        try:
            current=qqq_holdings.load_current()
            _snapshot(kind,current["symbols"],current)
        except ERRORS as e:
            st.warning(tr("無法載入已保存的 QQQ 持股。請檢查本機資料，或選用自訂美股。",
                          "QQQ holdings could not be loaded. Check the local data or choose custom stocks."))
            st.caption(str(e))
    if kind!="sector":
        st.caption(tr("美股目前只支援日內研究。生成草稿時，若本機缺少行情，Winter 會將相關代碼送至 Yahoo Finance。不同股票池的可用日期可能不同，請核對草稿中的區間。",
                      "Stocks support day-trade research only. Generating a draft sends uncached tickers to Yahoo Finance. Study dates can differ across pools. Check the dates on each draft."))
    return kind,symbols


def _author(drafts,engine):
    from .strategy_library import removed
    excluded = removed("strategy")
    records = [draft for draft in drafts.history() if draft["id"] not in excluded]
    options={NEW:tr("新增想法","New idea")}
    options.update({r["id"]:((_label(POOLS,r["pool_kind"])+" · ") if r.get("pool_kind") else "")+r["idea"][:68]+" · "+r["id"][-8:] for r in records})
    def _restore(saved, prompt=None, kind=None, symbols=None):
        spec=saved["spec"] if saved else {}
        if kind is None:
            kind=_pool(spec) if saved else ("custom" if symbols else "qqq_holdings")
        if symbols is None and saved and kind=="custom" and _pool(spec)=="custom":
            symbols=spec["universe"]
        st.session_state.update(idea_text=prompt if prompt is not None else (saved["idea"] if saved else "日內交易，請 Winter 提供因子組合"),
                                idea_pool=kind,idea_symbols=_symbols_text(symbols))
    staged=st.session_state.pop("factor_idea_stage",None)
    if staged:
        prompt,identifier,*args=staged
        if identifier and identifier not in options:
            st.warning(tr("找不到連結的草稿。下方保留原有描述，你可以重新生成。",
                          "The linked draft is unavailable. Its idea is available below for a new draft."))
        st.session_state["idea_selected"]=identifier if identifier in options else NEW
        _restore(drafts.load(identifier) if identifier in options and identifier!=NEW else None,prompt,*args)
    if "idea_selected" not in st.session_state or st.session_state["idea_selected"] not in options:
        st.session_state["idea_selected"]=records[0]["id"] if records else NEW
    def _change():
        choice=st.session_state["idea_selected"]
        _restore(drafts.load(choice) if choice!=NEW else None)
    selected=st.selectbox(tr("草稿紀錄","Draft history"),list(options),format_func=options.get,key="idea_selected",on_change=_change)
    draft=drafts.load(selected) if selected!=NEW else None
    if "idea_text" not in st.session_state or "idea_pool" not in st.session_state:
        _restore(draft)
    kind,symbols=_stock_input(draft)
    idea=st.text_area(tr("用中文描述你的策略想法","Describe your strategy idea in Chinese"),key="idea_text",max_chars=1200,
        placeholder="日內交易，動能 60%、低波動 40%，選 3 隻。")
    disabled=not idea.strip() or (kind=="custom" and not symbols.strip())
    if st.button(tr("生成因子組合草稿","Generate factor draft"),key="idea_generate",type="primary",disabled=disabled,icon=":material/edit_note:"):
        with st.spinner(tr("核對本機因子庫與研究資料…","Checking the local factor catalog and research data…")):
            inputs={} if kind=="sector" else {"pool_kind":kind}
            if symbols is not None: inputs["symbols"]=symbols
            proposed=drafts.propose(idea.strip(),**inputs)
        st.session_state["factor_idea_stage"]=(proposed["idea"],proposed["id"])
        st.rerun()
    st.caption(tr("可直接修改描述再生成。已保存草稿與其確認紀錄均保留。", "Edit the description and generate a new draft to revise the rules. Saved versions and their confirmations are preserved."))
    if not draft:
        return
    spec=draft["spec"]
    if idea.strip()!=draft["idea"].strip() or kind!=_pool(spec) or (symbols is not None and symbols!=_symbols_text(spec["universe"])):
        st.warning(tr("你已修改描述或股票池。請按「生成因子組合草稿」核對新版本。", "The idea or stock universe has changed. Generate a draft to review the new version."))
        return
    if not _describe(draft) or draft["state"]!="draft" or not _has_sources(spec):
        return
    receipt=drafts.confirmation(draft["id"])
    if not receipt:
        st.subheader(tr("確認這份草稿","Confirm this draft"),anchor=False)
        consent=st.checkbox(tr("我已核對股票池、因子、權重、持倉數量、頻率、交易時間及回測資料。","I have checked the universe, factors, weights, selection size, frequency, trading times and data."),key="idea_ack_"+draft["id"])
        if st.button(tr("確認這個版本","Confirm this version"),key="idea_confirm",disabled=not consent):
            drafts.confirm(draft["id"],acknowledged=True)
            st.rerun()
    else:
        st.success(tr("此版本已確認。按下方按鈕後才會執行歷史回測。","This version has been confirmed. Its historical backtest runs only when requested below."))
        if st.button(tr("執行已確認草稿的歷史回測","Run confirmed historical backtest"),key="idea_backtest",type="primary",icon=":material/analytics:"):
            with st.spinner(tr("正在核對確認紀錄、行情與研究帳本…","Checking the confirmation, source and historical ledgers…")):
                study=engine.run(draft["id"])
            st.session_state["factor_idea_done"]=study["id"]
            st.rerun()


def _report(engine):
    history=engine.history()
    if not history:
        st.info(tr("尚未保存中文策略草稿的回測。確認一份草稿後，可另行執行歷史回測。","There are no backtests for strategy ideas yet. Confirm a draft and request a historical backtest to save a result."))
        return
    choices={r["id"]:f"{r['start']} – {r['end']} · {r['draft_id'][-8:]} · {r['id'][-8:]}" for r in history}
    key=st.selectbox(tr("選擇已保存回測","Saved backtest"),list(choices),format_func=choices.get,key="idea_report")
    report=engine.load(key)
    def open_validation():
        st.session_state.update(workspace="樣本外驗證",vibe_generic_validation_version=key)
    st.button(tr("用這個版本做樣本外驗證","Validate this version out of sample"),
              key="idea_validate_"+key,on_click=open_validation)
    from . import qqq_study_ui
    qqq_study_ui.review_action(report)
    if qqq_study_ui.choose(report) != "original":
        return
    spec=report["spec"]
    _snapshot(_pool(spec),spec["universe"],spec.get("pool_info",{}))
    _controls(spec)
    periods=report["periods"]
    index=st.selectbox(tr("回測期間","Study window"),list(range(len(periods))),key="idea_window_"+key,
                       format_func=lambda i:f"{periods[i]['start']} – {periods[i]['end']} · {periods[i]['sessions']} "+tr("個交易日","sessions"))
    p=periods[index]; intraday=report["spec"]["mode"]=="day_trade"
    if intraday:
        st.warning(tr("日內研究只涵蓋已核實的盤中行情。回撤按五分鐘估值及成交時計算，更短時間內的跌幅可能較大。各基準採用相同進出場時點。","The intraday test covers only verified intraday history. Drawdown uses five-minute marks and fills. Losses within a bar may be larger. Benchmarks enter and exit at matched times."))
        skipped=report.get("protocol",{}).get("omitted_intraday_marks",[])
        if skipped:
            count=len(skipped)
            st.warning(tr(f"三組均略過 {count} 個盤中估值時點。缺失行情可能令回撤被低估。",
                          f"All three portfolios skipped {count} intraday valuation times. Gaps may understate drawdown."))
            with st.expander(tr("查看略過的估值時點（美東）","Inspect omitted marks (New York)"),on_change="rerun") as details:
                if details.open:
                    _rows([{tr("日期","Date"):day,tr("時間","Time"):time} for day,time in skipped],
                          tr("因行情不齊略過的時點","Valuation times skipped due to missing data"))
    lines=[]
    for name in BOOKS:
        for case,c in p["scenarios"].items():
            m=c["books"][name]["metrics"]
            lines.append({tr("組合","Portfolio"):_label(BOOKS,name),tr("成本","Costs"):tr("一般","Standard") if case=="base" else tr("雙倍","Double"),
                          tr("扣費回報","Net return"):f"{m['return_pct']:+.2f}%",tr("最大回撤","Max drawdown"):f"{m['max_drawdown_pct']:.2f}%",
                          **({tr("按收市估值回撤","End-of-day drawdown"):f"{m['eod_max_drawdown_pct']:.2f}%"} if "eod_max_drawdown_pct" in m else {}),
                          tr("成本（美元）","Costs (USD)"):round(m["total_cost"],2),tr("成交筆數","Fills"):m["trade_count"]})
    _rows(lines,tr("因子策略與同期基準","Factor strategy and matched controls"))
    case=st.segmented_control(tr("查看成本情境","Inspect cost scenario"),["base","double"],required=True,default="base",
                              key="idea_result_case",format_func=lambda c:tr("一般成本","Standard costs") if c=="base" else tr("雙倍成本","Double costs"))
    books=p["scenarios"][case]["books"]
    series=pd.DataFrame({_label(BOOKS,k):{n["date"]:n["nav"] for n in books[k]["nav"]} for k in BOOKS})
    series.index=pd.to_datetime(series.index)
    st.line_chart(series,y_label=tr("收市淨值（美元）","End-of-day NAV (USD)"),alt=tr("所選成本情境的每日淨值","Daily portfolio values for the selected cost scenario"))
    selections=p["rankings"]
    if selections:
        items={r["trade_date"]:r for r in selections}
        day=st.selectbox(tr("核對調倉日","Inspect an allocation date"),list(reversed(items)),key="idea_result_day_"+key+str(index))
        sel=items[day]
        st.caption(tr("訊號日期","Signal date")+f" · {sel['signal_date']}　"+tr("入選標的","Selections")+" · "+", ".join(sel["selected"]))
        _rows([{tr("代碼","Symbol"):r["symbol"],tr("組合分數","Blend score"):round(r["score"],6)} for r in sel["ranking"]],
              tr("該次調倉的組合排名","Combined ranking for this allocation"))
        with st.expander(tr("查看各標的的因子分數與貢獻","Inspect each factor’s contribution by symbol"),on_change="rerun") as details:
            if details.open:
                contributions=[{tr("代碼","Symbol"):r["symbol"],tr("因子","Factor"):fid,
                                tr("原分數","Raw value"):c["raw"],tr("方向調整排名","Directed rank"):c["directed_rank"],
                                tr("加權貢獻","Weighted contribution"):c["contribution"]}
                               for r in sel["ranking"] for fid,c in r.get("components",{}).items()]
                _rows(contributions,tr("因子數值與加權貢獻","Factor scores and weighted contributions"))
        fills=[f for f in books["blend"]["fills"] if f["date"]==day]
        _rows([{tr("代碼","Symbol"):f["symbol"],tr("方向","Side"):tr("買入","Buy") if f["side"]=="buy" else tr("賣出","Sell"),
                tr("時間（美東）","Time (New York)"):f.get("time") or tr("交易日開市","Session open"),
                tr("股數","Shares"):round(f["shares"],5),tr("成交價（美元）","Fill price (USD)"):round(f["price"],4),
                tr("佣金（美元）","Commission (USD)"):round(f["commission"],4),tr("滑價（美元）","Slippage (USD)"):round(f["slippage"],4)} for f in fills],
              tr("所選日期的歷史成交","Historical fills for the selected date"))
    st.caption(tr("草稿版本","Draft version")+" · "+report["draft_id"])
    st.caption(tr("研究編號","Research ID")+" · "+report["id"])


def show_ideas():
    from . import factor_idea_drafts as drafts, blend_backtest as engine
    st.subheader(tr("從策略想法到因子組合","From an idea to a factor blend"),anchor=False)
    st.caption(tr("先生成草稿，再由你確認。確認後仍需另按回測。這一頁只做歷史研究。","Generate a draft and review it before confirming. The backtest requires a separate action. This page is for historical research."))
    result=st.session_state.pop("factor_idea_done",None)
    if result:
        st.session_state.update(idea_tab="results",idea_report=result)
    if "factor_idea_stage" in st.session_state:
        st.session_state["idea_tab"]="draft"
    st.session_state.setdefault("idea_tab","draft")
    mode=st.segmented_control(tr("策略研究工作","Research task"),["draft","results"],required=True,key="idea_tab",
                              format_func=lambda x:tr("草稿與確認","Draft and confirm") if x=="draft" else tr("歷史回測紀錄","Saved backtests"))
    try:
        if mode=="draft": _author(drafts,engine)
        else: _report(engine)
    except ERRORS as e:
        st.error(tr("未能完成這項研究，請核對條件與本機行情。","This action could not be completed. Check the rules and local market data."))
        st.caption(str(e))
