"""Interactive research sizing for an explicit, hypothetical long-only account."""

from early_winter.workbench.i18n import tr
from .knowledge_market_labels import display_label
from datetime import datetime, timezone
import json
import re

import streamlit as st

from ..position_decision import plan_positions


_ACTIONS = {"enter": "建倉", "enter_probe": "試倉", "add": "加倉", "trim": "減半",
            "hold": "持有", "wait": "等待", "avoid": "暫停新增", "exit": "退出"}
_TICKER = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,19}")


def _other_positions(text, ticker):
    positions = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = line.upper().split()
        if len(fields) != 2 or not _TICKER.fullmatch(fields[0]) or fields[0] == ticker or fields[0] in positions:
            raise ValueError("其他持倉每行填一個不同的證券代碼及百分比，例如 SPY 20。")
        positions[fields[0]] = float(fields[1].removesuffix("%")) / 100
    return positions


def _news_signal(review, ticker):
    if (review.get("status") != "reviewed" or review.get("disposition") not in {"adopted", "qualified"}
            or review.get("ticker") != ticker or not review.get("evidence_ids")
            or not review.get("as_of") or review.get("signal") not in {"bullish", "bearish", "neutral"}):
        raise ValueError("人物研究缺少同一標的的已覆核訊號、資料時間或原始證據。")
    strength = review["confidence"]
    if type(strength) not in (float, int) or not 0 <= strength <= 100:
        raise ValueError("人物研究的信心數值無效。")
    return {"model_name": review["analyst"], "ticker": ticker, "date": review["as_of"],
            "value": {"bullish": 1, "bearish": -1, "neutral": 0}[review["signal"]] * strength / 100,
            "reasoning": review["reasoning"], "horizon_days": review["horizon_days"],
            "metadata": {"evidence_ids": review["evidence_ids"], "upstream_version": review["upstream_version"],
                         "disposition": review["disposition"], "application_reason": review.get("application_reason", "")}}


def render_position_sizing(*, key, recommendation=None, persona_review=None):
    """Use the same sizing policy from an admitted recommendation or a reviewed news signal."""
    rec = recommendation or {}
    symbol = str((persona_review or {}).get("ticker") or rec.get("proxy") or rec.get("instrument") or "").upper()
    fixed_symbol = bool(_TICKER.fullmatch(symbol))
    if (persona_review or recommendation) and not fixed_symbol:
        return
    with st.expander(tr("研究倉位試算", "Research position sizing")):
        if persona_review:
            st.caption(tr(f"使用這份人物分析對 {symbol} 的觀點，研究期限 {persona_review['horizon_days']} 個交易日。", f"Uses this analyst's view of {symbol} over {persona_review['horizon_days']} trading days."))
        st.caption(tr("以你填寫的假設持倉試算。試倉用一半配置額度，減半保留一半現倉。", "Enter hypothetical holdings. A probe uses half the allocation budget. Trimming halves the current position."))
        with st.form("position_" + key):
            ticker = st.text_input(tr("證券代碼", "Ticker"), value=symbol if fixed_symbol else "", disabled=fixed_symbol,
                                   key="pos_symbol_" + key).strip().upper()
            action = st.selectbox(tr("研究動作", "Research action"), list(_ACTIONS), format_func=lambda value: display_label(_ACTIONS[value]),
                                  index=list(_ACTIONS).index(rec.get("action", "wait")), disabled=bool(rec.get("action")),
                                  key="pos_action_" + key)
            first, second = st.columns(2)
            current = first.number_input(tr("現持比例（%）", "Current weight (%)"), 0.0, 100.0, 0.0, key="pos_current_" + key)
            budget = second.number_input(tr("本輪配置額度（%）", "Allocation budget (%)"), 0.01, 100.0, 6.0, key="pos_budget_" + key)
            cap = first.number_input(tr("單一標的上限（%）", "Single-position cap (%)"), 0.01, 100.0, 10.0, key="pos_cap_" + key)
            gross = second.number_input(tr("組合持倉上限（%）", "Gross portfolio cap (%)"), 0.01, 100.0, 100.0, key="pos_gross_" + key)
            others = st.text_area(tr("其他持倉（每行填代碼及佔組合百分比）", "Other holdings (one ticker and portfolio percentage per line)"), placeholder="SPY 20",
                                  key="pos_others_" + key)
            use_analyst, horizon = False, None
            if persona_review:
                horizon = st.number_input(tr("本策略的持有期限（交易日）", "Holding period (trading days)"), min_value=1, value=None,
                                          key="pos_horizon_" + key)
                use_analyst = st.checkbox(tr("期限相同時，將人物訊號用於倉位配置", "Use the analyst signal for sizing when the horizons match"), key="pos_use_analyst_" + key)
            submitted = st.form_submit_button(tr("計算目標倉位", "Calculate target position"))
        if submitted:
            st.session_state.pop("pos_result_" + key, None)
            try:
                if not _TICKER.fullmatch(ticker):
                    raise ValueError("請輸入資料中已核實的證券代碼。")
                held = _other_positions(others, ticker)
                held[ticker] = current / 100
                as_of = (persona_review or {}).get("as_of") or datetime.now(timezone.utc).isoformat()
                row = {"proxy": ticker, "action": action,
                       "action_reason": rec.get("action_reason") or rec.get("reason") or "使用者指定的試算動作",
                       "evidence_ids": rec.get("key_evidence", [])}
                if persona_review:
                    row.update(analyst_signals=[_news_signal(persona_review, ticker)], use_analyst_sizing=use_analyst,
                               evidence_ids=persona_review["evidence_ids"])
                result = plan_positions([row], held, as_of=as_of, allocation_budget=budget / 100,
                                        max_position=cap / 100, max_gross=gross / 100, horizon_days=horizon)
                st.session_state["pos_result_" + key] = result
            except (TypeError, ValueError, KeyError) as error:
                st.error(tr("無法試算。請核對持倉和限制。", "Could not calculate the position. Check the holdings and limits. ") + str(error))
        receipt = st.session_state.get("pos_result_" + key)
        if receipt:
            for item in receipt["positions"]:
                st.write(tr(f"{item['ticker']}　原持 {item['current_weight']:.2%} → 研究目標 {item['raw_weight']:.2%}"
                         f" → 風控後 {item['target_weight']:.2%}，變動 {item['delta_weight'] * 100:+.2f} 個百分點。", f"{item['ticker']}: current {item['current_weight']:.2%} → research target {item['raw_weight']:.2%} → after limits {item['target_weight']:.2%}, a change of {item['delta_weight'] * 100:+.2f} percentage points."))
                if item["reason"] == "no_eligible_positive_signal":
                    st.caption(tr("有效訊號未支持增加持倉。", "Eligible signals do not support increasing this position."))
                for review in item["research_signals"]:
                    status = {"sizing": tr("人物訊號已用於同期限的配置", "Analyst signal applied for a matching horizon"), "research_only_action": tr("這個動作按已定研究指示處理", "Used the specified research action"),
                              "research_only_by_choice": tr("本次按策略本身配置", "Used the strategy allocation"), "research_only_horizon_mismatch": tr("策略與人物的期限未匹配", "The strategy and analyst horizons differ")}
                    st.caption(tr(f"{status[review['usage']]}。人物研究依據 ", f"{status[review['usage']]}. Analyst evidence: ") + "、".join(review["metadata"]["evidence_ids"]))
                for clamp in item["limits"]:
                    name = {"max_position_pct": tr("單一標的上限", "Single-position cap"), "max_gross_exposure": tr("組合持倉上限", "Gross portfolio cap")}[clamp["limit"]]
                    st.caption(tr(f"{name}觸發　{clamp['before']:.2%} → {clamp['after']:.2%}", f"{name} applied: {clamp['before']:.2%} → {clamp['after']:.2%}"))
            st.download_button(tr("下載決策紀錄", "Download decision record"), data=json.dumps(receipt, ensure_ascii=False, indent=2),
                               file_name="winter-position.json", mime="application/json", key="pos_download_" + key)
