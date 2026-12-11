"""Display saved, matched ETF studies. Rendering never runs a job or opens an account."""
import sqlite3
import zlib

import pandas as pd
import streamlit as st

from .chat_ui import tr


BOOKS = {
    "high52w": ("52 週高位", "52-week high"),
    "momentum20": ("20 日動能", "20-day momentum"),
    "equal_hold": ("11 隻 ETF 等權持有", "Buy and hold all 11 ETFs"),
}
CASES = {"base": ("一般成本", "Standard costs"), "double": ("雙倍成本", "Double costs")}


def _history():
    from .strategy_comparison import history
    return history()


@st.cache_data(max_entries=2, ttl=120, show_spinner=False)
def _load(key):
    # Immutable research IDs identify the underlying evidence.
    from .strategy_comparison import load
    return load(key)


def _case_label(case, record):
    commission, slip = record["commission_bps"], record["slippage_bps"]
    return tr(*CASES[case]) + tr(f"（佣金 {commission:g}、滑價 {slip:g} 基點）",
                                     f" ({commission:g} bps commission, {slip:g} bps slippage)")


def _summary(report, labels=BOOKS):
    cases = report["scenarios"]
    rows = []
    for key, label in labels.items():
        for case in CASES:
            m = cases[case]["books"][key]["metrics"]
            nav = cases[case]["books"][key]["nav"]
            trough = max(nav, key=lambda x: x["drawdown_pct"])["date"] if m["max_drawdown_pct"] > 0 else "—"
            rows.append({
                tr("策略", "Strategy"): tr(*label), tr("成本情境", "Cost scenario"): tr(*CASES[case]),
                tr("扣費回報", "Net return"): f"{m['return_pct']:+.2f}%",
                tr("最大回撤", "Max drawdown"): f"{m['max_drawdown_pct']:.2f}%",
                tr("回撤谷底日", "Drawdown trough"): trough,
                tr("交易成本（美元）", "Costs (USD)"): f"{m['total_cost']:,.2f}",
                tr("成交筆數", "Fills"): m["trade_count"],
                tr("配置次數¹", "Allocations¹"): m["rebalance_count"],
            })
    st.dataframe(rows, hide_index=True, alt=tr("各策略在一般及雙倍成本下的回報、回撤與交易活動",
                                                 "Returns, drawdowns, costs and trading activity under both cost assumptions"))
    st.caption(tr("¹ 配置次數包括期初建倉。等權持有只在第一天買入。成本是每次買賣的佣金與滑價合計。",
                  "¹ Allocations include the initial purchase. Buy and hold invests on the first day only. Costs include commission and slippage on buys and sells."))
    st.caption(" · ".join(_case_label(k, cases[k]) for k in CASES))
    # The original Winter risk screen used a 10% reference. Rechecking this
    # single number in a new period can never establish strategy approval.
    above = [f"{tr(*labels[key])} / {tr(*CASES[case])}"
             for key in labels for case in CASES if cases[case]["books"][key]["metrics"]["max_drawdown_pct"] > 10]
    if above:
        st.warning(tr("歷史最大回撤超過 10% 參考線的組合", "Portfolios above the 10% historical drawdown reference") +
                   " · " + tr("、", ", ").join(above))
    else:
        st.caption(tr("這段期間，各組結果的最大回撤均在 10% 參考線以內。",
                      "All maximum drawdowns are within the 10% reference in this period."))
    st.caption(tr("10% 是前次風控審查的回撤參考線。本頁只展示本期結果，沒有重新批准策略。",
                  "The previous risk review used a 10% drawdown reference. This page reports the study period without issuing a risk decision."))


def _curve(report, case, labels=BOOKS):
    books = report["scenarios"][case]["books"]
    capital = report["protocol"]["initial_cash"]
    series = pd.DataFrame({tr(*label): {r["date"]: 100 * (r["nav"] / capital - 1) for r in books[key]["nav"]}
                           for key, label in labels.items()})
    series.index = pd.to_datetime(series.index)
    st.line_chart(series, y_label=tr("累計扣費回報（%）", "Cumulative net return (%)"),
                  alt=tr("各策略在所選成本情境下的累計回報", "Cumulative net returns in the selected cost scenario"))


def _inspect(report, case, labels=BOOKS):
    books = report["scenarios"][case]["books"]
    rebalances = {key: {d["date"]: d for d in books[key]["rebalances"]} for key in labels}
    days = sorted(set().union(*(index.keys() for index in rebalances.values())), reverse=True)
    if not days:
        st.info(tr("所選期間沒有配置紀錄。", "There are no recorded allocations in this period."))
        return
    day = st.selectbox(tr("調倉開市日", "Rebalance opening date"), days, key="winter_compare_day_" + report["id"])
    selections, fills = [], []
    for key, label in labels.items():
        decision = rebalances[key].get(day)
        if decision:
            selections.append({tr("策略", "Strategy"): tr(*label),
                               tr("訊號收市日", "Signal close"): decision["signal_date"] if key != "equal_hold" else "—",
                               tr("當日配置", "Allocation at the open"): ", ".join(decision["selected"])})
        elif key == "equal_hold":
            selections.append({tr("策略", "Strategy"): tr(*label), tr("訊號收市日", "Signal close"): "—",
                               tr("當日配置", "Allocation at the open"): tr("繼續持有期初組合", "Hold initial basket")})
        for f in books[key]["fills"]:
            if f["date"] != day:
                continue
            fills.append({tr("策略", "Strategy"): tr(*label), "ETF": f["symbol"],
                          tr("買賣", "Side"): tr("買入", "Buy") if f["side"] == "buy" else tr("賣出", "Sell"),
                          tr("股數", "Shares"): round(f["shares"], 6), tr("成交價（美元）", "Price (USD)"): round(f["price"], 4),
                          tr("佣金（美元）", "Commission (USD)"): round(f["commission"], 4),
                          tr("滑價（美元）", "Slippage (USD)"): round(f["slippage"], 4)})
    st.dataframe(selections, hide_index=True, alt=tr("各策略的訊號日及持有的 ETF", "Signal dates and ETF baskets for the selected opening date"))
    if fills:
        st.dataframe(fills, hide_index=True, alt=tr("所選日期的歷史回測成交", "Historical backtest fills on the selected opening date"))
        st.caption(tr("股數與價格使用統一的拆股調整單位。拆股前的股數以拆股後等值股數顯示。",
                      "Shares and prices use consistent split-adjusted units. Share quantities before a split are shown in equivalent post-split shares."))
    else:
        st.caption(tr("當天沒有需要成交的股數變動。", "No position changes required fills on this date."))
    return day


def _show(report):
    start, end, n = report["start"], report["end"], report["sessions"]
    initial = report["protocol"]["initial_cash"]
    st.caption(tr(f"{start} 至 {end} · {n} 個交易日 · 各組起始資金 {initial:,.0f} 美元",
                  f"{start} to {end} · {n} trading sessions · Starting capital USD {initial:,.0f} per portfolio"))
    count = report["scenarios"]["base"]["books"]["high52w"]["metrics"]["rebalance_count"]
    if count <= 4:
        st.warning(tr(f"兩個每週策略各只有 {count} 次配置，短期排名容易受起訖日期影響。",
                      f"Each weekly strategy has only {count} allocations. A short window can be sensitive to its start and end dates."))
    _summary(report)
    st.subheader(tr("走勢與調倉", "Performance and rebalances"), anchor=False)
    case = st.segmented_control(tr("查看成本情境", "Inspect cost scenario"), list(CASES), default="base",
                                format_func=lambda k: tr(*CASES[k]), required=True, key="winter_compare_case")
    _curve(report, case)
    _inspect(report, case)
    with st.expander(tr("固定規則與資料來源", "Fixed rules and data sources")):
        st.write(tr("兩個每週策略都在一週最後交易日收市後，從相同的 11 隻美國板塊 ETF 選出三隻並等權配置，按下一交易日開市價及所選成本換倉。",
                    "Both weekly strategies rank the same 11 US sector ETFs at the final close of each week, select three at equal weights, and trade at the next session’s opening prices with the selected costs."))
        st.write(tr("52 週高位按收市價相對過去 252 個交易日最高收市價排名，20 日動能按過去 20 個交易日收市價升幅排名。基準在期初等權買入全部 11 隻 ETF，持有至期末。",
                    "The 52-week high rule ranks the close relative to its highest close in 252 sessions. Momentum uses the 20-session price change. The benchmark buys all 11 ETFs at equal weights at the start and holds them through the end."))
        source = report["source"]
        st.caption(tr("Vibe 的 52 週高位公式在分母加入 10⁻¹²。兩隻同日創新高的 ETF 也可能有極小分數差異，只有分數完全相同才按 ETF 代碼排序。",
                      "Vibe adds 10⁻¹² to the 52-week high denominator. Two ETFs at new highs can have slightly different scores. Only exact ties are ordered by ticker."))
        st.write(tr("各研究期間獨立以相同本金開始。股息按除淨日獨立計入，不再投資。期末保留持倉並按收市價計值，沒有強制平倉。各分段回報不宜相加。",
                    "Each study starts with the same capital. Dividends accrue separately on the ex-date and remain uninvested. Positions stay open and are marked at the final close. Subperiod returns should not be added."))
        st.text(tr("行情來源", "Price source") + " · " + str(source["label"]))
        st.text(tr("行情涵蓋日期", "Source coverage") + f" · {source['start']} – {source['end']}")
        st.text(tr("預定研究期間", "Requested study window") + f" · {report['requested_start']} – {report['requested_end']}")
        st.text(tr("252 日預熱期間", "252-session warm-up") + f" · {report['warmup_start']} – {report['first_signal']}")
        st.text(tr("規則版本", "Rule version") + " · " + str(report["protocol"]["policy_version"]))
        st.text(tr("行情清單 SHA-256", "Price manifest SHA-256") + " · " + str(source["sha256"]))
        st.text(tr("研究紀錄", "Study ID") + " · " + report["id"])
        st.caption(tr("行情預熱日不計入回報。所有數字是歷史回測，未計入投資者稅務，也不能預測未來結果。",
                      "Warm-up sessions do not contribute to performance. The historical backtests exclude investor taxes and cannot predict future results."))


def show_comparison():
    st.subheader(tr("三個策略的同期回測", "Three strategies over the same period"), anchor=False)
    st.caption(tr("唯讀歷史研究。選擇期間或查看成交紀錄，不會啟動模擬交易或更改策略。",
                  "Read-only historical research. Viewing results or fills does not start paper trading or change a strategy."))
    try:
        records = sorted(_history(), key=lambda r: (r["sessions"], r["end"]), reverse=True)
        if not records:
            st.info(tr("尚未保存這三個策略的同期比較。研究結果保存後會在此顯示。",
                       "No matched studies have been saved yet. Completed studies will appear here."))
            return
        labels = {r["id"]: f"{r['start']} – {r['end']} · " +
                  tr(f"{r['sessions']} 個交易日", f"{r['sessions']} sessions") + f" · {r['label']}" for r in records}
        if len(set(labels.values())) != len(labels):
            labels = {k: f"{v} · {k[-8:]}" for k, v in labels.items()}
        key = st.selectbox(tr("比較期間", "Study window"), list(labels), format_func=labels.get, key="winter_compare_study")
        report = _load(key)
        from .long_research_ui import stage_risk
        st.button(tr("送風控重新審查", "Send for long-term risk review"), key="long_risk_handoff",
                  on_click=stage_risk, args=(key,), icon=":material/policy:",
                  help=tr("帶同本研究前往風控部，再選策略並按鈕保存新複核。", "Open Risk control with this study. Choose a strategy there before saving a review."))
        _show(report)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, zlib.error) as exc:
        st.error(tr("這份研究紀錄未能讀取，請先核對封存檔。", "This study could not be displayed. Check the saved archive."))
        st.caption(str(exc))
