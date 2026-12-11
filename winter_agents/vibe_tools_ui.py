"""Browse the installed Alpha Zoo and compare one ranking on a saved Qlib scenario."""
from functools import lru_cache
import json
import sqlite3

import pandas as pd
import streamlit as st

from . import chat_ui, qlib_scenario_ui, vibe_compare, vibe_factors
from .chat_ui import output_language, tr
from .factor_guide import guides
from .factor_guide_ui import show_guide
from .qlib_ranking import DEFAULT, normalize_strategy


HIGH52W = "academic_high52w"
SERIES = {
    "alpha101": ("Alpha101", "Alpha101"),
    "gtja191": ("國泰君安 GTJA191", "GTJA191"),
    "qlib158": ("Qlib Alpha158", "Qlib Alpha158"),
    "academic": ("學術研究", "Academic"),
    "fundamental": ("基本面", "Fundamental"),
    "custom": ("自訂因子", "Custom factors"),
}
THEMES = {
    "volume": "成交量", "momentum": "動量", "reversal": "反轉", "volatility": "波動",
    "microstructure": "市場微結構", "quality": "質量", "value": "價值", "liquidity": "流動性",
    "growth": "成長", "leverage": "槓桿", "sentiment": "情緒",
    "mean_gap": "均線乖離",
}


@lru_cache(maxsize=1)
def _converter():
    from opencc import OpenCC
    return OpenCC("s2t")


@lru_cache(maxsize=1024)
def _traditional(value):
    return _converter().convert(value) if value else ""


def _matches(meta, query):
    if not query:
        return True
    zh = meta.get("name_zh") or ""
    words = [meta["id"], meta.get("nickname") or "", zh, _traditional(zh),
             *meta["theme"], *(THEMES.get(t, "") for t in meta["theme"]),
             *SERIES.get(meta["zoo"], ()), *meta["columns_required"]]
    if meta["id"] == HIGH52W:
        words.extend(["52週高點", "52周高點", "52周高点"])
    guide = guides().get(meta["id"])
    if guide:
        words.extend((guide.title, guide.measure))
    text = " ".join(words).casefold()
    return all(term in text or _traditional(term) in text for term in query.casefold().split())


def _label(meta):
    zh = _traditional(meta.get("name_zh"))
    guide = guides().get(meta["id"])
    if guide:
        zh = guide.title
    name = tr(zh, "") or meta.get("nickname")
    return meta["id"] + (f" · {name}" if name else "")


def _pick(catalog, initial_factor):
    if initial_factor and not any(m["id"] == initial_factor for m in catalog):
        st.error(tr("本機目錄找不到指定的因子。", "The requested factor is not in the local catalog."))
        return None
    series = {k: tr(*SERIES.get(k, (k, k))) for k in sorted({m["zoo"] for m in catalog})}
    series = {"all": tr("全部系列", "All series"), **series}
    with st.container(horizontal=True, vertical_alignment="bottom"):
        query = st.text_input(tr("搜尋因子", "Search factors"), key="zoo_query",
                              placeholder=tr("名稱、代碼或概念，例如收市價", "Name, ID or theme, e.g. momentum"),
                              type="search", max_chars=100)
        group = st.selectbox(tr("系列", "Series"), list(series), key="zoo_group", format_func=series.get)
        local = st.toggle(tr("只看本機欄位齊全的因子", "Local fields only"), key="zoo_local",
                          help=tr("欄位齊全仍需檢查歷史長度和有效分數。", "History length and valid scores are checked when you run."))
    items = {m["id"]: m for m in catalog if (group == "all" or m["zoo"] == group)
             and (not local or not vibe_factors.missing_inputs(m)) and _matches(m, query)}
    if not items:
        st.info(tr("找不到符合條件的因子。試試清除搜尋或放寬篩選。", "No matches. Clear the search or relax the filters."))
        return None
    # Keep the current selection only if it still belongs to the displayed options.
    options = sorted(items, key=lambda i: (i != HIGH52W, i))
    if initial_factor:
        st.session_state["zoo_factor"] = initial_factor
    elif st.session_state.get("zoo_factor") not in items:
        st.session_state.pop("zoo_factor", None)
    count = f"{len(items)} / {len(catalog)}"
    choice = st.selectbox(tr(f"選擇因子 · {count}", f"Select a factor · {count}"), options,
                          key="zoo_factor", format_func=lambda i: _label(items[i]))
    return items[choice]


def _details(meta):
    missing = vibe_factors.missing_inputs(meta)
    fields = sorted(vibe_factors.required_fields(meta) | set(missing))
    with st.container(border=True):
        with st.container(horizontal=True):
            st.badge(tr("需擴充資料", "Extended inputs required") if missing else tr("可試算", "Eligible for testing"),
                     color="orange" if missing else "blue")
            for theme in meta["theme"]:
                st.badge(tr(THEMES.get(theme, theme), theme), color="gray")
            bars = meta["min_warmup_bars"]
            st.badge(tr(f"至少 {bars} 個交易日", f"At least {bars} sessions"), color="gray")
        show_guide(meta["id"])
        if meta["id"] == HIGH52W:
            if output_language() == "en":
                st.markdown("Divide the close by the highest close in the last 252 sessions including today, then standardize across ETFs. Higher scores are closer to the 52-week high.")
            st.caption(tr("Vibe 計算比率時在分母加入 10⁻¹² 保護值。即使兩隻 ETF 同日創 52 週收市新高，分數也可能有極微小差異。分數完全相同時按 ETF 代碼排序。",
                          "Vibe adds 10⁻¹² to the denominator. Two ETFs at their 52-week closing highs can have slightly different scores. Exact ties are sorted by ticker."))
        if "[PRICE PROXY]" in (meta.get("nickname") or ""):
            st.warning(tr("此因子用行情近似原研究的指標。請查看公式和原註。",
                          "This factor uses a price proxy for the original measure. See the formula and source notes."))
        st.caption(tr("所需欄位", "Required inputs") + " · " + ", ".join(fields))
        formula = meta.get("formula_latex") or ""
        if formula.startswith("\\"):
            st.latex(formula)
        elif formula:
            st.code(formula, language=None, wrap_lines=True)
        with st.expander(tr("Vibe 原註與適用市場", "Vibe source notes and markets")):
            st.caption(tr("原列市場", "Listed markets") + " · " + ", ".join(meta.get("universe", [])))
            if meta.get("nickname"):
                st.text(meta["nickname"])
            if meta.get("notes"):
                st.text(meta["notes"])
        if missing:
            st.info(tr("本機 ETF 行情缺少以下資料，無法比較。", "The ETF archive lacks these inputs, so comparison is unavailable.") +
                    " " + ", ".join(missing))
            def open_extended():
                from .vibe_enriched_factors import observed_example
                example = observed_example(meta["id"])
                dataset = example["panel"] if example else "upload"
                st.session_state.update(workspace="擴充因子資料", xf_data=dataset,
                                        xf_mode="score", xf_staged=meta["id"])
                if example:
                    st.session_state["xf_staged_date"] = example["date"]
                st.session_state.pop("xf_factor_" + dataset, None)
                st.session_state.pop("xf_date_" + dataset, None)
            st.button(tr("用擴充行情或財報試算","Open extended market or filing data"),
                      key="extra_inputs_"+meta["id"],on_click=open_extended)
    return not missing


def _scenario():
    api = qlib_scenario_ui.API
    def fetch(path):
        try:
            return chat_ui._api(path)
        except OSError as exc:
            raise ValueError(tr("無法連接 Winter 的本機服務。請使用 winter.cmd 啟動 Winter，再載入 Qlib 情境。",
                                "Could not reach the Winter gateway. Start Winter with winter.cmd, then reload Qlib scenarios.") +
                             f" ({exc})") from exc
    records = fetch(api)
    if not records:
        st.info(tr("請先在策略開發部的 Qlib 情境比較執行一次回測。", "First run a Qlib scenario comparison in Strategy development."))
        return None
    records = sorted(records, key=lambda r: not {"全期", "Full period"}.intersection(r["scenario_names"]))
    names = {r["id"]: qlib_scenario_ui._saved_label(r) for r in records}
    if len(set(names.values())) < len(names):
        names = {k: f"{v} · {k}" for k, v in names.items()}
    with st.container(horizontal=True):
        source = st.selectbox(tr("已保存的 Qlib 比較", "Saved Qlib comparison"), list(names),
                              key="zoo_comparison", format_func=names.get)
        saved = st.session_state.get("zoo_source")
        if not saved or saved["id"] != source:
            saved = fetch(api + "/" + source)
            st.session_state["zoo_source"] = saved
        rows = saved["scenarios"]
        last = max(r["end"] for r in rows)
        def priority(i):
            r = rows[i]
            return (r["end"] != last, normalize_strategy(r.get("strategy")) != DEFAULT, r["start"],
                    r["commission_bps"] + r["slippage_bps"])
        idx = st.selectbox(tr("基準情境", "Reference scenario"), sorted(range(len(rows)), key=priority),
                           format_func=lambda i: rows[i]["name"], key="zoo_row_" + source)
    return saved, idx


def _direction(value):
    if value == "strongest":
        return tr("選最高分", "Highest scores")
    return tr("選最低分", "Lowest scores")


def _compare(meta):
    st.markdown(tr("**比較 11 隻美國板塊 ETF 的排名策略**", "**Compare rankings for 11 US sector ETFs**"))
    selected = _scenario()
    if not selected:
        return
    saved, idx = selected
    row = saved["scenarios"][idx]
    costs = qlib_scenario_ui._cost(row)
    st.caption(qlib_scenario_ui._rule_text(row) + f" · {row['start']} – {row['end']} · " +
               tr(f"單邊佣金 / 滑價 {costs} 基點", f"Commission / slippage per side {costs} bps"))
    st.caption(tr("新規則沿用原有持倉數量、調倉頻率、資金和成本。若初期歷史不足，所有組合從首個可比較的調倉日重跑。ETF 試算未必符合原研究的適用市場。",
                  "Keep the same portfolio size, rebalance frequency, capital and costs. If history is short, all portfolios restart on the first comparable rebalance. ETFs can fall outside the original study's universe."))
    direction = st.segmented_control(tr("因子排名方向", "Factor ranking direction"), ["strongest", "weakest"],
                                     key="zoo_direction_" + meta["id"], format_func=_direction,
                                     default="strongest", required=True)
    origin = st.session_state.get("vibe_daily_factor_origin")
    if origin and origin.get("factor_id") != meta["id"]:
        st.session_state.pop("vibe_daily_factor_origin", None)
        origin = None
    if origin:
        sector = origin.get("sector_etf", "")
        st.caption(tr(f"來自新聞簡報的研究問題 · {sector}。此回測只檢驗價格規則，沒有使用新聞作為買賣訊號。",
                      f"News research question · {sector}. This backtest uses price rules. It does not trade on news."))
        if st.button(tr("解除這次新聞交接", "Detach this research handoff"), key="zoo_detach_news"):
            st.session_state.pop("vibe_daily_factor_origin", None)
            st.rerun()
    identity = (saved["id"], idx, meta["id"], direction, meta.get("source_sha256"), origin)
    if st.button(tr("執行並保存因子比較", "Run and save factor comparison"), key="zoo_run", type="primary",
                 icon=":material/play_arrow:"):
        st.session_state.pop("zoo_report", None)
        with st.spinner(tr("正在核對行情、計算分數並重跑 Qlib…", "Checking prices, scoring ETFs and rerunning Qlib…")):
            report = vibe_compare.compare(saved, row, meta["id"], direction=direction)
            if origin:
                from .vibe_daily import bind_comparison
                bind_comparison(origin, report)
        st.session_state["zoo_report"] = (identity, report)
    previous = st.session_state.get("zoo_report")
    if previous and previous[0] == identity:
        if origin:
            from .vibe_daily import load as load_brief
            brief = load_brief(origin["brief_id"])
            if previous[1]["end"] < brief["day"]:
                end, day = previous[1]["end"], brief["day"]
                st.warning(tr(f"這次價格回測在 {end} 結束，早於 {day} 的新聞簡報。它只檢驗價格規則，不能用來驗證這批新聞的影響。",
                              f"This price study ends on {end}, before the news brief on {day}. It cannot measure the effect of those news items."))
        show_report(previous[1])


def show_report(report):
    st.subheader(tr("同期回測結果", "Matched backtest results"), anchor=False)
    rule = report["strategy"]
    cost = report["protocol"]
    start, end, n = report["start"], report["end"], report["sessions"]
    factor = report["factor_id"]
    st.markdown(f"**{factor}** · " + _direction(report["direction"]) + f" · {start} – {end} · " +
                tr(f"{n} 個交易日", f"{n} trading sessions"))
    st.caption(qlib_scenario_ui._rule_text({"strategy": rule}) + " · " +
               tr("原規則", "original rule"))
    if all(k in cost for k in ("commission_bps", "slippage_bps", "capital")):
        fees = qlib_scenario_ui._cost(cost)
        st.caption(tr(f"各組合起始資金 {cost['capital']:,.2f} 美元 · 單邊佣金 / 滑價 {fees} 基點",
                      f"Starting capital USD {cost['capital']:,.2f} per portfolio · Per-side commission / slippage {fees} bps"))
    if report.get("adjusted_warmup"):
        first = report.get("warmup_start", "")
        st.caption(tr(f"預熱期從 {first} 起使用拆股調整收市價。", f"Warm-up uses split-adjusted closing prices from {first}."))
    if report["skipped"]:
        k = report["skipped"]
        st.warning(tr(f"因子起初沒有足夠的有效分數，略過首 {k} 次調倉。以下組合共用縮短後的時段。",
                      f"The factor lacked valid scores at the start. Skipped {k} initial rebalances for all portfolios."))
    names = {"original": tr("原有升跌幅規則", "Original price-return rule"),
             "factor": factor, "equal_hold": tr("11 隻期初等權持有", "All 11, buy and hold")}
    returns = {k: report[k]["metrics"]["return_pct"] for k in names}
    gap = returns["factor"] - returns["original"]
    with st.container(horizontal=True):
        st.metric(tr("因子策略扣成本回報", "Factor net return"), f"{returns['factor']:+.2f}%")
        st.metric(tr("原規則扣成本回報", "Original net return"), f"{returns['original']:+.2f}%")
        st.metric(tr("兩者相差（百分點）", "Difference (pp)"), f"{gap:+.2f}",
                  help=tr("以未四捨五入的因子回報減去原規則回報。", "Factor return less original return, using unrounded figures."))
    summary = []
    for key, name in names.items():
        m = report[key]["metrics"]
        summary.append({tr("組合", "Portfolio"): name, tr("扣成本回報", "Net return"): f"{m['return_pct']:+.2f}%",
                        tr("最大回撤", "Max drawdown"): f"{m['max_drawdown_pct']:.2f}%",
                        tr("佣金與滑價（美元）", "Costs (USD)"): f"{m['total_cost']:,.2f}",
                        tr("成交筆數", "Fills"): m["trade_count"]})
    st.dataframe(summary, hide_index=True, alt=tr("三個組合的同期扣費回報、回撤及成本", "Matched returns, drawdowns and costs for all three portfolios"))
    nav = pd.DataFrame({name: {d["date"]: d["nav"] for d in report[k]["nav"]} for k, name in names.items()})
    nav.index = pd.to_datetime(nav.index)
    cumulative = (nav / cost["capital"] - 1.0) * 100
    st.line_chart(cumulative, y_label=tr("累計扣費回報（%）", "Cumulative net return (%)"),
                  alt=tr("因子、原規則及等權持有的累計扣費回報",
                         "Cumulative net return of the factor, original and buy-and-hold portfolios"))
    with st.expander(tr("查看每日淨值（美元）", "View daily NAV (USD)")):
        st.dataframe(nav.round(2), alt=tr("三個組合每日收市淨值", "Daily closing NAV of all three portfolios"))
    orig = {r["trade_date"]: r for r in report["original"]["rankings"]}
    ranks = report["factor"]["rankings"]
    st.markdown(tr("**逐次調倉記錄**", "**Rebalance decisions**"))
    st.dataframe([{tr("訊號收市日", "Signal close"): r["signal_date"], tr("執行開市日", "Execution open"): r["trade_date"],
                   tr("原有選擇", "Original picks"): ", ".join(orig[r["trade_date"]]["selected"]),
                   tr("因子選擇", "Factor picks"): ", ".join(r["selected"])} for r in ranks],
                 hide_index=True, alt=tr("同日訊號下兩種策略選取的 ETF", "ETFs selected by both rules for each signal date"))
    if ranks:
        with st.expander(tr("核對個別 ETF 的分數", "Inspect individual ETF scores")):
            lookup = {r["trade_date"]: r for r in ranks}
            day = st.selectbox(tr("執行開市日", "Execution open"), list(reversed(lookup)), key="zoo_day_" + report["id"])
            base = {s["symbol"]: s["score"] for s in orig[day]["ranking"]}
            st.dataframe([{"ETF": s["symbol"], tr("因子分數", "Factor score"): s["score"],
                           tr("原有價格升跌幅", "Original price return"): f"{base[s['symbol']]:+.2%}"} for s in lookup[day]["ranking"]],
                         hide_index=True, alt=tr("各 ETF 的因子分數及原有回看期升跌幅", "Factor scores and original lookback returns for each ETF"))
    st.caption(tr("歷史模擬使用已封存行情，結果只涵蓋所示時段。短期差距不能證明策略長期有效。未傳送任何交易指令。",
                  "This simulation uses archived prices for the displayed period. A short sample cannot establish lasting performance. No orders were sent."))
    st.download_button(tr("下載逐日淨值、分數及成交明細", "Download daily NAV, scores and fills"),
                       json.dumps(report, allow_nan=False, ensure_ascii=False), file_name=report["id"] + ".json",
                       mime="application/json", key="zoo_download_" + report["id"], on_click="ignore")
    from .vibe_review_ui import show_ic
    show_ic(report)
    from .vibe_paper_ui import show_report_handoff
    show_report_handoff(report)
    if report.get("comparison_id"):
        st.link_button(tr("核對來源 Qlib 情境與排名", "Inspect the source Qlib scenario and rankings"),
                       f"{chat_ui.BASE}/?view=qlib-scenarios&comparison={report['comparison_id']}",
                       key="zoo_source_scenario_" + report["id"], icon=":material/open_in_new:")


def _history():
    rows = vibe_compare.history()
    requested = st.session_state.get("zoo_history_id")
    if requested and requested not in {row["id"] for row in rows}:
        st.warning(tr(f"找不到指定的因子報告 {requested}。", f"The requested factor report {requested} is unavailable."))
        st.button(tr("瀏覽已保存結果", "Browse saved results"), key="zoo_reset_requested_report",
                  on_click=st.session_state.pop, args=("zoo_history_id", None))
        return
    if not rows:
        st.info(tr("尚未保存因子比較。請先在因子庫選擇因子並執行。", "No factor comparisons yet. Select a factor and run a comparison first."))
        return
    names = {r["id"]: " · ".join(filter(None, [r["factor_id"],
                   _direction(r["direction"]) if r.get("direction") else "",
                   r["scenario"], f"{r['start']} – {r['end']}", r["id"][:13]])) for r in rows}
    if len(set(names.values())) < len(names):
        names = {key: f"{label} · {key}" for key, label in names.items()}
    selected = st.selectbox(tr("已保存的因子比較", "Saved factor comparison"), list(names),
                            format_func=names.get, key="zoo_history_id")
    show_report(vibe_compare.load(selected))


def _catalog():
    return vibe_factors.active_catalog()


def show_tools(*, initial_factor=None):
    if brief_id := st.session_state.get("vibe_factor_return_brief"):
        from .vibe_daily_ui import _goto
        st.button(tr("返回交接的新聞簡報", "Return to the source brief"), key="zoo_return_brief",
                  on_click=_goto, args=("news", brief_id), icon=":material/arrow_back:")
    st.subheader("Alpha Zoo · " + tr("因子研究", "Factor research"), anchor=False)
    st.caption(tr("選擇因子，查看它量度甚麼、分數怎樣讀及解讀限制，也可以與原有板塊 ETF 規則比較。",
                  "Browse Vibe's factor formulas and compare one against a saved sector ETF rule. Research runs locally and uses no model credits."))
    if initial_factor:
        for key in ("zoo_query", "zoo_group", "zoo_local", "zoo_view"):
            st.session_state.pop(key, None)
    modes = {"catalog": tr("因子庫", "Factor catalog"), "history": tr("已保存的結果", "Saved results"),
             "web": tr("原生公式與原始碼", "Native formulas and source")}
    st.session_state.setdefault("zoo_view", "catalog")
    view = st.segmented_control(tr("研究頁面", "Research view"), list(modes), required=True,
                                format_func=modes.get, key="zoo_view")
    try:
        if view == "web":
            from .vibe_ui import show_native_catalog
            show_native_catalog()
            return
        if view == "history":
            _history()
            return
        with st.spinner(tr("正在讀取本機因子目錄…", "Reading the local factor catalog…")):
            catalog = _catalog()
        if not catalog:
            st.warning(tr("本機目錄沒有因子。請檢查 Vibe 安裝。", "The catalog is empty. Check the Vibe installation."))
            return
        meta = _pick(catalog, initial_factor)
        if meta and _details(meta):
            from .long_research_ui import stage_factor
            st.button(tr("用這個因子比較六段長期行情", "Compare this factor across six fixed periods"),
                      key="long_factor_handoff", on_click=stage_factor, args=(meta["id"],), icon=":material/timeline:")
            _compare(meta)
    except (RuntimeError, ValueError, OSError, KeyError, sqlite3.Error) as exc:
        st.error(str(exc))
