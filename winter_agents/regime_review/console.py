"""Read-only supplement. Never substitute a median breadth label into the original account."""
from __future__ import annotations

import streamlit as st

from ..alpha_lab import protocol,registry
from ..phase11 import console as base
from . import design


def related(parent,history):
    candidates=[r for r in history if r["state"]=="completed" and r["title"].startswith("市況覆核 · ")]
    for item in candidates:
        doc=registry.read(item["id"])
        if (doc.get("kind")==design.KIND and doc.get("source")==parent["id"]
                and doc.get("source_hash")==parent["signature"]):
            if st.button("查看同一帳戶的市況缺口與中位數覆核",key="breadth_go_"+parent["id"]):
                st.session_state["alpha_pending"]=doc["id"]
                st.rerun()
            return


def checked(doc):
    if (doc.get("kind")!=design.KIND or doc.get("state")!="completed" or doc.get("version")!=design.VERSION
            or doc.get("protocol_hash")!=protocol.digest(doc["registration"])
            or doc.get("review_plan")!=design.PLAN or doc["registration"]["plan"]!=design.spec()
            or doc.get("engine")!=design.engine() or doc["gate"]["passed"] is not False
            or any(doc.get(k) is not v for k,v in design.LIMITS.items())):
        raise ValueError("補充市況研究的方案或權限不符。")
    parent=registry.read(doc["source"])
    design.verify(parent,doc["window"])
    if (parent["signature"]!=doc["source_hash"] or doc["days"]!=parent["days"]
            or protocol.digest(parent["attachments"])!=doc["trace"]["attachment_hash"]):
        raise ValueError("市況與原始帳戶不一致。")
    return parent


def show(doc):
    parent=checked(doc)
    rid=doc["id"]
    clock=doc["clock"]
    plan=doc["registration"]["plan"]
    st.markdown("#### 市況缺口與典型股票的表現")
    st.caption(parent["title"])
    st.warning("看過主期結果後增加的診斷。只對原帳戶的日回報重新分組，沒有改變模型、倉位、成交或原始績效。")
    if st.button("回到原組合研究",key="breadth_back_"+rid):
        st.session_state["alpha_pending"]=doc["source"]
        st.rerun()
    n=len(doc["days"])
    old=clock["original_counts"].get("unknown",0)
    new=clock["counts"].get("unknown",0)
    st.write(f"共 {n:,} 個評估日。原等權均值可判定 {n-old:,} 日，典型股票中位數可判定 {n-new:,} 日。"
             f"兩者均可判定的 {clock['common']:,} 日中，有 {clock['agree']:,} 日相同。")
    st.caption("中位數反映典型股票，沒有補回每隻股票的未知價格。兩個指標所回答的問題不同，不能互換。")
    base._table([{"原均值市況":title,**{b:clock["transition"][key].get(a,0) for a,b in base.REGIMES.items()}}
                 for key,title in base.REGIMES.items()],"原均值與典型股票市況交叉表")
    with st.expander("哪些缺價日會影響原時鐘？"):
        st.caption("一個缺口最多影響二十日觀察與其後六十三日門檻。區段可能重疊，不能逐列相加。")
        base._table([{"缺價日":v["day"],"前日有價成員":"、".join(v["symbols"]),
                      "屬於訓練期":v["training"],"受影響評估日":v["sessions"]}
                     for v in clock["gaps"]],"缺口與重疊日數")
        u=clock["universe"]
        st.write(f"行業全齊 {u['classified_days']:,} 日，風險全齊 {u['estimated_days']:,} 日。"
                 f"同時滿足全池要求 {u['full_days']:,} 日，核實子池可用 {u['subset_days']:,} 日。")
        base._table([{"股票":s,"行業缺失日":m,"風險缺失日":u["missing_risk_by_stock"].get(s,0)}
                     for s,m in sorted(u["missing_sector_by_stock"].items(),key=lambda t:(-t[1],t[0]))],
                    "當日成員中缺少行業的股票")
    case=st.selectbox("原有帳戶的成本情境",list(base.CASES),format_func=base.CASES.get,key="breadth_case_"+rid)
    options=doc["comparisons"][case]
    first="X/fixed-D/fixed"
    pair=st.selectbox("按前一日典型股票市況配對", [first,*(k for k in options if k!=first)],key="breadth_pair_"+rid)
    sample=options[pair]
    if sample["cash_only"]:
        st.warning("有一組沒有可核實持倉。只能用作現金對照。")
    if not sample["complete"]:
        st.caption("只列雙方可核對的前段日數。")
    st.caption("前者減後者，每日費後差額以基點表示。相同組別在兩種分類下的整段結果完全相同。")
    base._table([{"市況":title,"日數":q["days"],"費後日差 bp":base._num(1e4*q["mean_net_diff"]) if q["days"] else "—",
                 "HAC 標準誤 bp":base._num(1e4*q["hac_se"]) if q["hac_se"] is not None else "—",
                 "前者較佳":base._pct(q["win_rate"]),"正差年份":q["positive_years"],"負差年份":q["negative_years"]}
                 for k,title in base.REGIMES.items() for q in [sample["by_regime"][k]]],"中位數市況下的原帳戶差額")
    days=doc["days"]
    point=st.selectbox("檢視收市可判定範圍",days,index=len(days)-1,key="breadth_day_"+rid)
    record=clock["daily"][days.index(point)]
    st.caption("原均值　"+base.REGIMES[record["original"]]+"　·　中位數　"+base.REGIMES[record["regime"]])
    base._table([{"指標":title,"下限":base._pct(record[k][0]) if record[k] else "—",
                  "上限":base._pct(record[k][1]) if record[k] else "—"}
                 for k,title in (("median","股票回報中位數"),("trend","二十日複合趨勢"),
                                 ("volatility","二十日年化波動"),("threshold","前六十三日高波動門檻"))],
                "即使缺價仍可確認的保守上下界")
    with st.expander("資料範圍、方法與試驗紀錄"):
        for name in ("motivation","observation","classification","diagnostic","boundaries","evaluation"):
            st.write(plan[name])
        st.json({"gate":doc["gate"],"source":doc["source"],"source_hash":doc["source_hash"],
                 "protocol_hash":doc["protocol_hash"],"review_plan":doc["review_plan"]},expanded=False)
