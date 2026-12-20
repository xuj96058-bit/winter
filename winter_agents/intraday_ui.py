"""Streamlit surface shared by the strategy library, the assistant and A3."""
import re
import sqlite3
import pandas as pd
import streamlit as st
from early_winter.workbench.i18n import tr as t
from . import chan_data, chan_structure, intraday_program as program, intraday_replay as replay, intraday_store as store


def _status(s):
    return {"blocked":t("未執行","Blocked"),"insufficient":t("樣本不足","Insufficient evidence"),
            "failed":t("未通過","Failed"),"passed":t("達到研究門檻","Research thresholds met"),
            "replay":t("重複驗證","Previously tested")}.get(s,s)


def _report(doc,key):
    d = doc["data"]
    st.markdown(f"#### {d['symbol']} · {_status(doc['status'])}")
    st.caption(f"{d['start']} – {d['end']}  ·  {d['days']} "+t("個交易日","sessions")+f"  ·  {d['bars']:,} × 5m  ·  {d['source']}")
    if not doc["final"]:
        st.warning(" ".join(doc["reasons"]))
        return
    st.caption(t("以下結果屬於已保存的設定。修改上方條件後請重新執行。","Saved settings. Run again to test edits."))
    st.write(t("鎖定版本","Frozen version")+" · "+doc["selected_id"]+"  ·  "+doc["freeze_hash"][:12])
    rows=[]
    for name,label in (("train",t("訓練","Train")),("validation",t("驗證","Validation")),("holdout",t("最終測試","Final"))):
        part,m=doc["splits"][name],doc[name]
        rows.append({t("階段","Phase"):label,t("時段","Period"):part["start"]+" – "+part["end"],
                     t("訊號","Signals"):m["signal_count"],t("交易","Trades"):m["trades"],
                     t("扣費回報 %","Net %"):round(m["return_pct"],4) if m["trades"] else None,
                     t("最大回撤 %","Drawdown %"):round(m["drawdown_pct"],4) if m["trades"] else None,
                     t("成本 %","Costs %"):round(m["cost_pct"],4)})
    st.dataframe(rows,hide_index=True,alt=t("三段驗證","Three research periods"))
    st.write("  \n".join(doc["reasons"]))
    for warning in d["warnings"]+doc["warnings"]:
        st.caption(warning)
    if doc["holdout"]["trades"]:
        chart = pd.DataFrame(doc["final"]["equity"])
        chart["time"]=pd.to_datetime(chart["time"],utc=True)
        st.line_chart(chart,x="time",y="nav",alt=t("最終測試段淨值","Holdout NAV"))
    st.markdown(t("**診斷與改版**","**Diagnosis and revisions**"))
    for diagnosis in doc["diagnosis"]:
        st.write(diagnosis)
    st.dataframe([{t("版本","Version"):c["id"],t("變更理由","Reason"):c["reason"],
                   t("訓練交易","Training trades"):c["train"]["trades"],
                   t("驗證交易","Validation trades"):c["validation"]["trades"],
                   t("驗證扣費 %","Validation net %"):round(c["validation"]["return_pct"],4) if c["validation"]["trades"] else None,
                   t("通過篩選","Eligible"):c["eligible"]} for c in doc["candidates"]],
                 hide_index=True,alt=t("所有測試版本","All tested versions"))
    with st.expander(t("查看每一版的判斷及鎖定紀錄","Review all decisions and the freeze record")):
        for c in doc["candidates"]:
            st.write(c["id"]+" · "+" ".join(c["reasons"] or [t("通過開發期門檻","Eligible")]))
        for message in doc["log"]:
            st.caption(message)
        st.json(doc["selected_spec"])
    with st.expander(t("原始結構訊號與成交明細","Original structural events and fills")):
        st.write(doc["features"])
        if doc.get("setups"):
            st.caption(t("原版日線及背馳條件對照，buy3_close 另列收盤版本。時間為訊號確認時刻。",
                         "Original trend and divergence flags at confirmation. buy3_close shows the close variant."))
            st.dataframe(doc["setups"],hide_index=True,alt=t("原始買點清單","Original setups"))
        records = [dict(phase=part,**trade) for part,items in doc["selected_trades"].items() for trade in items]
        if records:
            st.caption(t("盤中停損和止盈時間為觸發棒起點，棒內實際順序未知。","Intrabar stop and target times denote the bar opening timestamp."))
            st.dataframe(records,hide_index=True,alt=t("分段研究模擬成交","Research fills"))
        else:
            st.write(t("這一版沒有成交。","No trades."))
    st.download_button(t("下載完整驗證紀錄","Download study"),store.encode(doc),f"Winter-A3-{d['symbol']}.json",
                       "application/json",key=key+"download",on_click="ignore")


def _settings(draft,key):
    prefs=draft.get("preferences") or {}
    p=dict(program.DEFAULTS)
    for old,new in (("target_pct","allocation_pct"),("initial_cash","initial_cash"),("stop_loss_pct","risk_pct"),("take_profit_pct","profit_pct")):
        if old in prefs:
            p[new]=float(prefs[old])
    labels={"initial_cash":t("模擬本金 USD","Starting USD"),"allocation_pct":t("倉位 %","Position %"),
            "risk_pct":t("止損 %","Stop %"),"profit_pct":t("止盈 %","Take profit %"),"fee_bps":t("單邊佣金 bps","Fee bps"),
            "slip_bps":t("單邊滑價 bps","Slippage bps"),"max_hold":t("持倉上限（棒）","Max hold (bars)"),
            "cooldown":t("平倉後等待（棒）","Cooldown (bars)"),"confirm_bars":t("背馳有效（棒）","Divergence (bars)")}
    with st.expander(t("調整倉位、風控與成本假設","Sizing, risk and cost assumptions")):
        st.caption(t("止損、止盈或持倉上限填 0 代表關閉該項。棒數以 5 分鐘計算，允許隔夜持倉。",
                     "Zero disables a stop, target or holding cap. Five-minute bars. Overnight holdings allowed."))
        for i,(field,label) in enumerate(labels.items()):
            if i%3==0:
                cols=st.columns(3)
            with cols[i%3]:
                p[field]=st.number_input(label,value=p[field],key=key+field)
    st.caption(t("本次假設","Assumptions")+f" · USD {p['initial_cash']:,.0f} · "+t("倉位","Size")+f" {p['allocation_pct']:g}% · "+
               t("止損／止盈","Stop / target")+f" {p['risk_pct']:g}% / {p['profit_pct']:g}% · "+t("單邊佣金＋滑價","Fee + slip per side")+
               f" {p['fee_bps']:g} + {p['slip_bps']:g} bps · "+t("持倉上限","Cap")+f" {p['max_hold']} × 5m")
    return p


def _editor(draft,key):
    try:
        rules,label=program.proposal(draft)
    except ValueError as error:
        st.warning(str(error))
        rules,label={"entry":"","exit":""},t("請重新定義雙邊規則","Specify both rules")
    st.caption(label)
    if draft:
        st.caption(t("只執行下方顯示的條件。教材中的線段、一買後盤整及強勢頂分型沒有唯一量化方式，請核對研究近似。",
                     "Only the conditions below run. Review the segment, consolidation and top-reversal approximations."))
    entry=st.text_input(t("進場條件","Enter when"),value=rules["entry"],key=key+"entry",max_chars=600,
                        placeholder="日線向上 且 三買 且 5分鐘底背馳")
    leave=st.text_input(t("出場條件","Exit when"),value=rules["exit"],key=key+"exit",max_chars=600,
                        placeholder="結構賣點 且 5分鐘頂背馳")
    with st.expander(t("中文寫法、公式與纏論定義","Syntax and research definitions")):
        st.code("日線向上 且 (二買 或 三買) 且 5分鐘底背馳\n收盤價下穿20均線 或 RSI(14) 高於 70\n"
                "cross_above(ema(close, 8), ema(close, 21)) and volume > sma(volume, 20)\n"
                "recent(top30, 6) and close < center_high",language=None)
        st.write(t("數值","Values")+" · "+", ".join(sorted(program.NUMERIC)))
        st.write(t("訊號","Events")+" · "+", ".join(sorted(program.FLAGS)))
        st.caption("and / or / not · lag · highest · lowest · rsi · sma · ema · recent · all_true · cross_above · cross_below")
        st.caption(t("窗口為連續 5 分鐘棒，可跨日。minute 是美東收線時刻距午夜的分鐘數。close30 為最近完成的 30 分鐘收市價。各段重新暖機公式，結構訊號可使用先前歷史。",
                     "Windows use consecutive 5m bars. minute is ET close time in minutes since midnight. close30 is the last completed 30m close. Formulas warm up in each split, structural features use prior history."))
        st.write(chan_structure.METHOD)
        st.caption(t("整股模擬，不加槓桿。入場後若同棒觸及停損與止盈，先計停損。跳空以可成交開盤價計。各段末按最後收市價平倉，雙邊收費。未建模企業行動、股息與衝擊成本。",
                     "Whole shares, no leverage. Stops first on ambiguous bars. Gaps use open. Force-close each period with costs. No corporate actions, dividends or impact model."))
    if not entry.strip() or not leave.strip():
        return
    pair=program.compile_rules(entry,leave)
    st.code("ENTRY   "+pair["entry"]+"\nEXIT    "+pair["exit"],language=None)
    structural=st.checkbox(t("同時使用買點結構停損","Use structural stops as well"),
                           value=bool(re.search(r"\bbuy[123]",pair["entry"])),key=key+"structural")
    p=_settings(draft,key)
    variants=program.variants(pair,p)
    names={"trend_mode":t("日線改用前收高於五日均線","Previous close above 5-day average"),
           "retest_mode":t("三買改用收盤守上緣","Close-based retest"),
           "confirm_bars":t("延長同日背馳時效","Extend divergence"),
           "max_hold":t("持倉上限","Holding cap"),"cooldown":t("平倉後等待","Cooldown")}
    options=st.multiselect(t("允許自動驗證的改動（可清空）","Changes allowed for validation"),list(variants),
                           default=list(variants),format_func=lambda k:names[k]+(" "+str(variants[k]) if not k.endswith("_mode") else ""),
                           key=key+"tuning")
    spec=program.validate(dict(**pair,structural_stop=structural,params=p,tuning={k:variants[k] for k in options if k in variants}))
    st.caption(t("依日期約 60% 訓練、20% 驗證、20% 最終測試。只根據訓練期問題改版，最多 6 版。驗證後鎖定一版。每段至少 10 筆、最大回撤不超過 10%，並核對額外成本。",
                 "Chronological 60/20/20 split. Train-only diagnosis, up to six changes. Freeze one rule before final test. At least ten trades per period, drawdown ≤10%, with extra cost check."))
    st.download_button(t("下載可執行規則","Download executable rules"),store.encode(spec),"Winter-A3-rules.json",
                       "application/json",on_click="ignore",key=key+"rules")
    prefs=draft.get("preferences") or {}
    target=prefs.get("universe","")
    if target:
        st.write(t("草稿標的","Draft universe")+" · "+target)
    source=st.segmented_control(t("5 分鐘行情","Five-minute data"),["local","csv"],required=True,default="local",
                                format_func=lambda x:t("本機快照","Snapshots") if x=="local" else "CSV",key=key+"source")
    file=None
    if source=="local":
        choices=chan_data.catalog()
        symbol=st.selectbox(t("選擇單一標的","Select one instrument"),list(choices),
                            index=list(choices).index(target) if target in choices else None,
                            format_func=lambda s:s+" · "+choices[s],key=key+"symbol")
    else:
        st.download_button(t("下載 CSV 表頭","Download CSV header"),chan_data.CSV_TEMPLATE,"Winter-5m.csv","text/csv",
                           on_click="ignore",key=key+"csvheader")
        st.caption(t("只用同一標的。時間為 1 或 5 分鐘 K 線起點，提供 ISO 時區或美東時間。只取最長連續完整交易日。",
                     "One symbol. Bar starts in ET or with ISO offset. Only the longest complete consecutive span is used."))
        symbol=st.text_input(t("股票代號","Symbol"),key=key+"csvid").strip().upper().removeprefix("US.").replace(".","-")
        file=st.file_uploader(t("1 或 5 分鐘行情（20 MiB）","1m or 5m CSV (20 MiB)"),type="csv",key=key+"csv")
    if target and symbol and target!=symbol:
        st.warning(t("這是單一標的的獨立試驗，結果不代表原股票池。","This separate symbol does not represent the draft universe."))
    if symbol and source=="local":
        from .intraday_cli import generate
        st.download_button(t("下載 Python 重播程式","Download Python replay"),generate(spec,symbol),
                           f"Winter-A3-{symbol}.py","text/x-python",key=key+"code",on_click="ignore")
    if st.button(t("執行回測與自動驗證","Run backtest and validation"),type="primary",key=key+"run",
                 disabled=not symbol or (source=="csv" and file is None)):
        with st.spinner(t("檢查行情、確認結構並分段驗證","Checking data, structures and validation periods")):
            bars=chan_data.load(symbol) if source=="local" else chan_data.from_csv(file.getvalue(),symbol)
            doc=replay.run(bars,spec,symbol,draft_id=draft.get("draft_job_id",""))
            if doc["final"]:
                doc=store.save(doc)
                st.session_state[key+"pick"]=doc["id"]
            else:
                st.warning(" ".join(doc["reasons"]))


def show(draft=None, *, key="a3-intraday-"):
    st.caption(t("美股單一標的 · 做多研究 · 本機運算 · 至少 15 個完整交易日，未滿 30 日僅供探索 · 不連接下單",
                 "US single-symbol long research · Offline · 15+ complete sessions, exploratory under 30 · No orders"))
    draft=draft or {}
    if draft.get("preferences",{}).get("market") not in (None,"US") or draft.get("preferences",{}).get("direction") not in (None,"long"):
        st.warning(t("此研究器目前只支援美股做多，沒有改動原策略。","Only US long research is supported. Original rules preserved."))
        return
    try:
        _editor(draft,key)
    except (OSError,ValueError,sqlite3.Error) as exc:
        st.warning(str(exc))
    try:
        items=store.history(draft.get("draft_job_id"))
        if items:
            st.divider()
            st.caption(t("以下是已完成的研究。原稿文字保留當時版本，這裡顯示後續執行紀錄。",
                         "Completed studies. The saved text above predates these runs."))
            labels={r["id"]:f"{r['symbol']}  ·  {_status(r['decision'])}  ·  {r['created'][:16]} UTC  ·  {r['id'][:8]}" for r in items}
            selected=st.selectbox(t("已保存的盤中驗證","Saved intraday studies"),list(labels),format_func=labels.get,key=key+"pick")
            _report(store.read(selected),key)
    except (OSError,ValueError,sqlite3.Error) as exc:
        st.warning(str(exc))


def panel(draft, key):
    box=st.expander(t("編譯策略與多週期回測","Compile rules and backtest across timeframes"),on_change="rerun",key="panel-"+key)
    if box.open:
        with box:
            show(draft,key=key+"-")
