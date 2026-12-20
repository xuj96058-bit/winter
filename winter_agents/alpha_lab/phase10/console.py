"""User-initiated research controls and read-only Phase 10 report views."""
from __future__ import annotations

import csv
from datetime import date

import numpy as np
import pandas as pd
import streamlit as st

from . import design
from ..ui import EXTRAS, TREES, clean

SECTIONS={"overview":"收益與風險","rank":"選股證據","explain":"收益歸因","cost":"成交與成本","audit":"驗收紀錄"}
ROLES={"primary":"主檢驗","early":"早期對照","daily":"舊期重播","legacy":"更早期重播","local":"本機自訂"}
SCENARIOS={"base":"基準","fixed":"固定費用","double":"雙倍摩擦","thin":"¼ 流動性","delay":"延後一日","10x":"十倍本金"}
LABELS={"A":"公式","B":"全池","C":"全池限買","D":"子群重訓","F":"共用前處理","G":"跨日置換","market":"市場特徵","stock":"個股特徵"}


def pct(v):
    return "—" if v is None else f"{v:+.2%}"


def share(v):
    return "—" if v is None else f"{v:.2%}"


def points(v):
    return "—" if v is None else f"{100*v:+.2f} 個百分點"


def num(v):
    return "—" if v is None else f"{v:.4f}"


def table(rows,alt):
    if rows:
        st.dataframe(rows,width="stretch",hide_index=True,alt=alt)


def launch(status):
    from . import runner
    st.markdown("**股票通過公式後，值得為它們單獨訓練模型嗎？**")
    st.write("以 XGBoost 的 D 對 C 為主，另跑 LightGBM 和 64 組同日置換。"
             "每個帳戶由 10 萬美元起步，收市後評分，次日開盤買入，預定持有 10 個交易日。")
    st.caption("只使用未曾重疊登記的開發股票。開始後會永久保留本次樣本用途。"
               "這裡會開新研究，查閱已完成的結果請選「研究紀錄」。")
    info=status.get("inventory",{}).get("tables",{}).get("us_history",{})
    lo=max(date(2005,1,3),date.fromisoformat(info.get("start") or "2005-01-03"))
    hi=min(date.today(),date.fromisoformat(info.get("end") or date.today().isoformat()))
    if lo>=hi:
        st.warning("沒有可用的歷史日期範圍。")
        return
    cfg=design.DEFAULT
    left=max(lo,min(hi,date.fromisoformat(cfg["start"])))
    right=min(hi,max(lo,date.fromisoformat(cfg["end"])))
    if left>=right:
        left,right=lo,hi
    with st.form("ten_form",enter_to_submit=False):
        a,b=st.columns(2)
        start=a.date_input("訓練開始",left,min_value=lo,max_value=hi)
        end=b.date_input("開發期結束",right,min_value=lo,max_value=hi)
        a,b=st.columns(2)
        limit=a.number_input("股票上限（含跨股組）",8,384,192,key="ten_limit")
        count=b.number_input("最多同時持有",2,20,10,key="ten_k")
        a,b=st.columns(2)
        initial=a.number_input("最初訓練日數",80,1260,252,key="ten_initial")
        folds=b.number_input("向前驗證段數",2,6,4,key="ten_folds")
        extra=st.multiselect("附加資料",[*cfg["extras"],"factors"],default=cfg["extras"],
                             format_func=EXTRAS.get,key="ten_extras")
        st.caption("20 基點為訓練用來回費用。交易帳戶另外估算價差、佣金、滑點、市場衝擊和容量。"
                   "使用本機 CPU，實際時間視樣本量而定。")
        go=st.form_submit_button("登記並開始選股驗證",type="primary",icon=":material/science:")
    if go:
        if not start or not end or start>=end:
            st.warning("請先核對開始與結束日期。")
            return
        params=dict(start=start.isoformat(),end=end.isoformat(),train_days=initial,folds=folds,
                    top_k=count,limit=limit,extras=extra)
        st.session_state["alpha_pending"]=runner.start(params)
        st.rerun()


def _metrics(items):
    for col,(name,val) in zip(st.columns(len(items)),items):
        col.metric(name,val)


def _overview(doc,m):
    pair=m["pairs"]["D_C"]
    a=m["accounts"]
    _metrics([("D 淨回報",pct(a["D"]["net"] if "D" in m["daily_returns"] else None)),
              ("C 淨回報",pct(a["C"]["net"] if "C" in m["daily_returns"] else None)),
              ("D 減 C",points(pair["net"]))])
    paths={k:100*np.cumprod(1+np.asarray(m["daily_returns"][k])) for k in ("D","C","A","B") if k in m["daily_returns"]}
    if paths:
        df=pd.DataFrame(paths,index=pd.to_datetime(doc["days"]))
        df.index.name="交易日"
        st.line_chart(df,width="stretch",height=260,y_label="累計淨值（初始 100）",alt="已完成交易和估值核對的主要帳戶累計淨值")
    st.caption("A 用公式排名，B 用全池模型，C 直接沿用 B 的分數並限制可買股票，D 只用通過公式的樣本重訓。")
    rows=[]
    for k,label in LABELS.items():
        b=a[k]
        reason="可比較" if k in m["daily_returns"] else ("缺少評分" if not m["arm_coverage"][k] else
                 "沒有成交" if b["matched"] and not b["trades"] else "成交或估值缺口")
        rows.append({"版本":k+"  "+label,"狀態":reason,"淨回報":pct(b["net"] if k in m["daily_returns"] else None),
                     "回撤":share(b["drawdown"] if k in m["daily_returns"] else None),"平倉":b["trades"],
                     "買賣額／初始本金":f'{b["turnover"]:.2f} 倍',"成本／本金":share(b["cost"]),
                     "獲利段":b["positive_folds"]})
    table(rows,"不同模型與公式對照的淨回報、風險、成本及交易筆數")
    st.caption("— 代表不能完整計算。成本和買賣額以初始本金為分母。F 沿用 B 的資料轉換和葉節點限制。"
               "G 打亂跨日標籤。市場特徵和個股特徵各自重訓，只作診斷。")
    table([{"比較":k.replace("_"," − "),"毛利差":points(p["gross"]),"成本差":points(p["cost"]),
            "淨收益差":points(p["net"]),"回撤差":points(p["drawdown"])} for k,p in m["pairs"].items()],
          "比較各版本的毛利、成本和回撤差異")
    if doc["gate"]["reasons"]:
        with st.expander("未通過的原因 · 以 XGBoost 為主",expanded=True):
            for item in doc["gate"]["reasons"]:
                st.write("• "+item)


def _rank(doc,m):
    study=m["diagnosis"]
    q=study["qlib"]
    if q["verified"]:
        st.success(f"Qlib {q['version']} 已核對 {q['checks']:,} 個截面及 {q['spreads']:,} 組首尾毛收益差。")
    else:
        st.warning("Qlib 交叉核對不完整。請在驗收紀錄查看狀態。")
    st.caption("首尾差的獨立核對限於標籤完整且切分邊界無同分的日期。各表為本機固定費標籤。")
    sig=study["signals"]
    table([{"版本":k,"Rank IC":num(x["rank_ic"]),"排名日":x["rank_days"],"完整日":x["complete_days"],
            "前 K 名回報":pct(x["top_net"]),"贏家捕捉率":share(x["winner_recall"]),"首尾差":pct(x["spread"]),
            "有標籤":x["labels"],"候選":x["candidates"]} for k in design.ACTIONS for x in [sig[k]["overall"]]],
          "同日排序與十日收益，分列整池覆蓋和可計算日期")
    scope=study["scope"]
    st.caption(scope["signal"]+scope["groups"]+scope["winners"])
    groups=[{"分數組別":str(i+1),**{k:pct(sig[k]["groups"][i]["mean_net"]) for k in design.ACTIONS}} for i in range(5)]
    table(groups,"各版本由高分至低分的分組十日平均淨回報")
    with st.expander("Qlib 獨立核對範圍"):
        st.caption(q.get("coverage","請查閱當時的核對範圍。"))
        table([{"版本":k,"IC":v["ic"],"Rank IC":v["rank_ic"],
                "首尾核對一致":v.get("spread_matches"),"五組核對一致":v.get("quintile_matches"),
                "不一致":v["mismatches"]} for k,v in q.get("methods",{}).items()],
              "原生排名相關、首尾毛收益及五分組的有效核對日數")
        table([{"版本":k,**{f"第 {i} 組":pct(x) for i,x in enumerate(z["quintile_means"],1)}}
               for k,z in q.get("methods",{}).items() if z.get("quintile_means")],
              "以 Qlib 截面排名獨立重建的五組毛收益，僅計入分組完整的共同日")
        st.caption(q.get("group_rule","")+q.get("units",""))
    st.markdown("**相同名額時如何選股**")
    x=m["matched_draws"]
    st.caption(x["scope"])
    table([{"可比較日":x["usable_dates"],"排除日":x["excluded_dates"],"共同名額":x["usable_slots"],
            **{k:pct(x["means"][k]) for k in ("A","C","D")},"池內等權":pct(x["means"]["equal"]),
            "隨機平均":pct(x["random"]["mean"])}],"三組在同一可買名額的排序效果")
    with st.expander("四組共同名額與實際成交"):
        st.caption(scope["common"]+scope["orders"])
        table([{"組別":k,"共同名額":v["common_slots"],"共同排名":pct(v["common_top_net"]),
                "只買正分":pct(v["common_buy_net"]),"買入意圖":v["intents"],"成交":v["fills"],
                "已售淨回報":pct(v["realized_net"])} for k in ("A","C","D","F") for v in [sig[k]["overall"]]],
              "四組共同池、入場、實際成交及回報")
    st.markdown("**同日置換對照 E**")
    rank=m["rank"]
    table([{"口徑":kind,"有效種子":f"{v['n']} / {v['total']}","D":fmt(v["observed"]),"中位數":fmt(v["median"]),
            "5%":fmt(v["p05"]),"95%":fmt(v["p95"]),"右尾比例":share(v["right_tail"])}
           for kind,v,fmt in [("帳戶淨收益",m["permutations"],pct),("共同日 Rank IC",rank["distribution"],num)]],
          "同日重排訓練標籤後，六十四組策略與原模型的差異")
    st.caption(f"排名有 {rank['common_days']} 個共同日。保留每日漲跌分布，僅打亂標籤的股票對應。"
               "有帳戶未結算時，分位數僅描述可核實部分，不計帳戶右尾比例。")
    with st.expander("逐月訊號"):
        table([{"月份":row["month"],"版本":k,"排名日":row["rank_days"],"Rank IC":num(row["rank_ic"]),
                "候選":row["candidates"],"前 K 名":pct(row["top_net"]),"成交":row["fills"]}
               for k in ("D","C") for row in sig[k]["monthly"]],"逐月排名與成交覆蓋率")


def _explain(doc,m):
    study=m["diagnosis"]
    scope=study["scope"]
    st.caption(scope["reference"]+scope["identity"])
    attr=study["attribution"]
    lines=[]
    for k,v in [(k,attr[k]) for k in design.ACTIONS]+[("D − C",study["paired"]["D_C"])]:
        lines.append({"版本":k,"淨收益":pct(v["net"]),"市場成分":pct(v["market"]),"擇時":pct(v["timing"]),
                      "延後退出":pct(v["holding"]),"選股":pct(v["selection"]),"未核實毛利":pct(v["unverified_gross"]),
                      "成本":share(v["cost"]),"完整": "是" if v["complete"] else "否"})
    table(lines,"以本金為基礎的市場、擇時、選股、持有延長、成交成本及未解釋毛利")
    st.caption(scope["timing"]+scope["units"])
    table([{"版本":k,"公式篩選":pct(v["screen"]),"池內選股":pct(v["within"]),
            "已核實投入":share(v["verified_notional"]/v["notional"] if v.get("notional") and v.get("verified_notional") is not None else None),
            "無法核實日":v["unverified_days"],"延遲賣單":v["delayed_sales"]} for k,v in attr.items()],
          "選股收益拆分與可核實的投入本金")
    x=m["exposure"]
    st.markdown("**持股比例與市場敏感度**")
    st.caption(x["source"]+f'　可用 {x["complete_days"]} / {x["days"]} 日。')
    table([{"版本":k,"平均持股":share(v["mean_weight"]),"空倉收市":v["flat_closes"],"β":num(v["beta"]),
            "R²":num(v["r_squared"]),"日截距（基點）":num(v["intercept_bp"])} for k,v in x["arms"].items()],
          "每日收市的實際模擬持股比例以及相對市場的回歸係數")
    st.markdown("**刪除單一貢獻來源後重新訓練**")
    table([{"移除":("最大正貢獻股票" if v["kind"]=="symbol" else "最高增益特徵"),
            "項目":v.get("omitted","—"),"預測改變":"是" if v["changed"] else "否",
            "D":pct(v["net"]),"C":pct(v["control_net"]),"可比較":"是" if v["matched"] else "否"}
           for v in m["sensitivity"]],"分別去除一隻股票或一個特徵的敏感度測試")
    with st.expander("模型使用了哪些特徵"):
        st.caption("分裂增益反映模型怎樣使用輸入。它不代表該特徵貢獻了等額收益。"
                   "f_13f_activity 是全市場共同的申報活躍度，不表示機構增持某一隻股票。")
        table([{"特徵":i["feature"],"平均增益佔比":share(i["importance"]),"使用段數":i["folds"]}
               for i in m["effects"]],"主版本特徵增益與覆蓋")


def _cost(doc,m):
    from . import artifacts, ten_execution
    style=doc["registration"]["rules"]["cost"]
    rid=doc["id"]
    group=st.segmented_control("帳戶版本",list(design.ACTIONS),required=True,default="D",key="ten_book_"+rid)
    b=m["accounts"][group]
    st.caption(style["sizing"]+style["missing"])
    if not b["matched"]:
        st.warning("有未核實的成交或估值。以下保留委託和成本紀錄，受影響的績效留空。")
    rows=[]
    for k,label in SCENARIOS.items():
        x=b if k=="base" else b["scenarios"][k]
        ok=(m["arm_coverage"][group] and x["matched"] and x["trades"]
            and (k!="delay" or x["paired_evaluable"]))
        rows.append({"情境":label,"淨收益":pct(x["net"] if ok else None),"回撤":share(x["drawdown"] if ok else None),
            "已產生成本":share(x["cost"]),"可比意圖":x["comparable_intents"],"已買入":x["fills"],
            "平倉":x["trades"],"容量受限":x["capacity_hits"],
            "缺價":x["missing_prices"],"缺流動性資料":x["missing_liquidity"],"缺估值":x["stale_marks"],
            "未平倉":x["unresolved"],"退出重試":x["exit_retries"]})
    table(rows,"相同買入意圖對不同成本、流動性、時點及本金的敏感度")
    delay=b["scenarios"]["delay"]
    st.caption(style["stresses"]+f'　延後情境排除 {delay["boundary_excluded"]} 筆尾單，'
               f'同一子集的基準回報為 {pct(delay["paired_base"]["net"] if delay["paired_evaluable"] else None)}。')
    labels={"commission":"佣金","half_spread":"半邊價差","slippage":"滑點","impact":"衝擊","tax":"稅項","borrow":"借貸"}
    table([{"成本":labels.get(k,k),"佔初始本金":share(v),"美元":f'{b["capital"]*v:,.2f}'} for k,v in b["fees"].items()],
          "基準帳戶已產生的費用明細")
    st.caption("開盤競價量與衝擊沒有逐單核實。"+style["tca"])
    if not b["matched"] or not b["trades"]:
        return
    tag=rid+"_"+m["model"]+"_"+group
    if not st.checkbox("讀取此帳戶的本機委託，核對自報成交",key="ten_tca_"+tag):
        return
    book=artifacts.load(rid,m["model"],group)
    st.download_button("下載空白成交核對表",ten_execution.template(book),file_name="winter-"+tag+".csv",
                       mime="text/csv",key="ten_csv_"+tag,on_click="ignore")
    st.caption("僅填寫範本指定欄位。不要附帳號、持有人姓名或任何金鑰。只在本機比對，不更改回測或模型。")
    upload=st.file_uploader("成交核對 CSV",type=["csv"],key="ten_upload_"+tag,max_upload_size=8)
    if upload is not None and st.button("核對此檔案",key="ten_compare_"+tag):
        try:
            out=ten_execution.reconcile(book,upload.getvalue())
        except (ValueError,UnicodeError,csv.Error,OverflowError,ArithmeticError):
            st.warning("無法對齊。請檢查檔案編碼、欄名、報價單位、日期及訂單識別。")
            return
        result=out.get("summary") or {}
        st.info(f'自報成交尚未獨立核實。已對齊 {out["matched"]} 筆，缺 {out["missing"]} 筆。')
        _metrics([("自報基點",num(result.get("observed_bps"))),("估計基點",num(result.get("modeled_bps"))),
                  ("平均絕對誤差",num(result.get("mae_bps")))])


def _audit(doc,m):
    gate=doc["gate"]
    t=gate["statistics"]
    st.markdown("**XGBoost 主比較條件**")
    _metrics([("校正後 p 值",num(t.get("p_adjusted"))),
              ("DSR 機率",share((t.get("dsr") or {}).get("probability"))),
              ("PBO 估計",share((t.get("pbo") or {}).get("probability")))])
    st.caption(f'重疊時段先前 {gate["previous_trials"]:,} 次，本次計入 {gate["new_trials"]:,} 次，'
               f'合計 {gate["trials"]:,} 次。採用 {t.get("block",10)} 日移動區塊，實際抽樣 {t.get("samples",0):,} 次。'
               "校正後 p 值須小於 0.05，DSR 至少 95%，PBO 低於 50%。缺失值不視作通過。")
    st.markdown("**逐折資料邊界與可比性**")
    table([{"段":v["fold"],"訓練列":v["train_rows"],"通過公式":v["filtered_rows"],
            "最後結算日":v["label_end"],"隔離日":v["embargo"],"評估首日":v["first"],"末日":v["last"],
            "重排核實":v["verified_shuffles"],
            "C/D 評分範圍相同":v["comparison"].get("identical_C_D_rows"),
            "欄位相同":v["comparison"].get("identical_features"),
            "處理界限相同":v["comparison"].get("identical_bounds"),
            "D/F 訓練列相同":v["comparison"].get("identical_D_F_train_rows"),
            "D/F 葉限制相同":v["comparison"].get("identical_D_F_leaf")} for v in m["folds"]],
          "各段的訓練與評估邊界，以及重訓共同條件")
    c=doc["coverage"]
    ledger=m["balances"]
    st.caption(f'{c["train_symbols"]} 隻開發股票，{c["witness_symbols"]} 隻隔離。'
               f'成熟標籤 {c["labels"]:,} 筆。已對帳 {ledger["checked"]} 組，'
               f'未結清或未完整核實 {ledger["unsettled"]} 組。')
    if m["reproduction"]:
        st.info("已重現舊版評分與基準成交。" if m["reproduction"]["matches"] else "舊版重播有差異，禁止視作完全重現。")
    for warning in dict.fromkeys([*doc["warnings"],*m["warnings"]]):
        st.caption(clean(warning))
    with st.expander("研究設定、覆蓋和核對指紋"):
        st.json(dict(id=doc["id"],version=doc["version"],signature=doc["signature"],
                     protocol=doc["protocol_hash"],engine=doc["engine"],settings=doc["config"],
                     labels=c["label_audit"],snapshot=c["version"],qlib=m["diagnosis"]["qlib"],
                     replays=m["reproduction"],artifacts=m["artifacts"],limits=gate),expanded=False)


def show(doc):
    if (doc.get("version")!=design.VERSION or doc.get("research_only") is not True or doc.get("cloud") is not False
            or doc.get("execution_authorized") is not False or doc.get("independent_release") is not False):
        raise ValueError("無法確認選股研究版本及授權範圍。")
    gate=doc["gate"]
    st.markdown("**"+ROLES.get(gate["study"],"其他對照")+"　·　"+doc["days"][0]+" 至 "+doc["days"][-1]+"**")
    st.caption("美股日線　·　"+doc["origin"]+f'　·　{len(doc["days"]):,} 個評估日　·　每個帳戶獨立管理現金')
    (st.info if gate["passed"] else st.warning)(doc["verdict"])
    rid=doc["id"]
    model=st.segmented_control("研究模型",list(design.METHODS),format_func=TREES.get,
                               default="xgboost",required=True,key="ten_model_"+rid)
    if model!="xgboost":
        st.caption("LightGBM 是次要對照，無法取代事前選定的 XGBoost 主比較。")
    view=st.segmented_control("報告內容",list(SECTIONS),default="overview",required=True,
                              format_func=SECTIONS.get,key="ten_view_"+rid)
    pages={"overview":_overview,"rank":_rank,"explain":_explain,"cost":_cost,"audit":_audit}
    pages[view](doc,doc["results"][model])
