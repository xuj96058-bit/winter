"""Read-only links to the supplemental ledgers, without a runner or order channel."""
from __future__ import annotations
import streamlit as st
from ..alpha_lab import registry
from ..phase11 import console as base
from . import design,records


def related(parent,history):
    for kind,title in design.TITLES.items():
        for row in history:
            if row["state"]!="completed" or not row["title"].startswith(title+" · "):
                continue
            doc=registry.read(row["id"])
            if doc.get("kind")==kind and doc.get("source")==parent["id"] and doc.get("source_hash")==parent["signature"]:
                if st.button("查看"+title,key=kind+"_go_"+parent["id"]):
                    st.session_state["alpha_pending"]=doc["id"]
                    st.rerun()
                break


def status(r):
    if r["first_gap"]:
        return "缺口 "+r["first_gap"]
    if not r["matched"]:
        return "未完成交收"
    if r["no_exposure"]:
        return "全期現金"
    return "已核清"


def table(parent,doc,case,arms):
    rows=[]
    causes=[]
    for arm in arms:
        check=doc["audit"][case][arm]
        for label,data,notes in (("原帳",parent,check["old"]),("補查",doc,check["new"])):
            r=data["accounts"][case][arm]
            rows.append({"組別":arm,"版本":label,"清算":status(r),"費後":base._pct(r["net"]),
                         "最大回撤":base._pct(r["drawdown"]),"可核對日":r["verified_days"],
                         "持倉日":r["invested_days"],"合規日":r["risk_compliant_days"],
                         "合規比例":base._pct(notes["risk_share"]),"相對中性比例":base._pct(notes["neutral_share"]),
                         "平均倉位":base._pct(r["mean_gross"]),"費用佔本金":base._pct(r["verified_cost"]),
                         "雙向年換手":base._num(r["turnover_per_year"]),"持有日中位數":base._num(r["median_holding_days"]),
                         "強制減倉成交":r["forced_orders"]})
            c=notes["causes"]
            causes.append({"組別":arm,"版本":label,"風險未明":c.get("risk_unknown",0),
                           "單股波動":c.get("single_vol",0),"整體波動":c.get("total_vol",0),
                           "絕對 β":c.get("beta",0),"單股權重":c.get("name",0),"名額或總額":c.get("gross",0),
                           "子池未中性":c.get("relative",0),"最大單股波動超額":base._pct(notes["largest_single_vol_excess"])})
    base._table(rows,"實際收市持倉與交易成本")
    st.caption("合規比例以可核對的持倉日為分母，按原始風險上限計算。中性另列。未核清只展示可核對的前段成本與曝險，整期績效留空。")
    base._table(causes,"超限原因可重疊，以交易日計")


def show(doc):
    parent=design.verify(doc)
    kind,rid=doc["kind"],doc["id"]
    plan=doc["registration"]["plan"]
    st.markdown("#### "+design.TITLES[kind])
    st.caption(parent["title"])
    st.warning("這是看過開發樣本後的補查。各組在同一份預測上重演，沒有重新訓練或改寫原帳。不能挑選策略或下單。")
    if st.button("回到原組合研究",key="pos_back_"+rid):
        st.session_state["alpha_pending"]=doc["source"]
        st.rerun()
    if kind==design.RISK:
        st.write(plan["method"])
        st.caption(plan["neutrality"])
    else:
        st.write(plan["treatment"])
        st.caption("2017 年 8 月 28 日美東 06:02:19，Amazon 的 8-K 已獲接收。每股 42 美元現金。券商實際到帳時間仍未證實。")
        links=plan["evidence"]["references"]
        st.markdown("　·　".join(f"[{label}]({url})" for label,url in zip(("SEC 接收時間","買方 8-K","被收購方 8-K","Nasdaq 公告"),links)))
        base._table([{"指定持倉測試":base.CASES[r["case"]],"入帳日":r["day"],"假設可用":r["cash_date"] or "凍結",
                      "核清":r["verified"],"計入回報":r["included_in_performance"]} for r in doc["rights"]["probes"]],
                    "只用作清算檢查的指定持倉")
    case=st.selectbox("原帳及補查的交收情境",list(base.CASES),format_func=base.CASES.get,key="pos_case_"+rid)
    table(parent,doc,case,plan["arms"])
    arm=st.selectbox("選擇補查帳簿",plan["arms"],format_func=lambda a:a+" · "+base.LABELS[a],key="pos_arm_"+rid)
    if st.button("核對補查帳簿並讀取明細",key="pos_load_"+rid):
        record=records.read(doc,case,arm)
        base._table([{"日期":v["day"],"可核對":v["valid"],"持倉":v["invested"],"倉位":base._pct(v["gross"]),
                     "有倉且合規":v["valid"] and v["invested"] and v["risk_limits"],
                     "重設內層目標":(v["intended"] or {}).get("reset")} for v in record["decisions"]],"逐日風控")
        st.json(dict(summary=record["summary"],events=[e for e in record["events"] if e["status"]!="no_entitlement"]),expanded=False)
    with st.expander("方案與來源"):
        st.json(dict(plan=plan,gate=doc["gate"],signature=doc["signature"],parent=parent["signature"],
                     protocol=doc["protocol_hash"],check=doc["audit"][case][arm]),expanded=False)
