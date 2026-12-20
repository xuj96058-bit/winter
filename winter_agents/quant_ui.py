"""The strategy development desk. Manual reviews and bounded, tab-local offline rounds."""
import sqlite3

import pandas as pd
import streamlit as st

from . import quant_committee as committee, quant_desk as desk
from .chat_ui import tr as t

ERRORS = (ValueError, OSError, RuntimeError, sqlite3.Error, KeyError, ArithmeticError)


def _decision(code):
    return {"reject":t("淘汰","Rejected"), "revise":t("退回研究","Revise"),
            "insufficient":t("資料不足","Insufficient"), "duplicate":t("重複訊號","Duplicate"),
            "exploratory":t("僅供探索","Exploratory"),
            "eligible_for_holdout":t("可申請留出檢查","Eligible for historical holdout")}.get(code, code)


def _flags(codes):
    labels = dict(negative_net="扣費虧損", drawdown="回撤達 25%", cost_fragile="雙倍成本不通過",
                  borrow_fragile="借券費敏感", execution_delay="延遲後虧損", unstable_neighbors="鄰近參數不穩",
                  year_concentration="盈利年度不足", top_five_dependency="依賴最佳五日",
                  multiple_testing_not_significant="多重校正未通過", low_deflated_sharpe="校正後夏普不足",
                  high_backtest_overfitting="過擬合風險", nonpositive_lower_bound="平均收益下界不為正",
                  rare_rebalances="調倉樣本不足", weak_fixed_rule="固定規則逐段表現不足",
                  nonpositive_walk_forward="逐段選優虧損", weak_fold_consistency="正回報分段不足")
    return "、".join(t(labels.get(c,c),c.replace("_"," ")) for c in codes) or "—"


def _table(data, label):
    st.dataframe(data, hide_index=True, alt=label)


def _select(key):
    return st.selectbox(t("研究規則","Research rule"),list(committee.RULES),
                        format_func=lambda k:committee.RULES[k]["title"],key=key)


def _export(obj, name):
    st.download_button(t("下載研究底稿","Download evidence"),committee.encode(obj),
                       name+".json","application/json",key="quant-export-"+name,on_click="ignore")


def _results(doc, entries):
    st.caption(t("2020-03-02 至 2024-12-31 · 已見歷史 · 5 個主規則 × 3 個窗口 · 下一交易日開盤成交",
                 "Mar 2020–Dec 2024 · Previously seen history · Five rules, three windows each · Next open"))
    _table([{t("規則","Rule"):k, t("裁決","Decision"):_decision(v["decision"]),
             t("扣費累計 %","Net %"):v["base"]["return_pct"],t("最大回撤 %","Drawdown %"):v["base"]["max_drawdown_pct"],
             t("雙倍成本 %","Double costs %"):v["stress"]["double"]["return_pct"],
             t("延遲 %","Delayed %"):v["stress"]["delay"]["return_pct"],
             t("去最佳五日 %","Ex top 5 %"):v["stress"]["without_top_five"]["return_pct"]}
            for k,v in doc["strategies"].items()],t("固定策略及反證","Strategies and stresses"))
    kind = _select("quant-rule")
    item = doc["strategies"][kind]
    rule = item["rule"]
    st.write(rule["description"])
    if rule["source"]:
        st.link_button(rule["authors"],rule["source"])
    st.caption(rule["limitations"])
    st.write(_decision(item["decision"])+" · "+_flags(item["flags"]))
    data = item["statistics"]
    cols = st.columns(3)
    for col,label,group,key in ((cols[0],"DSR","dsr","probability"),(cols[1],"PBO","pbo","probability"),
                                (cols[2],t("校正 p 值","Adjusted p"),"multiple_testing","adjusted_p_value")):
        val = (data.get(group) or {}).get(key)
        col.metric(label, "—" if val is None else f"{val:.4f}",border=True)
    st.caption(t("DSR 為校正夏普的機率指標，PBO 衡量選優過擬合。逐段驗證使用 5 日清除與 5 日隔離，獨立核算每日淨值。所有統計只涵蓋本輪預定的 15 個配置。",
                 "Deflated Sharpe probability and PBO are diagnostics for this fixed 15-trial family. Walk-forward uses five-session purge and embargo. NAV is independently recomputed."))
    nav = pd.DataFrame({str(n):doc["returns"][kind+"_"+v] for n,v in zip(
        rule["windows"],("short","main","long"))}, index=pd.to_datetime(doc["dates"]))
    st.line_chart((1+nav).cumprod(),alt=t("三個窗口的扣費淨值","Net NAV by lookback window"))
    with st.expander(t("裁決證據、交易成本及逐段核對","Evidence, costs and walk-forward checks")):
        st.write(t("每邊佣金和滑價各 5 基點，年化借券費假設 1%，現金零息，期末平倉。無即時借券供應、容量及衝擊數據。主策略以兩套記帳方法交叉核對，共用行情與訊號。",
                   "5 bps each for commission and slippage, 1% annual borrow, zero cash yield, terminal exit. No live borrow, capacity or impact data. Two accounting methods share inputs and signals."))
        st.json(item,expanded=False)
    status,names = desk.gate(entries)
    st.info({"blocked":t("沒有規則通過全部門檻，歷史留出保持封存。","No eligible rule. Historical tail remains sealed."),
             "adaptive":t("已啟動追加研究，本版不再有權開封。","Adaptive search started. The holdout stays closed."),
             "eligible":t("合資格","Eligible")+" · "+", ".join(names),
             "consumed":t("本機已使用一次性開封名額。","Historical token consumed.")}.get(status,status))
    if status=="eligible":
        st.caption(t("2025 年起的歷史留出在其他工具可能已被查看，不能證明獨立樣本外績效。所有合格規則一次開封，失敗也會記錄。",
                     "This historical tail may have been seen elsewhere. All eligible rules open together once. Failure consumes the ticket."))
        if st.button(t("一次開封全部合資格規則","Open all qualifying rules once"),key="quant-unlock"):
            desk.unlock()
            st.rerun()
    for entry in entries:
        if entry["action"]=="archive":
            st.json(entry["data"], expanded=False)
    _export(doc,"Winter-research-"+committee.digest(doc)[:10])


def _factors():
    from . import quant_factor_lab as lab
    panel = st.selectbox(t("行情截面","Market panel"),["auto","cn","us","us_vwap","us_vwap_broad"],key="quant-panel")
    report = lab.report(panel=panel)
    if report["pending"]:
        with st.container(horizontal=True):
            count = st.selectbox(t("每批上限","Batch size"), [24,96,478],key="quant-limit")
            if st.button(t("續跑未完成因子","Resume remaining factors"),key="quant-batch"):
                with st.spinner(t("逐訊號截斷歷史計算中","Scoring truncated histories")):
                    report = lab.run_batch(panel=panel,limit=count)
    st.progress(report["completed"]/478,text=f'{report["completed"]} / 478')
    cols=st.columns(4)
    for col,k,label in zip(cols,("evaluated","insufficient","duplicates","eligible"),
                           (t("可評估","Scored"),t("資料不足","Insufficient"),t("相似排名","Similar ranks"),t("探索候選","Candidates"))):
        col.metric(label,report[k],border=True)
    st.caption(t("每 20 個交易日觀察一次。使用訊號翌日開盤至第 1、5、20 日收盤。BY 校正涵蓋 1,434 次比較。相似排名屬可評估因子的子集。僅供探索，資料版本與成分可能帶來偏差。",
                 "Every 20 sessions. Next open through closes 1, 5 and 20. BY across 1,434 comparisons. Similar ranks are a subset. Exploratory, subject to vintage and membership bias."))
    if not report["cards"]:
        return
    horizon = st.radio(t("預測交易日","Horizon"),["1","5","20"],horizontal=True,index=2)
    group = st.selectbox(t("篩選","Filter"),["all","eligible","insufficient","duplicate","evaluated"])
    cards = {c["id"]:c for c in report["cards"] if group in ("all",c["status"]) or
             (group=="eligible" and c["eligible"]) or (group=="duplicate" and c["duplicate_of"])}
    if cards:
        _table([dict(ID=k, **v["metrics"][horizon], reason=v["reason"],duplicate=v["duplicate_of"],
                     turnover_pct=v["turnover_pct"],net_20d_pct=v["net_return_pct"]) for k,v in cards.items()],
               t("因子篩查結果","Factor screening"))
        card = cards[st.selectbox(t("因子研究卡","Factor card"),list(cards),key="quant-card")]
        st.write(card["name"]+" · "+str(card["panel"])+" · "+card["reason"])
        st.caption(t("換手為目標單邊權重變化。20 日扣費數字是分次等權籃子的平均回報，沒有連乘。","Target turnover is one-way. The 20-day net figure averages independent baskets without compounding."))
        st.json(card,expanded=False)
    _export(report,"Winter-factors-"+report["run_id"][:10])


def _allocation(doc):
    study=doc["allocation"]
    st.warning(t("壓力測試納入所有規則，包括已淘汰策略。目標比重僅用來檢查集中風險。實際倉位由風控部決定。",
                 "Stress test includes rejected rules. Weights diagnose concentration. Risk retains sizing authority."))
    st.caption(t("按過去 63 日波動率倒數，每月重配，每個策略目標上限 40%。另計調倉成本，與同成本等權比較。",
                 "Monthly inverse volatility using the prior 63 sessions. 40% target cap, additional turnover costs and equal-weight control."))
    if study["status"]=="ok":
        _table([dict(model=k,**study[k]) for k in ("risk_weighted","equal_weight")],t("組合比較","Portfolio comparison"))
        st.dataframe(pd.DataFrame(study["correlations"]),alt=t("策略相關性","Strategy correlation"))
        st.area_chart(pd.DataFrame([dict(date=pd.Timestamp(r["date"]),**r["weights"]) for r in study["weights"]]).set_index("date"),
                      alt=t("模擬配置變化","Simulated strategy weights"))
        st.write(t("風險提示","Risk flags")+" · "+", ".join(study["failure_flags"]))
    st.json(study,expanded=False)


def _forward(doc):
    from . import quant_forward as f
    st.write(t("按紐約時間鎖定登記後 63 個交易日。無論原裁決為何，結算只用作觀察。到期前不會接受行情，亦不會下載或下單。",
               "Register the next 63 New York sessions for observation only. No early settlement, downloads or orders."))
    k=_select("quant-register-rule")
    if st.button(t("登記未來觀察期","Register observation"),key="quant-register"):
        f.register(doc,k)
    rows=f.history()
    if not rows:
        st.info(t("尚未登記前瞻研究。","No prospective studies."))
        return
    labels={r["id"]:r for r in rows}
    row=labels[st.selectbox(t("登記紀錄","Registration"),list(labels),
        format_func=lambda i:" · ".join(labels[i][v] for v in ("kind","start","end","status")))]
    st.caption(t("300 日預熱。每列填寫拆股調整開收盤、含息調整收盤、股息、來源 HTTPS 網址及到期後 UTC 擷取時間。原始 CSV 存入本機私人資料庫，請勿提供金鑰或帳戶資料。無獨立供應商簽章。",
                 "300 warmup sessions. Supply split-adjusted opens and closes, adjusted closes, dividends, HTTPS source and UTC capture after maturity. Raw CSV saved locally. No credentials. Source not independently signed."))
    if row["status"]=="settled":
        st.json(row["report"],expanded=False)
    else:
        st.download_button(t("下載行情模板","Download template"),f.template(row["id"]),"Winter-forward.csv","text/csv",on_click="ignore")
        if row["status"]=="ready":
            file=st.file_uploader(t("上載完整行情","Upload full panel"),type=["csv"],key="forward-"+row["id"])
            if file and st.button(t("一次結算","Settle once")):
                f.settle(row["id"],file.getvalue())
                st.rerun()


def _review(doc, entries):
    from early_winter.workbench.settings import connection_values
    from . import research_budget as budget
    st.write(t("研究員選擇新假設，反方另選壓力測試。兩次獨立請求可用相同模型。數據、程式、回測及統計由本機檢查，委員會按固定門檻裁決。追加研究只作探索。",
               "A researcher selects a hypothesis and a separate critic picks a stress. Two requests may share one model. Local code and fixed gates decide. Adaptive results are exploratory."))
    kind=_select("quant-research-target")
    mode=st.radio(t("本輪方法","Mode"),["rules","cloud"],horizontal=True,
                  format_func={"rules":t("固定規則","Rules"),"cloud":"OpenAI"}.get,key="quant-engine")
    ready=True
    key=None
    if mode=="cloud":
        provider, model, _, valid, _ = connection_values()
        key=st.session_state.get("ai_api_key","").strip()
        ready=provider=="openai" and model==desk.agents.MODEL and valid and bool(key)
        if ready:
            st.caption(t("只傳送策略代碼、公開行情回測統計及測試選項。最多兩次付費請求，共用一次研究上限。",
                         "Only public replay metrics, model codes and permitted tests. Two paid requests maximum, same job limit.")+
                       f' {model} · USD {budget.task_limit():.2f} / {budget.daily_budget_summary()["available_usd"]:.2f}')
        else:
            st.warning(t("請在本分頁選擇 OpenAI、gpt-6.2-sol，並提供相符的金鑰。","Use OpenAI gpt-6.2-sol and its session key."))
    past=desk.trials(entries,doc)
    count=sum(r["kind"]==kind for r in past)
    st.caption(t("啟動追加研究會關閉本版尚未使用的歷史留出資格。","Starting adaptive research closes this family’s unopened historical gate."))
    if st.button(t("執行研究與反證","Run research and challenge"),key="quant-challenge",
                 disabled=not ready or count>=(3 if kind=="rotation" else 4),type="primary"):
        with st.spinner(t("正在獨立核算","Verifying the replay")):
            desk.experiment(kind,mode=mode,key=key)
        st.rerun()
    for i,row in enumerate(reversed(past)):
        label=committee.RULES[row["kind"]]["title"]
        with st.expander(label+" · "+_decision(row["decision"])+f' · #{row["trial_count"]}',expanded=i==0):
            researcher,critic=row["researcher"],row["critic"]
            st.caption(researcher.get("model",t("固定規則","Rules"))+
                       f' · USD {researcher["cost_usd"]+critic["cost_usd"]:.6f}')
            st.write(t("研究員","Researcher")+" · "+desk.agents.HYPOTHESES[researcher["tool"]])
            if researcher["tool"]=="half_turnover":
                before,after=row["base"]["turnover"],row["experiment"]["turnover"]
                st.caption(t("累計雙邊換手倍數","Cumulative two-way turnover")+f" · {before:.2f}× → {after:.2f}×")
            st.write(t("反方","Critic")+" · "+critic["description"])
            labels={"base":t("原規則","Original"),"experiment":t("新假設","Variant"),"stress":t("壓力測試","Stress")}
            _table([{t("情境","Case"):v, t("扣費累計 %","Net %"):row[k]["return_pct"],
                     t("最大回撤 %","Drawdown %"):row[k]["max_drawdown_pct"],
                     t("夏普比率","Sharpe"):row[k]["sharpe"]} for k,v in labels.items()],
                   t("研究與反證","Challenge results"))
            if row["decision"]=="reject":
                reasons=[]
                if row["experiment"]["return_pct"]<=0:
                    reasons.append(t("新假設扣費後未獲利","Nonpositive net return"))
                if row["stress"]["return_pct"]<=0:
                    reasons.append(t("壓力測試後未獲利","Nonpositive stressed return"))
                if row["experiment"]["max_drawdown_pct"]>=committee.POLICY["maximum_drawdown_pct"]:
                    reasons.append(t("新假設最大回撤達 25%","Variant drawdown ≥25%"))
                st.warning(t("淘汰原因","Rejection reasons")+" · "+" · ".join(reasons))
            st.caption(t("在已用過的歷史上追加測試，不能取得交易資格。","Additional tests on seen history cannot authorize trading."))
            st.json({k:v for k,v in row.items() if k!="candidate_returns"},expanded=False)


@st.fragment(run_every="60s")
def _tick():
    remaining=st.session_state.get("quant-left",0)
    if not remaining:
        return
    if st.button(t("停止本機研究","Stop local study"),key="quant-stop"):
        st.session_state["quant-left"]=0
        st.rerun()
    st.caption(t("剩餘輪數","Rounds left")+f" · {remaining}")
    try:
        result=desk.cycle(mode=st.session_state["quant-auto-mode"])
        st.session_state["quant-left"]=0 if result["complete"] else remaining-1
        st.json(result)
        if not st.session_state["quant-left"]:
            st.rerun()
    except ERRORS:
        st.session_state["quant-left"]=0
        st.error(t("本機研究已停止，請核對資料或模型狀態。","Stopped. Check market data and model availability."))


def _loop(entries):
    st.write(t("此頁開啟時約每分鐘跑一輪。每輪最多補算 24 個因子和一項未試假設。完成後自動停止。離開此頁會暫停，不會使用雲端或開封留出段。",
               "While open, this view runs up to 24 factors and one untried hypothesis per minute. Stops when exhausted, pauses away. No cloud calls or holdout access."))
    if not st.session_state.get("quant-left"):
        with st.form("quant-local-rounds"):
            mode="rules"
            st.caption(t("自動循環使用固定規則。雲端評閱可在單輪研究選用。","Automatic rounds use fixed rules. Cloud review is available for individual rounds."))
            n=st.number_input(t("輪數上限","Maximum rounds"),1,20,1,step=1)
            if st.form_submit_button(t("啟動本機循環","Start local rounds")):
                st.session_state.update({"quant-left":int(n),"quant-auto-mode":mode})
                st.rerun()
    else:
        _tick()
    _table([dict(seq=e["seq"],utc=e["time"],action=e["action"],kind=e["data"].get("kind"),
                 decision=e["data"].get("decision"),sha256=e["sha256"][:14]) for e in reversed(entries)],
           t("研究日誌","Research log"))
    if entries:
        _export(entries,"Winter-quant-journal")


def show():
    from .intraday_upgrade import ensure_research_ui
    ensure_research_ui()
    st.subheader(t("量化研究室","Quantitative research lab"))
    if st.toggle(t("投研驗證中心","Research validation"),key="ev-quant-open"):
        import runtime
        from .evidence_ui import render
        render(st,runtime.storage_root())
        return
    st.caption(t("僅供研究 · 不改變風控、模擬執行或券商權限","Research only · No change to risk, paper or broker permissions"))
    views={"papers":t("論文與驗收","Studies"),"agents":t("獨立審查","Challenge"),"factor":t("因子篩查","Factors"),
           "portfolio":t("組合診斷","Allocation"),"forward":t("前瞻登記","Forward"),"rounds":t("自主研究","Local rounds")}
    view=st.segmented_control(t("研究工作","Task"),list(views),default="papers",required=True,
                              format_func=views.get,key="quant-view")
    try:
        if view=="factor":
            return _factors()
        entries=desk.history()
        if view=="rounds":
            return _loop(entries)
        doc=desk.current(entries)
        if view=="papers" or not doc:
            if st.button(t("重新核算五套策略","Reproduce five studies") if doc else t("執行五套策略驗收","Evaluate five strategies"),
                         key="quant-run",type="secondary" if doc else "primary"):
                with st.spinner(t("核對日線並獨立回放","Checking inputs and replaying")):
                    desk.research()
                st.rerun()
        if not doc:
            st.info(t("先完成預定的行業輪動、時序動能、低貝塔、統計套利及方差風險溢酬驗收。","Run the five predefined studies first."))
            return
        if view=="papers":
            _results(doc,entries)
        elif view=="portfolio":
            _allocation(doc)
        elif view=="agents":
            _review(doc,entries)
        elif view=="forward":
            _forward(doc)
    except ERRORS:
        st.error(t("未能完成，請檢查資料、登記時段、重複實驗或模型預算。未取得任何交易授權。",
                   "Check inputs, registration dates, duplicate runs or model budget. No trading permissions granted."))
