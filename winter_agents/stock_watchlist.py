"""Local stock discovery from dated issuer results. No model or network calls."""
from datetime import datetime, timedelta, timezone
import json
import math
import re

from . import a1, news_signal_events
from .equity import HK, _cutoff
from .equity_fundamentals import cached_fundamentals
from .investment_research import EVENT_TYPE
from .output_language import wording


_MARKETS = {
    "US": r"美股|美國|美国|\bU\.?S\.?\b|\bUnited States\b|\bAmerican\b",
    "HK": r"港股|香港|Hong Kong|\bHK\b",
    "CN": r"[Aa]股|中國內地|中国内地|中國|中国|滬股|沪股|深股|\bChina\b|mainland",
    "other": r"歐洲|欧洲|歐股|欧股|英股|日股|日本|韓股|韩股|印度|台股|臺股|台灣|臺灣|台湾|新加坡|加股|加拿大|澳股|澳洲|European?|Japan(?:ese)?|Taiwan|Korea|India|Canada|Australia|Singapore|\bUK\b",
}


def _reported_events(cutoff, sectors):
    end = cutoff.astimezone(timezone.utc)
    start = end - timedelta(days=90)
    try:
        rows = news_signal_events.collect_events(start.date().isoformat(), end.date().isoformat(),
                                                observed_until=end.isoformat(), use_model=False)
    except (ValueError, OSError):
        return []
    # Repeated captures of an issuer release belong to the same financial period.
    by_symbol = {}
    for row in rows:
        symbol, period, metric = row.get("symbol"), row.get("period"), row.get("event_type")
        change = row.get("observed_pct")
        if (not symbol or not period or type(change) not in (float, int) or not math.isfinite(change)
                or metric not in ("monthly_net_sales_yoy", "quarterly_revenue_yoy", EVENT_TYPE)
                or (sectors and row.get("sector_etf") not in sectors)):
            continue
        released, available = _cutoff(row["published_at"]), _cutoff(row["available_at"])
        if start <= released <= available <= end:
            by_symbol.setdefault(symbol, []).append(row)
    output = []
    for symbol, rows in by_symbol.items():
        latest = max(rows, key=lambda r: (_cutoff(r["published_at"]), r["evidence_id"]))
        same_period = [r for r in rows if (r["period"], r["event_type"]) == (latest["period"], latest["event_type"])]
        values = [r["observed_pct"] for r in same_period]
        if min(values) <= 0 or max(values) - min(values) > 0.55:
            continue
        previous = max((r for r in rows if r["period"] != latest["period"] and
                        r["event_type"] == latest["event_type"] and _cutoff(r["published_at"]) < _cutoff(latest["published_at"])),
                       key=lambda r: _cutoff(r["published_at"]), default=None)
        output.append((latest, previous))
    return output


def _source(row):
    return dict(id=row["evidence_id"], title=row["title"], url=row["url"], date=row["published_at"],
                available_at=row["available_at"], symbol=row["symbol"], publisher=row["publisher"])


def _us_candidates(cutoff, sectors, language):
    t = wording(language)
    for row, previous in _reported_events(cutoff, sectors):
        symbol = row["symbol"]
        monthly = row["event_type"] == "monthly_net_sales_yoy"
        measure = t("月度淨銷售額", "monthly net sales") if monthly else t("季度營收", "quarterly revenue")
        value = row["observed_pct"]
        view = t(f"{row['period']} 的{measure}按年增加 {value:g}%。",
                 f"{row['period']} {measure} increased {value:g}% year over year.")
        sources = [_source(row)]
        if previous:
            prior = previous["observed_pct"]
            view += t(f" 上一次保存的可比公告為 {previous['period']}，當期按年增幅 {prior:g}%。",
                      f" The previous comparable release in the archive, {previous['period']}, recorded {prior:g}% year-over-year growth.")
            sources.append(_source(previous))
        check = (t("下次月報須核對同店銷售，並用季報的毛利率確認銷售增長能否改善盈利。",
                   "Check comparable-store sales in the next release and quarterly gross margin to see whether sales growth translates into earnings.")
                 if monthly else t("下一季須核對毛利、自由現金流與收入指引，評估增長能否轉為可持續盈利。",
                                   "Check gross profit, free cash flow and revenue guidance next quarter to assess how much growth reaches earnings."))
        valuation = cached_fundamentals(symbol, cutoff, output_language=language)
        if valuation and _cutoff(valuation["available_at"]) >= cutoff - timedelta(days=90):
            sources.append(dict(valuation, symbol=symbol, publisher="Yahoo Finance"))
            view += " " + valuation["text"]
        yield dict(symbol=symbol, date=row["published_at"], view=view, check=check, sources=sources)


def _listing_candidates(cutoff, sectors, markets, language):
    t = wording(language)
    path = a1.INSTALL / "config/equity_evidence.json"
    if not path.is_file():
        return
    for issuer in json.loads(path.read_text(encoding="utf-8"))["issuers"]:
        # The local issuer catalogue currently has no verified sector classification.
        if sectors:
            continue
        listings = [s for s in issuer["listings"] if (
            (s.endswith(".HK") and "HK" in markets) or (s.endswith((".SH", ".SZ")) and "CN" in markets))]
        if not listings:
            continue
        recent = [r for r in issuer.get("disclosures", []) if cutoff - timedelta(days=90)
                  <= _cutoff(r["available_at"]) <= cutoff and r.get("url")]
        if not recent:
            continue
        filing = max(recent, key=lambda r: _cutoff(r["available_at"]))
        sales, prior = filing.get("revenue_million"), filing.get("prior_quarter_revenue_million")
        if not (isinstance(sales, (float, int)) and isinstance(prior, (float, int)) and sales > prior > 0):
            continue
        symbol = listings[0]
        date = filing["available_at"]
        growth = 100 * (sales / prior - 1)
        view = t(f"{issuer['name']}披露，季度收入 {sales:,.1f} 百萬{filing['currency']}，按季增加 {growth:.1f}%。",
                 f"{issuer['name']} reported quarterly revenue of {filing['currency']} {sales:,.1f} million, up {growth:.1f}% sequentially.")
        margin = filing.get("gross_margin_pct")
        guide = filing.get("next_quarter_margin_pct")
        if margin is not None and guide:
            view += t(f" 本季毛利率 {margin:g}%，下一季公司指引為 {guide[0]:g}% 至 {guide[1]:g}%。",
                      f" Gross margin was {margin:g}%, against next-quarter guidance of {guide[0]:g}% to {guide[1]:g}%.")
        src = dict(id=filing["id"], title=filing["title"], url=filing["url"], date=date,
                   available_at=date, symbol=symbol, publisher=issuer["name"])
        yield dict(symbol=symbol, date=date, view=view, sources=[src],
                   check=t("用下一季毛利率及每股盈利核對增收能否改善股東回報，並核對這個上市股別的最新估值。",
                           "Recheck gross margin and EPS next quarter, and verify the valuation of this specific share class."))


def discover(question, as_of, language):
    cutoff = min(_cutoff(as_of), datetime.now(HK))
    markets = {name for name, pattern in _MARKETS.items() if re.search(pattern, question, re.I)}
    if not markets:
        markets = {"US", "HK", "CN"}
    sectors, _ = a1._tokens(question)
    if re.search(r"科技股|半[導导][體体]|semiconductors?", question, re.I):
        sectors.add("XLK")
    rows = list(_us_candidates(cutoff, sectors, language)) if "US" in markets else []
    rows.extend(_listing_candidates(cutoff, sectors, markets, language))
    return sorted(rows, key=lambda r: (_cutoff(r["date"]), r["symbol"]), reverse=True)[:5]


def local_stock_report(question, as_of, language):
    t = wording(language)
    rows = discover(question, as_of, language)
    evidence = [s for r in rows for s in r["sources"]]
    symbols = ", ".join(r["symbol"] for r in rows)
    summary = (t(f"可列入研究名單的個股有 {symbols}。以下按公告日期排列。",
                 f"The local equity watchlist contains {symbols}, ordered by disclosure date.")
               if rows else t("在指定範圍內，近 90 天的本機公司資料未能核實有正增長的營收或銷售候選。",
                              "No positive revenue or sales growth candidate could be verified in local issuer records for the requested scope over the last 90 days."))
    sections = [summary]
    for row in rows:
        sections.append(f"**{row['symbol']} · {row['date'][:10]}**  \n{row['view']} {row['check']}")
        sections.append(" · ".join(f"[{s['title']}]({s['url']})" for s in row["sources"]))
    sections.append(t("範圍為研究截止日前 90 天內已收錄並有數據可核對的公司公告。這個篩選比較營收或銷售增長，未作全市場排名。現價、同業估值及風險仍需核對，才足以判斷買入條件。",
                      "Coverage is limited to locally archived, verifiable issuer releases published and available in the 90 days through the research cutoff. This revenue and sales growth screen has limited market coverage. Current prices, peer valuations and risks still need checking before establishing entry conditions."))
    result = dict(type="report", source_mode="stock_discovery", title=t("個股研究名單", "Equity research watchlist"),
                  question=question, as_of=as_of, summary=summary, markdown="\n\n".join(sections),
                  status="partial_evidence" if rows else "insufficient_evidence", hypothesis=None,
                  evidence=evidence, evidence_ids=[s["id"] for s in evidence], output_language=language)
    revision = a1._digest(result)
    return dict(result, id="A1-" + revision[:20], revision_id=revision)
