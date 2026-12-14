"""Explicit, local scenario inputs only. This page never loads or saves positions."""
import re
from decimal import Decimal
import streamlit as st

from .chat_ui import tr
from .etf_scenario import calculate


def _values(raw, limit):
    nums = re.split(r"[,，\n]", raw.strip())
    if len(nums)>limit or not all(re.fullmatch(r"[+-]?(?:\d{1,6}(?:\.\d{1,8})?|\.\d{1,8})",s.strip()) for s in nums):
        raise ValueError("Invalid input")
    return [Decimal(s.strip()) for s in nums]


def show_scenario():
    st.subheader(tr("每日重設 ETF 情境試算", "Daily reset ETF scenarios"), anchor=False)
    st.caption(tr("只適用於追蹤同一指數的基金。假設每天精確達標，忽略費用與追蹤誤差，餘款為零息現金，期間不調倉。"
                  "只在本機試算，不讀取持倉、不更改限額。",
                  "Use one underlying index. Daily targets are met exactly, without fees or tracking error. "
                  "Cash earns zero and positions are held without rebalancing. No holdings or limits are changed."))
    st.write(tr("每個數字以逗號分隔。基金權重和倍數按相同次序填寫，反向基金的倍數填負數。",
                "Separate numbers with commas. Match each weight to its signed daily multiple. Use negative multiples for inverse funds."))
    left,right = st.columns(2)
    weights = left.text_input(tr("各基金期初權重（%）","Initial fund weights (%)"),placeholder="30, 10",key="etf_weights")
    multiples = right.text_input(tr("各基金每日目標倍數","Daily target multiples"),placeholder="2, -1",key="etf_multiples")
    path = st.text_input(tr("指數逐日回報（%）","Daily index returns (%)"),placeholder="-5, 3, 1",key="etf_path")
    if not (weights and multiples and path):
        st.caption(tr("最多 20 隻基金、252 個交易日。如只檢查期初曝險，逐日回報請填 0。",
                      "Up to 20 funds and 252 trading days. Use a single 0 for initial exposures only."))
        return
    try:
        w,m,d = _values(weights,20),_values(multiples,20),_values(path,252)
        summary = calculate(w,m,d)
    except (ArithmeticError,ValueError):
        st.error(tr("無法試算。請核對數字、基金數量和倍數。權重合計不可超過 100%，各基金及指數單日跌幅須小於 100%。",
                    "Check numbers, matching funds and multiples. Total weight cannot exceed 100%. "
                    "Index and fund losses must each be less than 100% on every day."))
        return
    a,b,c,e = st.columns(4)
    for col,tag,key in ((a,("期初淨曝險","Initial net exposure"),"net_pct"),
                        (b,("期初總曝險","Initial gross exposure"),"gross_pct"),
                        (c,("指數累計","Index return"),"index_pct"),
                        (e,("組合累計","Portfolio return"),"portfolio_pct")):
        col.metric(tr(*tag),f"{summary[key]:,.4f}%")
    data = [{tr("基金","Fund"):str(i+1),tr("期初權重","Initial weight"):f"{weight}%",
             tr("每日倍數","Daily multiple"):f"{m[i]}×",
             tr("方向曝險","Signed exposure"):f"{weight*m[i]:.4f}%",
             tr("累計回報","Total return"):f"{summary['funds_pct'][i]:.4f}%",
             tr("相對指數（百分點）","vs index (pp)"):f"{summary['spread_pp'][i]:.4f}"}
            for i,weight in enumerate(w)]
    st.dataframe(data,hide_index=True,width="stretch",alt=tr("各基金試算明細","Fund scenarios"))
    st.caption(tr("期初現金","Initial cash") + f"  {100-sum(w)}%  ·  " +
               tr("每隻基金逐日計算 1 ＋ 每日倍數 × 指數回報率，再連乘減一。組合以期初權重加總各基金累計回報。",
                  "Compound each fund’s daily growth factors and subtract one. Weight cumulative returns by initial allocations."))
