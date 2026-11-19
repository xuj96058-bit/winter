"""Strategy gallery, executable-framework images, factors and experiment evidence."""
from __future__ import annotations

import json
import math

import pandas as pd
import streamlit as st

from . import data
from . import strategies_data as model


STATUS = {"completed": "已完成研究", "complete": "已完成研究", "running": "研究中",
          "failed": "研究未完成", "error": "研究未完成", "stale": "來源已變更",
          "deleted": "來源已刪除", "source_changed": "來源已變更", "source_deleted": "來源已刪除"}


def _number(value, pct=False):
    if type(value) not in (int, float) or not math.isfinite(value):
        return "—"
    return f"{value:.2%}" if pct else f"{value:,.2f}"


def _select(ident):
    st.session_state["ew_strategy_id"] = ident


def _metrics(values):
    with st.container(horizontal=True):
        st.metric("累計收益", _number(values.get("total_return"), True), border=True)
        st.metric("最大回撤", _number(values.get("max_drawdown"), True), border=True)
        st.metric("Sharpe", _number(values.get("sharpe")), border=True)
        trades = values.get("closed_trades", values.get("trade_count", values.get("trades")))
        if trades is not None:
            st.metric("完成交易數", _number(trades), border=True)


def _framework(name, stages, key):
    st.subheader("策略框架", anchor=False)
    svg = model.framework_svg(name, stages)
    st.image(svg, width="stretch", alt=f"{name}的資料、訊號、倉位及回測流程圖")
    st.caption("框架圖依目前策略規格繪製，可與下方參數、因子及實驗結果逐項核對。")
    st.download_button("下載策略框架圖", svg, file_name=f"{key}-framework.svg", mime="image/svg+xml",
                       key=f"framework-download-{key}", icon=":material/download:")


def _factor_cards(factors):
    st.subheader("因子與規則如何使用", anchor=False)
    for factor in factors:
        with st.container(border=True):
            st.markdown(f"**{factor.get('name', factor.get('id', '因子'))}**")
            if role := factor.get("role"):
                st.caption(str(role))
            st.write(factor.get("definition", "尚無定義說明。"))
            if usage := factor.get("usage"):
                st.write("在策略中的用途：" + str(usage))
            if code := factor.get("key"):
                st.caption("對應欄位：" + code)
            if parameters := factor.get("parameters"):
                st.caption("本策略參數：" + json.dumps(parameters, ensure_ascii=False))


def _experiment_buttons(ident, go_to):
    with st.container(horizontal=True):
        st.button("開啟完整實驗圖表", icon=":material/monitoring:", on_click=go_to,
                  args=("總覽與圖表", ident), key=f"strategy-experiment-{ident}")
        st.button("與 Agent 討論這份實驗", icon=":material/chat_bubble:", on_click=go_to,
                  args=("Agent 對話", ident), key=f"strategy-chat-{ident}")


def _legacy(root, item, go_to):
    detail = model.legacy_detail(root, item["version"])
    st.subheader(item["name"], anchor=False)
    st.write(detail["summary"])
    st.caption("既有曝險控制策略 · 歷史研究 · " + detail["source"])
    _framework(item["name"], detail["stages"], item["id"])
    st.write(detail["detail"])
    _factor_cards(detail["factors"])
    if selections := detail["selections"]:
        st.subheader("每段真正使用的候選", anchor=False)
        rows = []
        for row in selections:
            parameters = row.get("parameters") or {}
            rows.append({"區間": f"{row.get('validation_start')} → {row.get('validation_end')}",
                         "候選": row.get("candidate_id"), "增倉至全額": parameters.get("enable_boost"),
                         "原策略回撤停倉": parameters.get("shadow_stop_drawdown"),
                         "確認交易日": parameters.get("confirmation_sessions"),
                         "全部參數": json.dumps(parameters, ensure_ascii=False)})
        selected_frame = pd.DataFrame(rows)
        if item["version"] != "v4":
            selected_frame = selected_frame.drop(columns=["增倉至全額", "原策略回撤停倉", "確認交易日"])
        st.dataframe(selected_frame, hide_index=True, alt="每個驗證區間實際使用的凍結候選及參數")
        if item["version"] == "v4":
            st.caption("沒有啟用增倉的區間，仍以市場和原策略回撤控制風險；不會使用增倉因子將乘數提高至 1。")
    experiment = detail["experiment"]
    st.subheader("關聯實驗與對照結果", anchor=False)
    focus = detail["focus"]
    st.caption(f"{experiment['label']} · {experiment.get('start') or '—'} → {experiment.get('end') or '—'} · 主方案：{focus.get('label', '—')}")
    _metrics(focus)
    rows = [{"方案": case["label"], "累計收益 %": (case["total_return"] * 100) if case.get("total_return") is not None else None,
             "最大回撤 %": (case["max_drawdown"] * 100) if case.get("max_drawdown") is not None else None,
             "Sharpe": case.get("sharpe")} for case in experiment["cases"]]
    st.dataframe(pd.DataFrame(rows), hide_index=True, alt="所選策略的關聯實驗與對照方案績效")
    if focus.get("curve_available"):
        curve = data.load_curve(root, detail["directory"], focus["id"])
        st.line_chart(curve.set_index("date")[["equity"]].rename(columns={"equity": "主方案淨值"}),
                      alt="所選主方案保存的完整扣成本淨值曲線")
        st.caption("此圖顯示保存的完整淨值曲線，可能包含暖機期；上方績效按實驗原有評估區間計算。")
    st.info(data.RETROSPECTIVE_LIMIT)
    _experiment_buttons(detail["directory"], go_to)


def _artifact_value(evaluation, field, filename):
    if value := evaluation.get(field):
        return str(value)
    if directory := evaluation.get("artifact_dir"):
        return str(directory).replace("\\", "/").rstrip("/") + "/primary/" + filename
    return None


def _run_metadata(run):
    api = run.get("api_summary") or {}
    if not api:
        return
    with st.container(border=True):
        st.markdown("**本批研究使用的模型與用量**")
        provider = {"openai": "OpenAI", "deepseek": "DeepSeek", "anthropic": "Anthropic"}.get(api.get("provider"), api.get("provider", "未記錄"))
        st.write(f"{provider} · {api.get('model', '未記錄')} · 已完成 {api.get('calls_completed', 0)}／最多 {api.get('max_calls', '—')} 次模型請求")
        usage = api.get("usage") or {}
        st.caption(f"輸入 {usage.get('prompt_tokens', 0):,} tokens · 輸出 {usage.get('completion_tokens', 0):,} tokens · 合計 {usage.get('total_tokens', 0):,} tokens")
        billed = api.get("observed_cost_usd")
        st.caption("實際帳單費用：" + (f"US${billed:,.4f}" if type(billed) in (int, float) else "尚未取得，以上 token 數不等於帳單金額。"))
        if type(api.get("reserved_usd")) in (int, float):
            st.caption(f"本機保守預留額 US${api['reserved_usd']:.4f}" +
                       (f"／預估預算上限 US${api['max_estimated_cost_usd']:.2f}" if type(api.get("max_estimated_cost_usd")) in (int, float) else "") + "；這是執行預算紀錄。")
        st.caption("模型名稱與用量取自這一批研究的保存紀錄。")


def _round_comparison(run, record):
    comparison = model.compare_research_round(run, record)
    consumed, predecessor, changes = comparison["consumed"], comparison["predecessor"], comparison["changes"]
    if not record.get("previous_feedback_ids"):
        return
    st.subheader("這一輪讀了哪些結果、改了什麼", anchor=False)
    if not consumed:
        st.info("保存了前一輪回饋識別碼，但目前沒有可顯示的對應策略內容。")
        return
    st.caption("以下是本輪提案實際引用的前輪回饋；回饋只包含開發期指標。")
    rows = []
    for prior in consumed:
        feedback = prior.get("feedback") or {}
        observed = feedback.get("development", {})
        rows.append({"策略": prior.get("name", prior["id"]), "回饋記憶": prior.get("feedback_note_id"),
                     "開發期進場": observed.get("entry_count"), "開發期完成交易": observed.get("closed_trades"),
                     "開發期收益 %": observed["total_return"] * 100 if type(observed.get("total_return")) in (int, float) else None,
                     "開發期回撤 %": observed["max_drawdown"] * 100 if type(observed.get("max_drawdown")) in (int, float) else None})
        st.button("查看前輪策略 · " + prior.get("name", prior["id"]),
                  key=f"strategy-prior-{run['run_id']}-{record['id']}-{prior['id']}", on_click=_select,
                  args=(f"book-{run['run_id']}-{prior['id']}",))
    st.dataframe(pd.DataFrame(rows), hide_index=True, alt="本輪實際引用的前輪策略回饋與開發期績效")
    if predecessor:
        st.write("同形態上一輪對照：" + predecessor.get("name", predecessor["id"]))
        if changes:
            st.dataframe(pd.DataFrame([{"修改項目": change["label"], "原規則": model.parameter_text(change["field"], change["before"]),
                "本輪規則": model.parameter_text(change["field"], change["after"]), "規格欄位": change["field"]} for change in changes]),
                hide_index=True, alt="相較實際引用的同形態前輪策略，量化規格改動的逐項比較")
            st.caption(f"由保存的策略規格比對出 {len(changes)} 項變更。研究動機見上方假設；參數比較不額外推斷模型的想法。")
        else:
            st.caption("保存的可執行規格與同形態上一輪相同。")
    else:
        st.caption("引用的前輪結果中沒有唯一同形態策略，因此不指定單一父策略或推導參數差異。")


def _feedback_summary(run, record):
    feedback = record.get("feedback")
    if not feedback:
        return
    st.subheader("研究回饋與下一輪", anchor=False)
    if isinstance(feedback, str):
        st.write(feedback)
        return
    metrics = feedback.get("development") or {}
    if metrics:
        entries, closed = metrics.get("entry_count"), metrics.get("closed_trades")
        st.write(f"寫回記憶的開發期觀察：{metrics.get('start', '—')} → {metrics.get('end', '—')}，"
                 f"進場 {entries if entries is not None else '—'} 次、完成 {closed if closed is not None else '—'} 筆交易，"
                 f"扣成本收益 {_number(metrics.get('total_return'), True)}，最大回撤 {_number(metrics.get('max_drawdown'), True)}。")
        if entries == 0:
            st.info("這組條件在開發期沒有觸發進場，無法用這次結果評估獲利能力；後續可研究哪些條件讓訊號變少。")
        elif type(closed) is int and closed < 10:
            st.info("開發期完成交易很少，這次回饋只能作為後續研究線索，尚不足以判斷形態是否有效。")
    if feedback.get("interpretation"):
        st.caption(feedback["interpretation"])
    consumers = [row for row in run.get("strategies", []) if record.get("feedback_note_id") in row.get("previous_feedback_ids", [])]
    if consumers:
        st.write("此回饋已用於：" + "、".join(row.get("name", row["id"]) for row in consumers))
    else:
        st.caption("此回饋已保存，目前沒有後續策略引用它。")
    comparison = model.compare_research_round(run, record)
    predecessor = comparison["predecessor"]
    if predecessor and metrics:
        before = (predecessor.get("feedback") or {}).get("development", {})
        if before:
            st.write(f"相較同形態前輪，開發期進場由 {before.get('entry_count', '—')} 次變成 {metrics.get('entry_count', '—')} 次，"
                     f"扣成本收益由 {_number(before.get('total_return'), True)} 變成 {_number(metrics.get('total_return'), True)}。")
    with st.expander("完整回饋紀錄"):
        st.json(feedback, expanded=True)


def _book_results(root, run, record):
    evaluation = record.get("evaluation") or {}
    if not evaluation or not evaluation.get("metrics"):
        st.info("此策略尚未有完成的回測結果；提案與研究狀態會保留在這裡。")
        return
    st.subheader("實驗結果", anchor=False)
    _metrics(evaluation["metrics"])
    rows = [{"實驗": "本策略／全部評估區間", **evaluation["metrics"]}]
    for name, baseline in (evaluation.get("baselines") or {}).items():
        metrics = baseline.get("metrics", baseline) if isinstance(baseline, dict) else {}
        label = {"buy_and_hold": "買入持有基準", "matched_fraction_buy_and_hold": "相同起始倉位買入持有", "cash": "持有現金基準"}.get(name, name)
        rows.append({"實驗": label + "／全部", **metrics})
        if isinstance(baseline, dict):
            for period, values in baseline.get("periods", {}).items():
                rows.append({"實驗": label + "／" + {"development": "前段歷史", "later_history": "後段歷史"}.get(period, period), **values})
    if baseline := evaluation.get("baseline_metrics"):
        rows.append({"實驗": "買入持有基準", **baseline})
    for name, metrics in (evaluation.get("periods", evaluation.get("split_metrics", {})) or {}).items():
        rows.append({"實驗": {"development": "前段歷史", "later_history": "後段歷史"}.get(name, name), **metrics})
    columns = ["實驗", "start", "end", "total_return", "max_drawdown", "sharpe", "closed_trades", "trade_count", "total_costs", "sessions"]
    frame = pd.DataFrame(rows)
    frame = frame[[column for column in columns if column in frame]]
    for column in ("total_return", "max_drawdown"):
        if column in frame:
            frame[column] = pd.to_numeric(frame[column], errors="coerce") * 100
    st.dataframe(frame.rename(columns={"total_return": "累計收益 %", "max_drawdown": "最大回撤 %",
                 "sharpe": "Sharpe", "closed_trades": "完成交易", "trade_count": "交易數",
                 "total_costs": "總成本", "sessions": "交易日", "start": "開始日期", "end": "結束日期"}), hide_index=True,
                 alt="獨立蠟燭圖策略、基準與不同時間區間的實際回測指標")
    if path := _artifact_value(evaluation, "curve_path", "curve.csv"):
        curve = model.load_numeric_table(root, run["run_id"], path, "curve")
        if not curve.empty:
            st.line_chart(curve.set_index("date")[["equity"]].rename(columns={"equity": "策略淨值"}),
                          alt="獨立蠟燭圖策略扣除成本後的每日淨值")
            if "drawdown" in curve:
                st.area_chart(curve.set_index("date")[["drawdown"]].mul(100).rename(columns={"drawdown": "回撤 %"}),
                              color="#b95e5e", alt="獨立蠟燭圖策略相對此前高點的回撤")
    if diagnostics := evaluation.get("diagnostics"):
        counts = [("出現形態", diagnostics.get("pattern_count")), ("通過情境與過濾", diagnostics.get("eligible_pattern_count")),
                  ("確認後訊號", diagnostics.get("entry_signal_count")), ("實際進場", diagnostics.get("executed_entry_count"))]
        if all(type(value) is int for _, value in counts):
            st.subheader("從形態到交易", anchor=False)
            st.bar_chart(pd.DataFrame(counts, columns=["階段", "次數"]).set_index("階段"), horizontal=True,
                         alt="形態出現、通過條件、形成訊號與實際進場的次數")
            st.caption("訊號可能在已持倉時出現，因此訊號數和實際進場數不同。")
        with st.expander("訊號與成交診斷"):
            st.json(diagnostics, expanded=True)
    if ablations := evaluation.get("ablations", (evaluation.get("diagnostics") or {}).get("ablations")):
        st.subheader("因子對照實驗", anchor=False)
        st.caption("僅比較已實際執行的對照；整體策略表現不能直接當成單一因子的貢獻。")
        if isinstance(ablations, list):
            names = {"without_trend": "移除前置趨勢", "without_confirmation": "移除收盤確認",
                     "without_volume": "移除成交量門檻", "without_volatility": "移除波動門檻"}
            ablation_rows = [{"對照": "完整策略", **evaluation["metrics"]}]
            for result in ablations:
                ablation_rows.append({"對照": names.get(result.get("id"), result.get("id", "對照")), **result.get("metrics", {})})
            ablation_frame = pd.DataFrame(ablation_rows)
            for field in ("total_return", "max_drawdown"):
                if field in ablation_frame:
                    ablation_frame[field] = pd.to_numeric(ablation_frame[field], errors="coerce") * 100
            show = [field for field in ("對照", "total_return", "max_drawdown", "sharpe", "entry_count", "closed_trades") if field in ablation_frame]
            st.dataframe(ablation_frame[show].rename(columns={"total_return": "累計收益 %", "max_drawdown": "最大回撤 %",
                         "sharpe": "Sharpe", "entry_count": "進場次數", "closed_trades": "完成交易"}),
                         hide_index=True, alt="移除或改變條件後實際重跑的因子對照")
        else:
            st.json(ablations, expanded=True)
    if path := _artifact_value(evaluation, "trades_path", "trades.csv"):
        trades = model.load_numeric_table(root, run["run_id"], path, "trades")
        with st.expander("逐筆交易與下載"):
            if trades.empty:
                st.info("此區間沒有完成的交易，或未保存逐筆交易檔。")
            else:
                st.dataframe(trades.head(200), hide_index=True, alt="策略實際成交的進出場、持有日數與損益")
                st.caption(f"顯示前 {min(len(trades), 200)}／{len(trades)} 筆；下載包含全部保存交易。")
                st.download_button("下載全部交易", trades.to_csv(index=False).encode("utf-8-sig"),
                                   f"{record.get('id', 'strategy')}-trades.csv", "text/csv")
    st.info("這是本機歷史行情上的研究結果。前後時間分段不代表真正未見資料驗證；形態和參數仍需更多市場與資料檢驗。")


def _book(root, item, navigate, entries, go_to):
    run, record = item["run"], item["record"]
    st.subheader(item["name"], anchor=False)
    st.caption(f"獨立蠟燭圖策略 · {STATUS.get(item['status'], item['status'])} · 研究 {run['run_id']}")
    _run_metadata(run)
    if not item["source_current"]:
        st.warning("來源已修改或刪除，舊的書籍理解與策略說明不再視為目前有效知識。歷史數值僅保留作追溯。")
        _book_results(root, run, record)
        return
    st.write(record.get("hypothesis", ""))
    if round_number := record.get("round"):
        st.caption(f"第 {round_number} 輪 · " + ("已引用前一輪研究回饋" if record.get("previous_feedback_ids") else "以來源理解形成初始假設"))
    spec = record.get("strategy") or {}
    _framework(item["name"], model.candle_stages(spec), item["id"])
    st.caption("此策略自行定義蠟燭形態、進場、出場與倉位。止損／止盈由收盤觸發，下一交易日開盤執行。")
    try:
        _factor_cards(model.candle_factors(spec))
    except (ImportError, ValueError, KeyError, TypeError):
        st.info("策略規格未完成或版本不支援，暫不推導因子說明。可查看保存的規格。")
    with st.expander("完整可執行策略規格"):
        st.json(spec, expanded=True)
    if descriptions := record.get("factor_descriptions"):
        with st.expander("Agent 如何把知識轉成因子"):
            for factor in descriptions:
                st.markdown(f"**{factor.get('name', '因子')}**")
                st.write(factor.get("definition", ""))
                st.write("使用方式：" + str(factor.get("usage", "")))
                st.caption("來源與量化選擇：" + str(factor.get("origin", "")))
    if expectation := record.get("expected_effect"):
        st.write("研究前的預期：" + str(expectation))
    if failure := record.get("failure_conditions"):
        st.write("什麼情況會否定這個假設：" + str(failure))
    _round_comparison(run, record)
    st.subheader("Agent 從書籍學到什麼", anchor=False)
    st.caption("來源：" + str(run.get("source_title", "已匯入書籍／研究筆記")) + "。依實際匯入內容與使用者修訂理解，不把待測門檻當成作者原話。")
    learning = {str(row.get("memory_id", row.get("id"))): row for row in run.get("learning", [])}
    links = record.get("knowledge_links", [])
    if not links:
        links = [{"memory_id": ident} for ident in record.get("memory_ids", [])]
    for number, link in enumerate(links):
        ident = link.get("memory_id")
        learned = learning.get(str(ident), {})
        understanding = learned.get("understanding", learned)
        with st.container(border=True):
            st.markdown(f"**記憶 #{ident} → 策略規則**")
            if claim := link.get("claim", understanding.get("summary")):
                st.write("提煉的知識：" + str(claim))
            if application := link.get("application"):
                st.write("本策略如何使用：" + str(application))
            if limits := understanding.get("limitations"):
                st.caption("限制：" + str(limits))
            if quote := understanding.get("source_quote"):
                with st.expander("查看依據片段"):
                    st.text(quote)
            if type(ident) is int:
                st.button("查看這條記憶與來源", key=f"strategy-memory-{item['id']}-{number}",
                          on_click=navigate, args=("記憶追溯",), kwargs={"ew_memory_id": ident, "ew_memory_book_id": None})
    if not links:
        st.info("尚未保存這個提案的知識引用；不把它標示為已引用書籍的策略。")
    if run.get("source_id"):
        st.button("查看整本書的記憶", key=f"strategy-source-{item['id']}", on_click=navigate,
                  args=("記憶追溯",), kwargs={"ew_memory_book_id": run["source_id"], "ew_memory_id": None})
    _book_results(root, run, record)
    _feedback_summary(run, record)
    experiment_id = run.get("experiment_id")
    if not experiment_id:
        experiment_id = next((entry["id"] for entry in entries if entry["id"].split("/")[-1] == run["run_id"]), None)
    if experiment_id:
        _experiment_buttons(experiment_id, go_to)
    with st.expander("研究設定與來源追溯"):
        st.json(run.get("protocol", {}), expanded=True)


def show_strategies(root, entries, knowledge_store, navigate, go_to):
    items, runs = model.catalog(root, entries, knowledge_store)
    mapping = {item["id"]: item for item in items}
    selected = st.session_state.get("ew_strategy_id")
    if selected in mapping:
        st.button("返回策略列表", icon=":material/arrow_back:", on_click=_select, args=(None,))
        item = mapping[selected]
        if item["kind"] == "既有策略":
            _legacy(root, item, go_to)
        else:
            _book(root, item, navigate, entries, go_to)
        return
    st.caption("從策略查看框架、因子怎樣使用，以及支持或反駁它的實驗。數量按實際保存的策略顯示。")
    st.button("從書籍開始研究", icon=":material/auto_stories:", on_click=navigate,
              args=("記憶追溯",), kwargs={"ew_memory_book_id": None, "ew_memory_id": None})
    query = st.text_input("搜尋策略、因子或研究假設", key="strategy-search", placeholder="例如：v4、蠟燭、回撤…").strip().casefold()
    kind = st.segmented_control("策略類型", ["全部", "獨立蠟燭圖", "既有策略"], default="全部", key="strategy-kind") or "全部"
    filtered = [item for item in items if (kind == "全部" or item["kind"] == kind)
                and (not query or query in (item["name"] + " " + item["summary"]).casefold())]
    st.caption(f"{len(items)} 個策略 · 顯示 {len(filtered)} 個 · {len(runs)} 批書籍研究")
    for offset in range(0, len(filtered), 2):
        for column, item in zip(st.columns(2), filtered[offset:offset + 2]):
            with column.container(border=True, height="stretch"):
                st.subheader(item["name"], anchor=False)
                st.caption(item["kind"] + " · " + STATUS.get(item["status"], item["status"]))
                st.write(item["summary"])
                if item.get("run") and item.get("source_current"):
                    st.caption("來源：" + str(item["run"].get("source_title", "已匯入來源")))
                st.space("stretch")
                st.button("查看策略", key="strategy-open-" + item["id"], on_click=_select,
                          args=(item["id"],), icon=":material/account_tree:", width="stretch")
    if not filtered:
        st.info("沒有符合條件的策略；可移除篩選條件，或先執行一批書籍研究。")
    if runs:
        with st.expander("書籍研究執行紀錄"):
            st.dataframe(pd.DataFrame([{"研究": run["run_id"], "來源": run.get("source_title", "—"),
                "狀態": STATUS.get(run.get("status"), run.get("status")), "策略數": len(run.get("strategies", [])),
                "建立時間": run.get("created_at", "—")} for run in runs]), hide_index=True,
                alt="書籍蒸餾及策略研究的執行狀態")
