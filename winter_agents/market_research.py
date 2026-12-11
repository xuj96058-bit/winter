"""Answer open market questions with Earlywinter's opportunity book and a fresh price check."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
import re
from xml.etree.ElementTree import ParseError

from early_winter.stock_discovery import is_stock_discovery
from . import a1
from .output_language import source_quote, wording


_BROAD = re.compile(
    r"(?:投[資资]|配置|市[場场]|行[業业]|板[塊块]|股市).{0,12}(?:方向|[機机][會会]|展望|主[線线]|重點|重点|值得[關关]注|看好|怎[麼么麽]看)|"
    r"(?:看好|留意|[關关]注|配置|推[薦荐]).{0,8}(?:哪[些個个一]|什[麼么麽]).{0,5}(?:行[業业]|板[塊块]|資產|资产|市[場场])|"
    r"(?:有哪[些個个]|什[麼么麽]|哪[些個个一]).{0,6}(?:行[業业]|板[塊块]|資產|资产).{0,8}(?:可投|值得|[關关]注|配置)|"
    r"(?:最近|近期|目前|現在|现在).{0,5}(?:適合|适合|可以|[應应][該该])?(?:投[資资]|[買买]).{0,3}什[麼么麽]|"
    r"(?:最近|近期|目前|現在|现在).{0,4}(?:看好|留意).{0,3}(?:什[麼么麽]|哪[些個个一])|"
    r"(?:投[資资]|配置)(?:建[議议]|想法)|\b(?:investment|market|sector|asset allocation)\s+"
    r"(?:ideas?|opportunit(?:y|ies)|outlook|views?|themes?|directions?)\b|\bwhere\s+(?:should\s+(?:i|we)\s+|to\s+)invest\b",
    re.I)
_REGIONS = {"HK": r"港股|香港|恆[生指]|恒[生指]|Hong Kong", "JP": r"日股|日本|日[經经]|Japan",
            "EU": r"[歐欧]股|[歐欧]洲|[歐欧]元區|Europe", "US": r"美股|美[國国]|華爾街|U\.?S\.? equities"}
_INDEX = {"HK": "^HSI", "JP": "^N225", "EU": "^STOXX50E", "US": "SPY"}
_HK = timezone(timedelta(hours=8))


def is_market_outlook(question):
    # Named sectors already have a dedicated research and backtest path.
    return bool(_BROAD.search(question)) and not a1._tokens(question)[0]


def _edition(cutoff, current, output_language="zh-Hant"):
    from early_winter.weekly_market_data import collect_week, latest_completed_week
    from early_winter.weekly_workflow import generate_week
    week = latest_completed_week(cutoff)
    versions = a1.list_editions(cutoff.isoformat())
    saved = None
    for version in versions:
        if version["week_end"] != versions[0]["week_end"]:
            break
        edition = a1._report(version["id"])
        if edition.get("output_language", "zh-Hant") != output_language:
            if saved is None:
                saved = edition  # Existing editions remain usable as original sources.
            continue
        editorial = edition.get("weekly_editorial") or {}
        if saved is None or saved.get("output_language", "zh-Hant") != output_language or (not editorial.get("question") and not saved.get("opportunities")):
            saved = edition
        if editorial.get("editor") == "analyst" and not editorial.get("question"):
            saved = edition
            break
    if saved and saved["week_end"] == week:
        return saved
    if current:
        packet = collect_week(week, allow_network=True, timeout=4)
        if packet.get("observations"):
            return generate_week(week, db_path=a1.WEEKLY_DB, allow_network=True, collector=lambda *a, **kw: packet, output_language=output_language)
    return saved


def _updates(report, cutoff, refresh):
    """Recheck only completed daily sessions, with a common week-end baseline from the report."""
    from early_winter.weekly_market_data import INSTRUMENTS, _fetch
    if not refresh:
        return {}
    # All covered exchanges have already closed sessions before this Hong Kong calendar date.
    end = cutoff.astimezone(_HK).date() - timedelta(days=1)
    base = {r.get("symbol"): r for r in report["evidence"] if r.get("kind") == "market"}
    instruments = [i for i in INSTRUMENTS if i.symbol in base and (
        i.symbol in _INDEX.values() or i.symbol == "DGS2" or i.asset_class == "sector")]

    def check(instrument):
        previous = base[instrument.symbol]
        first = date.fromisoformat(previous["end_date"])
        if first >= end:
            return None
        try:
            values = _fetch(instrument, end, 4)
        except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError, OverflowError, ParseError):
            return None
        sessions = [d for d in values if first < d <= end and d.weekday() < 5]
        if not sessions or first not in values:
            return None
        last = max(sessions)
        start_value, end_value = values[first], values[last]
        if start_value <= 0 and not instrument.is_percent_level:
            return None
        move = (end_value - start_value) * 100 if instrument.is_percent_level else (end_value / start_value - 1) * 100
        return {"id": f"D-{instrument.key}-{last}", "symbol": instrument.symbol, "title": instrument.label,
                "date": last.isoformat(), "start_date": first.isoformat(), "start": start_value, "end": end_value,
                "change": move, "unit": "基點" if instrument.is_percent_level else "%", "url": instrument.url,
                "kind": instrument.asset_class, "captured_at": datetime.now(timezone.utc).isoformat()}

    with ThreadPoolExecutor(max_workers=6) as workers:
        results = list(workers.map(check, instruments))
    return {r["symbol"]: r for r in results if r}


def _return_row(symbol, updates, week_rows):
    if symbol in updates:
        return updates[symbol]
    if (r := week_rows.get(symbol)) and r.get("change_unit") == "%":
        return {"id": r["id"], "symbol": symbol, "title": r["label"], "date": r["end_date"],
                "start_date": r["start_date"], "change": r["change"], "unit": "%"}


def _same_window(a, b):
    return a and b and a["start_date"] == b["start_date"] and a["date"] == b["date"]


def run_market_research(task, progress):
    from .equity import _cutoff

    # The desktop launcher normally supplies these paths. Tests and direct local callers use the same engine.
    import sys
    for path in (a1.ENGINE, a1.ENGINE / "src", a1.ENGINE / "vendor/ndxbots/src"):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    language = task.get("options", {}).get("output_language", "zh-Hant")
    t = wording(language)
    now = datetime.now(_HK)
    question = task["question"]
    as_of = str(task.get("as_of") or now.date())
    cutoff = min(_cutoff(as_of), now)
    refresh = as_of == now.date().isoformat() and task.get("options", {}).get("allow_network", True)
    progress(t("A1 正在查找截止時間前的跨市場研判、候選方向與反證條件", "A1 is checking cross-market research, opportunities and invalidation conditions available by the cutoff."))
    report = _edition(cutoff, refresh, language) if language == "en" else _edition(cutoff, refresh)
    if not report:
        raise ValueError(t(f"截至 {as_of} 尚未取得可核對的市場截面，無法排列投資方向。", f"No verifiable market snapshot was available by {as_of}. There is insufficient evidence to rank investment ideas."))
    quoted = report.get("output_language", "zh-Hant") != language
    week = report["week_end"]
    rows = {r["symbol"]: r for r in report["evidence"] if r.get("kind") == "market" and r.get("symbol")}
    regions = [region for region, terms in _REGIONS.items() if re.search(terms, question, re.I)]
    us_in_scope = not regions or "US" in regions
    progress(t("A1 正在對照候選板塊、基準指數與不同市場的已收市行情", "A1 is comparing candidate sectors, benchmarks and completed trading sessions across markets."))
    updates = _updates(report, cutoff, refresh)
    ids, extra, parts = [], {}, []

    def cite(row):
        if row:
            ids.append(row["id"])
            if row.get("captured_at") and "end" in row:
                extra[row["id"]] = row

    last_date = max([week, *(r["date"] for r in updates.values())])
    current_note = (t(f"週報後補查的行情最晚至 {last_date} 收市；下列各市場列明各自的日期。", f"Updated closing prices extend through {last_date}. Dates are shown for each market.")
                    if updates else t(f"本次最近可核對的行情止於 {week}；以下是該週形成的研究方向。", f"The latest verifiable prices are as of {week}. These ideas refer to evidence available that week."))
    if (cutoff.date() - date.fromisoformat(last_date)).days > 10:
        current_note += t("距提問日期已有逾十天，這些方向需要更新行情與盈利資料才能用於當前配置。",
                          " These observations are over ten days old. Update market prices and earnings before using them for current allocation.")
    prospects = [p for p in report.get("opportunities", []) if p.get("evidence_ids") and p.get("thesis")] if us_in_scope else []
    benchmark = _return_row("SPY", updates, rows)
    summary = ""
    if prospects:
        lead = prospects[0]
        symbol = lead.get("symbol")
        asset = _return_row(symbol, updates, rows) if symbol else None
        fresh_relative = (symbol in updates and "SPY" in updates and _same_window(asset, benchmark)
                          and lead.get("benchmark") == "SPY")
        if fresh_relative:
            diff = asset["change"] - benchmark["change"]
            span = (date.fromisoformat(asset["date"]) - date.fromisoformat(asset["start_date"])).days
            summary = (t(f"{symbol} 是最近一期研究選出的相對配置候選。{asset['start_date']} 至 {asset['date']}，"
                       f"{symbol} {asset['change']:+.2f}%，SPY {benchmark['change']:+.2f}%，"
                       f"{'領先' if diff >= 0 else '落後'} {abs(diff):.2f} 個百分點。",
                         f"The latest research identified {symbol} as a relative allocation candidate. From {asset['start_date']} to {asset['date']}, {symbol} returned {asset['change']:+.2f}% against SPY’s {benchmark['change']:+.2f}% ({diff:+.2f} percentage points). ")
                       + (t("短線相對價格支持繼續跟進，下一步要核對盈利與估值。", "Near-term relative prices support further investigation of earnings and valuation.") if diff >= 0 else
                          t("新的相對價格削弱了短線論據，暫緩增加曝險，等待下述條件得到確認。", "New relative prices weaken the short-term case. Wait for the conditions below before raising exposure."))
                       + t(f"這次價格覆核涵蓋 {span} 個曆日，尚需配合盈利資料判斷原有論點。", f" This price review spans {span} calendar days. Earnings evidence is still needed to assess the original thesis."))
            cite(asset)
            cite(benchmark)
        else:
            summary = t(f"截至 {week} 的首要研究方向是「{lead['title']}」。{lead['thesis']}", f"The leading archived idea as of {week} was for {lead.get('symbol') or 'the market'}. The report recorded this thesis:\n\n{source_quote(lead['thesis'])}")
        for p in prospects[:2]:
            ids.extend(p["evidence_ids"])
            paragraphs = [p.get(k) for k in ("pricing", "catalyst", "invalidation") if p.get(k)]
            if p.get("horizon"):
                paragraphs.append(t("覆核期限為", "Review horizon: ") + p["horizon"] + "。")
            section = f"### {p['title']}\n\n" + "\n\n".join(paragraphs)
            parts.append(source_quote(section) if quoted else section)

    region_text = []
    region_rows = [_return_row(_INDEX[k], updates, rows) for k in (regions or _INDEX)]
    for row in region_rows:
        if row:
            cite(row)
            region_text.append(t(f"{row['title']} {row['start_date']} 至 {row['date']} 為 {row['change']:+.2f}%", f"{row.get('symbol') or row['title']} returned {row['change']:+.2f}% from {row['start_date']} to {row['date']}"))
    if region_text:
        parts.append(t("### 地區股市\n\n", "### Regional equities\n\n") + t("；", "; ").join(region_text) + t("。以上為各市場本幣價格變動。", ". These are local-currency price changes."))
    if not summary:
        if regions and region_text:
            summary = t("先從當地市場的價格強弱判斷是否值得增加研究。", "Start by assessing relative prices in the local market. ") + t("；", "; ").join(region_text) + t("。", ".")
            if not us_in_scope:
                summary += t("這份研究只核對到區域指數，當地行業盈利與估值仍需補查。", " This research covers regional indexes. Local sector earnings and valuations still need verification.")
        else:
            summary = report.get("summary") or report["title"]
            if quoted:
                summary = t("封存市場觀點原文如下。", "The archived market assessment reads:") + "\n\n" + source_quote(summary)

    if us_in_scope and benchmark:
        comparisons = []
        for symbol in a1.SECTORS:
            asset = _return_row(symbol, updates, rows)
            if _same_window(asset, benchmark):
                comparisons.append((asset["change"] - benchmark["change"], symbol, asset))
        if len(comparisons) >= 2:
            comparisons.sort()
            worst, best = comparisons[0], comparisons[-1]
            if best[0] > worst[0]:
                cite(benchmark)
                cite(best[2])
                cite(worst[2])
                parts.append(t(f"### 美國行業輪動\n\n{benchmark['start_date']} 至 {benchmark['date']}，在 {len(comparisons)} 個"
                             f"有同段行情的板塊中，{a1.SECTORS[best[1]][0]}（{best[1]}）相對 SPY 為 {best[0]:+.2f} 個百分點，"
                             f"{a1.SECTORS[worst[1]][0]}（{worst[1]}）為 {worst[0]:+.2f} 個百分點。"
                             "這個排序只反映價格；把領先板塊升格為配置前，還需驗證盈利預期及估值。",
                               f"### US sector rotation\n\nFrom {benchmark['start_date']} to {benchmark['date']}, across {len(comparisons)} sectors with comparable data, the highest relative return was {best[1]} at {best[0]:+.2f} percentage points against SPY and the lowest was {worst[1]} at {worst[0]:+.2f} points. The ranking reflects prices. Check earnings expectations and valuations before making an allocation."))
    primary = next((s for s in a1._sections(report) if s.get("evidence_ids") and s.get("analysis")), None)
    if us_in_scope and primary:
        ids.extend(primary["evidence_ids"])
        macro = t(f"{week} 的判斷：{primary['analysis']}", f"Archived assessment for {week}:\n\n{source_quote(primary['analysis'])}")
        if rates := updates.get("DGS2"):
            cite(rates)
            macro += (t(f"\n\n之後從 {rates['start_date']} 至 {rates['date']}，兩年期美債收益率由 "
                      f"{rates['start']:.2f}% 變為 {rates['end']:.2f}%（{rates['change']:+.0f} 基點）。",
                        f"\n\nFrom {rates['start_date']} to {rates['date']}, the two-year Treasury yield moved from {rates['start']:.2f}% to {rates['end']:.2f}% ({rates['change']:+.0f} bps)."))
        parts.append(t("### 利率與風險環境\n\n", "### Rates and the risk environment\n\n") + macro)

    evidence = a1._sources(report["evidence"], ids)
    evidence.extend(dict(r, sha256=a1._digest(r)) for r in extra.values())
    result = {"type": "report", "source_mode": "market_outlook", "title": t("近期投資方向與覆核條件", "Investment outlook and review conditions"),
              "question": question, "as_of": cutoff.date().isoformat(), "market_data_through": last_date,
              "source_report_id": report["id"], "source_week_end": week, "summary": summary,
              "markdown": "\n\n".join([summary, current_note, *parts]),
              "evidence": evidence, "evidence_ids": [s["id"] for s in evidence], "hypothesis": None,
              "status": "completed" if evidence else "insufficient_evidence"}
    if language == "en":
        result["output_language"] = language
    result["revision_id"] = a1._digest(result)
    result["id"] = "A1-" + result["revision_id"][:20]
    return result
