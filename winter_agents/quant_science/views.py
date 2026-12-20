"""Read-only Streamlit pages over the audited research data. No button here starts a job."""
from __future__ import annotations

from unicodedata import normalize
import streamlit as st

from . import catalog,estimators,journals,ledger,papers
from ..continuous import store
from ..strategy_rsi import journal

LABELS={"trend":"趨勢","reversion":"均值回歸","liquidity":"流動性","event":"事件",
        "exposure":"共同風險","regime":"市場狀態","volatility":"波動","learning":"統計學習"}
KINDS={"calibrated":"自主估計","primitive":"模型輸出","factor":"外部因子","mutation":"組合改寫","paper_relation":"文獻啟發",
       "equation":"論文公式","combination":"聯合對照","retest":"跨期重測","redesign":"失敗後重設",
       "AB":"聯合對照","A":"單模型 A","B":"單模型 B","paper_test":"文獻合成試驗","experts":"動態預測組合"}
PAGES=("研究軌跡","數學模型庫","期刊與預印本","模型履歷")


def _table(rows,desc):
    if rows:
        st.dataframe(rows,hide_index=True,width="stretch",alt=desc)


def _matches(row,query):
    """Search the visible descriptions and provenance, not JSON keys or implementation hashes."""
    fields=("key","title","family","formula","section","clock","status","variant","notes","scope")
    terms=[row.get(k) for k in fields]+[LABELS.get(row["scope"]),*row["sources"],*row.get("aliases",())]
    terms.extend(row.get("guide",{}).values())
    for rec in row["records"]:
        terms.extend(rec.get(k) for k in ("source","title","original","level","result"))
        terms.extend(rec.get("papers",()))
    return any(query in normalize("NFKC",s).casefold() for s in terms if isinstance(s,str))


def _models():
    st.subheader("數學模型庫",anchor=False)
    section=st.segmented_control("模型類型",catalog.SECTIONS,default=catalog.SECTIONS[0],
                                 required=True,key="qs_catalog")
    a,b=st.columns([3,1])
    search=a.text_input("搜尋公式、名稱、代號、來源或方法",key="qs_find",max_chars=80,
                        placeholder="可用舊名稱或代號，例如 GARCH、總資產回報率、qlib158_sump10")
    find=normalize("NFKC",search).casefold().strip()
    days=b.number_input("完整交易日",min_value=1,max_value=2000,value=346,key="qs_days")
    with store.connect() as db:
        data=catalog.inventory(db,days=days)
        recent=db.execute("""SELECT run,n FROM cr_jobs WHERE json_extract(assignment,'$.science.fit_policy')
                             IS NOT NULL ORDER BY n DESC LIMIT 1""").fetchone()
    candidates=[r for r in data if section in (catalog.SECTIONS[0],r["section"])]
    if section=="原生模型":
        roles=st.multiselect("按用途篩選",list(LABELS),format_func=LABELS.get,key="qs_filter")
        candidates=[r for r in candidates if not roles or r["scope"] in roles]
    elif section=="因子目錄":
        if not catalog.zoo():
            st.warning("未能驗證外部因子目錄。其餘模型仍可查閱。")
        n=sum(r.get("eligible",False) for r in candidates)
        st.caption(f"按美股輸入欄位及上述歷史長度，可試算 {n} 個外部因子。自訂因子只供查閱。")
        if not st.checkbox("同時顯示自訂、已停用及不符合條件的因子",value=False,key="qs_all"):
            candidates=[r for r in candidates if r.get("eligible")]
    rows=[r for r in candidates if not find or _matches(r,find)]
    st.caption(f"本頁 {len(rows)} 項　·　全庫 {len(data)} 項。同式的多個來源與試驗合併顯示，保留不同時間和估計方法。")
    if not rows:
        st.info("沒有符合條件的公式。")
        return
    _table([{"名稱":r["title"],"代號":r["key"],"狀態":r["status"],"版本":r["variant"],
             "類別":r["section"],"方法":r["family"],"可用時間":r["clock"],
             "最少日數":r["warmup"],"來源數":len(r["sources"])} for r in rows],
           "同一個模型庫內的策略特徵、日頻輸入、研究公式與驗證方法")
    options={r["uid"]:r for r in rows}
    labels={k:v["key"]+"　"+v["title"] for k,v in options.items()}
    selected=st.selectbox("查看公式、限制與來源",list(options),format_func=labels.__getitem__,key="qs_detail")
    r=options.get(selected,rows[0])
    with st.container(border=True):
        st.text("　·　".join(x for x in (r["title"],r["variant"],r["clock"],r["status"]) if x))
        if r.get("aliases"):
            st.text("其他名稱或代號　"+"、".join(r["aliases"]))
        if r.get("window"):
            st.caption(f"觀察窗口 {r['window']} 日　·　計算至少需要 {r['warmup']} 個完整交易日")
        if r.get("guide"):
            guide=r["guide"]
            st.text("計算方式　"+guide["measure"])
            st.text("分數解讀　"+guide["reading"])
            st.text("使用限制　"+guide["caution"])
            st.caption("原始因子目錄中的公式或簡寫")
        st.code(r["formula"],language="latex" if r["section"]=="因子目錄" else None,wrap_lines=True)
        if r["scope"]:
            st.text("用途或輸入　"+LABELS.get(r["scope"],r["scope"]))
        if r["notes"] and r.get("guide"):
            with st.expander("原始目錄備註"):
                st.text(r["notes"])
        elif r["notes"]:
            st.text(r["notes"])
        st.text("來源　"+"、".join(r["sources"]))
        if r["version"]:
            st.caption("版本或指紋　"+r["version"])
        if r["records"]:
            st.json(r["records"],expanded=False)
    relatives=[x for x in data if x["family"]==r["family"]]
    if len(relatives)>1:
        st.caption("同一方法的其他版本一併列出，包含目前搜尋範圍外的項目。請按各自的狀態和可用時間判斷。")
        _table([{"同類方法":x["title"],"代號":x["key"],
                 **({"窗口（日）":x.get("window")} if r.get("window") else {"版本":x["variant"]}),
                 "最少日數":x["warmup"],"狀態":x["status"],"可用時間":x["clock"],
                 "計算":x.get("guide",{}).get("measure",x["formula"]),
                 "限制":x.get("guide",{}).get("caution",x["notes"])} for x in relatives],"相同方法的不同版本")
    if r["family"] in ("HMM","GARCH") or (not find and section in ("全部公式","原生模型")):
        if recent:
            latest=journal.load(recent[0]).get("science",{}).get("locked",{}).get("fits")
            if latest:
                _fits(latest,"catalog_"+str(recent[1]),title=f"最近一題 R{recent[1]:03} 的固定版與自估版")
        else:
            st.caption("第一題完成參數學習後會在這裡顯示比較。自估版未穩定勝過固定版就不入選。")
    if section=="原生模型":
        with st.expander("Hurst 與 DFA 的短窗偏差校準",key="qs_null"):
            st.caption("同一批 2,048 組獨立高斯增量，使用相同估計器。門檻只用於研究對照。")
            _table([{"方法":k,"平均":v["center"],"標準差":v["sd"],"5%":v["q05"],"95%":v["q95"]}
                    for k,v in estimators.scaling_null().items()],"隨機遊走下的尺度估計分布")
    if section=="風險與驗證":
        st.caption("風險分析只提供診斷。模型和研究程式都不能調高倉位或啟用帳戶。")


def _fits(fit,tag,*,title="固定版與自估版"):
    with st.expander(title,key="qs_fits_"+tag,expanded=True):
        st.caption(f"截至 {fit['asof']}　·　{len(fit['history'])} 次更新　·　{fit['trials']} 次候選估計。"
                   "比較預測下一日的平均對數似然差，正數代表自估版較佳。")
        _table([{"固定版":k.removesuffix("_fit"),"自估版":k,"有效日":s["days"],"預測比較數":s["pairs"],
                 "三段增量":" / ".join(f"{x:.5f}" for x in s["blocks"]),"平均增量":s["mean"],
                 "簡單模型對照":{"fit":"支持自估","iid_preferred":"未支持額外複雜度"}.get(
                     s.get("selection",{}).get("reason"),"無穩定證據"),
                 "結論":"可進行策略試驗" if s["better"] else "保留固定版",
                 "獨立重算數":fit["verified_cells"][k]} for k,s in fit["compared"].items()],
               "同一開發期內的逐日預測對照，沒有使用封存行情")
        params=[]
        for end,record in sorted(fit["history"].items()):
            model=record["winner"]
            w,a,b=model.get("garch",{}).get("theta",[None]*3)
            params.append({"資料起點":record["begin"],"估算截止":record["fit_end"],"內層比較截止":end,
                           "HMM 候選狀態":model.get("hmm",{}).get("k"),
                           "支持狀態數":record.get("selection",{}).get("hmm",{}).get("states"),
                           "各狀態預期日數":" / ".join(f"{x:.1f}" for x in model.get("hmm",{}).get("duration",[])),
                           "ω":w,"α":a,"β":b,
                           "穩定性 α + β":a+b if a is not None else None})
        _table(params,"按收市日鎖定的估計值，缺值代表無穩定估計")
        st.caption("候選參數保留作診斷。支持狀態數為 1 代表無需切換，空白代表資料或穩定性不足。")
        st.json(fit["history"],expanded=False)


def _measurements(audit,tag):
    from .stress import REGIMES
    sim=audit["simulation"]
    check=audit["crosscheck"]
    c=check["coint"]
    v=audit["stock_risk"]
    status="一致" if check["passed"] else "未通過"
    st.markdown("**人工市場和獨立核對**")
    st.caption(f"獨立數值檢查 {check['checks']} 項，結果{status}　·　人工情境 {sim['evaluations']} 次。"
               f"協整覆核 {c['n']} 窗，{c['plausible']} 窗符合單根前提初篩，其中 {c['passed']} 窗低於 5% 臨界值。")
    innovations=check["innovations"]
    if innovations["records"]:
        st.caption(f"自估 GARCH 殘差平方仍有自相關警號的股票 {innovations['flagged']} / "
                   f"{len(innovations['records'])}。{innovations['basis']}")
    if not check["passed"]:
        st.error("未能核對全部數值，不能進入獨立樣本。")
    items=audit["diagnostics"]
    _table([{"版本":k,"投入建議":catalog.ADVICE[audit["advice"][k]["action"]],
             "有效日":r["evidence"]["n"],"PSR 對零":r["evidence"].get("psr"),
             "校正後最少日數":r["evidence"].get("minimum"),"尚缺日數":r["evidence"]["remaining"],
             "原 t":r["evidence"].get("t"),"HAC t":r["evidence"].get("lo_t"),
             "最長水下日":r["recovery"]["underwater"],"谷底至恢復日數":r["recovery"]["days_from_trough"],
             "情境最大回撤 %":sim["versions"][k]["worst_dd"],
             "超限情境":"、".join(sim["versions"][k]["breaches"]),
             "說明":r["evidence"]["reason"]} for k,r in items.items()],"證據長度、風險與後續研究決策")
    st.caption("最低觀察期按現有矩估計及搜尋基準推算。樣本相關、制度改變都會使它失準。未達基準不推算達標日。")
    with st.expander("人工市場、成交落差與限權組合",key="qs_scenarios_"+tag):
        st.text(sim["basis"])
        _table([{"版本":k,"路徑":t["path"],"情境":REGIMES[t["scenario"]],"成交":t["trades"],
                 "淨收益 %":t["return_pct"],"回撤 %":t["drawdown_pct"],"成本 %":t["cost_pct"]}
                 for k,vv in sim["versions"].items() for t in vv["tests"]],"各版本人工市場壓力測試")
        st.caption("成交價已含滑點。正值代表額外成本。VWAP、TWAP 是成交棒起 30 分鐘事後比較，未成交機會成本未知。")
        _table([{"版本":k,"方向":title,"配對":t["matched"],"略過":t["omitted"],"落差 bp":t["shortfall_bp"],
                 "半小時可比":t["window_matches"],"VWAP bp":t["vwap_bp"],"TWAP bp":t["twap_bp"]}
                for k,r in items.items() for side,title in (("entry","買入"),("exit","賣出"))
                for t in [r["execution"][side]]],"相對決策價和時段基準的已成交成本")
        st.text(v["scope"])
        st.caption(f"後續完整 {v['blocks']} 段中，{v['lower']} 段限權組合的實現波動較低。")
        _table([{"日期":p["date"],"狀態":p["status"],"收縮前條件數":p.get("raw_condition"),
                 "收縮後條件數":p.get("condition"),"等權日波動":p.get("equal"),"限權日波動":p.get("realized")}
                for p in v["rebalances"]],"協方差穩定性與等權組合的後續比較")
        st.json(check,expanded=False)


def _paper_list():
    with store.connect() as db:
        available=papers.archive(db,limit=500)
        calls=db.execute("SELECT key,state,size FROM cr_paper_queries ORDER BY id DESC LIMIT 16").fetchall()
    index={r["id"]:r for r in papers.seeds()+journals.seeds()+available}
    items=sorted(index.values(),key=lambda r:(any(x["formula"] for x in r.get("math",[])),bool(r["pages"]),r["date"]),reverse=True)
    st.caption("本頁只查閱已保存的資料。原文按版本日期篩選，摘要和關鍵詞只能提出假設。")
    query=st.text_input("按論文題目、方法、期刊或識別碼搜尋",key="qs_paper",max_chars=80).casefold().strip()
    rows=[r for r in items if query in (r["title"]+" "+r["id"]+" "+r.get("journal","")+" "+" ".join(r["concepts"])).casefold()]
    _table([{"日期上界":r["date"],"文獻":r["title"],"來源":r.get("journal",r["source"]),
             "讀取層級":r["level"],"可試算公式":sum(bool(x["formula"]) for x in r.get("math",[]))}
            for r in rows],"文獻索引與已提取公式數目")
    if rows:
        selected=st.selectbox("查看原文依據",[r["id"] for r in rows],
                              format_func=lambda k:k+"　"+index[k]["title"][:80],key="qs_source")
        r=index[selected]
        with st.container(border=True):
            st.text(r["title"])
            st.text("　·　".join(str(t) for t in [r.get("author"),r.get("journal"),r["date"],r.get("license")] if t))
            with st.container(horizontal=True,vertical_alignment="center"):
                st.link_button("開啟原文頁面",r["url"],icon=":material/open_in_new:")
                if r["pages"]:
                    st.caption(f"已處理 {r['pages']} / {r['total_pages']} {r.get('unit','頁')}，有長度上限")
            st.text("方法線索　"+("、".join(r["concepts"]) or "尚無可用方法"))
            if r.get("evidence"):
                _table([{"對應模型":k,"位置（0 為摘要）":", ".join(str(t) for t in v)}
                        for k,v in r["evidence"].items()],"關鍵方法所在的頁或節")
            math=r.get("math",[])
            if math:
                explain=[x for x in math if x["formula"]]
                st.text(f"定位 {len(math)} 條算式，能轉成研究表達式 {len(explain)} 條。")
                for i,x in enumerate(explain):
                    with st.expander("公式 "+x["label"]+"　"+x["level"],key=f"qs_eq_{i}"):
                        st.code(x["math"],language=None,wrap_lines=True)
                        st.code(x["formula"],language="python",wrap_lines=True)
                        st.text(x["assumptions"])
                with st.expander("未轉換或拒用的公式",key="qs_unmapped"):
                    _table([{"編號":x["label"],"狀態":x["level"],"原式":x["math"],"備註":x["assumptions"]}
                            for x in math if not x["formula"]],"原式未能安全轉換的紀錄")
            if theory:=r.get("theory"):
                st.text("數學試驗　"+theory["stage"])
                st.caption(theory["reason"])
                _table([{"代次":t["generation"],"假設":t["relation"],"算式":t["formula"],
                         "檢查":"通過" if t["passed"] else "失敗","脈衝反應":t.get("pulse_change"),
                         "原因":" ".join(t["reasons"])} for t in theory["tests"]],"文獻推導、脈衝試驗和備選模型")
            if r.get("equations"):
                st.caption("文字鄰近算式只供追查，未確認等價。")
                _table([{"位置":e["page"],"方法":e["operator"],"本機對照":e["approximation"]}
                        for e in r["equations"]],"正文中與公式鄰近的方法及本機對照")
            if r.get("pdf_hash"):
                st.text("原始檔雜湊　"+r["pdf_hash"])
    else:
        st.info("沒有符合條件的論文。")
    if calls:
        with st.expander("最近的公開查詢",key="qs_calls"):
            _table([{"來源與題目":k,"狀態":{"reserved":"預留","ok":"完成","unavailable":"未能讀取"}.get(s,s),
                     "接收位元組":n} for k,s,n in calls],"論文查詢紀錄")


def _registry():
    with store.connect() as db:
        rows=ledger.records(db,limit=300)
    if not rows:
        st.info("尚未完成含數學模型的研究。每次結題會保留失敗、重測和前瞻紀錄。")
        return
    st.caption("同版本要通過兩個不重疊的完整區間，再通過前瞻觀察，才可列入研究重用名單。實驗重測與交易權限分開。")
    _table([{"指紋":r["key"][:10],"狀態":ledger.STATES[r["state"]],"公式":r["formula"],
             "跨期證據":sum(e["counts"] for e in r["evidence"]),"前瞻次數":len(r["observations"])}
            for r in rows],"按版本區分的研究證據與衰減狀態")
    index={r["key"]:r for r in rows}
    k=st.selectbox("查閱模型履歷",list(index),format_func=lambda s:s[:10]+"　"+index[s]["formula"],key="qs_reg")
    r=index[k]
    st.code(r["formula"],language="python",wrap_lines=True)
    _table([{"任務":e["run"][-8:],"版本":e["version"],"起始":e["lo"],"結束":e["hi"],
             "進最終期":e["finalist"],"通過":e["passed"],"計為新證據":e["counts"]} for e in r["evidence"]],
           "同一模型在不同研究任務的接受與拒絕紀錄")
    if r["observations"]:
        _table([{"任務":o["run"][-8:],"淨收益 %":o["return_pct"],"回撤 %":o["drawdown_pct"],
                 "通過":o["ok"]} for o in r["observations"]],"模型的事後前瞻監測")


def study(doc):
    plan=doc["assignment"]["science"]
    sc=doc.get("science")
    st.text(plan["question"])
    st.caption(plan["clock"])
    read=plan["reading"]
    if read["papers"]:
        _table([{"版本日期":v["date"],"文獻":v["title"],"引用層級":v["level"],"文獻 ID":v["id"]}
                for v in read["papers"]],"本題可以採用的文獻")
    st.caption(f"研究起點 {read['cutoff']}　·　延後使用 {read['deferred']} 篇較新文獻。")
    if not sc:
        st.info("模型計算尚未完成。")
        return
    audit=doc.get("model_audit",{})
    scan=sc["search"]
    trials=audit.get("attempts",{})
    with st.container(horizontal=True):
        st.metric("開發公式",len(scan["archive"]),border=True)
        st.metric("截短覆核",f"{sc['prefix']['checked']} 項",border=True)
        st.metric("搜尋總數",trials.get("total","待鎖定"),border=True)
        st.metric("最終樣本","已開啟" if doc.get("opened") else "封存",border=True)
    if trials:
        st.caption(f"條件 {trials['conditions']}　·　公式方向 {trials['formula_directions']}　·　方法復算 {trials['reproduction']}　·　參數候選 {trials.get('calibration',0)}　·　策略試驗 {trials['programs']}")
        if parts:=trials.get("condition_breakdown"):
            st.caption(f"條件明細　配對 {parts['pairs']}　·　分支切分 {parts['tree']}　·　虧損分組 {parts['adverse']}。無結論的比較也計入。固定方向的公式亦預留兩次。")
    if fit:=sc.get("locked",{}).get("fits"):
        _fits(fit,doc["id"][-10:])
    if audit.get("simulation"):
        _measurements(audit,doc["id"][-10:])
    st.text(scan["reason"])
    if sc["external_note"]:
        st.warning(sc["external_note"])
    st.markdown("**模型改版與失敗原因**")
    rows=[x for x in doc["attempts"] if x.get("formula")]
    tag=doc["id"][-10:]
    if rows:
        _table([{"版本":"V"+str(x["index"]+1),"研究動作":x["title"],"開發交易":x.get("train",{}).get("trades"),
                 "淨收益 %":x.get("train",{}).get("return_pct"),"公式":x["formula"],
                 "原因":" ".join(x.get("dev_reasons",[])) or "待完整驗證"} for x in rows],"實際參與回測的模型與開發限制")
        pos=st.selectbox("查看回測模型",[r["index"] for r in rows],
                         format_func=lambda i:f"V{i+1}　"+doc["attempts"][i]["title"],key="qs_trial_"+tag)
        item=doc["attempts"][pos]
        st.code(item["formula"],language="python",wrap_lines=True)
        st.text(item["change"])
        st.text(item["falsifier"])
        if item.get("lineage"):
            parent=item["lineage"]
            st.text("來源　"+("、".join(parent["source_ids"]) or "本機模型庫"))
            st.text("母公式　"+("、".join(k[:12] for k in parent["parents"]) or "單一研究假設"))
        if item.get("model"):
            st.caption("版本 "+item["model"]["identity"][:16]+"　·　獨立計算 "+("通過" if item.get("independent") else "未完成"))
        name=f"V{pos+1}"
        r=audit.get("statistics",{}).get(name)
        if r:
            f=r.get("full_search",{})
            _table([{"全搜尋 DSR":(f.get("dsr") or {}).get("probability"),"策略 PBO":(r.get("pbo") or {}).get("probability"),
                "校正 p 值":f.get("adjusted_p"),"實際路徑":f.get("paths"),"統計門檻":"通過" if r.get("admitted") else "未通過"}],
                "多重試驗與過度擬合檢查")
            if r.get("reason_codes"):
                st.text("不足項　"+"、".join(r["reason_codes"]))
        if name in audit.get("diagnostics",{}):
            with st.expander("風險與容量診斷",key="qs_risk_"+tag):
                st.json(audit["diagnostics"][name])
    if audit.get("paired"):
        with st.expander("與基準及單一模型逐項比較",key="qs_pair_"+tag):
            st.caption("共同交易日上的配對收益差。區間使用五日區塊重抽樣，僅供開發診斷。")
            _table([{"對照":k,"日均差 bp":r["mean_bp"],"下界 bp":r["lower_bp"],"上界 bp":r["upper_bp"],
                    "HAC t":(r["hac"] or {}).get("t")} for k,r in audit["paired"].items()],"各版相對基準的淨增量")
    if audit.get("survivorship"):
        st.warning(audit["survivorship"]["warning"])
        population=audit["survivorship"].get("composition",{})
        if population.get("members"):
            st.caption(f"期初成分 {population['members']}，符合全段行情要求 {population['admitted']}，"
                       f"扣除用過及不可用樣本後 {population['eligible_after_history']}，本題 {population['selected']}。"
                       f"期末已離開指數 {population['exits']}，其中 {population['exits_covered']} 檔仍有合格行情。"
                       "離開指數的原因未核實。期末成分只用作核對。")
    attempts=sc.get("replication",{}).get("attempts",[])
    if attempts:
        with st.expander("論文方法復算",key="qs_rep_"+tag):
            st.caption(sc["replication"]["evidence"])
            for row in attempts:
                st.text(row["id"]+"　"+row["test"])
                _table(row["evidence"],"論文方法的開發期核對")
                st.text(row["finding"])
    with st.expander("所有搜尋及排除紀錄",key="qs_search_"+tag):
        st.caption("下一個交易日開盤至收市的分組差用來分配實驗預算，不能當作可成交的回測結果。")
        _table([{"來源":KINDS.get(r["origin"],r["origin"]),"公式":r.get("expression",r["formula"]),
            "可用觀察":r["score"].get("n"),"排除原因":r["score"].get("reason",""),
            "開發篩選分":r.get("priority")} for r in scan["archive"]],"所有公式的開發搜索結果，含無效模型")
    with st.expander("完整統計證據",key="qs_stat_"+tag):
        st.json(dict(development=audit,validation=doc.get("robustness",{}).get("model"),
                     final=(doc.get("final") or {}).get("model")),expanded=False)


def _work():
    with store.connect() as db:
        options={rid:f"R{n:03}　"+question for rid,n,question in db.execute("""
          SELECT run,n,json_extract(assignment,'$.science.question') FROM cr_jobs
          WHERE json_extract(assignment,'$.science') IS NOT NULL ORDER BY n DESC LIMIT 250""")}
    if not options:
        st.info("首題啟動後，這裡會追蹤研究問題、文獻、公式、回測及淘汰理由。舊研究的驗證結果保持原樣。")
        st.markdown("**每題怎樣研究**")
        _table([{"步驟":a,"研究內容":b} for a,b in (
            ("提出問題","取用已知開發失敗，選擇估計方法或替代假設。"),
            ("查閱文獻","檢查發表時間、對應公式和必要的因果改寫。"),
            ("設計對照","以相同資金和成本，分別測試 A、B、聯合與新設計。"),
            ("鎖定與驗證","先鎖定候選，再看驗證段、其他股票和一次性最終樣本。"),
            ("跨期追蹤","失敗的開發經驗留給下一題。已驗證模型等待新資料重測。"))],"自主數學研究流程")
        return
    rid=st.selectbox("研究題目",list(options),format_func=options.get,key="qs_doc")
    study(journal.load(rid))


def show():
    s=store.status()
    cfg=s["config"]
    with store.connect() as db:
        count=db.execute("SELECT COUNT(*) FROM cr_papers").fetchone()[0]
        usage=db.execute("SELECT COUNT(*) FROM cr_paper_queries WHERE hk_day=?",(store.day(),)).fetchone()[0]
    st.subheader("自主數學研究",anchor=False)
    status="已啟用" if cfg["science"] else "已關閉"
    online="允許公開檢索" if cfg["paper_search"] and cfg["science"] else "僅使用本機資料"
    st.caption(f"Model RSI　{status}　·　{online}　·　可在「設定與授權」調整。瀏覽此頁不會開始研究或下載。")
    with st.container(horizontal=True):
        st.metric("原生數學輸出",len(catalog.DEFS),border=True)
        st.metric("外部因子目錄",len(catalog.zoo()),border=True)
        st.metric("已索引文獻",count,border=True)
        st.metric("今日公開查詢",f"{usage} / {papers.MAX_CALLS}",border=True)
    page=st.segmented_control("檢閱內容",PAGES,default=PAGES[0],required=True,key="qs_view")
    {_p:f for _p,f in zip(PAGES,(_work,_models,_paper_list,_registry))}[page or PAGES[0]]()
