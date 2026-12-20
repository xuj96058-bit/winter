"""Read-only by default. A replay or filing lookup requires its own explicit button."""
from __future__ import annotations

import json
import pandas as pd
import streamlit as st

from ..alpha_lab import protocol, registry, service
from . import archive, contract, experiments as ex, factor_book, filings, predict


VIEWS = ("費後表現", "風控與中性", "市場狀態", "清算與成交", "財報與機構", "606 項", "驗收")
CASES = {"strict":"嚴格入帳", "conditional":"假設如期交付", "double":"交付及雙倍摩擦", "thin":"交付及四分一流動性"}
REGIMES = {"up_calm":"上升 · 平穩", "up_stress":"上升 · 高波動", "down_calm":"下跌 · 平穩",
           "down_stress":"下跌 · 高波動", "unknown":"資料不足"}
LABELS = {**{k+"/fixed": title for k,title in predict.TITLES.items()},
          "X/buffer":"X 加持倉緩衝", "X/risk":"再加風險上限", "X/regime":"再按市況控倉",
          "X/adjusted":"再按風險調整排名", "X/neutral":"全池相對中性", "X/subset":"核實子池相對中性"}
STATUS = {"market":"市場不適用", "audited":"已診斷", "diagnostic_unavailable":"診斷證據不足", "dependency":"缺必要資料",
          "flat":"截面無差異或太少", "ranked":"已計截面排序", "missing":"當期無有效值", "indicative":"僅供觀察"}


def _pct(x):
    return "—" if x is None else f"{x:.2%}"


def _num(x):
    return "—" if x is None else f"{x:.3f}"


def _table(rows, title):
    if not rows:
        st.caption(title+"，此窗口沒有符合條件的資料。")
        return
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", alt=title)


def launch(status):
    from . import run
    plan, signature = contract.read_plan()
    st.markdown("#### 清算、選股及風險研究")
    st.write("每個研究窗沿用已見的開發股票，從空倉開始，逐日比較 14 組策略和四種交付及成本情境。")
    labels = {k:f"{r['title']}　{r['first_scored']} 至 {r['end']}" for k,r in plan["windows"].items()}
    key = st.selectbox("選擇歷史研究窗", contract.WINDOWS, format_func=labels.get, key="p11_window")
    win = plan["windows"][key]
    st.caption(f"開發股票 {win['count']} 隻　·　隔離 {win['witness_excluded']} 隻　·　"
               f"評估 {win['sessions']} 日　·　{win['folds']} 段滾動訓練")
    matching = [r for r in status.get("history", []) if r["state"] == "completed"
                and r["title"].startswith("Phase 11 · "+win["title"]+" · ")]
    if matching and st.button("查看這個窗口的研究結果", key="p11_view_results", type="primary"):
        st.session_state["alpha_pending"] = matching[0]["id"]
        st.rerun()
    with st.expander("查看鎖定規則與來源"):
        for k in ("features", "learning", "settlement", "transaction_cost", "risk", "scope"):
            st.write(plan["rules"][k])
        st.caption("方案 SHA-256　"+signature)
        st.caption("本機版本　"+plan["version"])
    approved = st.checkbox("我了解重跑會新增試驗紀錄，並且仍屬於已看過的樣本。", key="p11_opt_"+key)
    if st.button("在本機重播這個窗口" if matching else "登記並開始組合研究", key="p11_start_"+key,
                 disabled=not approved, icon=":material/science:"):
        st.session_state["alpha_pending"] = run.launch(key, signature, repeat=bool(matching))
        st.rerun()


def _performance(doc, case, arms):
    order = list(ex.ARMS)
    rows = []
    for arm in order:
        a = arms[arm]
        state = ("未核清" if not a["matched"] else "全期現金" if a["no_exposure"] else "已核清")
        rows.append({"組別":arm, "選股與持倉":LABELS[arm], "狀態":state, "費後累計":_pct(a["net"]),
                     "最大回撤":_pct(a["drawdown"]), "成本／本金":_pct(a["verified_cost"]),
                     "年雙邊換手":_num(a["turnover_per_year"]), "持有日中位":_num(a["median_holding_days"]),
                     "平均股票比重":_pct(a["mean_gross"]), "持倉日":a["invested_days"], "首個缺口":a["first_gap"] or "—"})
    _table(rows, "含摩擦成本的逐日現金帳戶比較")
    st.caption("成本、持倉和換手只計至第一個無法核對的交易日前。費後累計及回撤只列完整清算且實際有持倉的帳戶。年雙邊換手按前日權益計。")
    if case in doc["curves"]:
        series = [k for k in ("A/fixed", "D/fixed", "X/fixed", "X/regime") if not arms[k]["no_exposure"]]
        if series:
            chart = pd.DataFrame({k:[None if x is None else x*100 for x in doc["curves"][case][k]] for k in series},
                                 index=pd.DatetimeIndex(doc["days"]))
            st.line_chart(chart, y_label="累計淨變動 (%)", x_label="交易日", height=288)
            st.caption("出現缺口後曲線中止。每條線按相同初始本金各自運作。")


def _risk(doc, arms):
    _table([{"組別":k, "持倉日":v["invested_days"], "核實風險日":v["risk_verified_days"],
             "實際風險達標日":v["risk_compliant_days"], "基準齊備日":v["benchmark_days"],
             "相對基準中性日":v["neutral_days"], "相對全池中性日":v["full_neutral_days"],
             "絕對 β 偏差均值":_num(v["beta_gap_abs_mean"]), "行業最大偏差均值":_pct(v["sector_gap_mean"]),
             "強制沽出成本／本金":_pct(v["forced_cost"])} for k in ex.ARMS if k.startswith("X/") for v in [arms[k]]],
           "收市後實際持倉、強制減倉及中性誤差")
    st.caption("持倉價格變動或部分成交可使實際曝險偏離下單目標。資料不足和空倉均不計作通過中性。")
    for k in ("sizing", "brake", "benchmark", "neutrality"):
        st.write(doc["registration"]["plan"]["rules"]["model_rules"][k])
    st.markdown("##### 零市場 β 的多空暴露核對")
    _table([{"範圍":label, "測試":d["scheduled"], "符合零暴露":d["verified"],
             "最大絕對 β":d["max_abs_beta"], "最大行業殘差":d["max_sector_gap"]}
            for label,d in (("全池",doc["zero_beta"]["full"]),("核實子池",doc["zero_beta"]["subset"]))],
           "研究用多空因子，沒有交易或回報")
    st.caption("此處只核對權重。沒有沽空、融券或多空績效假設。")


def _regimes(doc, case):
    groups = doc["comparisons"][case]
    first = "X/regime-X/fixed"
    choices = [first, *(k for k in groups if k != first)]
    key = st.selectbox("兩個帳戶的逐日差額", choices, key="p11_pair_"+doc["id"])
    item = groups[key]
    st.caption(f"以交易前一收市的市況分組，已配對 {item['days']} 日。"
               + ("全段帳戶均完成。" if item["complete"] else "只有可核對的前段資料。"))
    _table([{"市況":REGIMES[k], "日數":v["days"], "平均每日淨差 (bp)":_num(1e4*v["mean_net_diff"]) if v["mean_net_diff"] is not None else "—",
             "前者較佳比例":_pct(v["win_rate"]), "誤差可評估":"可以" if v["sufficient"] else "不足",
             "正差年份":v["positive_years"], "負差年份":v["negative_years"]}
            for k, v in item["by_regime"].items()], "按前一收市分組的費後配對結果")
    st.caption("標準誤差採二十階 HAC，缺資料的日子保留原有間隔。不能按這張表回頭挑選最賺錢的市況。")
    st.write(doc["registration"]["plan"]["rules"]["model_rules"]["market"])


def _clearing(doc, case):
    st.write(doc["registration"]["plan"]["rules"]["settlement"])
    side = "strict" if case=="strict" else "conditional"
    probes = [r for r in doc["corporate_probes"] if r["case"] == side]
    st.markdown("##### 事後指定持倉的清算測試")
    st.caption("事件前指定持倉只為測試帳務。沒有混入策略回報，壓力情境顯示相同交付規則的基準測試。")
    _table([{"日期":r["day"], "證券":r["symbol"], "類別":r["kind"], "狀態":r["status"],
             "前次買入成功":r["purchased"], "完成核算":r["verified"], "接續證券":r["successor"] or "—",
             "最早可賣":r["tradable"] or "—", "現金可用":r["cash_date"] or "—",
             "首個缺口":r["first_gap"] or "—"} for r in probes], "公司行動逐項清算例證")
    terms = doc["execution"]["terms"]
    if terms:
        with st.expander("對照公司公告、交易所通知及 SEC 原件"):
            for r in terms:
                st.markdown(f"**{r['symbol']}**　{r['effective']}　[{r['kind']}]({r['source']})")
                st.write(r["reason"])
    arm = st.selectbox("本機帳戶明細", ex.ARMS, index=ex.ARMS.index(ex.FOCUS), key="p11_account_"+doc["id"])
    if st.button("核對並載入逐筆成交", key="p11_load_"+doc["id"]):
        ledger = archive.read(doc, case+"_"+arm.replace("/", "_"))
        _table([{"交易日":o["day"],"訊號日":o["signal_day"],"股票":o["symbol"],"方向":o["side"],
                 "成交等效股數":o["filled"],"成交額 (USD)":o["notional"],"費用 (USD)":o["cost"],
                 "調整原因":o["reason"],"成交說明":"、".join(o["reasons"])} for o in ledger["orders"]], "核對已封存的成交明細")
        with st.expander("權益、待收與清算分錄"):
            st.json(ledger["events"], expanded=False)


def _filings(doc):
    data = doc["filings"]
    names = {"issuer":"發行人", "sector":"歷史行業", "report_end":"年度報告", "holding_rows":"核實個股機構持倉"}
    _table([{"對應項目":v, "股票交易日":data["availability"][k], "覆蓋率":_pct(data["availability"][k]/data["rows"])}
            for k,v in names.items()], "當時可取得的申報資料覆蓋")
    st.caption("13F 只計已通過同季證券識別及股別審查的公開申報，沒有申報不等於零持倉。SIC 依當時可用分類。")
    original = registry.read(doc["source"])
    reg = original["registration"]
    stocks = sorted(set(reg["names"])-set(reg["witness"]))
    with st.form("p11_trace_"+doc["id"]):
        stock = st.selectbox("研究股票", stocks)
        day = st.selectbox("查詢當日已公開資料", doc["days"], index=len(doc["days"])-1)
        lookup = st.form_submit_button("查核財報及個股持倉來源")
    if lookup:
        with st.spinner("查核原始收據及申報時間"):
            original, plan, _ = contract.check(doc["window"], doc["plan_sha256"])
            from ..alpha_lab.phase10 import design
            days = design.calendar(service.market_root(), original["config"])
            evidence = filings.trace(service.market_root(), stock, day, pack=contract.pack(), names=stocks, days=days)
            st.text("持倉條件　"+str(evidence["holdings_status"]))
            st.json(evidence, expanded=False)


def _catalog(doc):
    data = doc["catalog"]
    st.caption(data["composite_rule"]+"　"+data["caveat"])
    _table([{"類別":k, "總數":v["total"], "算出數值":v["numeric"], "進入組合":v["contributing"],
             "所在組參加擬合":v["fitted_group"]} for k,v in data["sections"].items()], "模型與因子分層計數")
    source = {r["key"]:r for r in factor_book.load(contract.pack())}
    section = st.selectbox("類別", ["全部", *factor_book.COUNTS], key="p11_section_"+doc["id"])
    q = st.text_input("查代碼、名稱或原因", key="p11_search_"+doc["id"]).strip().casefold()
    _table([{"代碼":r["key"], "名稱":r["title"], "狀態":STATUS.get(r["status"],r["status"]),
             "有效股日":r["observations"], "有值日期":r["dates"], "參加擬合的組別":"、".join(r["fits"]) or "—",
             "限制":r["reason"], "定義":source[r["key"]]["formula"]} for r in data["records"]
            if (section=="全部" or section==r["section"]) and q in " ".join([r["key"],r["title"],r["reason"]]).casefold()],
           "每個研究項目的公式、資料充分程度及排除原因")


def _acceptance(doc):
    st.warning("沒有獨立驗證或下單權限。試驗數按重疊開發時段累計，沒有把舊失敗當成新成功。")
    st.write(f"本輪記錄 {doc['gate']['new_trials']:,} 項檢查及試驗，連同已見時段累計 {doc['gate']['trials']:,} 項。")
    st.caption("下列 14 項診斷只覆核嚴格帳戶可確認的部分。")
    _table([{"代碼":k,"已計算":v["active"],"天數":v["days"],"驗收說明":v["reason"]}
            for k,v in doc["diagnostics"].items()], "診斷適用條件")
    with st.expander("查閱風險、統計與成交核對"):
        st.json(doc["diagnostics"], expanded=False)
    with st.expander("來源與研究指紋"):
        st.json({k:doc[k] for k in ("id","source","source_hash","plan_sha256","engine","protocol_hash",
                                    "trial_detail","boundary","gate")}, expanded=False)


def show(doc):
    if (doc.get("kind") != contract.KIND or doc.get("state") != "completed" or doc.get("version") != contract.VERSION
            or doc.get("protocol_hash") != protocol.digest(doc["registration"])
            or any(doc.get(k) is not v for k, v in contract.LIMITS.items())):
        raise ValueError("本機研究證據未通過完整性核對。")
    rid = doc["id"]
    st.markdown("#### "+doc["title"])
    st.caption(doc["verdict"])
    view = st.segmented_control("分析內容", VIEWS, required=True, default=VIEWS[0], key="p11_tab_"+rid)
    if view in VIEWS[:4]:
        case = st.selectbox("交付與成本條件", list(CASES), format_func=CASES.get, key="p11_case_"+rid)
        arms = doc["accounts"][case]
        if case != "strict":
            st.info("本頁使用假設交付日與保留零碎股。實際券商到帳時間仍未確認。")
        if view == VIEWS[0]:
            _performance(doc, case, arms)
        elif view == VIEWS[1]:
            _risk(doc, arms)
        elif view == VIEWS[2]:
            _regimes(doc, case)
        else:
            _clearing(doc, case)
    elif view == VIEWS[4]:
        _filings(doc)
    elif view == VIEWS[5]:
        _catalog(doc)
    else:
        _acceptance(doc)
