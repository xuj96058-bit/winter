"""Coverage, lineage and limitations of public, backfilled research data."""
import json
from . import evidence_market as market,evidence_filings as filings,evidence_data as data

LABELS=dict(finra="場外成交股數",nasdaq="財報日曆",eps="公布後 EPS 對照",fc="EPS 一致預期快照",
            ib="指示借券快照",borrow="借券變更",nyse="NYSE 成交價差",**{"605":"BZX 成交價差"})
KIND={"indicative_loan":"指示借券","loan_change":"費率變更","reported_eps":"已公布 EPS",
      "calendar_estimate":"日曆預期（未載實績）",
      "forecast_quarter":"季度預期","forecast_year":"年度預期","off_exchange":"場外成交","archived_loan":"早期借券存檔"}

def _archives(st,root):
    from . import evidence_loan_archive as loan,evidence_consensus_archive as consensus
    with st.expander("業績公布前已有日期的預期及歷史借券"):
        docs=consensus.observations(root)
        if docs:
            names=sorted({r["symbol"] for r in docs})
            st.markdown("**FactSet 與公司彙編的分析師預期**")
            st.caption(f"共 {len(docs)} 筆，涉及 {len(names)} 家公司。發表日精確到日。這批原始報告在事後收集，只供重建。年度預期保留各次版本。")
            choice=st.selectbox("篩選預期",["全部",*names],key="ev-archive-company")
            st.dataframe([{"代號":r["symbol"],"財期":r["period"],"發表日":r["published_date"],"業績日":r["reported_date"],
                           "來源":r["provider"],"項目":r["metric"],"口徑":r["basis"],"幣別":r["currency"],"單位":r["unit"],
                           "均值":r["average"],"中位數":r["median"],"標準差":r["sd"],"估計數":r["inputs"],
                           "原文":r["url"],"文件":r["document"]} for r in docs if choice in ("全部",r["symbol"])],
                           hide_index=True,alt="有發表日期的一致預期")
            st.caption("財期沿用原報告的定義。FactSet 未註明的會計口徑保留空缺，GAAP 及調整後 EPS 分開查閱。")
        past=[v for k in sorted(loan.COUNTS) for v in loan.history(root,k)]
        if past:
            st.markdown("**早期指示借券費率**")
            st.caption("轉載資料按首次公開提交日期存證。數量有上限標記，未作可借確認。")
            st.dataframe([{"代號":v["symbol"],"資料日":v["period"],"指示年率 bp":v["annual_bps"],
                "顯示股數":v["shares"],"界限":v["bound"],"公開時間":v["published_at"],"收到時間":v["received_at"],"版本":v["url"]}
               for v in past],hide_index=True,alt="有版本指紋的轉載借券資料")
        if not docs and not past:st.caption("本機尚未匯入核實版本。")

def render(st,root):
    st.subheader("市場資料與來源")
    status=market.summary(root)
    st.caption("每批保存來源、範圍、原檔指紋及本機收到時間。預期以財政月份標示。表中的日期可能是財期、交易日或報價變動時間。")
    with st.expander("財務申報與候補來源"):
        rows=filings.status(root)
        facts=data.history(root,kind="financial")
        detail=[]
        for x in rows:
            own=[r for r in facts if r["security_id"]=="US."+x["symbol"]]
            detail.append(dict(代號=x["symbol"],在庫版本=len(own),最新財期=max((r["period_end"] for r in own),default=None),
                 存檔來源="、".join(sorted({r["source"] for r in own})),輪查狀態=x["state"],重試時間=x["next_retry"],原因=x["reason"]))
        st.dataframe(detail,hide_index=True,alt="十家公司的財務證據及補收狀態")
        st.caption("財務版本可包含多份申報或比較期。PtData 為轉載，原有摘錄與發行人補錄個別列示。輪查只記自動工作。")
        if st.button("核對下一家已到期公司",key="ev-next-filing"):
            st.json(filings.refresh(root,limit=1))
    if status["feeds"]:
        st.dataframe([{"類別":LABELS[b["feed"]],"來源":market.FEEDS[b["feed"]],"證券數":b["symbols"],
            "版本":b["versions"],"未採用":b["excluded"],"首期":b["first"],"末期":b["last"],"最近收到 UTC":b["latest"][:19]}
                for b in status["feeds"]],hide_index=True,alt="市場研究資料覆蓋率和時間範圍")
        if st.button("核驗逐筆指紋",key="ev-verify-public"):
            st.success(f"{market.verify(root):,} 筆資料的內容及批次指紋均吻合。")
    if status["errors"]:
        st.warning("部分來源尚待重試，跳過的日期不會當作零值。")
        st.dataframe(status["errors"],hide_index=True,alt="來源重試及下次核對時間")
    _archives(st,root)
    names=sorted(market.universe(root))
    sym=st.selectbox("證券代號",names,index=names.index("MSFT"),key="market-symbol")
    archive=st.toggle("顯示歷史版本、回溯預期與日曆存檔",value=False,key="market-show-history")
    if archive:st.warning("以下回溯資料不證明公布前已有該情報，不能用於過去的交易決策。")
    rows=market.history(root,sym,research_archive=archive)
    if archive:
        from . import evidence_loan_archive as loan
        rows.extend(loan.history(root,sym))
    venue=st.radio("月度成交品質",["NYSE","BZX"],horizontal=True,key="market-venue")
    sample=market.cost_context(root,sym,venue=venue)
    a,b,c=st.columns(3)
    cost=sample["effective_usd"]; fee=sample["indicative_bps"]
    a.metric(venue+" 平均有效價差",f"USD {cost:.4f}" if cost is not None else "—",border=True)
    b.metric("參考月份",sample["month"] or "—",border=True)
    c.metric("指示借券年率",f"{fee:.2f} bp" if fee is not None else "—",border=True)
    if sample["effective_bps"] is not None:
        st.caption(f"本月涵蓋 {sample['covered_shares']:,.0f} 股。平均有效價差 {sample['effective_bps']:.3f} bp，單邊半價差參考 {sample['effective_bps']/2:.3f} bp。未含佣金或額外衝擊。")
    if sample["snapshot_at"]:
        st.caption("借券快照收到時間 UTC "+sample["snapshot_at"][:19]+"，來源報告上次變更 UTC "+sample["changed_at"][:19]+"。")
    st.caption("價差按該月已執行股數加權，只包括市價及可立即成交的限價訂單。不同交易所與月份分開列示，無法由此推導下單當刻全市場最優報價。")
    from . import evidence_liquidity
    evidence_liquidity.show(st,root,sym,venue)
    st.caption("借券由同一券商提供指示資料，不能視作已鎖定的券源。場外成交量不是借券庫存。EPS 預期按來源口徑保留，須另核對會計定義。")
    if rows:
        kinds=list(dict.fromkeys(r["metric"] for r in rows))
        pick=st.selectbox("查看資料",kinds,format_func=lambda x:KIND.get(x,x),key="market-metric")
        view=[r for r in rows if r["metric"]==pick]
        st.dataframe([{"所屬期間":r["period"],"來源":r["source"],"收到 UTC":r["received_at"][:19],
          **{k:v for k,v in r.items() if k not in {"period","metric","source","received_at","symbol","source_sha256"}},
          "原檔 SHA-256":r["source_sha256"]} for r in view],hide_index=True,alt="按證券、時期及來源核對的觀測值")
    else:st.info("此代號目前沒有可見資料。")
    with st.expander("補收與來源說明"):
        st.caption("到運作監察啟用輪查。下方按鈕每次只補收一個範圍。先處理最新未收到日，再補舊日。IB Desk 和 ChartExchange 同屬 IBKR 上游。")
        st.caption("最近五個交易日會重新核對修訂。借券快照超過 24 小時後只供歷史查閱。成交月報及借券變更歷史屬一次匯入。")
        st.markdown("[NYSE Rule 605](https://www.nyse.com/trade/reports/rule-605) · [SEC 報告欄位](https://www.sec.gov/files/rules/sro/nms/2025/34-103243-rule-605-plan.pdf)")
        kind=st.selectbox("選擇補收項目",["fc","eps","ib","nasdaq","finra"],format_func=LABELS.get,key="market-kind")
        if st.button("補收一批公開資料",key="market-sync"):
            st.json(market.refresh(root,kind))
        st.markdown("[Nasdaq](https://www.nasdaq.com/market-activity/earnings) · [IB Desk](https://ibdesk.com/tools/stock-loan/methodology) · [ChartExchange](https://chartexchange.com/docs/stocks/borrow-fee/) · [FINRA](https://www.finra.org/finra-data/browse-catalog/short-sale-volume-data) · [Cboe BZX](https://www.cboe.com/markets/us/equities/regulation/605/bzx)")
        st.download_button("匯出資料來源摘要",json.dumps(status,ensure_ascii=False,indent=2),
                           "winter-public-sources.json",on_click="ignore")
