"""Read-only historical risk of the target portfolio at a Qlib ranking date."""
import streamlit as st

from .chat_ui import tr


def _summary(report):
    symbols = report["selected"]
    target = 100 / len(symbols)
    window, count = report["window"], report["all_down_days"]
    period = f"{report['start']} – {report['signal_date']}"
    st.caption(tr(f"回報期間 {period} · 調倉日 {report['trade_date']} · 每隻目標比重 {target:.2f}%",
                  f"Return dates {period} · Rebalance {report['trade_date']} · Target per ETF {target:.2f}%"))
    with st.container(horizontal=True):
        st.metric(tr("入選組合年化波動率", "Selected · annualized volatility"), f"{report['vol_pct']:.2f}%", border=True)
        st.metric(tr("11 隻等權年化波動率", "All 11 · annualized volatility"),
                  f"{report['universe_vol_pct']:.2f}%", border=True)

    if len(symbols) > 1:
        st.markdown(tr(f"這 {window} 個交易日中，入選 ETF 有 **{count} 日全部下跌**。",
                       f"The selected ETFs **all fell on {count} of {window} trading days**."))
        mean = report["mean_corr"]
        if mean is not None:
            st.caption(tr(f"平均兩兩相關係數為 {mean:.2f}。越接近 +1，日回報越傾向同向變動。",
                          f"Mean pairwise correlation is {mean:.2f}. Closer to +1 means daily returns tend to move together."))
        if any(c is None for values in report["correlations"] for c in values):
            st.caption(tr("日回報沒有波動的 ETF 無法計算相關係數。平均值只包括可計算的配對。",
                          "ETFs with constant returns have undefined correlations. The average includes only defined pairs."))
    else:
        st.caption(tr(f"這隻 ETF 在 {window} 日中有 {count} 日下跌。只有一隻 ETF，沒有兩兩相關係數。",
                      f"This ETF fell on {count} of {window} days. Pairwise correlation requires at least two ETFs."))

    assets = report["assets"]
    contributions = [a for a in assets if a["risk_share_pct"] is not None]
    if len(symbols) > 1 and contributions:
        lead = max(contributions, key=lambda a: a["risk_share_pct"])
        share = lead["risk_share_pct"]
        leaders = ", ".join(a["symbol"] for a in contributions if round(a["risk_share_pct"], 2) == round(share, 2))
        st.markdown(tr(f"每隻 ETF 的目標比重都是 {target:.2f}%。**{leaders}** 的風險貢獻佔比最高，達 **{share:.2f}%**。",
                       f"**{leaders}** had the largest risk share at **{share:.2f}%** per ETF, with a {target:.2f}% target weight."))

    def percent(value):
        return "—" if value is None else f"{value:.2f}%"

    st.table([{"ETF": a["symbol"], tr("年化波動率", "Annualized volatility"): percent(a["vol_pct"]),
               tr("風險貢獻佔比", "Risk share"): percent(a["risk_share_pct"])} for a in assets],
             hide_index=True, border="horizontal",
             alt=tr("入選 ETF 的波動率及風險貢獻", "Volatility and risk contribution by selected ETF"))
    st.caption(tr("風險貢獻佔比衡量每隻 ETF 對組合回報方差的貢獻。負值表示它抵銷了部分波動。破折號表示無法計算。",
                  "Risk share measures each ETF’s contribution to portfolio return variance. Negative values offset some volatility. A dash means undefined."))
    if len(symbols) > 1:
        with st.expander(tr("查看每對 ETF 的相關係數", "Inspect pairwise ETF correlations")):
            st.dataframe([{"ETF": symbol, **{s: "—" if c is None else f"{c:.3f}"
                                            for s, c in zip(symbols, values)}}
                          for symbol, values in zip(symbols, report["correlations"])],
                         hide_index=True, alt=tr("日回報相關係數矩陣", "Daily return correlation matrix"))
    st.caption(tr("採用截至訊號日收市的含息日回報。假設每天維持目標等權，年化波動率按樣本標準差及每年 252 個交易日計算。"
                  "估算未反映實際持倉變化、佣金或滑價，亦不能預測未來風險。",
                  "Uses daily returns including dividends through signal close. Weights stay equal each day. "
                  "Volatility uses the sample standard deviation and 252 trading days per year. "
                  "These estimates exclude actual holdings changes, commissions and slippage and cannot predict future risk.")
               + f" · gs-quant {report['version']}")


def _addition(prepared, report, key):
    from . import gs_quant_risk

    remaining = sorted(set(prepared["symbols"]) - set(report["selected"]))
    if not remaining:
        return
    signal = report["signal_date"]
    extra = st.selectbox(tr("加入另一隻 ETF 會怎樣？", "What if you added another ETF?"),
                         remaining, index=None, key=f"{key}-extra-{signal}",
                         placeholder=tr("選擇一隻未入選的 ETF（可選）", "Choose an unselected ETF (optional)"))
    if extra is None:
        return
    with st.spinner(tr("正在比較兩個組合…", "Comparing the two portfolios…")):
        scenario = gs_quant_risk.analyze(prepared, signal, report["window"], add_symbol=extra)
    new_target = 100 / len(scenario["selected"])
    st.caption(tr(f"假設加入 {extra}，同一期間每隻 ETF 的比重改為 {new_target:.2f}%。這個比較不會更改策略或下單。",
                  f"Hypothetical only. Add {extra} and weight each ETF at {new_target:.2f}% over the same period. "
                  "No strategy is changed and no order is placed."))
    rows = []
    for label, basket in [(tr("原組合", "Original"), report), (tr(f"加入 {extra}", f"With {extra}"), scenario)]:
        mean = basket["mean_corr"]
        rows.append({tr("組合", "Portfolio"): label,
                     tr("年化波動率", "Annualized volatility"): f"{basket['vol_pct']:.2f}%",
                     tr("平均相關係數", "Mean correlation"): "—" if mean is None else f"{mean:.3f}"})
    st.table(rows, hide_index=True, border="horizontal",
             alt=tr(f"加入 {extra} 前後的風險比較", f"Risk comparison before and after adding {extra}"))
    delta = scenario["vol_pct"] - report["vol_pct"]
    share = next(a["risk_share_pct"] for a in scenario["assets"] if a["symbol"] == extra)
    change = tr(f"年化波動率變動 **{delta:+.2f} 個百分點**。", f"Annualized volatility changes by **{delta:+.2f} percentage points**.")
    if share is not None:
        change += tr(f"{extra} 的風險貢獻佔比為 **{share:.2f}%**。", f" {extra} contributes **{share:.2f}%** of the new portfolio’s variance.")
    else:
        change += tr(f"{extra} 的風險貢獻佔比無法計算。", f" {extra}’s risk share is undefined.")
    st.markdown(change)


@st.fragment
def show_risk(result, *, key, row=None):
    """Load the archive and calculate only after the reader opts in."""
    if not st.toggle(tr("查看入選 ETF 的風險（gs-quant）", "Review selected ETF risk (gs-quant)"), key=key + "-show"):
        return
    from . import gs_quant_risk

    with st.container(border=True):
        st.markdown(tr("**如果按這次排名等權持有，風險會集中在哪隻 ETF？**",
                       "**With equal weights at this ranking, which ETF contributes most to risk?**"))
        try:
            prepared = gs_quant_risk.prepare(result, row)
            decisions = {d["signal_date"]: d for d in prepared["decisions"]}
            if not decisions:
                st.warning(tr("這段回測沒有可分析的調倉訊號。", "This backtest has no eligible rebalance signals."))
                return
            with st.container(horizontal=True, vertical_alignment="bottom"):
                signal = st.selectbox(tr("風險分析訊號日", "Risk analysis signal date"),
                                      sorted(decisions, reverse=True), key=key + "-date")
                window = st.segmented_control(tr("回看交易日數", "Lookback in trading days"), [20, 60],
                                              default=60, required=True, key=key + "-window")
            st.caption(tr("當日入選", "Selected at signal close") + " · " + ", ".join(decisions[signal]["selected"]))
            with st.spinner(tr("正在本機計算組合風險…", "Calculating portfolio risk locally…")):
                report = gs_quant_risk.analyze(prepared, signal, window)
        except (ValueError, RuntimeError) as exc:
            st.warning(str(exc))
            return
        _summary(report)
        try:
            _addition(prepared, report, key)
        except (ValueError, RuntimeError) as exc:
            st.warning(str(exc))
