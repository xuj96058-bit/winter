"""Read-only supplemental panels. The original report and its decision never change."""
from __future__ import annotations

import streamlit as st
from ..alpha_lab import registry
from ..alpha_lab.phase10 import design
from ..alpha_lab.phase10.console import TREES,SCENARIOS,pct,num,share,table
from .core import KIND, VERSION


def _choose(rid):
    st.session_state["alpha_record"]=rid


def pointer(doc):
    with registry.db() as conn:
        row=conn.execute("""select id from jobs where state='completed' and json_extract(seal,'$.kind')=?
                     and json_extract(seal,'$.source')=? and json_extract(seal,'$.source_hash')=?
                     order by created desc limit 1""",(KIND,doc["id"],doc["signature"])).fetchone()
    if row:
        st.button("查看此期的名額與收市核對",key="supp_next_"+doc["id"],
                  on_click=_choose,args=(row[0],),icon=":material/table_view:")


def _bp(x):
    return "—" if x is None else f"{x*1e4:+.2f}"


def render(report):
    if (report["kind"]!=KIND or report["version"]!=VERSION or report["state"]!="completed"
            or report["post_hoc"] is not True or report["gate"]["passed"] is not False
            or report["promotion_allowed"] is not False or report["execution_authorized"] is not False
            or report["model_fitting"] is not False or report["cloud"] is not False
            or report["independent_release"] is not False or report["research_only"] is not True):
        raise ValueError("此補充核對不符合只讀範圍。")
    original=registry.read(report["source"])
    if original["signature"]!=report["source_hash"] or original["kind"]!=design.KIND:
        raise ValueError("原始報告指紋不符。")
    rid=report["id"]
    st.markdown("**事後診斷　·　"+report["days"][0]+" 至 "+report["days"][-1]+"**")
    st.warning("原研究判定仍為「"+original["verdict"].rstrip("。")+"」。"+report["verdict"])
    st.button("回到原始收益與驗收",key="supp_source_"+rid,on_click=_choose,
              args=(report["source"],),icon=":material/arrow_back:")
    model=st.segmented_control("研究模型",list(design.METHODS),format_func=TREES.get,
                               default="xgboost",required=True,key="supp_model_"+rid)
    out=report["results"][model]
    rank=out["ranking"]
    st.markdown("**固定前十名，還是只比較當天能買入的股票？**" if rank["top_k"]==10
                else "**固定名額與當日可買名額**")
    st.caption("每個數字是一次持有期的平均淨回報，已扣 20 基點。交易日期可以重疊，不能直接累加或複利。")
    labels=[("完整日固定名額","full_pool","day_weighted"),("限共同日期，固定名額","matched_full","day_weighted"),
            ("同日可買名額，日期等權","matched_slots","day_weighted"),
            ("同日可買名額，名額加權","matched_slots","slot_weighted")]
    rows=[]
    for name,key,weight in labels:
        info=rank[key]
        v=info[weight]
        rows.append({"範圍":name,"日數":info["days"],"名額":info["slots"],"A":pct(v["A"]),
                     "C":pct(v["C"]),"D":pct(v["D"]),"D 減 C（基點）":_bp(v["D_C"])})
    table(rows,"逐步限制日期與可用名額，對照同一批訊號的排序效果")
    if rank["first_failure"]:
        cov=rank["coverage"]
        st.warning(f'最早的帳戶缺口出現在 {rank["first_failure"]}。共同名額中有 '
                   f'{cov["on_or_after_failure"]["matched_days"]} 個配對日位於缺口當天或之後。'
                   "未清倉可能長期佔用名額。固定名額的全期排名不依賴帳戶。")
    r=rank["rank_ic"]
    st.caption(f'排名相關有 {r["days"]} 個共同日。D 平均為 {num(r["D"])}，同日置換的平均為 {num(r["E_mean"])}。'
               "這是排名診斷，帳戶置換仍按原報告的結算完整性判斷。")
    with st.expander("分開查看 11 個起算日"):
        table([{"首日":z["start"],"完整日":z["days"],"D 減 C（基點）":_bp(z["day_weighted"]["D_C"]),
                "排名日":z["rank_ic"]["days"],"D 減置換均值":num(z["rank_ic"]["D_E"])}
               for z in rank["offsets"]],"按連續交易日曆輪替的 11 個起算日")
        for text in rank["notes"]:st.caption(text)
    if report["quotes"]:
        st.markdown("**固定原委託，只核對收市估值和後續成本資料**")
        st.caption("沿用原來的股票、預算上限和出入場時鐘。補充資料取同一交易日的 SIP 日線，以前一交易日價格比率換算。"
                   "30 分鐘核對與 SIP 可能共用來源。沒有重建開盤價，也沒有重訓模型或替補入場。")
        table([{"股票":x["symbol"],"日期":x["day"],"收市核對":"已用於對照" if x["applied"] else "保留缺口",
                "30 分鐘":x.get("session_30m"),"缺 5 分鐘欄數":(x.get("minute_audit") or {}).get("missing5")}
              for x in report["quotes"]["quotes"]],"僅在收市生效的輔助報價與品質核對")
        mode=st.selectbox("成交情境",list(SCENARIOS),format_func=SCENARIOS.get,key="supp_case_"+rid)
        rows=[]
        for k in design.ACTIONS:
            x=out["replay"][k]["cases"][mode]
            l,b=x["before"],x["after"]
            rows.append({"版本":k,"原帳收益":pct(l["net"]),"對照收益":pct(b["net"]),"對照回撤":share(b["drawdown"]),
                "對照成本":share(b["cost"]),"原缺估值":l["stale_marks"],"仍缺估值":b["stale_marks"],
                "仍未清倉":b["unresolved"],"首次差異":x["first_difference"] or "無"})
        table(rows,"原帳及收市資料補充後的條件式重播，未核實績效留空")
        st.caption("原意圖的 A、B、C、D、F 五組有逐筆明細可覆核。沒有重新計算 E 的績效分布、顯著性或反證。"
                   "若發生換股、收購或需要券商確認的交付，不會用舊代號填補。")
        issues=[]
        for k,v in out["problems"].items():
            detail=v.get(mode,{})
            for order in detail.get("orders",[]):
                issues.append({"版本":k,"日期":order["day"],"標的":order["symbol"],"原始原因":"、".join(order["reasons"])})
        if issues:table(issues,"原帳戶中的缺價、流動性或其他失敗原因")
    with st.expander("來源與限制"):
        st.json(dict(id=rid,original=report["source"],original_hash=report["source_hash"],
                     checks=report["quotes"],protocol=report["protocol_hash"],
                     program=report["engine"],limits=report["gate"]),expanded=False)
