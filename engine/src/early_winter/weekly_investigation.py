"""Investigate questions raised by a completed market week, before paying for editorial writing."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, timedelta
from http.client import HTTPException
from math import isfinite
from statistics import median

from .weekly_language import chinese, english, gap_text, language_text
from .weekly_archive import load_report, save_report
from .weekly_research import SECTOR_ETFS, _escape, _stamp, _url


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _chart(key, title, unit, caption, rows, points):
    return {"id": key, "title": title, "unit": unit, "caption": caption,
            "points": [{"label": label, "value": round(value, 2)} for label, value in points],
            "evidence_ids": list(dict.fromkeys(r["id"] for r in rows))}


def _dates(row):
    return row.get("start_date"), row.get("end_date")


def _market_questions(report, focus, tr=chinese):
    markets = {r["symbol"]: r for r in report["evidence"] if r.get("kind") == "market"}
    spy = markets.get("SPY", {})
    moves = sorted((r for s, r in markets.items() if s in SECTOR_ETFS and _dates(r) == _dates(spy)),
                   key=lambda r: abs(r["change"] - spy["change"]), reverse=True)
    named = [r for r in moves if r["symbol"] in focus.upper() or r["label"].replace("美股", "").replace(" ETF", "") in focus]
    if named:
        moves = named + [r for r in moves if r not in named]
    sectors = (named or moves)[:1]
    questions = [focus] if focus else []
    if report.get("themes"):
        questions.append(tr("最影響配置的當週變化是甚麼？先檢驗「", "Which change matters most for allocation this week? Test whether “") + report["themes"][0]["title"] + tr("」與前週比較後是否仍然成立。", "” still holds against last week’s evidence."))
    if "^GSPC" in markets:
        questions.append(tr("本週股價主要在哪些交易日變動？哪些公布時間太晚，無法解釋此前的行情？", "Which trading days accounted for the equity move? Which releases arrived too late to explain those moves?"))
    if sectors:
        questions.append(tr(f"{sectors[0]['label']}相對 SPY 的變化，可由行業估值、已披露盈利或現金流支持嗎？", f"Do sector valuations, reported earnings or cash flows support the move in {sectors[0]['label']} relative to SPY?"))
    if any(r.get("asset_class") in ("equity", "sector") for r in markets.values()):
        questions.append(tr("比較最近兩份具日期的盈利資料：同一財季的預測和未來十二個月估值分別怎樣變化？", "Compare the two latest dated earnings reports. How did estimates for the same fiscal quarter and rolling 12-month valuation change?"))
    return markets, moves, [r["symbol"] for r in sectors], questions


def _market_charts(report, markets, moves, tr=chinese):
    charts = []
    spx = markets.get("^GSPC", {})
    days = sorted((i for i in spx.get("daily_levels", []) if _number(i.get("value"))), key=lambda i:i["date"])
    if len(days) >= 3 and (days[0]["date"], days[-1]["date"]) == _dates(spx):
        start, finish = days[0], days[-1]
        total = finish["value"] - start["value"]
        note = tr(f"累計點數以 {start['date']} 收市 {start['value']:,.2f} 點為起點，全週淨變動 {total:+,.2f} 點。", f"Changes are measured against the {start['date']} close of {start['value']:,.2f} points. The full-week net change was {total:+,.2f} points.")
        if total and abs(spx["change"]) >= 0.25:
            first_move = days[1]["value"] - start["value"]
            note += tr(f"首個觀測日 {days[1]['date']} 收市的累計變動為 {first_move:+,.2f} 點，相當於全週淨變動的 {first_move/total*100:.2f}%。", f" By the {days[1]['date']} close the cumulative change was {first_move:+,.2f} points, or {first_move/total*100:.2f}% of the net weekly move.")
        charts.append(_chart("index-path", tr("標普 500 在週內何時錄得升跌", "When did the S&P 500 move during the week?"), tr("相對期初的點數", "Points from the initial close"), note, [spx],
                             [(r["date"][5:],r["value"]-start["value"]) for r in days]))
    events = sorted({(r["published_at"][:10], r["title"]) for r in report["evidence"] if r.get("kind") == "news"
                     and ("bls.gov" in r.get("source_url","") or
                          ("monetary" in r.get("source_url","") and "fomc statement" in r["title"].casefold()))})
    if events and charts:
        charts[0]["caption"] += tr(" 當週公布時間：", " Releases during the week: ") + tr("、", ", ").join(f"{d} {name}" for d,name in events[:3]) + tr("。", ".")
        charts[0]["evidence_ids"].extend(r["id"] for r in report["evidence"] if (str(r.get("published_at",""))[:10],r.get("title")) in events[:3])
    nominal, real = markets.get("DGS10"), markets.get("DFII10")
    if nominal and real and _dates(nominal) == _dates(real):
        old, new = nominal["previous"]-real["previous"], nominal["value"]-real["value"]
        charts.append(_chart("real-rates", tr("十年期美債名義收益率的變動來自哪裏", "What drove the US 10-year nominal yield?"), tr("基點", "bp"),
            tr(f"{nominal['start_date']} 至 {nominal['end_date']}。十年期名義收益率由 {nominal['previous']:.2f}% 至 {nominal['value']:.2f}%，實質收益率由 {real['previous']:.2f}% 至 {real['value']:.2f}%。名義減實質的通脹補償由 {old:.2f}% 至 {new:.2f}%，也受風險及流動性溢價影響。", f"From {nominal['start_date']} to {nominal['end_date']}, the nominal 10-year yield moved from {nominal['previous']:.2f}% to {nominal['value']:.2f}%. The real yield moved from {real['previous']:.2f}% to {real['value']:.2f}%. Implied inflation compensation changed from {old:.2f}% to {new:.2f}% and also reflects risk and liquidity premia."),
            [nominal,real],[(tr("名義收益率", "Nominal yield"),nominal["change"]),(tr("實質收益率", "Real yield"),real["change"]),(tr("通脹補償", "Inflation compensation"),100*(new-old))]))
    if moves:
        spy = markets["SPY"]
        sectors = sorted(moves,key=lambda x:x["change"])
        middle = median(r["change"] for r in sectors)
        advancing = sum(r["change"] > 0 for r in sectors)
        outperforming = sum(r["change"] > spy["change"] for r in sectors)
        charts.append(_chart("sector-breadth",tr("美股行業升跌有多普遍", "Breadth across US equity sectors"),tr("週價格變動 %", "Weekly price change (%)"),
            tr(f"比較同一對收市日的 {len(sectors)} 隻行業 ETF，其中 {advancing} 隻上升，{outperforming} 隻跑贏 SPY，中位數為 {middle:+.2f}%，SPY 為 {spy['change']:+.2f}%。採用未計股息的收市價。", f"Across {len(sectors)} sector ETFs with the same closing dates, {advancing} advanced and {outperforming} outperformed SPY. The median price return was {middle:+.2f}% against {spy['change']:+.2f}% for SPY. Returns exclude dividends."),
            [spy,*sectors],[(r["label"].replace("美股","").replace(" ETF",""),r["change"]) for r in sectors]))
        candidate = moves[0]
        dates = {p["date"]:p["value"] for p in spy.get("history", [])}
        prev = (date.fromisoformat(candidate["start_date"]) - timedelta(days=7)).isoformat()
        hist = {p["date"]:p["value"] for p in candidate.get("history", [])}
        if hist.get(prev,0) > 0 and dates.get(prev,0) > 0:
            cw = candidate["change"]-spy["change"]
            cumul = (candidate["value"]/hist[prev] - spy["value"]/dates[prev])*100
            charts.append(_chart("relative-windows",candidate["symbol"]+tr(" 相對 SPY 的表現是否延續", " performance relative to SPY"),tr("百分點", "Percentage points"),
                tr(f"以各自收市價計算再相減，一週由 {candidate['start_date']} 起，兩週由 {prev} 起，同於 {candidate['end_date']} 結束。正值為跑贏。", f"Each series uses closing prices from {candidate['start_date']} for one week and {prev} for two weeks, ending on {candidate['end_date']}. Positive differences indicate outperformance."),
                [candidate,spy],[(tr("單週相對表現", "One-week relative return"),cw),(tr("兩週相對表現", "Two-week relative return"),cumul)]))
    regions = [markets[s] for s in ("^GSPC","^N225","^HSI","^STOXX50E") if s in markets]
    if len(regions) >= 2:
        groups = {}
        for row in regions:
            groups.setdefault(_dates(row), []).append(row)
        comparable = max(groups.values(), key=len)
        if len(comparable) >= 2:
            charts.append(_chart("regions", tr("主要市場本幣價格表現", "Major markets in local currency"), tr("週變動 %", "Weekly change (%)"),
                       tr(f"{comparable[0]['start_date']} 至 {comparable[0]['end_date']}。不同地區的行業權重及收市時區有別。", f"From {comparable[0]['start_date']} to {comparable[0]['end_date']}. Sector composition and closing times differ across markets."),
                       comparable, [(r["label"],r["change"]) for r in comparable]))
    return charts


def _fundamental_charts(rows, sectors, tr=chinese):
    editions = sorted([r for r in rows if r.get("publisher") == "FactSet" and r.get("metrics")],
                      key=lambda r:r["published_at"], reverse=True)
    if not editions:
        return []
    current = editions[0]
    m = current["metrics"]
    charts = []
    if all(_number(m.get(k)) and m[k]>0 for k in ("forward_pe","forward_pe_10y_avg")):
        pe, historical = m["forward_pe"], m["forward_pe_10y_avg"]
        cases = [(tr("盈利不變，倍數回到十年均值", "Unchanged earnings, multiple at its 10-year average"),historical/pe*100-100),
                 (tr("盈利下修 5%，倍數回到十年均值", "Earnings down 5%, multiple at its 10-year average"),historical/pe*.95*100-100),
                 (tr("盈利下修 5%，倍數不變", "Earnings down 5%, multiple unchanged"),-5)]
        charts.append(_chart("earnings-sensitivity",tr("盈利和市盈率對價格的影響", "Price sensitivity to earnings and valuation"),tr("假設價格變動 %", "Hypothetical price change (%)"),
                   tr(f"以 FactSet {current['published_at'][:10]} 期的 {pe:g} 倍預測市盈率和 {historical:g} 倍十年均值測算。價格變化＝新倍數÷原倍數×盈利變化因子−1。下修 5% 是敏感度假設，並非盈利預測或價格目標。", f"Based on FactSet’s {current['published_at'][:10]} forward multiple of {pe:g} and a 10-year average of {historical:g}. The scenario return equals the new multiple divided by the original multiple, multiplied by the earnings factor, less one. The 5% earnings decrease is a sensitivity assumption."),[current],cases))
    if len(editions)>1:
        previous = editions[1]
        same_period = current.get("quarter") and current.get("quarter")==previous.get("quarter")
        checks = [("forward_pe",tr("兩期標普 500 預測市盈率", "S&P 500 forward P/E across two editions"),tr("倍", "times"),tr("兩期均採來源的滾動十二個月估值，估值快照可能早於週五收市。", "Both reports use rolling 12-month valuations. Valuation snapshots may precede Friday’s close."),True),
                  ("forward_eps_usd",tr("兩期標普 500 未來十二個月每股盈利", "S&P 500 forward 12-month earnings per share"),tr("美元", "USD"),
                   tr("以兩期報告各自的滾動十二個月觀察，預測期也隨時間前移。", "The rolling 12-month forecast window advances between the two editions."),True),
                  ("blended_earnings_growth_pct",tr("同一季度的盈利增長估算", "Earnings growth estimates for the same quarter"),tr("按年增長 %", "Year-over-year growth (%)"),
                   tr(f"兩份報告的 {current.get('quarter','')} 混合增長率同時包含已交業績與仍待公布的估算。", f"Blended growth for {current.get('quarter','')} includes both reported earnings and estimates."),same_period),
                  ("next_quarter_earnings_growth_pct",tr("同一財季的預測有沒有上修", "Forecast revisions for the same fiscal quarter"),tr("按年增長 %", "Year-over-year growth (%)"),
                   tr(f"兩份報告均預測 {current.get('forecast_quarter','')}。", f"Both editions forecast {current.get('forecast_quarter','')}."),current.get("forecast_quarter") and current.get("forecast_quarter")==previous.get("forecast_quarter"))]
        for key,title,unit,caption,allowed in checks:
            if allowed and all(_number(r["metrics"].get(key)) for r in (previous,current)):
                charts.append(_chart(key,title,unit,caption,[previous,current],
                    [(r["published_at"][:10],r["metrics"][key]) for r in (previous,current)]))
    for sector in sectors:
        levels = current.get("sector_metrics",{}).get(sector,{})
        values = [(name, val) for name,val in [
            (tr("標普 500", "S&P 500"),m.get("forward_pe")), (sector+tr(" 對應行業", " sector"),levels.get("forward_pe")),
            (tr("行業五年均值", "Sector 5-year average"),levels.get("forward_pe_5y_avg")), (tr("行業十年均值", "Sector 10-year average"),levels.get("forward_pe_10y_avg"))] if _number(val)]
        if _number(levels.get("forward_pe")) and len(values)>=2:
            charts.append(_chart("sector-valuation-"+sector, sector+tr(" 對應行業的估值比較", " sector valuation comparison"),tr("預測市盈率（倍）", "Forward P/E (times)"),
                tr("採用同一期 FactSet 行業指數口徑，ETF 持股和權重可有差異。", "FactSet sector index figures come from the same edition. ETF constituents and weights can differ."), [current], values))
    return charts


def _company_charts(rows, sectors, tr=chinese):
    charts = []
    for row in rows:
        if row.get("source_type") != "company_filing" or row.get("sector_symbol") not in sectors:
            continue
        metrics = row.get("metrics", {})
        cash, payouts = metrics.get("free_cash_flow_usd"), metrics.get("shareholder_distributions_usd")
        if not (_number(cash) and _number(payouts)):
            continue
        symbol = row["symbol"]
        notes = (tr(f"{row['publisher']} {row['quarter']}，按公司披露口徑計算。自由現金流減股東分派為 "
                 f"{(cash-payouts)/1e8:,.2f} 億美元。單一公司的分派能力只可用作同業研究的起點。", f"Using figures reported by {row['publisher']} for {row['quarter']}, free cash flow less shareholder distributions was USD {(cash-payouts)/1e8:,.2f} hundred million. One issuer is only a starting point for peer research."))
        charts.append(_chart("cash-distributions-"+symbol, symbol+tr(" 的現金流能否覆蓋股東分派", " cash flow coverage of shareholder distributions"), tr("億美元", "USD 100 million"), notes,
                             [row], [(tr("自由現金流", "Free cash flow"),cash/1e8),(tr("股東分派", "Shareholder distributions"),payouts/1e8),
                                     (tr("分派後餘額", "Cash after distributions"),(cash-payouts)/1e8)]))
    return charts


def _collect(week_end, *, sector_symbols, allow_network):
    from .weekly_commentary import collect_commentary
    from .weekly_research_sources import collect_research_sources
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = (pool.submit(collect_research_sources,week_end,sector_symbols=sector_symbols,allow_network=allow_network),
                pool.submit(collect_commentary,week_end,allow_network=allow_network))
        records, gaps = [], []
        for job in jobs:
            try:
                rows, messages = job.result()
                records.extend(rows)
                gaps.extend(messages)
            except (OSError, HTTPException, ValueError):
                gaps.append("一組外部來源無法取得，保留可核實的其餘資料。")
    return records, gaps


def enrich_weekly_report(report, *, db_path=None, allow_network=True, focus="", source_loader=None):
    """Persist independently dated evidence and calculations for the exact market vintage."""
    focus = focus.strip()
    if report.get("edition_type") == "research" and report.get("investigation",{}).get("focus","") == focus:
        return report
    # A selected previously published report may contain later hand-picked evidence or editorial prose.
    ancestry = set()
    while report.get("edition_type") in {"edited","analyst","research"}:
        if report["id"] in ancestry:
            raise ValueError("週報來源版本循環。")
        ancestry.add(report["id"])
        parent = report.get("investigation_parent_id") or report.get("base_report_id") or report.get("parent_report_id")
        if not parent or not (report := load_report(parent,db_path=db_path)):
            raise ValueError("未能讀取該週封存的市場數據版本。")
    tr = language_text(report.get("output_language", "zh-Hant"))
    edition = deepcopy(report)
    markets, moves, sectors, questions = _market_questions(report, focus, tr)
    rows, gaps = (source_loader or _collect)(report["week_end"], sector_symbols=sectors, allow_network=allow_network)
    end = _stamp(report["week_end"])
    ids = {r["id"] for r in edition["evidence"]}
    urls = {r.get("source_url") or r.get("url") for r in edition["evidence"]}
    captured = []
    for raw in rows:
        url = _url(raw.get("url") or raw.get("source_url"))
        try:
            release = _stamp(raw.get("published_at"))
            available = _stamp(raw.get("available_at")) or release
            if not release or not available or max(release,available) > end:
                continue
        except (ValueError, TypeError, OverflowError):
            continue
        if not url or not raw.get("id") or raw["id"] in ids or url in urls or not raw.get("summary"):
            continue
        title = raw["title"]
        row = {**raw, "kind":"news", "label":title, "url":url, "source_url":url, "source":raw["publisher"]}
        edition["evidence"].append(row)
        captured.append(row)
        ids.add(row["id"])
        urls.add(url)
    charts = _market_charts(report, markets, moves, tr) + _fundamental_charts(captured,sectors, tr) + _company_charts(captured,sectors, tr)
    vintages = sorted((r for r in captured if r.get("publisher") == "FactSet" and r.get("metrics")),
                      key=lambda r: r["published_at"], reverse=True)
    gaps = [gap_text(gap) for gap in gaps] if tr is english else list(gaps)
    if vintages:
        for symbol in sectors:
            if not _number(vintages[0].get("sector_metrics", {}).get(symbol, {}).get("forward_pe")):
                gaps.append(tr(f"{symbol} 對應行業在最新一期文件的預測市盈率未能核實。", f"The latest document did not verify forward P/E for the sector corresponding to {symbol}."))
        if len(vintages) > 1 and any(not _number(r["metrics"].get("forward_eps_usd")) for r in vintages[:2]):
            gaps.append(tr("兩期文件未都有直接披露的未來十二個月每股盈利，市盈率取整會影響倒算的小幅修訂。", "Both documents did not disclose forward 12-month EPS directly. Rounding P/E ratios can distort small inferred revisions."))
    findings = []
    for chart in charts:
        refs = list(chart["evidence_ids"])
        sources = {r["id"]:r for r in edition["evidence"] if r["id"] in refs}
        values = tr("、", ", ").join(f"{p['label']} {p['value']:g} {chart['unit']}" for p in chart["points"])
        summary = chart["caption"] + " " + values + tr("。", ".")
        ref = "D-" + chart["id"]
        source = sources[refs[0]]
        edition["evidence"].append({"id":ref, "kind":"calculation", "label":chart["title"], "title":chart["title"],
                    "summary":summary, "source":tr("Earlywinter 按所列市場及原始文件計算", "Earlywinter calculations using cited market observations and original documents"),
                    "source_url":source["source_url"], "url":source["source_url"],
                    "end_date":report["week_end"], "evidence_ids":refs})
        chart["evidence_ids"].insert(0,ref)
        findings.append({"title":chart["title"], "summary":summary, "evidence_ids":[ref,*refs]})
    edition["investigation"] = {"focus":focus, "questions":questions, "findings":findings,"charts":charts,
        "gaps":list(dict.fromkeys(gaps)), "sector_symbols":sectors, "new_source_ids":[r["id"] for r in captured]}
    edition["edition_type"]="research"
    edition["investigation_parent_id"]=report["id"]
    edition.pop("base_report_id",None)
    edition["title"]=tr("研究資料 · ", "Research evidence · ")+report["title"]
    edition["coverage"] = {**edition.get("coverage", {}), "research_documents": len(captured), "calculations": len(charts)}
    notes = ["# " + edition["title"], tr("資料截至 ", "Data through ") + report["week_end"], tr("## 本週研究問題", "## Research questions")]
    notes.extend("- " + _escape(question) for question in questions)
    for finding in findings:
        notes.extend(["### " + finding["title"], finding["summary"]])
    if captured:
        notes.append(tr("## 新增原始文件與具名解讀", "## New primary sources and attributed commentary"))
        notes.extend(f"- [{_escape(r['title'])}]({r['source_url']})　{_escape(r['publisher'])} · {r['published_at'][:10]}"
                     for r in captured)
    if gaps:
        notes.extend([tr("## 仍待核實", "## Evidence gaps"), *["- " + _escape(gap) for gap in dict.fromkeys(gaps)]])
    notes.extend([tr("## 封存行情與當週消息", "## Archived market data and news"), report["markdown"].partition("\n")[2].lstrip()])
    edition["markdown"] = "\n\n".join(notes)
    ident = save_report(edition,db_path=db_path)
    return load_report(ident,db_path=db_path)
