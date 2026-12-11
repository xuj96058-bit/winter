"""Interactive retrospective replay across the verified Nasdaq-100 proxy calendar."""
import math
from subprocess import TimeoutExpired

import streamlit as st

from . import qqq_lab
from .chat_ui import tr


def replay(days, threshold):
    """Reprice observed equal-weight round trips, retaining known cash and unknown days."""
    if type(threshold) not in (float, int) or threshold not in qqq_lab.THRESHOLDS:
        raise ValueError("Unknown research threshold")
    filtered, common, always = [], [], []
    cash_dates, missing, always_missing = [], [], []
    previous = ""
    for row in days:
        day, signal = row["date"], row["signal_date"]
        if not previous <= qqq_lab._day(signal) < qqq_lab._day(day):
            raise ValueError("Unexpected signal order")
        previous = day
        symbols, scores = row["symbols"], row["scores"]
        if (len(set(symbols)) != 3 or len(symbols) != len(scores) or len(scores) != 3
                or scores != sorted(scores, reverse=True)
                or not all(qqq_lab._number(v) and 0 <= v <= 1 for v in scores)):
            raise ValueError("Invalid previous-session ranking")
        score = math.fsum(scores) / 3
        qqq_lab._equal(score, row["score"])
        trade = score >= threshold
        if not trade:
            cash_dates.append(day)
        if row["status"] == "missing_fill":
            if not row["missing"] or row["base"] is not None or row["double"] is not None:
                raise ValueError("Missing fill evidence conflicts with the ledger")
            always_missing.append(day)
            if trade:
                missing.append(day)
            else:
                filtered.append(dict(trade=False, base=0., double=0.))
            continue
        if row["status"] != "verified" or row["missing"] or [f["symbol"] for f in row["fills"]] != symbols:
            raise ValueError("Unrecognized trade evidence")
        gross_factors = []
        for fill in row["fills"]:
            buy, sell = fill["entry"][0], fill["exit"][0]
            if not all(qqq_lab._number(price) and price > 0 for price in (buy, sell)):
                raise ValueError("Missing or invalid observed execution price")
            gross_factors.append(sell / buy)
        gross = math.fsum(gross_factors) / len(symbols)
        returns = {}
        for name, fee in (("base", .0005), ("double", .001)):
            returns[name] = gross * ((1-fee)/(1+fee))**2 - 1
            qqq_lab._equal(returns[name], row[name])
        filtered.append(dict(trade=trade, **returns))
        common.append(filtered[-1])
        always.append(dict(trade=True, **returns))
    if not common:
        raise ValueError("No sessions with verified fills for comparison")
    return dict(threshold=threshold, scheduled=len(days), cash_dates=cash_dates, missing=missing,
                always_missing=always_missing, filtered=qqq_lab._summary(filtered),
                common_filtered=qqq_lab._summary(common), common_always=qqq_lab._summary(always))


def reproduce_earlier(data):
    report = data["earlier"]
    if report["sha256"] != qqq_lab._hash({k:v for k,v in report.items() if k != "sha256"}):
        raise ValueError("Archived Research Lab study seal mismatch")
    rows = [r for r in data["earlier_days"] if r["status"] == "verified"]
    fresh = qqq_lab.run_earlier(rows, data["reference_draft_id"],
                                train_sessions=data["early_coverage"]["train_verified"])
    if fresh["sha256"] != report["sha256"]:
        raise ValueError("Native Research Lab replay differs from the archived study")
    return fresh["sha256"]


def _draw(result):
    info = result["filtered"]
    st.write(tr("已重播的門檻", "Replayed threshold")+f" · {result['threshold']:.2f}")
    st.caption(tr("排程交易日", "Scheduled sessions")+f" {result['scheduled']}　"+
               tr("有成交紀錄的入場日", "Verified trading days")+f" {info['traded']}　"+
               tr("依規則持有現金", "Cash days")+f" {len(result['cash_dates'])}　"+
               tr("已觸發但缺成交", "Triggered days with missing fills")+f" {len(result['missing'])}")
    summaries = (("filtered", ("門檻策略・可核對日", "Threshold · resolved days")),
                 ("common_filtered", ("門檻策略・共同日", "Threshold · common days")),
                 ("common_always", ("每日入場・共同日", "Always trade · common days")))
    rows = []
    for key, name in summaries:
        stats = result[key]
        rows.append({tr("比較", "Comparison"):tr(*name),tr("日數", "Days"):stats["sessions"],
                     tr("一般成本回報", "Standard net return"):f"{stats['base']['return_pct']:+.2f}%",
                     tr("雙倍成本回報", "Double-cost net return"):f"{stats['double']['return_pct']:+.2f}%",
                     tr("一般成本收市最大回撤", "Standard closing drawdown"):f"{stats['base']['eod_max_drawdown_pct']:.2f}%",
                     tr("雙倍成本收市最大回撤", "Double-cost closing drawdown"):f"{stats['double']['eod_max_drawdown_pct']:.2f}%"})
    st.dataframe(rows, hide_index=True, alt=tr("門檻重播的扣費回報與收市回撤","Historical threshold replay net returns and closing drawdown"))
    st.caption(tr("回報按表中日數複利計算，回撤取這些日期的收市淨值。共同日要求每日入場策略也有完整成交。現金日回報按零計。",
                  "Returns compound across the listed days. Drawdown uses their closing NAV. Common days require verified fills for the always-trade control. Cash earns zero."))
    if result["missing"]:
        st.warning(tr("門檻策略有訊號但缺成交價的日期", "Triggered dates with missing execution prices")+" · "+", ".join(result["missing"]))
    if result["always_missing"]:
        st.caption(tr("每日入場策略缺成交價的日期", "Always-trade dates missing execution prices")+" · "+", ".join(result["always_missing"]))


def show(data):
    """Display below the confirmed proxy report returned by qqq_proxy.load_for."""
    key = "qqq_threshold_replay_"+data["proxy_risk"]["evidence_sha256"]
    st.subheader(tr("重播弱訊號留現金規則","Replay the cash-on-weak-signals rule"), anchor=False)
    st.caption(tr("使用上述半年已觀察的行情。以前一交易日排名前三隻股票的平均分判斷，達到門檻才入場。",
                  "Revisit the six historical months above. Trade when the previous session’s average score for the top three meets the threshold."))
    choice = st.segmented_control(tr("平均分門檻","Mean score threshold"), list(qqq_lab.THRESHOLDS),
                                  default=0., format_func=lambda v:f"{v:.2f}", key=key+"_choice")
    if st.button(tr("重播所選門檻","Replay selected threshold"), key=key+"_run", disabled=choice is None):
        st.session_state.pop(key, None)
        try:
            st.session_state[key] = replay(data["days"], choice)
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            st.error(tr("無法核實重播資料","Replay evidence could not be verified")+" · "+str(exc))
    if key in st.session_state and st.session_state[key]["threshold"] == choice:
        _draw(st.session_state[key])
    if data.get("earlier") and st.button(tr("重跑 Vibe 早段驗證並核對指紋","Rerun Vibe earlier validation and verify seal"), key=key+"_native"):
        try:
            with st.spinner(tr("正在重跑已封存的研究","Replaying the archived study")):
                digest = reproduce_earlier(data)
            st.success(tr("重跑結果與封存指紋一致","The replay matched the archived seal"))
            st.text("SHA-256 · "+digest)
        except (ValueError, RuntimeError, OSError, KeyError, TypeError, IndexError, TimeoutExpired) as exc:
            st.error(tr("無法重現已封存的驗證","Archived validation could not be reproduced")+" · "+str(exc))

