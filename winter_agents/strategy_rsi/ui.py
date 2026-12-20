"""Native Streamlit strategy studio shared by A3 and the research-only desktop entry."""
from __future__ import annotations

from datetime import datetime
from difflib import unified_diff
import json
import re
import sqlite3
from uuid import uuid4
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from early_winter.workbench.i18n import tr as t
from early_winter.workbench.research_api import RATES
from .. import chan_data, research_budget
from . import author, higher, journal, machine, mandate, methods, navigation, portfolio, report, research, scout, sources

MODES = {"A":"只跑已明確寫下的版本，保留你選定的進出場。","B":"保留必要條件，讓 Winter 改寫確認次序、退出和排序。",
         "C":"從研究目標找資料、提出假設、寫 Python 和回測。可以否定原理論，只把通過驗證的版本列為成果。"}
EXAMPLE = """def strategy(bar, memory):
    if bar.day_start:
        memory.armed = False
    enter = memory.armed and bar.close > memory.anchor and bar.required
    if enter:
        memory.armed = False
    elif bar.bottom5:
        memory.armed = True
        memory.anchor = bar.high
    return enter, bar.top5, 0, bar.position
"""
BOOK = {"initial_cash":"初始現金（美元）","max_slots":"同時持倉上限","allocation_pct":"每隻上限 %","trade_risk_pct":"每筆計劃風險 %",
        "risk_pct":"固定停損 %","profit_pct":"固定止盈 %（0 關閉）","max_hold":"最長持有棒數",
        "fee_bps":"每邊佣金（基點）","slip_bps":"每邊滑價（基點）"}
PAGES = {"new":"建立研究","records":"任務紀錄","learning":"研究方法"}
CATEGORIES = dict(objective="目標",strategy="策略",experiment="實驗",failure="失敗",success="通過",method="研究方法")


def _hk(value):
    return datetime.fromisoformat(value).astimezone(ZoneInfo("Asia/Hong_Kong")).strftime("%m/%d %H:%M")


def _session_connection():
    from early_winter.workbench.settings import connection_values
    if st.session_state.get("sr_isolated_page") and (not st.session_state.get("sr_connect_enabled")
             or not st.session_state.get("ai_api_key","").strip()):
        return "",None
    provider,model,key,valid,_ = connection_values()
    return (model,key) if provider=="openai" and valid and key and model in RATES else ("",None)


def _connection_settings():
    from early_winter.workbench.settings import _clear_key
    with st.expander("選填 · 本次工作階段的 OpenAI 連線",key="sr-openai-settings"):
        active=st.toggle("使用 Winter 核定的雲端寫碼模型",key="sr_connect_enabled",value=False,persist_state="session",
                         on_change=_clear_key)
        if not active:
            st.caption("本機研究可直接使用。此設定不會啟動任何模型請求。")
            return
        st.session_state["ai_provider"]="openai"
        st.selectbox("研究模型",list(RATES),key="ai_model",persist_state="session")
        value=st.text_input("本次連線的 API Key",type="password",key="ai_api_key",persist_state="session",
                            help="僅保存在這個瀏覽器工作階段，不會複製到紀錄或研究包。")
        st.button("清除本次輸入",on_click=_clear_key,disabled=not value,key="sr-key-clear")
        st.caption("費用從 Winter 的共用研究預算扣除。每題須另行開啟雲端寫碼及同意費用上限。")


def _request(rid=None):
    st.session_state["sr_target"]=rid or "new"


def _switch():
    if target:=st.session_state.pop("sr_target",None):
        if target=="new":
            st.session_state.update(sr_page="new",sr_seed=dict(mode="B",nonce=uuid4().hex[:10]))
        else:
            st.session_state.update(sr_page="records",sr_selected=target)
    st.session_state.setdefault("sr_seed",dict(mode="B",nonce=uuid4().hex[:10]))


def _book(prefix,defaults):
    result = {}
    with st.expander("共用資金、成本與持倉限制",key=prefix+"book-panel"):
        st.caption("每隻都從同一本帳扣款。先處理開盤賣出，再按分數由高至低買入。分數相同時按代號排序。")
        cols = st.columns(2)
        for i,(key,label) in enumerate(BOOK.items()):
            a,b = portfolio.BOUNDS[key]
            kind = type(portfolio.DEFAULTS[key])
            v = kind(defaults.get(key,portfolio.DEFAULTS[key]))
            result[key]=cols[i%2].number_input(label,kind(a),kind(b),v,
                           step=1 if kind is int else 1000. if key=="initial_cash" else .05,key=prefix+key)
        st.caption("基點為百分之一個百分點。跳空可超出計劃損失。同一根同時觸及止盈與停損，優先計入停損。")
    return result


def _source(prefix,goal,mode,preset,defaults):
    providers = {"academic":"跨年學術資料 · IEX","winter":"Winter 本機短期快照","csv":"自備 CSV"}
    selection=st.selectbox("行情來源",list(providers),format_func=providers.get,key=prefix+"source",
                           index=list(providers).index(defaults.get("source","academic")))
    net = False
    search = None
    uploads = {}
    problem = ""
    syms = []
    if selection=="academic":
        cached=sources.available()
        st.caption(f"{len(sources.catalog()['files']):,} 個檔案 · 已快取 {len(cached)} 個 · 2022 年 3 月至 2026 年 11 月，個別代號期間可能較短。")
        net=st.checkbox("允許本題匿名下載缺少的公開行情",value=False,key=prefix+"net",
                        help="按目錄的固定版本取得原始檔，逐檔核對 SHA-256。每題最多 16 隻，每檔至多 16 MiB。")
        requested=scout.requested(goal)
        auto = st.toggle("讓 Winter 按題目挑選研究樣本",value=mode=="C" and not preset,key=prefix+"auto")
        if auto:
            try:
                search=scout.find(goal,network=net)
                syms=search["symbols"]
                st.caption("按"+search["theme"]+"選擇，未按回報挑選。")
                st.write(" · ".join(syms))
                if search["unavailable"]:
                    st.caption("未納入尚未快取的 "+"、".join(search["unavailable"]))
            except ValueError as exc:
                problem=str(exc)
        else:
            opts = sorted(sources.catalog()["files"]) if net else cached
            omitted=scout.excluded(goal)
            pool = [s for s in (preset or requested or sources.REFERENCE) if s not in omitted]
            selected = [s for s in pool if s in opts]
            syms=st.multiselect("研究標的",opts,default=selected[:16] if preset or requested or omitted else selected or opts[:5],
                                max_selections=16,key=prefix+"pool")
            missing=set(pool)-set(syms)
            if (preset or requested) and missing:
                msg="目前沒有選入 "+"、".join(sorted(missing))+"。請確認快取、下載許可和研究標的。"
                if not st.checkbox("確認改用上方的研究標的",key=prefix+"override-"+mandate.fingerprint([pool,syms])[:16]):
                    problem=msg
        size=sum(sources.catalog()["files"][s][0] for s in syms if s not in cached)
        if size:
            st.caption(f"預計下載 {size/(1024**2):.1f} MiB，限本機研究區。")
        st.caption("只限學術與教學，禁止用於投資決策及交易。單一交易所，含缺棒與樣本選擇偏差。")
        with st.expander("查看來源、授權及資料處理",key=prefix+"terms"):
            st.write(sources.NOTICE)
            st.write(" · ".join(f"[{title}]({url})" for title,url in zip(
                ["使用條款","IEX 條款","資料引用","CC BY 4.0","資料鏡像"],sources.TERMS)))
            st.caption("只聚合可見成交，不補空價。五分鐘棒缺失會重置形態。新倉遇開盤分鐘缺失則跳過。")
    elif selection=="winter":
        local = chan_data.catalog()
        syms=st.multiselect("本機標的",list(local),default=[s for s in preset or [] if s in local],
                            max_selections=16,key=prefix+"local",
                            format_func=lambda s:s+" · "+local[s])
        st.caption("使用已核對的本機快照。至少 20 個共同交易日，短樣本只供探索。")
    else:
        if preset:
            st.caption("重用原研究請重新選擇 CSV。檔案和下載權限不會隨設定複製。")
        st.download_button("下載欄位範本",chan_data.CSV_TEMPLATE,"Winter-5m.csv","text/csv",on_click="ignore",key=prefix+"template")
        st.caption("每隻股票一檔，檔名如 MSFT.csv。時間為美東常規時段的開盤時間，1 或 5 分鐘線。每檔最多 20 MiB。")
        files=st.file_uploader("自備行情",type=["csv"],accept_multiple_files=True,max_upload_size=20,key=prefix+"files")
        try:
            for f in files:
                s=chan_data._symbol(f.name.rsplit(".",1)[0])
                if s in uploads or len(uploads)>=16:
                    raise ValueError("檔案代號重複或多於 16 隻。")
                uploads[s]=f.getvalue()
            syms=list(uploads)
        except ValueError as exc:
            problem=str(exc)
    left,right=st.columns(2)
    start=left.text_input("開始日",value=defaults.get("start",""),placeholder="YYYY-MM-DD",max_chars=10,key=prefix+"start")
    end=right.text_input("結束日",value=defaults.get("end",""),placeholder="YYYY-MM-DD",max_chars=10,key=prefix+"end")
    st.caption("留空使用全部共同期間。按日分成 55% 開發、20% 驗證和 25% 最終測試，段間各留一日。")
    overlaps=journal.exposed(syms,start,end)
    if overlaps:
        seen={r["symbol"] for r in overlaps}
        listed="、".join(sorted(seen))
        st.caption("本機已有探索或最終測試紀錄　"+"　".join(
            f"{r['symbol']} {r['lo']} 至 {r['hi']}" for r in overlaps[:5]))
        if search and not requested and set(syms)-seen:
            if st.checkbox("本題自選樣本先略過 "+listed,value=True,
                           key=prefix+"avoid-"+mandate.fingerprint(overlaps)[:12]):
                syms=[s for s in syms if s not in seen]
                search={**search,"symbols":syms,"cached":[s for s in search["cached"] if s in syms],
                        "fetch_bytes":sum(sources.catalog()["files"][s][0] for s in syms if s not in cached)}
                st.caption("本題實際樣本　"+" · ".join(syms))
        if set(syms)&seen:
            st.warning("若最終期與上述紀錄重疊，這份研究只能探索，不能發佈。已用於最終測試的資料也不能再拿來訓練。")
    return dict(source=selection,symbols=syms,network=net,search=search,start=start,end=end),uploads,problem


def _basis(prefix,mode,seed):
    initial=seed.get("basis") or ("discovery" if mode=="C" else "chan")
    opts=[v for v in mandate.BASES if (v!="discovery" or mode=="C") and (v!="idea" or mode!="A")]
    if initial not in opts:
        initial=opts[0]
    basis=st.selectbox("起始方法",opts,index=opts.index(initial),format_func=mandate.BASES.get,key=prefix+"basis")
    pfx = prefix+basis
    config=dict(basis=basis)
    if basis=="chan":
        picks=st.pills("研究買點",["1","2","3"],selection_mode="multi",
                       format_func={"1":"一買","2":"二買","3":"三買"}.get,
                       default=list(seed.get("picks","123")),key=pfx+"picks")
        config["picks"]="".join(sorted(picks))
        st.caption("原始規則用前兩個完整交易日定方向，30 分鐘找買點，5 分鐘查背馳。這是可驗證的近似定義。")
        if mode=="B":
            st.caption(mandate.LOCK)
        elif mode=="C":
            st.caption("C 只把買點用作起始假設，後續可完全推翻。若每一版都要保留纏論的進場結構，請選 B。")
    elif basis=="formula":
        config["entry"]=st.text_input("進場條件",value=seed.get("entry",""),placeholder="日線向上 且 收盤價 上穿 20均線",key=pfx+"entry")
        config["exit"]=st.text_input("退出條件",value=seed.get("exit",""),placeholder="收盤價 下穿 20均線",key=pfx+"exit")
        st.caption("支援中文比較、移動均線、RSI 及交叉。B 保留每一筆進場必須符合的原公式。")
    elif basis=="python":
        config["code"]=st.text_area("策略函式",value=seed.get("code",EXAMPLE),height=250,key=pfx+"code")
        with st.expander("Python 介面",key=pfx+"api"):
            st.caption("允許賦值、分支及數學運算。每根收線接收 bar 和 memory，回傳進場、退出、失效價及排序。0 表示無額外失效位。")
            for name,fields in (("bar 行情",machine.NUMBERS),("bar 事件",machine.FLAGS),("memory 狀態",machine.MEMORY),
                                ("歷史函式 (bar.欄位, 期數)",machine.WINDOWS)):
                st.text(name+"　"+", ".join(sorted(fields)))
    elif basis=="idea":
        st.caption("自由文字交由已授權的雲端模型寫成新程式。請把不可更改的入場條件另列在下面。")
    else:
        st.caption("無需指定指標。Winter 在開發期搜尋訊號組合，嘗試新條件和執行次序。")
    config["must"]=st.text_input("不可更改的進場條件"+(" · 必填" if mode=="B" and basis in ("python","idea") else " · 選填"),
               placeholder="例如 minute < 900 或 日線向上",value=seed.get("must",""),key=pfx+"must")
    return config

def _high_draft(ref):
    """Prefill a fresh form. No price-based selection, permission or automatically started job."""
    cached=sources.available()
    used=set()
    for i in range(0,len(cached),sources.SOURCE_CAP):
        used.update(r["symbol"] for r in journal.exposed(cached[i:i+sources.SOURCE_CAP]))
    pool=[s for s in cached if s not in used][:sources.SOURCE_CAP]
    goal=("以連結的纏論 PPT 草稿為起點研究美股。檢驗四小時以上的級別是否更適合，"
          "首版請實際用四小時或日線的纏論結構自主設計策略，交代採用了哪些原稿規則和近似。"
          "之後根據每次開發期回測找出具體失效原因，提出可被推翻的解釋並重寫邏輯。"
          "允許換掉原理論，優先找跨標的、跨時段、扣除成本後穩健的機制。不要只調參數。")
    initial=dict(**ref,basis="idea",goal=goal,higher=True,symbols=pool,source="academic",
                 book={"max_hold":780,"risk_pct":4.},max_rounds=12,max_seconds=4500)
    st.session_state["sr_seed"]=dict(mode="C",initial=initial,nonce=uuid4().hex[:10])


def _new(seed):
    if not any(seed.get(k) for k in ("initial","draft","prompt")) and (ref:=journal.recent_chan_draft()):
        st.button("用最近的纏論草稿研究四小時與日線 · C",key="sr-chan-higher",
                  help="載入原稿 "+ref["draft_id"][-8:]+"，先顯示條件和費用。此按鈕不會送出請求。",
                  on_click=_high_draft,args=(ref,))
    nonce="sr-"+seed["nonce"]
    labels={k:k+" · "+v for k,v in mandate.MODES.items()}
    mode=st.segmented_control("研究自由度",list(labels),format_func=labels.get,default=seed.get("mode","B"),
                              required=True,key=nonce+"mode",width="stretch")
    st.caption(MODES[mode])
    prefix=nonce+mode
    initial=seed.get("initial",{})
    if seed.get("draft"):
        try:
            initial=mandate.from_draft(seed["draft"])
        except ValueError as e:
            st.warning(str(e))
            st.button("建立獨立研究",on_click=_request,key=prefix+"clear-seed")
            return
    prompt=seed.get("prompt","")
    if re.fullmatch(r"(?i)\s*(?:我要|開始|開始用|打開|打开|請用|请用|進入|进入|用)?\s*(?:[ABC]\s*(?:模式|mode)|(?:模式|mode)\s*[ABC])\s*[。！!]?\s*",prompt):
        prompt=""
    first=prompt or initial.get("goal") or (mandate.FREE_GOAL if mode=="C" else mandate.CHAN_GOAL)
    if prompt and not initial and mode=="B" and not re.search("[纏缠][論论]|[一二三][買买]",first):
        initial={"basis":"idea"}
    if initial.get("draft_id"):
        with st.expander("已連結原稿 · "+initial["draft_id"][-8:],key=prefix+"draft"):
            st.text(initial.get("draft_text",""))
        universe=((seed.get("draft") or {}).get("preferences") or {}).get("universe")
        if universe and not initial.get("symbols"):
            st.warning("草稿指定「"+str(universe)[:80]+"」。目前未載入歷史成分名單，請另選樣本。")
            if not st.checkbox("我會另選研究標的，結果只代表該樣本",key=prefix+"subsample"):
                return
    left,right=st.columns([1.22,1],gap="medium")
    with left,st.container(border=True,gap="small"):
        st.subheader("研究問題",anchor=False)
        goal=st.text_area("目標與想法",value=first,max_chars=2000,height=105,key=prefix+"goal")
        if problem:=scout.incompatible(goal):
            st.warning(problem)
            return
        defaults={**initial.get("book",{}),**{k:initial[k] for k in ("start","end","source") if k in initial}}
        parsed=scout.settings(goal)
        hints=scout.goal_hints(goal)
        if "objective" in initial and goal==initial.get("goal"):
            # An explicit edit to the saved form outranks a suggestion in its old prompt.
            hints={k:initial[k] for k in hints}
            parsed={}
        defaults.update(parsed)
        for name,val in defaults.items():
            if name in portfolio.BOUNDS:
                lower,upper=portfolio.BOUNDS[name]
                if not lower<=val<=upper:
                    st.warning(BOOK[name]+f" 超出可用範圍 {lower} 至 {upper}，請在目標中核對。")
                    return
        requested=scout.requested(goal)
        suggested={**defaults,**hints,"pool":[requested,sorted(scout.excluded(goal))]}
        last=st.session_state.get(prefix+"suggested",{})
        if last and suggested!=last:
            for name in set(last)|set(suggested):
                if last.get(name)!=suggested.get(name):
                    suffix={"picks":"chanpicks","flat_daily":"flat","max_dd":"dd"}.get(name,name)
                    st.session_state.pop(prefix+suffix,None)
        st.session_state[prefix+"suggested"]=suggested
        if parsed:
            st.caption("從文字帶入的設定　"+" · ".join(f"{BOOK.get(k,{'picks':'買點','start':'開始日','end':'結束日'}.get(k,k))} {v}"
                       for k,v in parsed.items())+"。執行以表單為準。")
        inferred={"basis":"chan"} if "picks" in parsed or re.search("[纏缠][論论]",goal) else {}
        opts=_basis(prefix,mode,{**inferred,**initial,**defaults})
        high=False
        if opts["basis"]=="python" or mode!="A":
            suggested_high=initial.get("higher",False) or bool(re.search(r"(?:4|四)\s*(?:小[時时]|[Hh])",goal))
            high=st.checkbox("提供四小時與日線纏論欄位",value=suggested_high,key=prefix+"higher")
            if high:
                st.caption(higher.NOTE)
                if initial.get("higher") and mode=="C" and opts["basis"]=="idea":
                    st.caption("原稿僅作研究材料。首版由模型撰寫。預填快取中未標記探索或最終測試的標的，"
                               "預設固定停損 4%，最長持有 780 根五分鐘線，可在下方修改。")
        if "picks" in parsed and opts["basis"]!="chan":
            st.warning("文字提到限定買點，目前的起始方法未套用這項限制。請核對起始方法或另列不可更改的條件。")
        col1,col2=st.columns([1.6,1])
        objective=col1.selectbox("驗收優先次序",list(mandate.OBJECTIVES),format_func=mandate.OBJECTIVES.get,
                          index=list(mandate.OBJECTIVES).index(hints["objective"]),key=prefix+"objective")
        dd=col2.number_input("最大回撤 %",0.1,50.,max(.1,hints["max_dd"]),step=.5,key=prefix+"dd")
        flat=st.checkbox("每日收市前平倉",value=hints["flat_daily"],key=prefix+"flat")
        if hints["max_dd"]!=10. or hints["flat_daily"] or hints["objective"]!="robust":
            st.caption(f"題目提示　{mandate.OBJECTIVES[hints['objective']]} · 回撤 {hints['max_dd']:g}%"
                       +(" · 不隔夜" if hints["flat_daily"] else "")+"。以上方設定為準。")
        book=_book(prefix,defaults)
    with right,st.container(border=True,gap="small"):
        st.subheader("資料與預算",anchor=False)
        preset=initial.get("symbols")
        if requested and (not initial.get("objective") or goal!=initial.get("goal")):
            preset=requested if preset else None
        data,uploads,problem=_source(prefix,goal,mode,preset,defaults)
        col1,col2=st.columns(2)
        limit_n=initial.get("max_rounds",6) if mode==seed.get("mode") else 6
        rounds=col1.number_input("版本上限",1,16,1 if mode=="A" else limit_n,disabled=mode=="A",key=prefix+"limit")
        minutes=col2.number_input("時間上限（分鐘）",1,120,max(1,initial.get("max_seconds",900)//60),key=prefix+"time")
        cloud=False
        cap=0.
        model,key="",None
        if mode!="A":
            cloud=st.toggle("用 OpenAI 寫碼和修復",value=opts["basis"]=="idea",key=prefix+"cloud-"+opts["basis"])
        if cloud:
            if mode=="C" and high and opts["basis"]=="chan":
                st.caption("已選高週期纏論。首版交由模型以四小時或日線結構撰寫，原始 30 分鐘規則只供參照。")
            model,key=_session_connection()
            if not key:
                problem=problem or ("請在頁首「本次工作階段的 OpenAI 連線」輸入金鑰，再核對本題預算。"
                          if st.session_state.get("sr_isolated_page") else "請在 Winter 設定中連接已核定費率的 OpenAI 模型。")
            else:
                limit=min(float(research_budget.task_limit()),float(research_budget.DAILY_LIMIT_USD))
                if limit<.01:
                    problem=problem or "目前的研究費用上限為零。"
                else:
                    cap=st.number_input("本題模型費用上限（美元）",.01,limit,min(1.,limit),step=.1,key=prefix+"usd")
                    st.caption(f"{model} · 與其他研究共用每日 US$ {research_budget.DAILY_LIMIT_USD:g} 限額。")
        else:
            st.caption("本機演算法 · 模型費用 US$ 0。依畫面條件搜尋和寫程式，自由描述請使用雲端。")
    if problem:
        st.warning(problem)
        return
    try:
        ref={k:initial[k] for k in ("draft_id","draft_hash","draft_text") if k in initial}
        p=mandate.create(mode=mode,goal=goal,**opts,**ref,**data,book=book,max_rounds=rounds,
                        max_seconds=minutes*60,objective=objective,max_dd=dd,flat_daily=flat,
                        cloud=cloud,model=model,max_usd=cap,higher=high)
    except ValueError as exc:
        st.info(str(exc))
        return
    with st.expander("核對鎖定條件、首版程式及驗收要求",key=prefix+"preview"):
        st.text(mandate.scope(p))
        st.text("研究樣本　"+" · ".join(p["symbols"]))
        if p["entry"]:
            st.code("ENTRY  "+p["entry"]+"\nEXIT   "+p["exit"],language=None)
        if base:=author.baseline(p):
            st.code(base["source"],language="python")
        st.caption("開發期至少 24 筆，驗證期 60 日及 15 筆，最終期 120 日及 30 筆。須檢查分段、集中度、雙倍成本、回撤和最終期區塊重抽樣。")
        st.caption("程式只能用允許欄位，無法任意執行 Python。每版可額外修復一次。未指定的文字條件不會自動變成硬性限制。")
    consent=False
    if cloud:
        consent=st.checkbox("授權本題發送目標、草稿節錄、程式和開發期統計，最多 US$ "+f"{cap:.2f}",
                            value=False,key=prefix+"consent-"+mandate.fingerprint(p)[:16])
    if st.button("開始研究",type="primary",icon=":material/play_arrow:",key=prefix+"begin",disabled=cloud and not consent):
        rid=journal.create(p,uploads)
        research.start(rid,key=key if cloud else None,consent=consent)
        _request(rid)
        st.session_state["sr_seed"]=dict(mode=mode,nonce=uuid4().hex[:10])
        st.rerun()


def _pct(x):
    return f"{x:+.2f}%" if x is not None else "—"


def _inspect(doc):
    rid=doc["id"]
    rows=doc["attempts"]
    validation={x["index"]:x for x in doc["validations"]}
    if not rows:
        return
    overview=[]
    for r in rows:
        m=r.get("train",{})
        v=validation.get(r["index"],{})
        overview.append({"版本":f"V{r['index']+1}","假設":r["title"],"成交":m.get("trades"),
                         "開發淨回報":_pct(m.get("return_pct")),"驗證淨回報":_pct(v.get("metrics",{}).get("return_pct")),
                         "驗證雙倍成本":_pct(v.get("stress",{}).get("return_pct")),
                         "開發判定":report.TRIALS[r["outcome"]]})
    st.dataframe(overview,hide_index=True,alt="各版策略、交易數及分段淨回報")
    i=st.selectbox("檢查版本",list(range(len(rows))),key=rid+"inspect",
                 format_func=lambda i:f"V{i+1} · "+rows[i]["title"])
    trial=rows[i]
    st.text("改動　"+trial["change"])
    st.text("推翻條件　"+trial["falsifier"])
    if comparison:=report.remedy_text(trial):
        st.text("虧損條件對照　"+comparison)
    diag=trial.get("diagnosis",{})
    for issue in diag.get("issues",[]):
        st.caption(issue["title"]+"　"+issue["evidence"])
    if trial.get("error"):
        st.warning(trial["error"])
    if diag.get("armed"):
        st.caption(f"進入等待 {diag['armed']} 次 · 明確取消 {diag['cancelled']} 次")
    reasons=next((x["reasons"] for x in doc.get("review",{}).get("reviewed",[]) if x["index"]==i),[])
    if reasons:
        st.text("驗收紀錄　"+" ".join(reasons))
    with st.expander("Python 原始碼與改動",key=rid+"code"):
        st.caption(report.ORIGINS.get(trial["origin"],"")+" · "+trial.get("sha256","")[:16])
        st.code(trial["source"],language="python")
        if i:
            change=unified_diff(rows[i-1]["source"].splitlines(),trial["source"].splitlines(),
                                fromfile=f"V{i}",tofile=f"V{i+1}",lineterm="")
            st.code("\n".join(change),language="diff")
        if trial["repairs"]:
            st.json(trial["repairs"])
    if not trial.get("train"):
        return
    options=[k for k in report.PHASES if f"{k}-v{i+1}.json" in doc["files"]]
    detail=st.expander("共用帳戶曲線和逐筆紀錄",on_change="rerun",key=rid+"fills")
    if detail.open and options:
        with detail:
            phase=st.pills("時段",options,default=options[-1],format_func=report.PHASES.get,required=True,key=rid+"phase"+str(i))
            stats=json.loads(journal.read_file(doc,f"{phase}-v{i+1}.json"))
            m=stats["metrics"]
            cols=st.columns(4)
            for col,label,val in zip(cols,["淨回報","最大回撤","同期等權持有","成本"],
                    [_pct(m["return_pct"]),f"{m['drawdown_pct']:.2f}%",_pct(m["benchmark_pct"]),f"US$ {m['costs']:,.2f}"]):
                col.metric(label,val)
            chart=pd.DataFrame(stats["curve"],columns=["日期","權益","現金","持倉數"])
            chart["日期"]=pd.to_datetime(chart["日期"])
            st.line_chart(chart,x="日期",y="權益",color="#0E8279",height=230,alt="所選版本在此時段的模擬帳戶權益")
            st.caption(f"同時競爭 {m['competing_bars']} 根 · 最多 {m['peak_positions']} 隻 · 最低現金 US$ {m['min_cash']:,.2f}")
            if stats["trades"]:
                st.dataframe(stats["trades"],hide_index=True,alt="模擬逐筆成交，時間為美東時區")
            else:
                st.info("這段期間沒有成交。")

def _clone(doc):
    keep={k:doc["plan"][k] for k in ("basis","goal","draft_id","draft_text","draft_hash","entry","exit",
                                      "picks","must","code","symbols","book","objective","flat_daily","max_dd",
                                      "source","start","end","max_seconds","max_rounds")}
    keep["higher"]=doc["plan"].get("higher",False)
    st.session_state["sr_seed"]=dict(mode=doc["plan"]["mode"],initial=keep,nonce=uuid4().hex[:10])
    st.session_state["sr_page"]="new"


def _record(rid):
    doc=journal.load(rid)
    p=doc["plan"]
    finished=doc["state"] in journal.TERMINAL
    live=not finished and research.running(rid)
    status=report.outcome(doc)
    with st.container(border=True,gap="small"):
        with st.container(horizontal=True,vertical_alignment="center"):
            st.badge(p["mode"]+" · "+mandate.MODES[p["mode"]],color="blue")
            st.badge(report.STATUSES.get(status,doc["phase"]),color="green" if status=="passed" else "gray")
            st.caption(_hk(doc["created"])+" HKT · "+rid[-8:])
        st.text(p["goal"])
        st.caption(" · ".join(p["symbols"]))
        if not finished:
            st.progress(min(len(doc["attempts"])/p["max_rounds"],1.),text=doc["phase"])
        a,b,c,d=st.columns(4)
        a.metric("策略版本",f"{len(doc['attempts'])} / {p['max_rounds']}")
        b.metric("研究時間",f"{doc['elapsed']:.0f} / {p['max_seconds']} 秒")
        c.metric("模型費用",f"US$ {doc.get('receipt',{}).get('cost_usd',0):.4f}")
        d.metric("最終期","已開啟" if doc.get("opened") else "未開啟")
        if doc.get("writer_stop"):
            st.warning(doc["writer_stop"])
        if doc.get("experience",{}).get("studies"):
            seen=doc["experience"]
            st.caption(f"已參考 {len(seen['studies'])} 份同題開發紀錄，排除 {len(seen['rejected'])} 種被否決或重複的程式結構。")
        if not finished and doc.get("continuous"):
            st.info("此題由長期研究部管理。請使用長期研究頁的暫停、繼續或停止鍵。")
        elif not finished:
            if live:
                with st.container(horizontal=True):
                    if st.button("暫停",icon=":material/pause:",key=rid+"pause"):
                        journal.request(rid,"pause")
                        st.rerun()
                    if st.button("取消研究",icon=":material/stop:",key=rid+"stop"):
                        journal.request(rid,"cancel")
                        st.rerun()
                st.caption("目前步驟完成後暫停或取消。最終期一旦開啟會完成該次驗證。")
            else:
                key,consent=None,False
                if p["cloud"]:
                    model,key=_session_connection()
                    consent=st.checkbox(f"恢復本題雲端授權，上限仍為 US$ {p['max_usd']:.2f}",
                                        key=rid+"renew",disabled=not key or model!=p["model"])
                with st.container(horizontal=True):
                    if st.button("恢復研究",type="primary",icon=":material/play_arrow:",key=rid+"resume",
                                 disabled=p["cloud"] and not consent):
                        journal.request(rid,"resume")
                        research.start(rid,key=key,consent=consent)
                        st.rerun()
                    if st.button("結束本題",key=rid+"end"):
                        journal.request(rid,"cancel")
                        research.start(rid)
                        st.rerun()
        elif status=="passed":
            final=doc["final"]
            st.success(f"V{final['index']+1} 達到研究門檻。只供獨立重現，未授予任何下單權限。")
            st.text(f"最終期 {final['metrics']['trades']} 筆，淨回報 {_pct(final['metrics']['return_pct'])}，"
                    f"雙倍成本 {_pct(final['stress']['return_pct'])}。")
        elif status=="rejected" and not doc.get("opened") and doc.get("review",{}).get("reviewed"):
            st.info("沒有候選符合全部門檻。最終期保持封存。")
            for row in doc["review"]["reviewed"]:
                st.caption(f"V{row['index']+1}　"+" ".join(row["reasons"]))
        else:
            st.info(" ".join((doc["decision"] or {}).get("reasons",[])) or "未發佈候選。")
    if finished:
        with st.container(horizontal=True,vertical_alignment="center"):
            if not doc.get("continuous"):
                st.button("沿用研究起點",key=rid+"clone",on_click=_clone,args=(doc,),icon=":material/content_copy:")
            st.download_button("下載報告",report.page([doc]),f"Winter-{rid[-8:]}.html","text/html",on_click="ignore",key=rid+"html")
            with st.popover("研究包",icon=":material/folder_zip:",on_change="rerun",key=rid+"export") as package:
                if package.open:
                    st.caption("包含各版 Python、假設、逐筆回測、費用、資料指紋與研究記憶。原始行情和金鑰不會打包。")
                    st.download_button("下載 ZIP",report.bundle(doc),f"Winter-{rid[-8:]}.zip","application/zip",
                                       on_click="ignore",key=rid+"zip")
    if p["mode"]=="C" and status!="passed":
        detail=st.expander("檢視未發佈的 C 模式實驗",key=rid+"research",on_change="rerun")
        if detail.open:
            with detail:
                _inspect(doc)
    else:
        _inspect(doc)
    with st.expander("任務紀錄與資料範圍",key=rid+"audit"):
        st.text(mandate.scope(p))
        if doc.get("periods"):
            st.dataframe([dict(時段=label,開始=doc["periods"][k]["start"],結束=doc["periods"][k]["end"],
                              交易日=doc["periods"][k]["days"]) for k,label in report.PHASES.items()],
                         hide_index=True,alt="封存時段")
        st.dataframe(journal.events(rid),hide_index=True,alt="本機任務日誌")
        st.json({k:doc.get(k) for k in ("snapshot","engine_hash","seal","rules","sources","method_report","receipt")},expanded=False)
        if p["source"]=="academic":
            st.caption(sources.NOTICE)
    if doc["state"]!=journal.load(rid)["state"]:
        st.rerun()


def _records(rows):
    if not rows:
        st.info("尚未建立研究。")
        st.button("建立研究",on_click=_request,key="sr-empty")
        return
    labels={r["id"]:f"{r['mode']} · {_hk(r['created'])} · {report.STATUSES.get(r['result'] or r['state'],r['phase'])} · {r['goal'][:50]}" for r in rows}
    selected=st.session_state.get("sr_selected")
    if selected and selected not in labels:
        st.session_state.pop("sr_selected",None)
    rid=st.selectbox("已保存的研究",list(labels),format_func=labels.get,key="sr_selected")
    row=next(r for r in rows if r["id"]==rid)
    if row["state"] in ("ready","running"):
        @st.fragment(run_every="3s")
        def poll():
            state=journal.load(rid)["state"]
            if state not in ("ready","running"):
                st.rerun()
            _record(rid)
        poll()
    else:
        _record(rid)


def _learning(rows):
    st.subheader("研究方法如何改進",anchor=False)
    st.write("Harness² 重播同一批開發紀錄，對照原方法、覆蓋率、成本與風險，以及綜合次序。候選只影響遇到同類失敗時先試哪種改動。")
    st.caption("須有至少三個後續且樣本不重疊的有效對照，平均效用差超過 0.1，至少三分之二勝出，才替換同類任務的預設次序。不改動風控、評分或最終測試。")
    registry=methods.registry()
    if registry:
        st.dataframe(registry,hide_index=True,alt="研究方法版本、來源及不重疊的驗證次數")
        for row in registry:
            if row["state"]=="active":
                name=row["id"]
                with st.expander("管理 "+name,key="manage-"+name):
                    if st.button("撤回這版研究方法",key="rollback-"+name):
                        methods.rollback(name)
                        st.rerun()
    else:
        st.info("尚未有適合進一步驗證的研究方法。")
    if rows:
        st.divider()
        labels={r["id"]:f"{r['mode']} · {_hk(r['created'])} · {r['goal'][:55]}" for r in rows}
        rid=st.selectbox("研究記憶",list(labels),format_func=labels.get,key="sr-memory-id")
        mem=journal.memories(rid)
        names={k:v+f" · {sum(r['category']==k for r in mem)}" for k,v in CATEGORIES.items()}
        cat=st.pills("類別",list(names),format_func=names.get,default="method",required=True,key="sr-memory-cat")
        items=[r["value"] for r in mem if r["category"]==cat]
        if items:
            st.json(items,expanded=2)
        else:
            st.caption("這個類別尚無紀錄。")


def show(*,standalone=False):
    _switch()
    st.session_state["sr_isolated_page"]=standalone
    if standalone:
        st.caption("WINTER　/　A3　·　美股歷史研究")
    with st.container(horizontal=True,vertical_alignment="center"):
        st.subheader(t("自主策略研究","Autonomous strategy research"),anchor=False,width="content")
        st.badge(t("模擬研究 · 無下單權限","Simulation · No orders"),color="gray")
    rows=journal.history()
    pages={**PAGES,"records":f"任務紀錄 · {len(rows)}","continuous":"長期研究"}
    page=st.pills("研究工作區",list(pages),default="new",required=True,key="sr_page",
                  format_func=pages.get,label_visibility="collapsed")
    if standalone and page!="continuous":
        _connection_settings()
    try:
        if page=="continuous":
            from ..continuous.ui import show as show_continuous
            show_continuous()
        elif page=="new":
            _new(st.session_state["sr_seed"])
        elif page=="records":
            _records(rows)
        else:
            _learning(rows)
    except (ValueError,OSError,sqlite3.Error) as exc:
        st.error(str(exc) if isinstance(exc,ValueError) else "無法讀取研究紀錄。請確認資料和本機權限。")
