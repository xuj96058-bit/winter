"""Vibe-Trading ranking audit alongside Winter's existing net Qlib comparison."""
import json

import streamlit as st

from . import vibe_ranking
from .chat_ui import tr


def _pct(x):
    return "—" if x is None else f"{x:+.2%}"


def _number(x):
    return "—" if x is None else f"{x:+.3f}"


def _display(report, key):
    rows = report["periods"]
    n, count, wins = len(rows), report["ic_count"], report["wins"]
    excluded = report["excluded_signal"]
    st.caption(tr(f"完成 {n} 期，{count} 期可計算相關性。省略最後的 {excluded} 訊號，回測內沒有下一次調倉開市價。",
                  f"{n} complete periods, {count} valid correlations. The last signal ({excluded}) has no next rebalance open in this backtest."))
    with st.container(horizontal=True):
        st.metric(tr("平均排名相關性（IC）", "Average rank IC"), _number(report["ic_mean"]))
        st.metric(tr("排名相關性為正", "Periods with positive IC"),
                  f"{report['ic_positive']}/{count} · {report['ic_positive']/count:.0%}" if count else "—")
        if wins is not None:
            st.metric(tr("入選跑贏其餘", "Selected beat the rest"), f"{wins}/{n} · {wins/n:.0%}")
            st.metric(tr("每期平均領先（百分點）", "Mean spread per period (pp)"), f"{report['mean_spread']*100:+.2f}")
    weakest = report["rule"]["rank_direction"] == "weakest"
    st.caption(tr("原始數值越低，排名越前。" if weakest else "原始數值越高，排名越前。",
                  "Lower raw values rank first." if weakest else "Higher raw values rank first.") +
               tr(" IC 介乎 −1 和 +1。正值表示高分 ETF 下期表現通常較強。全部分數或回報相同時，該期 IC 留空。",
                  " IC ranges from −1 to +1. Positive means higher scores tended to precede better returns. Constant scores or returns leave IC undefined."))
    if wins is None:
        st.caption(tr("已選取全部 11 隻 ETF，沒有其餘組合可比較。", "All 11 ETFs were selected. There is no remaining group to compare."))
    st.caption(tr("每期兩組各自等權，按開市價計算，含持有期間應收股息，未扣交易成本。策略扣成本表現見上方 Qlib 回測。短期結果不能證明將來有效。",
                  "Each group starts at equal weights. Open-to-open returns include accrued dividends before costs. See Qlib above for net results. A short sample cannot establish future performance."))
    table = [{
        tr("訊號收市日", "Signal close"): r["signal"],
        tr("入場開市日", "Entry open"): r["start"],
        tr("下次調倉", "Next rebalance"): r["end"],
        tr("入選 ETF", "Selected ETFs"): ", ".join(r["selected"]),
        "IC": _number(r["ic"]),
        tr("入選", "Selected"): _pct(r["selected_return"]),
        tr("其餘", "Rest"): _pct(r["other_return"]),
        tr("差距（百分點）", "Spread (pp)"): "—" if r["spread"] is None else f"{r['spread']*100:+.2f}",
    } for r in rows]
    st.dataframe(table, hide_index=True, alt=tr("各期排名、相關性及含息回報", "Rankings, IC and dividend-inclusive returns by period"))
    st.caption(tr(f"Vibe-Trading {report['version']} 計算排名相關性。Winter 計算分組表現。下載可核對每隻 ETF 的分數、開市價、股息和行情指紋。",
                  f"Vibe-Trading {report['version']} computes IC. Winter computes group returns. Download to inspect each ETF's score, opening prices, dividends and archive hashes."))
    st.download_button(tr("下載逐期明細", "Download period details"), json.dumps(report, allow_nan=False, ensure_ascii=False),
                       file_name="winter-vibe-ranking.json", mime="application/json", key=key + "-download",
                       icon=":material/download:", on_click="ignore")


def show_ranking(result, *, key, row=None):
    with st.container(border=True):
        st.markdown(tr("**Vibe-Trading · 排名靠前的板塊，下期表現較好嗎？**",
                       "**Vibe-Trading · Did higher-ranked sectors perform better next period?**"))
        if st.button(tr("檢驗選股規則", "Test ranking rule"), key=key, icon=":material/query_stats:"):
            st.session_state.pop("vibe_ranking_report", None)
            try:
                with st.spinner(tr("正在核對封存行情和排名…", "Checking archived prices and rankings…")):
                    report = vibe_ranking.analyze(result, row)
                    st.session_state["vibe_ranking_report"] = (key, report)
            except (RuntimeError, ValueError, OSError, KeyError) as exc:
                st.error(str(exc))
        cached = st.session_state.get("vibe_ranking_report")
        if cached and cached[0] == key:
            _display(cached[1], key)
