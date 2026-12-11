"""Compose a reproducible weekly research baseline from dated observations."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import math
import re
from statistics import median
from urllib.parse import urlsplit

from .weekly_language import chinese, english, language_text, market_text, gap_text


SECTOR_ETFS = frozenset("XLB XLC XLE XLF XLI XLK XLP XLRE XLU XLV XLY".split())
ASSET_LABELS = {
    "equity": "股票", "equities": "股票", "index": "股票指數", "sector": "行業",
    "rates": "利率", "rate": "利率", "credit": "信用", "fx": "外匯",
    "commodity": "商品", "commodities": "商品", "volatility": "波動率",
}
BP_UNITS = {"bp", "bps", "basis points", "基點"}
PCT_UNITS = {"%", "pct", "percent", "percentage", "百分比"}


def _day(value):
    return date.fromisoformat(str(value)[:10])


def _text(value, limit=700):
    return " ".join(str(value or "").split())[:limit]


def _escape(value):
    return re.sub(r"([\\`*_{|}\[\]<>])", r"\\\1", _text(value, 2500))


def _url(value):
    value = str(value or "")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme in {"https", "http"} and parsed.hostname
                and not parsed.username and not parsed.password and not re.search(r"[\s()<>\\]", value)):
            return value
    except ValueError:
        pass
    return ""


def _stamp(value):
    if not value:
        return None
    raw = str(value)
    if len(raw) == 10:
        return datetime.combine(_day(raw), time.max, timezone.utc)
    stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("timestamp requires timezone")
    return stamp.astimezone(timezone.utc)


def _market_rows(packet, end):
    selected, skipped, symbols, ids = [], [], set(), set()
    monday = end - timedelta(days=4)
    for raw in packet.get("observations", ()):
        symbol = _text(raw.get("symbol"), 40)
        try:
            first, last = _day(raw["start_date"]), _day(raw["end_date"])
            if not (monday - timedelta(days=7) <= first < monday and monday <= last <= end):
                raise ValueError("different week")
            numbers = {}
            for key in ("value", "previous", "change"):
                if isinstance(raw[key], bool):
                    raise ValueError("boolean observation")
                numbers[key] = float(raw[key])
                if not math.isfinite(numbers[key]):
                    raise ValueError("invalid number")
            identifier = _text(raw["id"], 120)
            if not identifier or not symbol or not _text(raw.get("source")):
                raise ValueError("missing provenance")
            if symbol in symbols or identifier in ids:
                raise ValueError("duplicate series")
            unit = _text(raw["change_unit"], 40)
            if not unit or not _text(raw["unit"]) or not _text(raw["metric"]):
                raise ValueError("missing observation basis")
            if unit.lower() in BP_UNITS:
                unit = "bp"
                calculated = (numbers["value"] - numbers["previous"]) * 100
            elif unit.lower() in PCT_UNITS:
                unit = "%"
                if numbers["previous"] <= 0:
                    raise ValueError("unusable percentage denominator")
                calculated = (numbers["value"] / numbers["previous"] - 1) * 100
            else:
                calculated = numbers["change"]
            if not math.isclose(numbers["change"], calculated, rel_tol=.0001, abs_tol=.011):
                raise ValueError("reported move conflicts with underlying levels")
            row = {**raw, **numbers, "id": identifier, "symbol": symbol, "label": _text(raw.get("label") or symbol, 150),
                   "kind": "market", "asset_class": _text(raw["asset_class"], 80).lower(),
                   "change_unit": unit, "source": _text(raw["source"], 180), "source_url": _url(raw.get("source_url")),
                   "start_date": first.isoformat(), "end_date": last.isoformat()}
        except (KeyError, ValueError, TypeError, OverflowError):
            skipped.append(symbol or "未具名序列")
            continue
        selected.append(row)
        symbols.add(symbol)
        ids.add(identifier)
    return selected, skipped


def _news_rows(sources, end, cutoff, ids):
    seen_urls, selected = set(), []
    start = datetime.combine(end - timedelta(days=6), time.min, timezone.utc)
    for item in sources:
        try:
            published = _stamp(item.get("published_at"))
            available = _stamp(item.get("available_at")) or published
            if not published or not start <= published <= cutoff or not available or available > cutoff:
                continue
        except (ValueError, TypeError, OverflowError):
            continue
        url = _url(item.get("url") or item.get("source_url"))
        title = _text(item.get("title"), 240)
        if not url or not title or url in seen_urls:
            continue
        identifier = _text(item.get("id"), 120)
        if not identifier or identifier in ids:
            identifier = "news-" + hashlib.sha256(url.encode()).hexdigest()[:14]
        if identifier in ids:
            continue
        ids.add(identifier)
        seen_urls.add(url)
        selected.append({"id": identifier, "kind": "news", "title": title,
                         "label": title, "summary": _text(item.get("summary") or item.get("excerpt"), 500),
                         "source": _text(item.get("publisher") or item.get("source") or urlsplit(url).hostname, 150),
                         "source_url": url, "url": url, "published_at": published.isoformat(),
                         "available_at": available.isoformat(), "origin_id": _text(item.get("origin_id") or url, 500),
                         "acquisition": _text(item.get("acquisition") or "local_news_archive", 120),
                         "retrieved_at": _text(item.get("retrieved_at"), 120)})
    selected.sort(key=lambda row: (row["published_at"], row["id"]), reverse=True)
    return selected


def _number(n, digits=2):
    return f"{n:,.{digits}f}".rstrip("0").rstrip(".")


def _quote(row, key):
    return _number(row[key], 4 if _category(row) == "fx" else 2)


def _change(n, unit, tr=chinese):
    suffix = tr(" 個基點", " bp") if unit == "bp" else unit
    return f"{n:+,.2f}".rstrip("0").rstrip(".") + suffix


def _move(row, tr=chinese):
    return _change(row["change"], row["change_unit"], tr)


def _refs(ids):
    return "〔" + "、".join(_escape(i) for i in ids) + "〕"


def _category(row):
    key = row["asset_class"]
    if row["symbol"] in SECTOR_ETFS:
        return "sector"
    if key in {"equities", "stock", "equity_index", "equity_etf"}:
        return "equity"
    if key == "rate":
        return "rates"
    if key == "commodities":
        return "commodity"
    return key


def _same_window(a, b):
    return (a["start_date"], a["end_date"], a["change_unit"]) == (b["start_date"], b["end_date"], b["change_unit"])


def _same_price_basis(a, b):
    # Called only for US-listed USD equity proxies. Both changes use their own
    # denominator; an index in points and an ETF in USD have comparable price changes.
    return _same_window(a, b) and a["change_unit"] == "%" and a.get("metric") == b.get("metric")


def _theme(key, kind, title, judgment, alternative, next_check, rows, priority):
    return {"id": key, "kind": kind, "title": title, "judgment": judgment, "alternative": alternative,
            "next_check": next_check, "evidence_ids": [r["id"] for r in rows], "priority": priority}


def _compare_equities(rows, tr=chinese):
    by_symbol = {r["symbol"]: r for r in rows}
    benchmarks = [by_symbol[s] for s in ("SPY", "VOO", "IVV", "^GSPC", "SP500") if s in by_symbol]
    pairs = []
    for row in rows:
        if row["symbol"] not in SECTOR_ETFS | {"IWM", "RSP", "QQQ", "DIA", "^RUT", "^NDX"}:
            continue
        standard = next((r for r in benchmarks if _same_price_basis(row, r)), None)
        if standard:
            pairs.append((row["change"] - standard["change"], row, standard))
    if not pairs:
        return None, None
    gap, candidate, benchmark = max(pairs, key=lambda p: (abs(p[0]), p[1]["symbol"]))
    label, base = candidate["label"], benchmark["label"]
    direction = tr("領先", " outperformed ") if gap > 0 else tr("落後", " underperformed ") if gap < 0 else tr("持平於", " matched ")
    title = f"{label}{direction}{base}" + (tr(f" {_number(abs(gap))} 個百分點", f" by {_number(abs(gap))} percentage points") if gap else "")
    judgment = (tr(f"{label}本週變動 {_move(candidate)}，{base}為 {_move(benchmark)}。"
                f"在有相同報價口徑及起迄日的 {len(pairs)} 組美股比較中，兩者差距的絕對值最大。", f"{label} moved {_move(candidate, tr)} this week against {_move(benchmark, tr)} for {base}. This was the largest absolute gap across {len(pairs)} US equity comparisons with matching price conventions and dates."))
    alternative = tr("行業權重和少數成分股的大幅變動都可能拉開差距。單週相對表現無法辨認盈利趨勢。", "Sector weights and sharp moves in a few constituents can widen the gap. One week of relative performance cannot establish an earnings trend.")
    check = tr(f"比較{label}與大盤的等權重表現、成分股盈利預測修訂和估值，再判斷差距是否獲基本面支持。", f"Compare equal-weight returns, earnings revisions and valuations for {label} and the broad market.")
    theme = _theme("us-equity-relative", "relative_performance", title, judgment, alternative, check,
                   [candidate, benchmark], abs(gap) / 2)
    if not gap:
        return theme, None
    lead = {"title": tr(f"{label}相對{base}的定價是否合理？", f"Is {label} reasonably priced relative to {base}?"), "symbol": candidate["symbol"],
            "benchmark": benchmark["symbol"], "status": "research_lead", "status_label": tr("優先核查", "Priority review"),
            "thesis": judgment, "pricing": tr("已量得相對價格變動。尚待同口徑盈利修訂與估值比較，才能判斷預期是否已反映。", "The relative price move is observable. Comparable earnings revisions and valuations are needed to assess what prices already reflect."),
            "catalyst": tr("下一批成分股業績與指引，並在下一個週末重算相對表現。", "Watch the next earnings and guidance releases, then recalculate relative performance at the next weekly close."),
            "invalidation": tr("若差距能由行業權重及少數成分股解釋，撤回廣泛重估的假說。", "Reconsider a broad repricing if sector weights and a few constituents explain the gap."),
            "horizon": tr("下一期週報與下一輪業績", "Next weekly report and earnings cycle"), "evidence_ids": theme["evidence_ids"]}
    return theme, lead


def _yield_curve(rows, tr=chinese):
    by_symbol = {r["symbol"]: r for r in rows}
    short = next((by_symbol[s] for s in ("DGS2", "US2Y", "^UST2Y") if s in by_symbol), None)
    long = next((by_symbol[s] for s in ("DGS10", "US10Y", "^TNX") if s in by_symbol), None)
    if not short or not long or not _same_window(short, long) or short["change_unit"] != "bp":
        return None
    spread = 100 * (long["value"] - short["value"])
    shift = long["change"] - short["change"]
    word = tr("擴闊", "widened") if shift > 0 else tr("收窄", "narrowed") if shift < 0 else tr("持平", "was unchanged")
    title = tr("美債十年減兩年期限利差", "US 10-year minus 2-year Treasury spread ") + word + (tr(f" {_number(abs(shift))} 個基點", f" by {_number(abs(shift))} bp") if shift else "")
    return _theme("us-yield-curve", "yield_curve", title,
                  tr(f"兩年期收益率變動 {_move(short)}，十年期變動 {_move(long)}，期末十年減兩年利差為 {_change(spread, 'bp')}。", f"The 2-year yield moved {_move(short, tr)} and the 10-year yield moved {_move(long, tr)}. The closing 10-year minus 2-year spread was {_change(spread, 'bp', tr)}."),
                  tr("短端政策預期與長端期限溢價都會影響曲線，兩個期限的收市讀數不足以歸因。", "Both policy expectations at the short end and the long-end term premium affect the curve. Two closing yields cannot establish attribution."),
                  tr("對照同期政策利率期貨、通脹預期與實質收益率，判斷哪一端驅動變化。", "Compare policy-rate futures, inflation expectations and real yields to identify the source of the move."), [short, long], abs(shift) / 12)


def _asset_context(category, tr=chinese):
    if category in {"equity", "sector", "index"}:
        return (tr("盈利變化、估值調整或少數成分股均可能驅動價格。", "Earnings, valuations or concentrated constituent moves could explain the price change."), tr("核對行業貢獻、等權重表現及盈利預測的修訂。", "Check sector contributions, equal-weight performance and earnings revisions."))
    if category == "credit":
        return (tr("信用工具的價格亦受存續期與流動性影響。", "Credit prices also reflect duration and liquidity."), tr("按同期限國債比較信用利差，再檢查發行與違約資料。", "Compare spreads against duration-matched Treasuries and check issuance and default data."))
    if category == "rates":
        return (tr("通脹、實質利率與政策預期均可能影響名義收益率。", "Inflation, real rates and policy expectations all affect nominal yields."), tr("比較其他期限及實質收益率，檢查整條曲線。", "Check other maturities and real yields across the curve."))
    if category == "commodity":
        return (tr("供需、貨幣與期貨換月都可能改變報價。", "Supply, demand, currency moves or contract rolls can affect the quote."), tr("核對庫存、同商品不同交割月和相關生產商指引。", "Review inventories, adjacent futures contracts and producer guidance."))
    if category == "fx":
        return (tr("利差、資金流與風險需求都可能改變匯率。", "Interest differentials, flows and demand for risk can move exchange rates."), tr("對照兩地利差及其他交叉匯率，確認變動範圍。", "Compare bilateral interest differentials and other crosses to assess the breadth of the move."))
    return (tr("單一序列只顯示價格或指標變化。", "A single series measures a change in a price or indicator."), tr("核對同類可比指標及下一期公布，檢驗本週變化能否延續。", "Compare similar indicators and the next release to test whether the move persists."))


def _past_moves(row):
    values = {}
    for point in row.get("history", ()):
        try:
            day, value = _day(point["date"]), float(point["value"])
            if day <= _day(row["start_date"]) and math.isfinite(value):
                values[day] = value
        except (KeyError, ValueError, TypeError):
            continue
    dates = sorted(values)
    moves = []
    for start, end in zip(dates, dates[1:]):
        if not 4 <= (end - start).days <= 10:
            continue
        old, new = values[start], values[end]
        if row["change_unit"] == "bp":
            moves.append((new - old) * 100)
        elif row["change_unit"] == "%" and old > 0:
            moves.append((new / old - 1) * 100)
    return moves


def _asset_themes(rows, tr=chinese):
    grouped = defaultdict(list)
    for r in rows:
        grouped[(_category(r), r["change_unit"])].append(r)
    result = []
    for (category, unit), group in grouped.items():
        # Prefer moves unusually large for this market. Rare/short series
        # use an editorial scale, so bps never compete numerically with %.
        scale = 20 if unit == "bp" else {"commodity": 5, "fx": 1.5, "sector": 3, "volatility": 12}.get(category, 3)
        def attention(item):
            past = _past_moves(item)
            baseline = median(map(abs, past)) if len(past) >= 4 else 0
            return abs(item["change"]) / (baseline or scale) if unit in {"%", "bp"} else 0
        row = max(group, key=lambda r: (attention(r), r["symbol"]))
        alt, followup = _asset_context(category, tr)
        judgment = (tr(f"{row['label']}由 {_quote(row, 'previous')} 變為 {_quote(row, 'value')} {row['unit']}，"
                    f"{row['start_date']} 至 {row['end_date']} 變動 {_move(row)}。", f"{row['label']} moved from {_quote(row, 'previous')} to {_quote(row, 'value')} {row['unit']} between {row['start_date']} and {row['end_date']}, a change of {_move(row, tr)}."))
        previous = _past_moves(row)
        if len(previous) >= 4:
            baseline = median(map(abs, previous))
            unit_name = tr(" 個基點", " bp") if unit == "bp" else unit
            judgment += tr(f"此前 {len(previous)} 個可比星期的變動絕對值中位數為 {_number(baseline)}{unit_name}。", f" The median absolute move over the previous {len(previous)} comparable weeks was {_number(baseline)}{unit_name}.")
        result.append(_theme(f"series-{row['symbol']}", "asset_move", tr(f"{row['label']}本週 {_move(row)}", f"{row['label']}: {_move(row, tr)} this week"),
                             judgment, alt, followup, [row], attention(row)))
    return result


def _cross_asset(rows, tr=chinese):
    """A joint observation can motivate a question without asserting a cause."""
    by_symbol = {r["symbol"]: r for r in rows}
    stock = next((by_symbol[s] for s in ("^GSPC", "SPY") if s in by_symbol), None)
    bond = by_symbol.get("DGS2")
    if not stock or not bond or stock["change_unit"] != "%" or bond["change_unit"] != "bp":
        return None
    if (stock["start_date"], stock["end_date"]) != (bond["start_date"], bond["end_date"]):
        return None
    price = tr("上升", "rose") if stock["change"] > 0 else tr("下跌", "fell") if stock["change"] < 0 else tr("持平", "was flat")
    rate = tr("上升", "rose") if bond["change"] > 0 else tr("下跌", "fell") if bond["change"] < 0 else tr("持平", "was flat")
    if stock["change"] > 0 and bond["change"] > 0:
        reading = tr("股票在短端收益率上行時仍走高，僅靠短端借貸成本下降難以解釋本週股市反彈。", "Stocks gained as short-term yields rose. Lower short-term borrowing costs alone cannot explain the rally.")
    elif stock["change"] < 0 and bond["change"] < 0:
        reading = tr("短端收益率回落時股市仍下跌，可進一步檢查增長預期轉弱是否抵銷較低折現率的支持。", "Stocks fell even as short-term yields declined. Check whether weaker growth expectations offset lower discount rates.")
    else:
        reading = tr("股價與短端利率的組合值得與政策預期對照；單週價格無法確定兩者的因果關係。", "Compare these moves with policy expectations. One week of prices cannot establish causality.")
    return _theme("us-stocks-short-rates", "cross_asset", tr(f"{stock['label']}{price}，美國兩年期收益率{rate}", f"{stock['label']} {price} and the US 2-year yield {rate}"),
                  tr(f"同一對收市日，{stock['label']}變動 {_move(stock)}，兩年期國債收益率變動 {_move(bond)}。", f"Across the same closing dates, {stock['label']} moved {_move(stock, tr)} and the 2-year Treasury yield moved {_move(bond, tr)}. ")
                  + reading,
                  tr("若指數表現集中在少數公司，這個組合可以源於個別業績消息。", "If the index move was concentrated in a few companies, their earnings news could account for it."),
                  tr("將等權與市值加權指數並排，再比對當週政策利率預期和盈利修訂。", "Compare equal-weight and capitalization-weighted indices against policy expectations and earnings revisions."), [stock, bond],
                  min(abs(stock["change"]) / 2, abs(bond["change"]) / 15) + .4)


def _regional_dispersion(rows, tr=chinese):
    indices = [r for r in rows if r["symbol"] in {"^GSPC", "^HSI", "^N225", "^STOXX50E"}
               and r["metric"] == "close" and r["change_unit"] == "%"]
    pairs = [(a["change"] - b["change"], a, b) for a in indices for b in indices
             if a["change"] > b["change"] and _same_window(a, b)]
    if not pairs:
        return None
    gap, strong, weak = max(pairs, key=lambda p: (p[0], p[1]["symbol"]))
    if gap < .01:
        return None
    same = (strong["change"] > 0) == (weak["change"] > 0)
    view = tr("表現幅度不同", "moved by different amounts") if same else tr("走勢分歧", "moved in opposite directions")
    return _theme("regional-dispersion", "regional_equities",
                  tr(f"{strong['label']}與{weak['label']}{view}，本幣漲跌幅相差 {_number(gap)} 個百分點", f"{strong['label']} and {weak['label']} {view}, a local-currency gap of {_number(gap)} percentage points"),
                  tr(f"{strong['label']}本週 {_move(strong)}，{weak['label']}為 {_move(weak)}。兩者是本週同起迄日的"
                  "區域代表指數中差距最大的一組。按各地本幣計價，同一市場敘事難以概括兩地的價格表現。", f"{strong['label']} moved {_move(strong, tr)} and {weak['label']} moved {_move(weak, tr)}. These benchmarks had the largest gap among regional indices with matching dates, measured in their local currencies."),
                  tr("指數行業權重、匯率及兩地收市時間不同，可能放大表面差異，尚不能推論資金從一地流往另一地。", "Sector weights, currency movements and different closing times can affect this comparison. It does not establish cross-border fund flows."),
                  tr("比較兩地相同行業的漲跌與盈利預測，並換算共同貨幣，檢查地區差距能否保留。", "Compare like-for-like sectors and earnings estimates, then convert prices to a common currency."),
                  [strong, weak], gap / 2.5)


def _currency_breadth(rows, tr=chinese):
    by_symbol = {r["symbol"]: r for r in rows}
    euro, yen = by_symbol.get("EURUSD=X"), by_symbol.get("JPY=X")
    if not euro or not yen or not _same_window(euro, yen) or euro["change_unit"] != "%":
        return None
    if not euro["change"] or not yen["change"]:
        return None
    broad = euro["change"] * yen["change"] < 0
    stance = (tr("美元同時兌歐元及日圓升值", "the dollar strengthened against both the euro and the yen") if euro["change"] < 0 else tr("美元同時兌歐元及日圓貶值", "the dollar weakened against both the euro and the yen")) if broad else tr("美元兌歐元及日圓方向分歧", "the dollar moved in opposite directions against the euro and the yen")
    return _theme("usd-crosses", "currency_breadth", stance,
                  tr(f"歐元兌美元 {_move(euro)}，美元兌日圓 {_move(yen)}。兩個貨幣對的美元報價方向相反，換成美元視角後，{stance}。", f"EUR/USD moved {_move(euro, tr)} and USD/JPY moved {_move(yen, tr)}. The two pairs quote the dollar on opposite sides. From the dollar perspective, {stance}."),
                  tr("兩個貨幣對只涵蓋歐元及日圓；各自的央行政策消息都可能影響這項比較。", "These two crosses cover only the euro and yen. Local central bank news may have affected either pair."),
                  tr("檢查更廣泛的美元指數、歐美及美日短端利差，以區分共同美元因素與地區因素。", "Compare the broad dollar index and short-term rate differentials with Europe and Japan."),
                  [euro, yen], (abs(euro["change"]) + abs(yen["change"])) / 2 + .3)


def _news_theme(row, tr=chinese):
    publisher = row["source"]
    context = tr("來源摘要載有「", "The source summary reads “") + row["summary"][:260] + tr("」。", "”.") if row["summary"] else tr("本次材料只有標題。", "Only a headline is available.")
    return _theme("source-" + row["id"], "source_development", row["title"],
                  tr(f"{publisher}於 {row['published_at'][:10]} 發布這項消息。{context}", f"{publisher} published this item on {row['published_at'][:10]}. {context}"),
                  tr("該則消息反映發布者所報，單憑標題或摘錄不能判定市場已接受其解釋。", "This is the publisher’s account. A headline or excerpt alone does not establish how the market interpreted the news."),
                  tr("核對原公告中的主體、比較基準與變動，並檢查當週相關資產是否有相應反應。", "Check the original release, its comparison period and relevant asset prices during the week."), [row], 0)


def _charts(themes, evidence, tr=chinese):
    charts = []
    for theme in themes:
        series = []
        for key in theme["evidence_ids"]:
            row = evidence[key]
            if row["kind"] != "market":
                continue
            # A single chart never overlays incompatible quote units. Every line
            # is its own level series; the chart title states the corresponding interval.
            series.append({"symbol": row["symbol"], "label": row["label"], "unit": row["unit"],
                           "evidence_id": key, "points": row["history"]})
        if series:
            charts.append({"id": theme["id"], "title": theme["title"], "series": series,
                           "unit": series[0]["unit"] if len({s["unit"] for s in series}) == 1 else tr("各序列原單位", "Native units for each series")})
    return charts


def _weekly_comparison(rows, previous, end, tr=chinese):
    if not previous or previous.get("week_end") != (end - timedelta(days=7)).isoformat():
        return []
    current = {r["symbol"]: r for r in rows}
    prior = [r for r in previous.get("evidence", ()) if r.get("kind") == "market" and r.get("symbol") in current]
    focus = {i for t in previous.get("themes", ())[:1] for i in t["evidence_ids"]}
    compared = []
    for old in sorted(prior, key=lambda r: r["id"] not in focus):
        row = current[old["symbol"]]
        # Observe calendar adjacency and compare like for like. Restated levels
        # can come from a revised source snapshot; do not silently splice them.
        if (old["end_date"] != row["start_date"] or old["metric"] != row["metric"] or market_text(old["unit"]) != market_text(row["unit"])
                or old["change_unit"] != row["change_unit"] or market_text(old["source"]) != market_text(row["source"])
                or not math.isclose(old["value"], row["previous"], rel_tol=1e-7, abs_tol=1e-7)):
            continue
        text = tr(f"{row['label']}上週變動 {_move(old)}，本週 {_move(row)}。", f"{row['label']} moved {_move(old, tr)} last week and {_move(row, tr)} this week.")
        if old["change"] * row["change"] < 0:
            text += tr("方向逆轉，原有趨勢假說值得覆核。", " The direction reversed, warranting a review of the prior trend hypothesis.")
        elif old["change"] * row["change"] > 0:
            text += tr("價格方向延續，仍需另行核對基本面。", " The direction persisted. Check the underlying fundamentals separately.")
        compared.append({"symbol": row["symbol"], "text": text, "previous_week_end": previous["week_end"],
                         "prior_evidence_id": old["id"], "evidence_ids": [row["id"]]})
    return compared


def _research_leads(selected, lookup, equity_lead, tr=chinese):
    leads = [equity_lead] if equity_lead else []
    for theme in selected:
        if theme["kind"] != "asset_move":
            continue
        row = lookup[theme["evidence_ids"][0]]
        if _category(row) not in {"commodity", "rates", "credit", "fx"} or len(_past_moves(row)) < 4 or not row["change"]:
            continue
        leads.append({"title": tr(f"{row['label']}的本週變動能否延續？", f"Can this week’s move in {row['label']} persist?"), "symbol": row["symbol"],
            "benchmark": tr("自身此前可比週變動的絕對值中位數", "Median absolute change in prior comparable weeks"), "status": "research_lead", "status_label": tr("跟進定價", "Pricing follow-up"),
            "thesis": theme["judgment"], "pricing": tr("已觀察市場報價及自身歷史波幅；形成估值或風險溢價判斷仍需其他價格與基本面。", "Prices and historical volatility are available. Valuation or risk-premium conclusions require additional prices and fundamentals."),
            "catalyst": theme["next_check"], "invalidation": tr("若後續核對顯示主要變化源於報價口徑或短暫流動性，撤回趨勢解釋。", "Withdraw the trend hypothesis if quote conventions or temporary liquidity explain the change."),
            "horizon": tr("下週更新時核對", "Review at next week’s update"), "evidence_ids": theme["evidence_ids"]})
        break
    return leads


def _render(report, tr=chinese):
    parts = ["# " + _escape(report["title"]), tr("**觀測週末**　", "**Week ending**  ") + report["week_end"],
             tr("## 本週判斷", "## Weekly assessment"), report["summary"], tr("## 值得深入的問題", "## Research questions")]
    for theme in report["themes"]:
        parts.extend(["### " + _escape(theme["title"]), _escape(theme["judgment"]) + " " + _refs(theme["evidence_ids"]),
                      tr("**另一種解釋**　", "**Alternative explanation**  ") + _escape(theme["alternative"]), tr("**驗證重點**　", "**What to check**  ") + _escape(theme["next_check"])])
    parts.append(tr("## 與上週的判斷對照", "## Comparison with last week"))
    if report["comparisons"]:
        for item in report["comparisons"][:4]:
            parts.append("- " + _escape(item["text"]) + tr(" 上週 ", " Prior week ") + item["previous_week_end"] +
                         " " + _refs([item["prior_evidence_id"]]) + tr("；本週 ", "; this week ") + _refs(item["evidence_ids"]))
    else:
        parts.append(tr("未取得可直接銜接的上期封存觀測。本週判斷以各序列所列的起訖收盤為基準。", "No directly comparable prior edition was available. This edition uses the dated closing observations for each series."))
    parts.append(tr("## 機會與追蹤", "## Opportunities and follow-up"))
    if not report["opportunities"]:
        parts.append(tr("本週材料未形成具可比基準的機會線索；上列專題可按所列驗證重點繼續研究。", "No opportunity with a comparable benchmark emerged this week. The research questions above identify evidence to check next."))
    for item in report["opportunities"]:
        parts.extend(["### " + _escape(item["title"]),
                      _escape(item["status_label"] + "｜" + item["symbol"] + tr("｜比較基準 ", " | Benchmark: ") + item["benchmark"]) +
                      " " + _refs(item["evidence_ids"]), _escape(item["thesis"]),
                      tr("**價格反映**　", "**Pricing**  ") + _escape(item["pricing"]), tr("**追蹤時點**　", "**Review horizon**  ") + _escape(item["horizon"]),
                      tr("**下一項催化或驗證**　", "**Catalyst or check**  ") + _escape(item["catalyst"]), tr("**撤回條件**　", "**Invalidation**  ") + _escape(item["invalidation"])])
    parts.extend([tr("## 數據、範圍與來源", "## Data, coverage and sources"), _escape(report["coverage"]["note"])])
    market = [r for r in report["evidence"] if r["kind"] == "market"]
    if market:
        lines = [tr("| 觀測 | 起訖日 | 前值 → 期末 | 週變動 | 來源 |", "| Observation | Dates | Previous → close | Weekly change | Source |"), "|---|---|---:|---:|---|"]
        for row in market:
            link = _escape(row["source"])
            if row["source_url"]:
                link = f"[{link}]({row['source_url']})"
            lines.append(tr(f"| {_escape(row['label'])} {_refs([row['id']])} | {row['start_date']} 至 {row['end_date']} |"
                         f" {_quote(row, 'previous')} → {_quote(row, 'value')} {_escape(row['unit'])} |"
                         f" {_move(row)} | {link} |", f"| {_escape(row['label'])} {_refs([row['id']])} | {row['start_date']} to {row['end_date']} | {_quote(row, 'previous')} → {_quote(row, 'value')} {_escape(row['unit'])} | {_move(row, tr)} | {link} |"))
        parts.append("\n".join(lines))
        parts.append(tr("報價變動按各序列的單位計算。股價及 ETF 收盤比較不含股息；近月商品報價可能包含換月影響。", "Changes use the units stated for each series. Equity and ETF price returns exclude dividends. Front-month commodity prices may reflect contract rolls."))
    news = [r for r in report["evidence"] if r["kind"] == "news"]
    if news:
        parts.append(tr("### 本週消息來源", "### News sources"))
        parts.append("\n".join(f"- [{_escape(r['title'])}]({r['url']})　{_escape(r['source'])}　{r['published_at'][:10]} "
                               + _refs([r["id"]]) for r in news))
    if report["coverage"]["gaps"]:
        parts.append(tr("**資料缺口**　", "**Data gaps**  ") + "　".join(_escape(g) for g in report["coverage"]["gaps"]))
    return "\n\n".join(parts)


def build_weekly_report(packet: dict, previous_report: dict | None = None, *, sources=(), output_language='zh-Hant') -> dict:
    """Select questions from the observed week and retain local support for every claim."""
    tr = language_text(output_language)
    end = date.fromisoformat(packet["week_end"])
    if end.weekday() != 4:
        raise ValueError("週報須以週五為觀測週末。")
    cutoff = datetime.combine(end, time.max, timezone.utc)
    rows, skipped = _market_rows(packet, end)
    for row in rows:
        if tr is english:
            for key in ("label", "unit", "source"):
                row[key] = market_text(row[key])
        for field in ("history", "daily_levels"):
            if field == "daily_levels" and field not in row:
                continue
            levels = {}
            for point in row.get(field) or ():
                try:
                    day = _day(point["date"])
                    stamp = day.isoformat()
                    value = float(point["value"])
                    if stamp > row["end_date"] or not math.isfinite(value) or isinstance(point["value"], bool):
                        continue
                    if field == "daily_levels" and (stamp < row["start_date"] or day.weekday() >= 5):
                        continue
                    levels[stamp] = value
                except (KeyError, TypeError, ValueError, OverflowError):
                    continue
            levels.update({row["start_date"]: row["previous"], row["end_date"]: row["value"]})
            row[field] = [{"date": d, "value": levels[d]} for d in sorted(levels)]
    news = _news_rows(sources, end, cutoff, {r["id"] for r in rows})
    if not rows and not news:
        raise ValueError("沒有在本週截止前可引用的行情或消息。")
    equity, equity_lead = _compare_equities(rows, tr)
    candidates = [t for t in [equity, _yield_curve(rows, tr), _cross_asset(rows, tr), _regional_dispersion(rows, tr),
                              _currency_breadth(rows, tr), *_asset_themes(rows, tr)] if t]
    candidates.sort(key=lambda t: (-t["priority"], t["id"]))
    selected, used = [], set()
    for theme in candidates:
        if theme["kind"] == "asset_move" and all(key in used for key in theme["evidence_ids"]):
            continue
        selected.append(theme)
        used.update(theme["evidence_ids"])
        if len(selected) >= 4:
            break
    # At least one genuine comparison reaches the report when available,
    # even in a week dominated by large single-market percentage moves.
    if selected and selected[0]["kind"] == "asset_move":
        focus = set(selected[0]["evidence_ids"])
        comparison = next((t for t in candidates if t["kind"] != "asset_move" and
                           set(t["evidence_ids"]) & focus and t["priority"] > .2), None)
        if comparison is None and all(t["kind"] == "asset_move" for t in selected):
            comparison = next((t for t in candidates if t["kind"] != "asset_move"), None)
        if comparison and comparison not in selected:
            selected = [*selected[:3], comparison]
    origins = set()
    for row in news:
        if row["origin_id"] in origins:
            continue
        selected.append(_news_theme(row, tr))
        origins.add(row["origin_id"])
        if len(origins) >= 2:
            break
    evidence = [*rows, *news]
    lookup = {row["id"]: row for row in evidence}
    coverage = {**packet.get("coverage", {}), "observed": len(rows), "news_count": len(news),
                "by_asset_class": dict(Counter(_category(row) for row in rows)),
                "gaps": [*(gap_text(gap) if tr is english else gap for gap in packet.get("gaps", ())), *(tr(f"{s}的本週數值或比較期無法核查。", f"The observation or reference period could not be verified for {s}.") for s in skipped)],
                "note": tr(f"本期包含 {len(rows)} 條市場序列及 {len(news)} 則當週消息。", f"This edition covers {len(rows)} market series and {len(news)} news items. ")
                        + _text(tr(packet.get("as_of_policy"), market_text(packet.get("as_of_policy"))) or tr("數字按所列觀測日比較；歷史取得時間與觀測時間分開。", "Figures use the observation dates shown; the time of retrieval may differ."))}
    lead = selected[0]
    summary = _escape(lead["judgment"]) + " " + _refs(lead["evidence_ids"])
    if len(selected) > 1:
        related = next((t for t in selected[1:] if t["kind"] != "asset_move" and
                        set(t["evidence_ids"]) & set(lead["evidence_ids"])), None)
        if related:
            summary += " " + _escape(related["judgment"]) + " " + _refs(related["evidence_ids"])
        else:
            summary += tr(" 另一項值得跟進的變化是「", " Another development to follow is “") + _escape(selected[1]["title"]) + tr("」。 ", "”. ") + _refs(selected[1]["evidence_ids"])
    report = {"week_end": end.isoformat(), "title": tr(f"{end.isoformat()} 市場週報｜{lead['title']}", f"Weekly market report for {end.isoformat()} | {lead['title']}"),
              "summary": summary, "themes": selected, "opportunities": _research_leads(selected, lookup, equity_lead, tr),
              "evidence": evidence, "coverage": coverage, "comparisons": _weekly_comparison(rows, previous_report, end, tr),
              "charts": _charts(selected, lookup, tr)}
    if output_language == "en":
        report["output_language"] = output_language
    report["markdown"] = _render(report, tr)
    return report
