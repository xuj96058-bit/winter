"""Native Streamlit controls for local research and intentional source refreshes."""

from __future__ import annotations

import csv
import json
import re
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from zoneinfo import ZoneInfo

import streamlit as st

from . import client
from .labels import GROUPS, LABELS, METRICS, VIEWS
from .members_meta import ENDS

DEFAULTS = {
    "roster": "",
    "universe": "",
    "roster_diff": "",
    "index_crosscheck": "NDX",
    "ndx_compare": "NDX",
    "index_intervals": "AAPL",
    "index_snapshots": "NDX",
    "ndx_events": "",
    "us_missing": "",
    "us_price_gaps": "",
    "us_sessions": "US",
    "us_gaps": "",
    "minute_review": "",
    "form4_date_review": "",
    "us_futu_5m": "ADBE",
    "us_bar_pairs": "ADBE",
    "us_pair_checks": "ADBE",
    "insiders": "NVDA",
    "form4": "NVDA",
    "form4_owners": "NVDA",
    "winter_financials": "MSFT",
    "manager_lookup": "",
    "issuer_lookup": "SNDK",
    "hk_daily": "0700.HK",
    "ak_daily": "0700.HK",
    "hk_prices": "0700.HK",
    "ak_compare": "0700.HK",
    "us_actions": "MSFT",
    "ak_coverage": "",
    "roster_prices": "",
    "roster_coverage": "",
    "roster_aliases": "META",
    "us_history": "ANSS",
    "us_segments": "ANSS",
    "financial_coverage": "",
    "sec_coverage": "",
    "xbrl_coverage": "",
    "hk_tencent": "0388.HK",
    "hk_review": "0388.HK",
    "hk_coverage": "",
    "hk_notices": "",
    "us_sina_coverage": "",
    "former_issuers": "ANSS",
    "us_identifiers": "SNDK~201605",
    "sec_delisting": "0001013462",
    "gap_candidates": "HWM",
}
TITLES = {
    "day": "日期",
    "symbol": "代號",
    "close": "收市",
    "open": "開市",
    "high": "最高",
    "low": "最低",
    "volume": "成交量",
    "provider": "資料源",
    "currency": "幣種",
    "available_on": "最早採用日",
    "metric": "指標",
    "amount": "數值",
    "unit": "單位",
    "quarters": "季度數",
    "accession": "申報編號",
    "issuer": "發行人",
    "cik": "CIK",
    "period_start": "報告期起日",
    "duration_days": "報告天數",
    "statement_day": "標準表月底",
    "statement_amount": "標準表數值",
    "statement_tag": "標準表標籤",
    "accepted_utc": "接收時間（UTC）",
    "nearest_month_end": "對照月份",
    "latest_period": "最新報告期",
    "latest_filing": "最新申報日",
    "historical_ticker": "當時代號",
    "candidate_id": "候選識別碼",
    "candidate_close": "待核對收市",
    "bar_return_gap_bps": "開收變幅差（基點）",
    "futu_open": "富途開市",
    "futu_close": "富途收市",
    "sip_open_estimate": "SIP 對照開市",
    "sip_close_estimate": "SIP 對照收市",
    "paired": "成對線數",
    "observed": "已收線數",
    "expected5": "應有五分鐘線",
    "matched": "通過線數",
    "return_flags": "變幅超限",
    "max_return_bps": "最大變幅差（基點）",
    "max_close_bps": "最大收市差（基點）",
    "filed_at": "申報日",
    "filing_day": "申報日",
    "form": "表格",
    "name": "名稱",
    "direction": "方向",
    "shares": "股數",
    "price": "價格",
    "share_change": "持股變化",
    "share_class": "股份類別",
    "calendar_days_old": "距截止日天數",
    "quoted_price": "報價",
    "event_utc": "行情時間（UTC）",
    "dataset": "來源表",
    "last_sina": "新浪日期",
    "last_winter": "Winter 日期",
    "sina_close": "新浪收市",
    "winter_close": "Winter 收市",
    "last_overlap": "最後可比日",
    "overlap_days": "可比日數",
    "flags": "超限日數",
    "recent_flags": "最近 20 日超限",
    "sina_volume": "新浪成交量",
    "winter_volume": "Winter 成交量",
    "last_tencent": "騰訊日期",
    "last_ak": "AKShare 日期",
    "bars": "行情筆數",
    "supplements": "補充日數",
    "discrepancies": "差異日數",
    "event_date": "事件日期",
    "issue_id": "歷史識別碼",
    "members": "當日成分數",
    "priced": "有可用價格",
    "no_mapping": "無對照",
    "ambiguous": "多重對照",
    "archived_issue": "舊代號有價格",
    "percent_priced": "有價格比例 (%)",
    "missing_price": "缺價",
    "disagreement": "名單分歧",
    "candidates": "候選數",
    "price_source": "行情來源",
    "adjusted_close": "復權收市",
    "source": "原始資料源",
    "in_auto": "Auto-Index",
    "in_th": "thuningxu",
    "included_since": "納入日期",
    "valid_to": "截至",
    "status": "狀態",
    "valid": "可用",
    "owners": "申報人",
    "gap_bps": "差異（基點）",
    "close_ratio": "新浪收市 ÷ Winter 收市",
    "persistent_ratio": "連續三次比例相近且差異較大",
    "last_flagged": "最近超限日",
    "flagged_ratio_days": "重複比例提示日數",
    "close_gap_bps": "收市差異（基點）",
    "complete": "完整",
    "scale_check": "單位覆核",
    "agrees": "總計吻合",
    "manager": "管理機構",
    "start_ms": "起始 UTC（毫秒）",
    "end_ms": "收線 UTC（毫秒）",
    "current_shares": "本季股數",
    "previous_shares": "上季股數",
    "change_type": "變動",
    "has_price": "價格可用",
}


def csv_bytes(rows):
    out = StringIO(newline="")
    if rows:
        writer = csv.DictWriter(out, fieldnames=rows[0].keys())
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    k: (
                        "'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else v
                    )
                    for k, v in row.items()
                }
            )
    return out.getvalue().encode("utf-8-sig")


@st.cache_data(show_spinner=False, ttl=120, max_entries=16)
def _cached_query(params, location, versions):
    return client.query(**params)


def _choice(name, tr):
    return tr(*LABELS.get(name, (name, name)))


def _default(name, info):
    if name in DEFAULTS:
        return DEFAULTS[name]
    if name == "manager_changes" or info["key"] == "cik":
        return "0001067983" if name == "manager_changes" or "13f" in name else "0000320193"
    return "AAPL"


def _show_table(r, tr):
    rows = r["rows"]
    if any(n.startswith("Stale review") for n in r.get("notices", [])):
        st.warning(
            tr(
                "上游資料已有更新，這批核對仍沿用較早版本。請先重新核對後再採用。",
                "Newer source data is available. Rebuild the comparison before using these results.",
            )
        )
    if any("No automatic splice" in n for n in r.get("notices", [])):
        st.warning(
            tr(
                "可比日數不足，或收市價曾相差超過 10 個基點。未合併兩個來源，可分開查閱 AKShare 及歷史資料。",
                "Fewer than three overlaps or a close gap exceeded 10 bp. No automatic join. Check each source separately.",
            )
        )
    if r["table"] == "fundamentals" and any(row.get("status") == "different_value" for row in rows):
        st.warning(
            tr(
                "同一申報的兩個數值有差異。請查「原始申報與標準月份覆核」，這裡會留空。",
                "Paired amounts differ. Review the reconciliation before using these rows.",
            )
        )
    if not rows:
        if r["table"] == "roster_diff":
            st.info(tr("這次查詢未見兩份名單有差異。", "No differences in this selection."))
        else:
            st.info(
                tr(
                    "這段期間沒有符合條件的資料。可檢查代號、日期及來源涵蓋範圍。",
                    "No matching records. Check the ticker, dates and coverage.",
                )
            )
        return
    st.markdown(
        "**"
        + _choice(r["table"], tr)
        + "** · "
        + format(len(rows), ",")
        + tr(" 筆", " rows")
        + " · "
        + tr("截至 ", "As of ")
        + r["cutoff"]
    )
    if r["truncated"]:
        st.caption(
            tr(
                "僅列出最接近截止日的部分結果，下載亦限這批資料。",
                "Only part of the result is shown and exported.",
            )
        )
    import pandas as pd

    data = pd.DataFrame.from_records(rows)
    if r["table"] in {
        "us_sip_1m",
        "us_sip_5m",
        "us_sip_30m",
        "us_futu_5m",
        "us_bar_pairs",
        "alpaca_bars",
        "alpaca_events",
    }:
        field = next((k for k in ("start_ms", "end_ms", "timestamp_ms") if k in data), None)
        if field:
            ts = pd.to_datetime(data[field], unit="ms", utc=True).dt.tz_convert("America/New_York")
            name = (
                tr("紐約收線時間", "New York close")
                if field == "end_ms"
                else tr("紐約時間", "New York time")
            )
            data.insert(0, name, ts.dt.strftime("%Y-%m-%d %H:%M:%S %z"))
    chart_column = next((k for k in ["close", "aclose", "level_gap_bps", "gap_bps"] if k in data), None)
    if (
        chart_column
        and len(rows) > 2
        and "symbol" in data
        and data["symbol"].nunique() == 1
        and "day" in data
        and data["day"].is_unique
        and data[chart_column].notna().all()
    ):
        series = data[["day", chart_column]].sort_values("day")
        series["day"] = pd.to_datetime(series["day"])
        st.line_chart(
            series,
            x="day",
            y=chart_column,
            x_label=tr("日期", "Date"),
            y_label=tr(TITLES.get(chart_column, chart_column), chart_column),
            height=210,
        )
    config = {k: tr(v, k) for k, v in TITLES.items() if k in data}
    if r["table"] in ("hk_coverage", "hk_notices") and "reference" in data:
        config["reference"] = st.column_config.LinkColumn(tr("公告", "Notice"), display_text="HKEXnews")
    st.dataframe(data, hide_index=True, column_config=config, height=min(435, 38 + len(rows) * 35))
    with st.container(horizontal=True):
        st.download_button(
            tr("下載這批 CSV", "Save selection as CSV"),
            csv_bytes(rows),
            file_name=r["table"] + "-" + r["cutoff"] + ".csv",
            mime="text/csv",
            icon=":material/download:",
            on_click="ignore",
        )
        st.download_button(
            tr("下載查詢憑證", "Save query receipt"),
            json.dumps({k: v for k, v in r.items() if k != "rows"}, ensure_ascii=False, indent=2),
            file_name=r["id"][:14] + ".json",
            mime="application/json",
            icon=":material/receipt_long:",
            on_click="ignore",
        )
    with st.expander(tr("資料口徑、來源與版本", "Basis, sources and versions")):
        for name, item in r["inputs"].items():
            st.markdown("**" + item["provider"] + "** · " + name)
            st.caption(item["basis"])
            st.code(item["version"], language=None)
        for note in r.get("notices", []):
            st.caption(note)
        st.caption(tr("查詢指紋 ", "Query digest ") + r["id"])
        st.code(json.dumps(r["request"], ensure_ascii=False, indent=2), language="json")


def explorer(tables, tr):
    groups = {g: v for g, v in GROUPS.items() if any(VIEWS.get(n, n) in tables for n, _, _ in v[2])}
    if not groups:
        st.info(tr("尚未安裝市場資料。", "No market data installed."))
        return
    a, b = st.columns([1, 2])
    g = a.selectbox(
        tr("市場與主題", "Topic"), list(groups), format_func=lambda k: tr(*groups[k][:2]), key="mh_group"
    )
    names = [k for k, _, _ in groups[g][2] if VIEWS.get(k, k) in tables]
    name = b.selectbox(
        tr("查詢內容", "Dataset"), names, format_func=lambda k: _choice(k, tr), key="mh_table_" + g
    )
    base = VIEWS.get(name, name)
    info = tables[base]
    today = datetime.now(UTC).date()
    last = min(today, date.fromisoformat(info["end"])) if info["end"] else today
    first = info["start"]
    is_roster = name in ("roster", "roster_diff")
    if is_roster:
        last = date.fromisoformat(ENDS["th" if name == "roster_diff" else "auto"])
    if name == "hk_prices":
        st.caption(
            tr(
                "優先使用歷史庫，缺少的日期再按來源核對補入。請按來源分開比較成交量與復權因子。",
                "Archived prices take priority. Supplemental prices retain their source. Keep volume units and adjustment factors separate.",
            )
        )
    elif name != "price_sources":
        st.caption(
            info["provider"]
            + " · "
            + first
            + " — "
            + str(last)
            + " · "
            + format(info["rows"], ",")
            + tr(" 筆來源記錄", " source records")
        )
    if name == "price_sources":
        st.caption(
            tr(
                "接受美股及港股代號。每個來源顯示截至當日最後一筆，請分辨收市價、復權、成交和買賣盤。",
                "US and HK tickers. Check each observation date, price basis and type.",
            )
        )
    elif name in ("us_sina", "us_sina_checks", "us_sina_coverage"):
        st.caption(
            tr(
                "新浪為未復權日線。分開核對兩個來源的日期與拆股基準。單一來源標記為 single_source，價差超過 0.1% 標記為 review。",
                "Unadjusted Sina prices. Check dates and splits. Single-source days and gaps above 10 bp are flagged separately.",
            )
        )
        if name != "us_sina":
            st.caption(
                tr(
                    "若連續三次出現近似倍數，請核對拆股或其他公司行動。此提示不會調整價格。",
                    "A recurring ratio merits checking corporate actions. Prices are never changed by this diagnostic.",
                )
            )
    elif name in ("hk_notices", "hk_coverage", "hk_review"):
        st.caption(
            tr(
                "公告只用來解釋抽查過的缺口。請留意公告日、停牌日、復牌安排及價格口徑。",
                "These selected notices help explain coverage gaps. Check filing dates, halts, resumptions and price basis.",
            )
        )
    elif name == "roster_aliases":
        st.caption(
            tr(
                "部分歷史名單沿用了較新的股票代號。這些候選對照只供核實，未用來補價。",
                "Retrospective ticker aliases for review only. Candidate prices do not enter the panel.",
            )
        )
    elif name in ("roster_prices", "roster_coverage"):
        st.caption(
            tr(
                "逐個交易日對照歷史代號與證券。價格空白代表代號無法確認、名單不同或當日無有效價。兩庫來源有重疊，請分開使用。",
                "Daily identity and membership checks. Unresolved IDs and missing prices stay blank. The repositories share some source data.",
            )
        )
    elif name in ("former_issuers", "sec_delisting", "us_identifiers", "gap_candidates"):
        st.caption(
            tr(
                "停止報價不等同退市，Form 25 可能涉及其他證券。資料未包含退市結算或回收金額。",
                "Quotes may stop without a delisting. Form 25 can cover other securities. No payout or recovery is assumed.",
            )
        )
    elif name in ("issuer_lookup", "insiders", "form4", "form4_owners"):
        st.caption(
            tr(
                "一般查詢同時比對公司 CIK 和申報代號。輸入 CIK 可查同一發行人的其他代號。請另看證券描述、股類及修訂申報。",
                "Insiders checks both issuer CIK and reported ticker. Enter a CIK for all its tickers. Review the security class and amendments.",
            )
        )
    elif g == "ownership":
        st.caption(
            tr(
                "13F 按季末持倉和申報日分列。修訂版需分開檢視，期權和公司行動可能影響比較。",
                "13F periods and filing dates are separate. Review amendments, options and corporate actions.",
            )
        )
    elif name in ("fundamentals", "xbrl_checks", "xbrl_metrics", "xbrl_coverage"):
        st.caption(
            tr(
                "日期按實際報告期，申報翌日起可用。季度數按報告天數分組，保留原幣種。month_rounding 代表金額一致但標準表取了月底。no_pair 代表只有一邊可比。",
                "Dates are actual fiscal periods. Daily screens use filing +1 or later. Currency is unchanged. month_rounding is an equal amount with a different date. no_pair has no equivalent statement row.",
            )
        )
    elif g == "filings":
        st.caption(
            tr(
                "財務數值按申報時間篩選，最早於申報後翌日採用。缺少標準化指標時可查 Company Facts。",
                "Daily screens use the day after filing or later. For unmapped metrics see Company Facts.",
            )
        )
    elif name in ("us_bar_pairs", "us_pair_checks"):
        st.caption(
            tr(
                "富途與 SIP 按紐約收線配對。全日每根開收價與變幅差均須在 10 基點內。按當日收市因子換算，只能作事後核對。",
                "Bars paired at the same close. Each open, close and intrabar return must agree within 10 bp. Ex-post conversion uses the daily price scale.",
            )
        )
    elif g == "intraday":
        st.caption(
            tr(
                "封存 SIP 為復權價。五分鐘線須有五個有效分鐘，整天是否齊全可查「成分股整日覆蓋」。",
                "SIP archive prices are adjusted. Five valid observations per five-minute bar. Check full-day coverage separately.",
            )
        )
    elif g == "index":
        st.caption(
            tr(
                "兩份 GitHub 名單有重疊來源，部分日期有差異。名單屬事後重建，未核實當時公告時間。",
                "The two repositories share some source material and differ on some dates. Announcement times are unverified.",
            )
        )
    fields = info["fields"]
    form_key = "mh_" + name
    params = {"table": name}
    if name in ("roster", "roster_prices", "roster_coverage"):
        params["provider"] = st.selectbox(
            tr("名單來源", "Constituent source"),
            ["auto", "th"],
            format_func=lambda p: {"auto": "floyds1995 · Auto-Index", "th": "thuningxu · sp500nq100"}[p],
            key="mh_source",
        )
        last = min(last, date.fromisoformat(ENDS[params["provider"]]))
        if name != "roster":
            while last.weekday() >= 5:
                last -= timedelta(days=1)
        form_key += params["provider"]
    with st.form(form_key):
        a, b, c = st.columns([1.35, 1, 1])
        cik = name == "manager_changes" or info["key"] == "cik"
        label = "CIK" if cik else tr("代號（可留空）", "Symbol (optional)")
        if name in ("us_sip_1m", "us_sip_30m", "us_sip_5m", "hk_prices"):
            label = tr("股票代號", "Symbol")
        if name == "roster_coverage":
            a.caption(tr("按整個指數匯總", "All constituents by day"))
            sym = ""
        else:
            sym = (
                a.text_input(label, value=_default(name, info), max_chars=31, key=form_key + "_s")
                .strip()
                .upper()
            )
        if sym:
            params["symbol"] = sym
        if not is_roster and name not in ("manager_changes", "universe"):
            start = b.date_input(
                tr("起始日（可留空）", "From (optional)"),
                value=None,
                min_value=date(1980, 1, 1),
                max_value=today,
                key=form_key + "_start",
            )
            if start:
                params["start"] = start.isoformat()
        else:
            b.caption(tr("按指定日期查詢", "Single date"))
        target = last if is_roster or name in ("universe", "roster_prices", "roster_coverage") else today
        stop = c.date_input(
            tr("截止日", "As of"),
            target,
            min_value=date(1980, 1, 1),
            max_value=target,
            key=form_key + "_end",
        )
        params["end"] = str(stop)
        if name == "roster_prices" and not params.get("start"):
            params["start"] = str(stop)
        if is_roster or name == "universe" or "index_id" in fields:
            params["index"] = st.selectbox(tr("指數", "Index"), ["NDX", "SPX"], key=form_key + "_i")
        if name in ("fundamentals", "sec_metrics", "xbrl_metrics", "xbrl_checks"):
            m, n = st.columns(2)
            metric = m.selectbox(
                tr("財務指標", "Financial metric"),
                list(METRICS),
                format_func=lambda key: tr(METRICS[key], key.replace("_", " ").title()),
                key=form_key + "_metric",
            )
            params["metric"] = metric
            spans = {
                -1: tr("全部期間", "All periods"),
                0: tr("時點", "Instant"),
                1: tr("單季", "Quarter"),
                2: tr("半年累計", "Six months"),
                3: tr("九個月累計", "Nine months"),
                4: tr("全年", "Full year"),
            }
            span = n.selectbox(
                tr("報告期間", "Duration"), list(spans), format_func=spans.get, key=form_key + "_period"
            )
            if span != -1:
                params["quarters"] = span
        if name in ("companyfacts", "edgar_companyfacts", "sec_facts"):
            tag = st.text_input(
                tr("XBRL 標籤（可留空）", "XBRL tag (optional)"),
                placeholder="Assets",
                key=form_key + "_tag",
            )
            if tag:
                params["tag"] = tag.strip()
        if name == "manager_lookup":
            keyword = st.text_input(
                tr("機構名稱片段", "Part of the manager name"),
                "Berkshire Hathaway",
                key="mh_manager_keyword",
            )
            if keyword.strip():
                params["manager"] = keyword.strip()
        if name == "insiders":
            issuer = st.text_input(
                tr("指定發行人 CIK（優先於股票代號）", "Issuer CIK (overrides ticker)"),
                max_chars=10,
                key="mh_issuer",
            )
            if issuer.strip():
                params.pop("symbol", None)
                params["issuer_cik"] = issuer.strip()
        if name in ("holdings13f", "cusip_reference"):
            cusip = st.text_input("CUSIP", max_chars=9, key=form_key + "_cusip")
            if cusip:
                params["cusip"] = cusip.strip().upper()
        if name == "holdings13f":
            accession = st.text_input(tr("申報編號（可留空）", "Accession (optional)"), key="mh_13f_number")
            if accession:
                params["accession"] = accession.strip()
        if name in ("us_sip_1m", "us_sip_30m"):
            sess = st.selectbox(
                tr("交易時段", "Session"), ["rth", "pre", "post", "all"], key=form_key + "_sess"
            )
            if sess != "all":
                params["session"] = sess
        with st.container(horizontal=True, vertical_alignment="bottom"):
            params["limit"] = st.selectbox(
                tr("最多顯示", "Max rows"),
                [30, 100, 500, 1000, 5000],
                index=3 if is_roster or name in ("universe", "roster_prices") else 1,
                key=form_key + "_limit",
                width=150,
            )
            submit = st.form_submit_button(
                tr("查詢本機資料", "Search local data"), type="primary", icon=":material/search:"
            )
    last_key = "mh_last"
    token = (str(client.data_dir()), tuple(sorted({t["version"] for t in tables.values()})))
    if submit:
        st.session_state[last_key] = (form_key, params, token)
    cached = st.session_state.get(last_key)
    if cached and cached[0] == form_key and cached[1] == params and cached[2] == token:
        try:
            with st.spinner(tr("讀取已保存的資料…", "Reading stored data…")):
                result = _cached_query(params, *token)
            _show_table(result, tr)
        except (ValueError, OSError) as e:
            st.warning(
                tr("查詢未完成，請核對資料範圍。", "Check the query and data coverage.")
                + " "
                + str(e)[:200]
            )


@st.cache_data(show_spinner=False, ttl=300, max_entries=4)
def _health(location, versions):
    return client.profile()


def _coverage(db, tr):
    try:
        with st.spinner(tr("核對各市場覆蓋與缺口…", "Computing market coverage…")):
            p = _health(str(client.data_dir()), tuple(sorted(db["batches"].values())))
    except (OSError, ValueError) as e:
        st.warning(tr("未能載入覆蓋統計。", "Coverage summary unavailable.") + " " + str(e)[:130])
        return
    if p.get("outdated"):
        st.warning(
            tr("以下核對仍沿用較早來源，建議重建。", "These comparisons use earlier source versions.")
            + " "
            + ", ".join(sorted(p["outdated"]))
        )
    checks = []

    def line(label, value, limit):
        checks.append(
            {
                tr("範圍", "Scope"): label,
                tr("覆蓋", "Coverage"): value,
                tr("要留意的地方", "Limitations"): limit,
            }
        )

    if p.get("sina_us"):
        r = p["sina_us"][0]
        line(
            tr("新浪美股日線", "Sina US daily") + " · " + r["last_day"],
            f"{r['latest']:,} / {r['ids']:,}",
            tr(
                f"最近 20 個可比日有 {r['recent_match']:,} 個代號通過核對，{r['review']:,} 個代號有差異。",
                f"{r['recent_match']:,} symbols match over the last 20 common sessions. {r['review']:,} need review.",
            ),
        )
    if p.get("members"):
        r = p["members"][0]
        line(
            tr("美股成分股日線 · 2016 年起", "US member-days since 2016"),
            f"{r['priced']:,} / {r['stock_days']:,}",
            tr(
                f"{r['missing']:,} 個缺價或零成交量的股票交易日",
                f"{r['missing']:,} absent or zero-volume observations",
            ),
        )
    if p.get("independent"):
        r = p["independent"][0]
        line(
            tr("富途與 SIP 逐日覆核", "Futu and SIP sessions"),
            f"{r['passed']:,} / {r['sessions']:,}",
            tr(
                f"{r['passed_ids']:,} 個代號至少有一天通過。僅供事後檢查，不可作為盤中訊號。",
                f"{r['passed_ids']:,} tickers with validated sessions. Ex-post diagnostics only.",
            ),
        )
    if p.get("repair"):
        r = p["repair"][0]
        line(
            tr("舊分時缺口覆核", "Historical gaps"),
            f"{r['close_check']:,} / {r['n']:,}",
            tr(
                f"{r['complete']:,} 天完整，分母包括缺少時段的記錄。收市價為同源核對。",
                f"{r['complete']:,} complete. Close comparison uses the same vendor.",
            ),
        )
    if p.get("financials"):
        r = p["financials"][0]
        metrics = p.get("xbrl", [r])[0]["with_metrics"]
        line(
            tr("目前股票池財報", "Current issuer facts"),
            f"{r['with_facts']:,} / {r['ids']:,}",
            tr(
                f"{metrics:,} 個代號有標準化指標，各公司覆蓋期間不同。",
                f"{metrics:,} tickers have normalized fields. Periods differ.",
            ),
        )
    for r in p.get("ndx", []):
        line(
            "NDX · " + ("floyds1995" if r["provider"] == "auto" else "thuningxu"),
            f"{r['agree']:,} / {r['covered']:,}",
            tr(
                f"{r['disagree']} 天與 Winter 不一致，另有 {r['n'] - r['covered']} 天超出範圍。",
                f"{r['disagree']} differ from Winter, {r['n'] - r['covered']} beyond coverage.",
            ),
        )
    if p.get("managers"):
        r = p["managers"][0]
        line(
            tr("13F 申報核對", "13F reconciliation"),
            f"{r['matched']:,} / {r['filings']:,}",
            tr(
                "筆數與總額同時符合的申報。仍需檢查單位及修訂版本。",
                "Line counts and values agree. Verify units and amendments.",
            ),
        )
    if p.get("hongkong"):
        r = p["hongkong"][0]
        line(
            tr("港股最後報價日", "Hong Kong latest day") + " · " + r["last_day"],
            f"{r['last_count']:,} / {r['ids']:,}",
            tr(
                "按各來源最後一筆計算。停牌及跨來源差異請分開核對。",
                "Latest price seen in any source. Review halts and conflicts.",
            ),
        )
    for key, market in (("us_latest", tr("美股", "US")), ("hk_latest", tr("港股", "HK"))):
        if p.get(key):
            r = p[key][0]
            line(
                market + tr("同日收市比較", " paired closes") + " · " + r["last_day"],
                f"{r['close_match']:,} / {r['observations']:,}",
                tr(
                    f"收市差在 0.1% 內。{r['single_source']:,} 筆單一來源，{r['review']:,} 筆超限。",
                    f"Close gap ≤10 bp. {r['single_source']:,} single source. {r['review']:,} over threshold.",
                ),
            )
    if checks:
        st.dataframe(checks, hide_index=True, height=38 + 35 * len(checks))
    st.download_button(
        tr("下載覆蓋統計", "Save coverage report"),
        json.dumps(p, ensure_ascii=False, indent=2),
        file_name="winter-coverage.json",
        mime="application/json",
        on_click="ignore",
    )
    st.divider()


def _summary(db, tr):
    tables = db["tables"]
    items = []
    for key, t in sorted(tables.items()):
        items.append(
            {
                tr("資料", "Dataset"): _choice(key, tr),
                tr("來源", "Provider"): t["provider"],
                tr("筆數", "Rows"): t["rows"],
                tr("最早", "Start"): t["start"],
                tr("最晚", "End"): t["end"],
                tr("表名", "ID"): key,
                tr("版本", "Version"): t["version"][:12],
            }
        )
    all_bytes = sum(t["bytes"] for t in tables.values())
    with st.container(horizontal=True):
        st.metric(tr("目前資料表", "Installed tables"), len(tables), border=True)
        st.metric(tr("正使用的檔案", "Active files"), f"{all_bytes / 2**30:.2f} GiB", border=True)
        st.metric(tr("最近入庫（UTC）", "Last update (UTC)"), db.get("updated_at", "—")[:10], border=True)
    if tables:
        _coverage(db, tr)
    st.markdown("**" + tr("完整目錄", "All datasets") + "**")
    st.caption(
        tr(
            "日期欄反映每張表的內容，財報按報告期或申報日列示。不同股票的最後可用日期可能不同。",
            "Dates describe the data in each table. A report period can precede the filing. Coverage differs by ticker.",
        )
    )
    st.dataframe(items, hide_index=True, height=383)
    if tables:
        st.download_button(
            tr("下載資料目錄", "Save catalog"),
            csv_bytes(items),
            file_name="winter-catalog.csv",
            mime="text/csv",
            icon=":material/download:",
            on_click="ignore",
        )
    st.markdown("**" + tr("核對資料完整性", "Check stored files") + "**")
    st.caption(
        tr(
            "重算目前檔案及入庫憑證的 SHA-256，並逐表比對行數。只讀取本機資料。",
            "Recompute file and receipt digests and compare table counts. This check stays local.",
        )
    )
    if st.button(tr("開始完整核對", "Verify all tables"), icon=":material/verified:", key="mh_verify"):
        try:
            with st.spinner(tr("正在核對…", "Verifying…")):
                checked = client.refresh("verify")
            st.success(
                tr(
                    f"{len(checked)} 張資料表的雜湊和筆數吻合。",
                    f"{len(checked)} tables passed file and row checks.",
                )
            )
        except (OSError, ValueError) as e:
            st.error(tr("核對未通過。", "Verification failed.") + " " + str(e)[:200])
    with st.expander(tr("研究部門與實驗室用法", "Using the research tools")):
        st.caption(
            tr(
                "啟用自主研究後，可在對話指定「數據中心」。研究實驗室須指定日期區間。",
                "With autonomous research enabled, request market hub data. Include dates for the lab.",
            )
        )
        st.code(
            tr(
                "數據中心 AAPL 季度營收\n數據中心 NVDA Form 4\n數據中心 13F 0001067983 持股變化\n數據中心 0700.HK\n數據中心 2025-07-16 NDX 成分",
                "market hub AAPL quarterly revenue\nmarket hub NVDA Form 4\nmarket hub 13F 0001067983 changes\nmarket hub 0700.HK\nmarket hub NDX 2025-07-16",
            ),
            language=None,
        )
        st.code(
            "研究實驗室 數據中心行情 歷史成分 auto:NDX 多空動能 AAPL MSFT 從 2025-01-02 至 2025-05-30",
            language=None,
        )
        st.code(
            "研究實驗室 數據中心行情 雙源覆核 5分鐘 多空動能 ADBE MRVL 從 2026-06-30 至 2026-07-06",
            language=None,
        )


def _run(task, tr, **kwargs):
    try:
        with st.spinner(tr("正在核對來源和建立版本…", "Checking inputs and building a version…")):
            v = client.refresh(task, **kwargs)
        st.session_state.pop("mh_last", None)
        count = v.get("rows")
        st.success(
            (
                tr(f"已匯入 {count:,} 筆。", f"Imported {count:,} records.")
                if count
                else tr("已重新讀取本機快照。", "Local snapshots reloaded.")
            )
            + tr(" 請回到資料查詢查看。", " Return to Search to inspect the data.")
        )
        skipped = list(v.get("errors", {})) + v.get("missing", [])
        if skipped:
            st.warning(
                tr("這些代號未取得新資料。", "No new data for these symbols.") + " " + ", ".join(skipped)
            )
        if v.get("earlier_end"):
            st.info(
                tr(
                    "最後報價早於所選截止日，請查閱實際日期。",
                    "Last price precedes the selected end. Check the actual dates.",
                )
                + " "
                + ", ".join(v["earlier_end"])
            )
        if v.get("capped"):
            st.warning(tr("已達取樣筆數上限。", "The event cap was reached."))
    except (ValueError, OSError) as e:
        st.error(tr("更新未完成。", "Update incomplete.") + " " + str(e)[:180])


def _symbols(text):
    return list(dict.fromkeys(s.upper() for s in re.split(r"[\s,，]+", text) if s))


def _updates(tr):
    ready = client.status()
    today = datetime.now(UTC).date()
    st.caption(
        tr(
            "只在按下更新時連接所選來源。此頁不接收密碼或金鑰，也不會傳送委託。",
            "Only the selected action connects to its source. No passwords, API keys or orders are entered here.",
        )
    )
    st.markdown(
        "**" + tr("Winter 本機行情和財務證據", "Winter market snapshots and financial evidence") + "**"
    )
    if st.button(
        tr("讀取最新已保存快照", "Reload saved snapshots"),
        disabled=not ready["worker"],
        icon=":material/sync:",
        key="mh_local",
    ):
        _run("local", tr)
    st.divider()
    st.markdown("**" + tr("港股日線", "Hong Kong daily prices") + "**")
    st.caption(
        tr(
            "每次最多 32 個代號。以本地時間傍晚 5 時為當天收錄界線，無報價的日期留空。",
            "Up to 32 symbols. Same-day updates after 17:00 Hong Kong time. Missing days remain empty.",
        )
    )
    now_hk = datetime.now(ZoneInfo("Asia/Hong_Kong"))
    past_hk = now_hk.date() - timedelta(days=int(now_hk.hour < 17))
    hk_feed = st.radio(
        tr("港股來源", "HK feed"),
        ["akshare", "tencent_hk"],
        horizontal=True,
        key="mh_feed_hk",
        format_func=lambda t: "AKShare" if t == "akshare" else tr("騰訊財經", "Tencent Finance"),
    )
    if hk_feed == "tencent_hk":
        st.caption(
            tr(
                "限港股對照名單中的代號，單次最多一年。兩個來源各自保存。",
                "Comparison universe only. Up to one year. Sources are stored separately.",
            )
        )
    with st.form("mh_ak"):
        text = st.text_input(tr("股票代號", "Tickers"), "0700.HK, 9988.HK, 0388.HK", key="mh_ak_tickers")
        a, b = st.columns(2)
        start = a.date_input(
            tr("由", "Start"), past_hk - timedelta(days=100), max_value=past_hk, key="mh_ak_a"
        )
        end = b.date_input(tr("至", "End"), past_hk, max_value=past_hk, key="mh_ak_b")
        save = st.form_submit_button(
            tr("更新港股日線", "Refresh daily prices"),
            disabled=not (
                ready["akshare"] if hk_feed == "akshare" else ready["online"] and ready["worker"]
            ),
            icon=":material/download:",
            type="primary",
        )
        if save:
            codes = [
                s[:-3].zfill(4) + ".HK" if re.fullmatch(r"[0-9]{1,5}\.HK", s) else s for s in _symbols(text)
            ]
            _run(hk_feed, tr, symbols=codes, start=str(start), end=str(end))
    if not ready["akshare"]:
        st.caption(
            tr("目前環境未開放 AKShare 更新。", "AKShare updates are unavailable in this environment.")
        )
    st.divider()
    st.markdown("**AKShare · " + tr("新浪美股日線", "Sina US daily") + "**")
    st.caption(
        tr(
            "每次最多 32 個代號，限美東前一日或更早。資料會與 Winter 已存收市價分開顯示。",
            "Up to 32 US tickers. Prior New York dates only. Compare with Winter prices by day.",
        )
    )
    with st.form("mh_us_sina"):
        tickers = st.text_input(tr("美股代號", "US tickers"), "AAPL, MSFT, QQQ", key="mh_us_ticks")
        last_us = datetime.now(ZoneInfo("America/New_York")).date() - timedelta(days=1)
        a, b = st.columns(2)
        first = a.date_input(
            tr("由", "From"), last_us - timedelta(days=45), max_value=last_us, key="mh_us_from"
        )
        last = b.date_input(tr("至", "Through"), last_us, max_value=last_us, key="mh_us_to")
        if st.form_submit_button(tr("更新美股日線", "Refresh US prices"), disabled=not ready["akshare"]):
            _run("sina_us", tr, symbols=_symbols(tickers), start=str(first), end=str(last))
    st.divider()
    st.markdown("**Alpaca · " + tr("美股行情", "US market data") + "**")
    if ready["alpaca"]:
        method = st.radio(
            tr("查詢方式", "Method"),
            ["history", "latest", "stream"],
            horizontal=True,
            format_func=lambda k: {
                "history": tr("歷史 SIP", "Historical SIP"),
                "latest": tr("IEX 最新報價", "Latest IEX"),
                "stream": tr("IEX 短時取樣", "IEX sample"),
            }[k],
        )
        with st.form("mh_alpaca"):
            txt = st.text_input(tr("美股代號", "US tickers"), "AAPL, MSFT", key="mh_alpaca_ticks")
            args = dict(mode=method, symbols=_symbols(txt))
            if method == "history":
                a, b, c = st.columns(3)
                args["interval"] = a.selectbox(tr("週期", "Interval"), ["1d", "1m", "5m"])
                args["start"] = str(
                    b.date_input(tr("美東起始日", "From (ET)"), today - timedelta(days=10), key="mh_ap_a")
                )
                args["end"] = str(
                    c.date_input(
                        tr("已結束的美東日期", "Last finished day (ET)"),
                        today - timedelta(days=2),
                        key="mh_ap_b",
                    )
                )
            if method == "stream":
                args["seconds"] = st.slider(tr("取樣秒數", "Seconds"), 2, 120, 10)
            st.caption(
                tr(
                    "IEX 僅涵蓋單一交易所，請核對報價時間。SIP 歷史價格未復權。",
                    "IEX covers a single venue. Check quote time. SIP prices are unadjusted.",
                )
            )
            if st.form_submit_button(tr("取得行情樣本", "Capture market data")):
                _run("alpaca", tr, **args)
    else:
        st.caption(
            tr(
                "未啟用直連。歷史 SIP 封存仍可查詢。日後可在本機環境配置 Paper 市場數據金鑰。",
                "Direct access is off. The SIP archive is available. Configure paper market data credentials locally when ready.",
            )
        )
    st.markdown("**SEC EDGAR · EdgarTools**")
    if ready["edgar"]:
        with st.form("mh_sec"):
            kind = st.selectbox(tr("申報類別", "Filing type"), ["companyfacts", "form4", "13f"])
            cik = st.text_input(tr("公司或機構 CIK", "Issuer or manager CIK"), max_chars=10)
            st.caption(
                tr(
                    "Form 4 及 13F 每次取回最新一份。直接查詢將向 SEC 提供已配置的聯絡資料。",
                    "Requests the latest Form 4 or 13F. SEC will receive the configured contact identity.",
                )
            )
            if st.form_submit_button(tr("直接向 SEC 讀取", "Fetch from SEC")):
                _run("edgar", tr, kind=kind, cik=cik.strip())
    else:
        st.caption(
            tr(
                "未設定 SEC 請求聯絡資料。仍可查閱已保存的公開鏡像及本機申報資料。",
                "SEC request identity is unset. Public archives and stored filings are available.",
            )
        )


def render(tr):
    st.subheader(tr("金融數據中心", "Market data"))
    st.caption(
        tr(
            "研究專用 · 日線、分時、成分股與申報共用同一份本機資料。回測保留缺口，兩個模擬帳戶的成交規則維持原狀。",
            "For research. Local quotes, constituents and filings share a catalog. Missing observations stay missing. Paper execution remains unchanged.",
        )
    )
    try:
        db = client.inventory()
    except (OSError, ValueError, KeyError):
        st.error(
            tr(
                "無法讀取資料目錄，請先核對安裝檔案。",
                "Unable to read the data catalog. Verify the installation.",
            )
        )
        return
    pages = {
        "explore": tr("資料查詢", "Search"),
        "directory": tr("統一目錄", "Directory"),
        "research": tr("本機研究", "Local research"),
        "gaps": tr("補查缺項", "Fill gaps"),
        "guidance": tr("指引核對", "Guidance"),
        "coverage": tr("覆蓋與核對", "Coverage and checks"),
        "updates": tr("更新來源", "Update sources"),
    }
    if (client.data_dir() / "fusion/manifest.json").is_file():
        pages["fusion"] = tr("美股融合庫", "US fusion")
    page = st.segmented_control(
        tr("功能", "View"),
        list(pages),
        format_func=pages.get,
        default="explore",
        required=True,
        key="mh_page",
        label_visibility="collapsed",
    )
    if page in {"directory", "research", "gaps", "guidance"}:
        from . import research_ui
        research_ui.render(page, tr)
    elif page == "fusion":
        from . import fusion_ui
        fusion_ui.render(tr)
    elif page == "explore":
        explorer(db["tables"], tr)
    elif page == "coverage":
        _summary(db, tr)
    else:
        _updates(tr)
