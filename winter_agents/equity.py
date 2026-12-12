"""Single-company research using dated issuer records and explicitly identified listings."""
from contextlib import closing
from datetime import date, datetime, time
from functools import lru_cache
import json
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace
from urllib.error import URLError
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .output_language import source_quote, wording
from early_winter_news.analyzer import ENTITY_TO_TICKER
from early_winter_news.entities import normalize_ticker

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / "engine/memory_training/private"
HK = ZoneInfo("Asia/Hong_Kong")
_INVESTMENT = re.compile(
    r"買入|买入|買點|买点|賣出|卖出|賣點|卖点|持有|加倉|加仓|減倉|减仓|增持|減持|减持|"
    r"看好|看淡|目標價|目标价|股價|股价|估值|值不值得|值得.{0,4}[買买賣卖投]|"
    r"[可該该應应][以不否該该不]*[買买賣卖]|[能想][買买賣卖]|[貴贵便宜]了?[嗎吗]|"
    r"\b(?:buy|sell|hold|worth\s+(?:buying|selling|holding|investing)|bullish|bearish|undervalued|overvalued|valuation|price target)\b",
    re.I)
_CODE = re.compile(
    r"(?<![a-zA-Z0-9])(?:(?i:(?:HK(?:EX)?|SEHK|HKG)[.:]\s*\d{1,5}|\d{1,6}\.(?:HK|SH|SS|SZ)|\$[A-Z][A-Z.\-]{0,9})|"
    r"[A-Za-z][A-Za-z.\-]{0,7}|\d{5,6})(?![a-zA-Z0-9])", re.ASCII)
_NON_STOCKS = {"A1", "A3", "A5", "AI", "HK", "HKD", "USD", "ETF", "PE", "EPS", "RSI", "IPO",
               "Q1", "Q2", "Q3", "Q4", "I", "A", "XLE", "XLK", "SPY", "QQQ", "TLT", "SMH",
               "XLF", "XLI", "XLV", "XLP", "XLY", "XLC", "XLU", "XLB", "XLRE"}


def is_investment_question(question):
    return bool(_INVESTMENT.search(question))


def _issuer_rows():
    for path in (
        ROOT / "engine/modules/news/data/sec_universe.json",
        ROOT / "engine/modules/news/config/sec_universe.json",
    ):
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))["members"]
    from .investment_research import _ISSUERS
    # A clean installation can still identify the companies covered by the research desk.
    rows = [{"symbol": symbol, "name": name, "cik": cik} for symbol, (_, cik, _, name) in _ISSUERS.items()]
    _, cik, _, name = _ISSUERS["GOOGL"]
    rows.append({"symbol": "GOOG", "name": name, "cik": cik})
    return rows


@lru_cache(maxsize=1)
def _catalogue():
    records = json.loads((ROOT / "config/equity_evidence.json").read_text(encoding="utf-8"))["issuers"]
    by_symbol = {}
    names = {}
    for row in _issuer_rows():
        name, symbol = row["name"].strip(), row["symbol"]
        by_symbol[symbol] = {"name": name}
        if len(name) >= 4:
            names[name] = symbol
    for alias, symbol in ENTITY_TO_TICKER.items():
        if symbol not in _NON_STOCKS:
            names[alias] = symbol
            by_symbol.setdefault(symbol, {"name": symbol})
    for row in records:
        for symbol in row["listings"]:
            by_symbol[symbol] = row
            names[symbol.split(".")[0].zfill(5)] = symbol
        for alias in row["aliases"]:
            names[alias] = row["listings"][0]
    # Match whole English names/identifiers. Chinese questions need no spaces.
    aliases = sorted(names, key=len, reverse=True)
    pattern = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(a) for a in aliases) + r")(?![a-z0-9])", re.I | re.ASCII)
    return by_symbol, {k.casefold(): v for k, v in names.items()}, pattern


def equity_candidates(question):
    """An explicit share class takes priority over the same issuer's default listing."""
    from .hk_issuers import lookup_names, lookup_symbol
    by_symbol, aliases, pattern = _catalogue()
    # In Chinese the market qualifier is commonly attached directly to the issuer.
    name_query = re.sub(r"(?<=[\u3400-\u9fff])(?=[AH]股)", " ", question, flags=re.I)
    found = {aliases[m.group().casefold()] for m in pattern.finditer(name_query)}
    found.update(symbol for symbol, _ in lookup_names(question))
    if re.search(r"(?:人民[幣币]|RMB)\s*(?:櫃[台檯]|柜台|counter)", question, re.I):
        found = {s for s in found if s.startswith("8") and s.endswith(".HK")}
        if not found:
            return set()
    explicit = set()
    hk_number = re.search(r"(?:港股|香港上市)\s*[：:]?\s*(\d{1,5})(?!\d)", question)
    if not hk_number:
        hk_number = re.fullmatch(r"\s*(0\d{3,4})\s*[。？?]?", question)
    if hk_number:
        qualified = normalize_ticker("HK:" + hk_number[1])
        if lookup_symbol(qualified):
            explicit.add(qualified)
    english_subject = re.search(r"\bis\s+([a-z]{2,5})\s+(?:worth|a\s+(?:good\s+)?buy|"
                                r"under(?:valued|priced)|over(?:valued|priced))\b", question, re.I | re.ASCII)
    if english_subject and english_subject[1].upper() in by_symbol:
        explicit.add(english_subject[1].upper())
    for token in _CODE.findall(question):
        symbol = normalize_ticker(token)
        if token.startswith("$") or symbol.endswith((".HK", ".SZ", ".SH")) or (
                symbol in by_symbol and (token.isupper() or token.casefold() == question.strip().casefold())):
            if symbol not in _NON_STOCKS:
                explicit.add(symbol)
        elif token.isdigit() and token in aliases:
            explicit.add(aliases[token])
        elif token.casefold() in aliases:
            continue
        elif token.isdigit() and len(token) == 5:
            hk_symbol = normalize_ticker("HK:" + token)
            if lookup_symbol(hk_symbol):
                explicit.add(hk_symbol)
        elif re.fullmatch(r"[A-Z]{2,5}", token) and re.fullmatch(r"[A-Z]{2,5}", question.strip()):
            if symbol not in _NON_STOCKS:
                explicit.add(symbol)
    # Alias references to the same issuer should not change the explicitly named market.
    if len(explicit) == 1:
        picked = next(iter(explicit))
        alternatives = set(by_symbol.get(picked, {}).get("listings", [picked]))
        if found <= alternatives:
            return {picked}
    if len(found) == 1 and not explicit and re.search(r"A股|上海|科[創创]板|滬股|沪股", question, re.I):
        issuer = by_symbol.get(next(iter(found)), {})
        return {s for s in issuer.get("listings", []) if s.endswith((".SH", ".SZ"))}
    return found | explicit


def equity_subject(question):
    candidates = equity_candidates(question)
    return next(iter(candidates)) if len(candidates) == 1 else None


def short_subject(question):
    return bool(re.fullmatch(r"[\w .&$-]{1,36}[？?。]?", question.strip())) and not re.search(
        r"行業|行业|板[塊块]|市[場场]|[產产]能|收益率|利率|供需|需求|供[應应]|[營营]收|指[數数]|"
        r"宏[觀观]|油[價价]|利差|通[脹胀]|[經经][濟济]|\b(?:sector|industry|inflation|capacity|demand)\b",
        question, re.I)


def _cutoff(value):
    raw = str(value)
    if len(raw) == 10:
        return datetime.combine(date.fromisoformat(raw), time.max, HK)
    stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("研究截止時間必須包括時區。")
    return stamp


def _research_sources(symbol, cutoff, news_urls=()):
    from .department_sources import _public_url
    receipts = {}
    for path in sorted((PRIVATE / "weekly_research_source_cache").glob(f"*/{symbol}.json"), reverse=True):
        for row in json.loads(path.read_text(encoding="utf-8")).get("records", []):
            if (row.get("symbol") != symbol or row.get("source_type") != "company_filing" or
                    not row.get("url", "").startswith("https://") or not row.get("summary")):
                continue
            if all(_cutoff(row[k]) <= cutoff for k in ("published_at", "retrieved_at")):
                receipts[row["id"]] = {"id": row["id"], "title": row["title"], "url": row["url"],
                                       "date": row["published_at"][:10], "text": row["summary"]}
    path = PRIVATE / "research.sqlite3"
    if not path.exists():
        return list(receipts.values())[:2]
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            "SELECT body_json FROM research_sources WHERE julianday(available_at) <= julianday(?) "
            "AND julianday(published_at) <= julianday(?) ORDER BY julianday(published_at) DESC",
            (cutoff.isoformat(), cutoff.isoformat()))
        for (body,) in rows:
            record = json.loads(body)
            entities = record.get("entities", [])
            if not any(ent.upper() == symbol or equity_subject(ent) == symbol for ent in entities if isinstance(ent, str)):
                continue
            if not record.get("url", "").startswith(("https://", "http://")) or not record.get("text"):
                continue
            if any(record.get(k) and _cutoff(record[k]) > cutoff for k in ("captured_at", "ingested_at")):
                continue
            receipts[record["id"]] = {"id": record["id"], "title": record["title"], "url": record["url"],
                                      "date": record["published_at"][:10], "text": record["text"][:320]}
    ordered = sorted(receipts.values(), key=lambda r: r["date"], reverse=True)
    selected = ordered[:2]
    if news_urls:
        selected.extend(r for r in ordered[2:] if _public_url(r["url"]) in news_urls)
    return selected[:4]


def _quote(symbol, cutoff, archived):
    """Prefer a recent archived close. A current public quote lookup only sends the exchange ticker."""
    from early_winter.weekly_market_data import _read_public, _yahoo_series

    yahoo = symbol.replace(".SH", ".SS") if symbol.endswith(".SH") else (
        symbol if symbol.endswith((".HK", ".SZ")) else symbol.replace(".", "-"))
    now = datetime.now(HK)
    day = cutoff.astimezone(HK).date()
    saved = PRIVATE / "sector_price_cache" / (yahoo + ".json")
    url = "https://finance.yahoo.com/quote/" + quote(yahoo, safe="") + "/history/"
    def read_chart(raw, captured):
        block = raw["chart"]["result"][0]
        meta = block["meta"]
        if meta.get("instrumentType") != "EQUITY" or not meta.get("currency"):
            return None
        levels = _yahoo_series(raw, SimpleNamespace(symbol=yahoo))
        # Without an exchange-close timestamp, exclude the capture date's possibly unfinished bar.
        exchange_zone = ZoneInfo(meta["exchangeTimezoneName"])
        before = min(captured, cutoff).astimezone(exchange_zone).date()
        sessions = [d for d, close in levels.items() if d < before and close > 0]
        if not sessions:
            return None
        session = max(sessions)
        return {"id": f"PRICE-{symbol}-{session}", "title": f"{symbol} 歷史收市行情",
                "date": session.isoformat(), "url": url, "symbol": symbol, "currency": meta["currency"],
                "close": levels[session], "captured_at": captured.isoformat()}
    fallback = archived
    try:
        if saved.is_file():
            raw = json.loads(saved.read_text(encoding="utf-8"))
            captured = _cutoff(raw["earlywinter_capture"]["captured_at"])
            if captured <= cutoff:
                local = read_chart(raw, captured)
                if local and (not fallback or local["date"] > fallback["date"]):
                    fallback = local
        if (fallback and (day - date.fromisoformat(fallback["date"])).days <= 1) or day != now.date() or now > cutoff:
            return fallback
        endpoint = "https://query1.finance.yahoo.com/v8/finance/chart/" + quote(yahoo, safe="") + "?interval=1d&range=1mo"
        fresh = read_chart(json.loads(_read_public(endpoint, 4)), now)
        if fresh and (not fallback or fresh["date"] > fallback["date"]):
            return fresh
    except (OSError, ValueError, IndexError, TypeError, KeyError, URLError):
        pass
    return fallback


def _prior_guidance_check(name, filing, cutoff):
    """Use the original research engine to check issuer, basis, sources and release order."""
    from early_winter.research_valuation import compare_expectations

    prior = filing.get("previous_guidance")
    if not prior:
        return None
    meta = {"company": name, "metric": "gross_margin", "basis": "consolidated IFRS",
            "period": filing["period"], "unit": "ratio"}

    def observation(record, percentage):
        return {**meta, "value": percentage / 100, "source_ids": [record["id"]],
                "evidence_quote": record["margin_quote"]}

    low, high = prior["gross_margin_pct"]
    spec = {**meta, "actual": {**observation(filing, filing["gross_margin_pct"]),
                               "reported_at": filing["available_at"]},
            "benchmarks": [{"kind": "company_guidance", "issued_at": prior["available_at"],
                            "range": {"low": observation(prior, low), "high": observation(prior, high)}}]}
    sources = [{**row, "published_at": row["available_at"], "text": row["margin_quote"]} for row in (filing, prior)]
    return compare_expectations(spec, sources, cutoff.isoformat())


def _rolling_eps(earnings):
    profits = earnings["profit_attributable_usd_million"]
    shares = earnings["weighted_basic_shares_million"]
    if len(profits) != 4 or len(shares) != 4 or any(count <= 0 for count in shares):
        return None
    return sum(profit / count for profit, count in zip(profits, shares))


def _valuation_bridge(earnings, price, comparison, evidence, output_language="zh-Hant"):
    """Keep one share class and one TTM EPS methodology across both valuation dates."""
    t = wording(output_language)
    eps = _rolling_eps(earnings)
    if eps is None or eps <= 0:
        return []
    fx_low, fx_high = 7.75, 7.85
    fx_mid = (fx_low + fx_high) / 2
    pe = price["close"] / (eps * fx_mid)
    evidence.extend((earnings["earlier_filing"], {
        "id": "HKMA-USD-HKD", "title": t("金管局聯繫匯率制度 · 兌換保證區間", "HKMA linked exchange rate system · Convertibility undertakings"),
        "url": "https://www.hkma.gov.hk/eng/key-functions/money/linked-exchange-rate-system/"}))
    text = [t(f"**現價買到多少盈利？** {price['date']} 收市 HKD {price['close']:,.2f}。"
            f"{earnings['periods'][0]} 至 {earnings['periods'][-1]} 每季歸母盈利除以該季加權普通股數，"
            f"四季合計每股約 {eps:.4f} 美元。用聯繫匯率區間 {fx_low}–{fx_high} 換算，"
            f"往績市盈率約 {price['close'] / (eps * fx_high):.1f}–{price['close'] / (eps * fx_low):.1f} 倍。",
              f"**Earnings behind the current price.** The closing price on {price['date']} was HKD {price['close']:,.2f}. Dividing each quarter’s attributable profit by its weighted average share count from {earnings['periods'][0]} to {earnings['periods'][-1]} gives total EPS of approximately US${eps:.4f}. Using the linked exchange-rate range of {fx_low}–{fx_high} implies a trailing P/E of {price['close'] / (eps * fx_high):.1f}–{price['close'] / (eps * fx_low):.1f}×.")]
    if comparison:
        old_eps = _rolling_eps(comparison)
        if old_eps and old_eps > 0:
            old_price = comparison["price"]
            old_pe = old_price["close"] / (old_eps * fx_mid)
            evidence.extend(dict(r, date=r["available_at"][:10]) for r in (old_price, comparison["earlier_filing"]))
            text.append(t(f"**同一股份的前後對照。** {old_price['available_at'][:10]} 收市 HKD {old_price['close']:.2f}，"
                        f"當時已公布的四季每股盈利為 {old_eps:.4f} 美元。固定用 7.80 換算，"
                        f"兩個時點的市盈率由 {old_pe:.1f} 倍變成 {pe:.1f} 倍。"
                        f"期間股價變動 {100 * (price['close'] / old_price['close'] - 1):+.1f}%，"
                        f"滾動四季每股盈利變動 {100 * (eps / old_eps - 1):+.1f}%。"
                        "這兩個觀察點可以拆解盈利與價格的影響，較長週期的合理倍數仍需另行估計。",
                          f"**Comparison for the same share class.** At the {old_price['available_at'][:10]} close of HKD {old_price['close']:.2f}, published trailing EPS was US${old_eps:.4f}. Holding FX at 7.80, P/E moved from {old_pe:.1f}× to {pe:.1f}×. Price changed {100 * (price['close'] / old_price['close'] - 1):+.1f}%, versus {100 * (eps / old_eps - 1):+.1f}% for rolling four-quarter EPS. A fair multiple over a longer cycle still needs a separate assessment."))
    # Round down to the previous five-turn interval for a transparent compression stress.
    stress = 5 * (int(pe / 5) - 1) if pe >= 10 else pe * 0.8
    if stress > 0:
        required_eps = price["close"] / (fx_mid * stress)
        text.append(t(f"**盈利要增長多少，才承受得起估值下調？** 假設一年後市場只給 {stress:g} 倍往績市盈率，"
                    f"匯率維持 7.80，不計股息，維持 HKD {price['close']:.2f} 需要每股盈利約"
                    f" {required_eps:.4f} 美元，較目前高 {100 * (required_eps / eps - 1):.1f}%。"
                    f"若每股盈利持平，同一假設對應的價格跌幅約 {100 * (1 - stress / pe):.1f}%。"
                    "上述倍數是壓力測試的假設。",
                      f"**Multiple-compression stress test.** At an assumed trailing P/E of {stress:g}× in one year and an exchange rate of 7.80, EPS would need to reach US${required_eps:.4f} ({100 * (required_eps / eps - 1):.1f}% higher) to sustain HKD {price['close']:.2f}, excluding dividends. With flat EPS, the implied price decline would be {100 * (1 - stress / pe):.1f}%."))
    return text


def company_report(question, symbol, as_of, progress, *, output_language="zh-Hant", news_handoff=None):
    t = wording(output_language)
    from .a1 import _digest
    from .hk_issuers import lookup_symbol
    from .equity_fundamentals import cached_fundamentals
    from .department_sources import _public_url
    cutoff = _cutoff(as_of)
    name = _catalogue()[0].get(symbol, {}).get("name") or (lookup_symbol(symbol) if symbol else None) or symbol
    identification = f"{name}（{symbol}）" if name != symbol else symbol
    evidence = []
    facts = []
    if symbol:
        progress(t(f"A1 正在核對 {identification} 的公司披露、交易市場和資料日期", f"A1 is checking issuer disclosures, trading venue and dates for {identification}."))
        company = _catalogue()[0].get(symbol, {})
        reports = [r for r in company.get("disclosures", []) if _cutoff(r["available_at"]) <= cutoff]
        filing = max(reports, key=lambda r: r["available_at"], default=None)
        if filing:
            evidence.append(dict(filing, date=filing["available_at"][:10]))
            growth = 100 * (filing["revenue_million"] / filing["prior_quarter_revenue_million"] - 1)
            margin = filing["gross_margin_pct"]
            low, high = filing["next_quarter_margin_pct"]
            sales_low, sales_high = filing["next_quarter_revenue_growth_pct"]
            revenue = (t(f"{filing['revenue_million'] / 100:,.2f} 億美元", f"US${filing['revenue_million']:,.1f} million") if filing["currency"] == "USD" else
                       t(f"{filing['revenue_million']:,.1f} 百萬 {filing['currency']}", f"{filing['currency']} {filing['revenue_million']:,.1f} million"))
            operating = (t(f"**季度經營表現。** {filing['period']}營收 {revenue}，按季 {growth:+.1f}%。"
                         f"毛利率由 {filing['prior_quarter_margin_pct']:.1f}% 變為 {margin:.1f}%。",
                           f"**Quarterly operations.** Revenue for {filing['period']} was {revenue}, {growth:+.1f}% quarter over quarter. Gross margin moved from {filing['prior_quarter_margin_pct']:.1f}% to {margin:.1f}%."))
            if "capacity_utilization_pct" in filing:
                operating += (t(f"同期產能利用率由 {filing['prior_capacity_utilization_pct']:.1f}%"
                              f" 變為 {filing['capacity_utilization_pct']:.1f}%。",
                                f" Capacity utilization moved from {filing['prior_capacity_utilization_pct']:.1f}% to {filing['capacity_utilization_pct']:.1f}%."))
            guidance = _prior_guidance_check(name, filing, cutoff)
            if guidance:
                check = guidance["comparisons"][0]
                prior = filing["previous_guidance"]
                evidence.append(dict(prior, date=prior["available_at"][:10]))
                if check["status"] == "above":
                    operating += (t(f"公司在 {prior['available_at'][:10]} 給出的毛利率指引上限為"
                                  f" {100 * check['high']:g}%，實際超出 {100 * (guidance['actual'] - check['high']):.1f} 個百分點。",
                                f" Actual gross margin exceeded the upper end of the {prior['available_at'][:10]} guidance range ({100 * check['high']:g}%) by {100 * (guidance['actual'] - check['high']):.1f} percentage points."))
            facts.append(operating)
            gross_actual = filing.get("gross_profit_million")
            if gross_actual:
                guided_low = filing["revenue_million"] * (1 + sales_low / 100) * low / 100
                guided_high = filing["revenue_million"] * (1 + sales_high / 100) * high / 100
                gross_change_low = 100 * (guided_low / gross_actual - 1)
                gross_change_high = 100 * (guided_high / gross_actual - 1)
                facts.append(t(f"**下一季的關鍵是毛利額。** 按管理層的收入增幅 {sales_low}%–{sales_high}%"
                             f" 和毛利率 {low}%–{high}% 交叉計算，區間兩端對應毛利約 "
                             f"{guided_low:,.1f}–{guided_high:,.1f} 百萬 {filing['currency']}，本季為 "
                             f"{gross_actual:,.1f} 百萬。對應的按季變化為 {gross_change_low:+.1f}% 至 "
                             f"{gross_change_high:+.1f}%。從毛利推算歸母每股盈利，還須考慮營運開支、稅項及少數股東損益。",
                               f"**Next quarter’s gross profit.** Management’s {sales_low}%–{sales_high}% revenue growth and {low}%–{high}% margin guidance imply {filing['currency']} {guided_low:,.1f}–{guided_high:,.1f} million of gross profit, against {gross_actual:,.1f} million this quarter ({gross_change_low:+.1f}% to {gross_change_high:+.1f}% sequentially). Translating gross profit into attributable EPS also requires assumptions for operating expenses, taxes and minority interests."))
                midpoint_growth = (sales_low + sales_high) / 2
                break_even_margin = 100 * gross_actual / (filing["revenue_million"] * (1 + midpoint_growth / 100))
                if break_even_margin > high:
                    facts.append(t(f"**偏樂觀的情境。** 若收入按指引中點增長 {midpoint_growth:g}%，"
                                 f"毛利率達到約 {break_even_margin:.1f}% 就能維持本季毛利額，"
                                 f"只需比指引上限再高 {break_even_margin - high:.1f} 個百分點。"
                                 "下次業績應先檢查毛利能否越過這道門檻，再看改善是否流到普通股股東。",
                                f"**Upside scenario.** At midpoint revenue growth of {midpoint_growth:g}%, gross margin would need to reach {break_even_margin:.1f}% to sustain current gross profit, {break_even_margin - high:.1f} percentage points above the guidance ceiling. Check gross profit and its conversion into earnings attributable to ordinary shareholders at the next release."))
        leads = {_public_url(row["url"]) for row in news_handoff["sources"]} if news_handoff else set()
        history = _research_sources(symbol, cutoff, leads)
        valuation = cached_fundamentals(symbol, cutoff, output_language="en") if output_language == "en" else cached_fundamentals(symbol, cutoff)
        if valuation:
            history.append(valuation)
        evidence.extend(history)
        for source in history:
            body = source["text"]
            if output_language == "en" and source is not valuation:
                body = "Original source excerpt:\n\n" + source_quote(body)
            facts.append(f"{source['date']} · {source['title']}\n\n{body}")
        snapshots = [dict(v, date=v["available_at"][:10]) for v in company.get("valuations", [])
                     if v["symbol"] == symbol and _cutoff(v["available_at"]) <= cutoff]
        price = _quote(symbol, cutoff, max(snapshots, key=lambda v: v["date"], default=None))
        if price:
            evidence.append(price)
        earnings = filing.get("trailing_earnings") if filing else None
        recent_filing = filing and (cutoff.date() - date.fromisoformat(filing["available_at"][:10])).days <= 110
        if recent_filing and earnings and price and price["currency"] == "HKD" and filing["currency"] == "USD":
            eligible = [row for row in company.get("prior_multiple_observations", [])
                        if row["symbol"] == symbol and row["price"]["currency"] == price["currency"]
                        and row["later_filing_id"] in {s["id"] for s in evidence}
                        and row["price"]["available_at"][:10] < price["date"]
                        and _cutoff(row["earlier_filing"]["available_at"]) <= _cutoff(row["price"]["available_at"])]
            prior = max(eligible, key=lambda r: r["price"]["available_at"], default=None)
            facts.extend(_valuation_bridge(earnings, price, prior, evidence, output_language))
        elif price:
            facts.append(t(f"{price['date']} 的已核實收市價為 {price['currency']} {price['close']:,.2f}。", f"The verified closing price on {price['date']} was {price['currency']} {price['close']:,.2f}."))
        if recent_filing and price and (cutoff.date() - date.fromisoformat(price["date"])).days <= 7:
            margin_view = (t("低於本季實績，收入增長之下仍有毛利率回落的風險", "below the current quarter’s actual margin, leaving downside risk despite revenue growth") if high < margin else
                           t("高於本季實績，仍須觀察能否兌現", "above the current quarter’s margin and still to be achieved") if low > margin else t("涵蓋本季實績，盈利彈性仍待觀察", "around the current quarter’s margin, leaving the earnings response uncertain"))
            summary = (t(f"{identification} 暫列觀察。公司預期下一季收入按季增長 {sales_low}% 至 {sales_high}%，"
                       f"但毛利率指引{margin_view}。",
                         f"Keep {identification} on the watchlist. The company guides for sequential revenue growth of {sales_low}%–{sales_high}%, with gross-margin guidance {margin_view}."))
            if gross_actual and guided_high < gross_actual:
                summary = (t(f"以 {price['date']} 收市價 {price['currency']} {price['close']:.2f} 評估，"
                           f"我把{identification}暫列觀察。即使下季收入和毛利率同時達到公司指引上限，"
                           f"推算毛利額仍較本季低 {abs(gross_change_high):.1f}%。"
                           "買入的理由需要建立在公司再度超越指引，或盈利在更後的季度加速。",
                             f"At the {price['date']} close of {price['currency']} {price['close']:.2f}, keep {identification} on the watchlist. Even at the top of both revenue and margin guidance, gross profit would decline {abs(gross_change_high):.1f}% sequentially. The upside case requires another guidance beat or an earnings acceleration in later quarters."))
            facts.append(t(f"**什麼會讓我改判？** 若收入增幅達到 {sales_high}% 或以上、毛利率超過 {high}%，"
                         "而歸母每股盈利同步上升，我會重新評估買入的回報空間。"
                         f"若收入增幅跌穿 {sales_low}% 或毛利率低於 {low}%，"
                         "即使股價回落，也要先調低盈利假設，再檢視估值。",
                           f"**What would change the view?** Revisit the upside if revenue grows at least {sales_high}%, gross margin exceeds {high}%, and attributable EPS rises. If revenue growth falls below {sales_low}% or margin drops below {low}%, revise the earnings assumptions before reconsidering valuation."))
        elif valuation:
            summary = (t(f"{identification} 暫列觀察。下列估值採用分析師預測，每股盈利修訂與估值倍數須一併判讀。"
                       "目前還欠同業與公司自身歷史估值的比較，買入的安全邊際仍待確認。",
                         f"Keep {identification} on the watchlist. The valuation below uses analyst forecasts. Assess EPS revisions together with valuation multiples. Peer and historical comparisons are still needed to establish a margin of safety."))
        elif history:
            summary = (t(f"{identification} 暫列觀察。已找到與這家公司直接相關的資料，日期和內容列在下方。"
                       "仍要用近期每股盈利、現價及同業估值交叉核對，才有根據判斷買入價。",
                         f"Keep {identification} on the watchlist. The dated, company-specific evidence follows. Cross-check the latest EPS, price and peer multiples before assessing a purchase price."))
        else:
            summary = (t(f"{identification} 的證據暫時不足。"
                       "需要能對應同一股份的近期業績、估值與比較基準，才足以評估現價的安全邊際。",
                         f"Evidence for {identification} is insufficient. Recent earnings, valuation and a comparable benchmark for the same share class are needed to judge the margin of safety."))
    else:
        summary = (t("這一輪未能確定單一標的。若要評估個股，請提供公司的交易所和股號，例如「中芯國際 0981.HK」；"
                   "若想研究行業或市場主題，請說明想比較的指標或範圍。",
                     "I could not identify one instrument. For a company, give its exchange and ticker, such as SMIC (0981.HK). For a sector or market theme, specify the scope or comparison you want."))
    result = {"type": "report", "title": t(f"{identification or '個股'}投資研究", f"{identification or 'Equity'} investment research"), "question": question,
              "summary": summary, "markdown": "\n\n".join([summary, *facts]), "as_of": str(as_of),
              "company_name": name or "", "symbol": symbol, "source_mode": "company_research",
              "status": "partial_evidence" if evidence else "insufficient_evidence",
              "evidence": [dict(e, sha256=_digest(e)) for e in evidence], "evidence_ids": [e["id"] for e in evidence],
              "hypothesis": None}
    if output_language == "en":
        result["output_language"] = output_language
    if news_handoff:
        archive = {_public_url(item.get("url")): item["id"] for item in evidence if item.get("url")}
        matches = [{"news_id": row["id"], "report_evidence_id": archive[url]}
                   for row in news_handoff["sources"] if (url := _public_url(row["url"])) and url in archive]
        result["news_crosscheck"] = {"news_job_id": news_handoff["job_id"], "source_count": len(news_handoff["sources"]),
                                     "matching_urls": matches}
        result["markdown"] += "\n\n" + t(
            f"新聞收集經理交來 {len(news_handoff['sources'])} 份來源，其中 {len(matches)} 份網址與本報告的已存證據相符。",
            f"The News Collection Manager supplied {len(news_handoff['sources'])} sources. "
            f"{len(matches)} URLs matched the archived evidence in this report.")
    result["revision_id"] = _digest(result)
    result["id"] = "A1-" + result["revision_id"][:20]
    return result
