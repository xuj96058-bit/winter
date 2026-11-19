"""As-of primary evidence for US earnings, valuations and company case studies."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from html import unescape
from http.client import HTTPException
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

from .weekly_market_data import PRIVATE, latest_completed_week
from .workbench.research_api import write_json

FACTSET_INDEX = "https://insight.factset.com/topic/earnings"
FACTSET_ARCHIVE = ("https://advantage.factset.com/hubfs/Website/Resources%20Section/"
                   "Research%20Desk/Earnings%20Insight/EarningsInsight_")
ISSUER_INDEX = {
    "AAPL": "https://www.apple.com/newsroom/topics/company-news/",
    "XOM": "https://investor.exxonmobil.com/company-information/press-releases?category=financial",
    "JNJ": "https://www.jnj.com/media-center/press-releases/financial",
}
ISSUER_SECTORS = {"XLE": "XOM", "XLK": "AAPL", "XLV": "JNJ"}
SECTORS = {
    "XLB": ("Materials", "原材料"), "XLC": ("Communication Services", "通訊服務"),
    "XLE": ("Energy", "能源"), "XLF": ("Financials", "金融"), "XLI": ("Industrials", "工業"),
    "XLK": ("Information Technology", "科技"), "XLP": ("Consumer Staples", "必需消費"),
    "XLRE": ("Real Estate", "房地產"), "XLU": ("Utilities", "公用事業"),
    "XLV": ("Health Care", "醫療"), "XLY": ("Consumer Discretionary", "非必需消費"),
}
# Illustrative issuers, not a historical membership/weight assertion.
SEC_CASES = {"XLB": ("DOW",1659910), "XLC": ("GOOGL",1652044), "XLF": ("JPM",19617),
             "XLI": ("CAT",18230), "XLP": ("PG",80424), "XLRE": ("PLD",1045609),
             "XLU": ("NEE",753308), "XLV": ("JNJ",200406), "XLY": ("HD",354950),
             "XLE": ("CVX",93410), "XLK": ("MSFT",789019)}
NUM = r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
DATE = MONTH + r" \d{1,2}, \d{4}"
ORDINAL = {"first":1, "second":2, "third":3, "fourth":4}
ERRORS = (OSError, HTTPException, ValueError, KeyError, TypeError, ImportError)
SCHEMA = 1


def _get(url, limit=4_000_000, agent="Mozilla/5.0 (Earlywinter research)"):
    request = Request(url, headers={"User-Agent": agent, "Accept": "*/*"})
    with urlopen(request, timeout=8) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("source exceeds size limit")
    return raw


def _plain(html):
    html = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", html, flags=re.I | re.S)
    return " ".join(unescape(re.sub("<[^>]*>", " ", html)).split())


def _number(match, group=1):
    return float(match[group].replace(",", ""))


def _stamp():
    return datetime.now(timezone.utc).isoformat()


def _row(url, day, publisher, title, summary, **fields):
    return {"id": "R-" + sha256(url.encode()).hexdigest()[:12], "url": url, "publisher": publisher,
            "title": title, "summary": summary, "published_at": day, "retrieved_at": _stamp(), **fields}


def _quarter_after(quarter):
    q, y = map(int, re.fullmatch(r"Q([1-4]) (\d{4})", quarter).groups())
    return f"Q{q % 4 + 1} {y + (q == 4)}"


def _parse_report(pages, expected_day, url):
    # Word's exported PDFs insert spaces within some hyphenated terms and digits.
    def clean(page):
        page = " ".join(page.split())
        page = re.sub(r"\s*-\s*", "-", page)
        return re.sub(r"(?<=\d) (?=\d(?:[.,%)]|\b))", "", page)

    head = clean(pages[0])
    match = re.search(r"EARNINGS INSIGHT\s+(" + DATE + r")\s+Key Metrics", head, re.I)
    if not match or datetime.strptime(match[1], "%B %d, %Y").date() != expected_day:
        raise ValueError("edition date mismatch")
    cleaned = [clean(page) for page in pages]
    text = " ".join(cleaned)
    # The "Topic of the Week" can discuss a different quarter or index universe.
    # Current-season scorecard/revisions and sector valuation belong to the
    # standard overview and following sections, located by the publisher's own TOC.
    overview = re.search(r"\bOverview\s+(\d{1,2})\b", cleaned[1]) if len(cleaned) > 1 else None
    if overview:
        start = int(overview[1]) - 1
        standard = " ".join(cleaned[start:]) if 1 <= start < len(cleaned) and "Overview" in cleaned[start] else ""
    else:
        standard = " ".join(cleaned[1:])
    quarter_match = re.search(r"Earnings (?:Scorecard|Growth|Decline):\s*For (Q[1-4] \d{4})", head, re.I)
    if not quarter_match:
        raise ValueError("reporting quarter missing")
    quarter = quarter_match[1].upper()
    metrics, sector_metrics = {}, {}
    labels = {"reporting_pct":"已公布業績比例", "positive_eps_surprise_pct":"已公布業績公司中盈利高於預期的比例",
              "aggregate_eps_surprise_pct":"已公布業績公司的整體盈利相對預期差幅",
              "blended_earnings_growth_pct":"綜合盈利按年增長", "forward_pe":"預期十二個月市盈率",
              "forward_pe_5y_avg":"預期市盈率五年均值", "forward_pe_10y_avg":"預期市盈率十年均值"}
    patterns = {
        "reporting_pct": r"with (" + NUM + r")% of S&P 500 companies reporting actual results",
        "positive_eps_surprise_pct": r"reporting actual results\), (" + NUM + r")% of S&P 500 companies have reported a positive EPS surprise",
        "blended_earnings_growth_pct": r"the blended \(year-over-year\) earnings (growth|decline) rate for the S&P 500 is (" + NUM + r")%",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, head, re.I)
        if match:
            if key == "blended_earnings_growth_pct":
                metrics[key] = -abs(_number(match, 2)) if match[1].lower() == "decline" else _number(match, 2)
            else:
                metrics[key] = _number(match)
    valuation = re.search(r"Valuation: The forward 12-month P/E ratio for the S&P 500 is (" + NUM + r")\.(.{0,170})", head, re.I)
    if valuation:
        metrics["forward_pe"] = _number(valuation)
        for years in (5,10):
            avg = re.search(fr"\b{years}-year average (?:of |\()(" + NUM + r")", valuation[2], re.I)
            if avg:
                metrics[f"forward_pe_{years}y_avg"] = _number(avg)
    surprise = re.search(r"In aggregate, companies are reporting earnings that are (" + NUM +
                         r")% (above|below) (?:the )?(?:estimates|expectations)", standard, re.I)
    if surprise:
        metrics["aggregate_eps_surprise_pct"] = (-1 if surprise[2].lower() == "below" else 1) * abs(_number(surprise))
    forecast_quarter = _quarter_after(quarter)
    forecast = re.search(fr"For {forecast_quarter}, analysts are (?:projecting|predicting|calling for) "
                         r"(?:\(year-over-year\) )?earnings (growth|decline) of (" + NUM + r")%", standard, re.I)
    if forecast:
        metrics["next_quarter_earnings_growth_pct"] = (-1 if forecast[1].lower() == "decline" else 1) * abs(_number(forecast, 2))

    # Association is local to the source sentence. A price date never defaults to the report date.
    price_date = ""
    basis = re.search(r"On (" + MONTH + r" \d{1,2})(?:, (\d{4}))?, the forward 12-month P/E ratio for the S&P 500 was (" +
                      NUM + r")\. This forward 12-month P/E ratio was based on a closing price of (" + NUM +
                      r") and a forward 12-month EPS estimate of \$\s*(" + NUM + r")", text, re.I)
    if basis and _number(basis, 3) == metrics.get("forward_pe"):
        basis_day = datetime.strptime(f"{basis[1]}, {basis[2] or expected_day.year}", "%B %d, %Y").date()
        if 0 <= (expected_day - basis_day).days <= 7:
            price_date = basis_day.isoformat()
            metrics.update(index_close=_number(basis,4), forward_eps_usd=_number(basis,5))
    close = re.search(r"bottom-up target price for the S&P 500 is [\d,.]+, which is [\d.]+% (?:above|below) the closing price of (" +
                      NUM + r")", standard, re.I)
    if close:
        metrics.setdefault("index_close", _number(close))

    # Decimals are part of the sentence.
    for passage in re.findall(r"At the sector level, ((?:(?!\.\s)[\s\S]){0,700})", standard, re.I):
        if not re.search(r"(?:highest|lowest) forward 12-month P/E ratios", passage, re.I):
            continue
        for symbol,(name,_) in SECTORS.items():
            pe = re.search(r"\b" + name + r" \(\s*(" + NUM + r")\s*\)", passage, re.I)
            if pe:
                sector_metrics.setdefault(symbol,{})["forward_pe"] = _number(pe)
    for symbol,(name,_) in SECTORS.items():
        growth = re.search(r"blended earnings (growth rate|decline) for the " + name +
                           r" sector has (?:increased|decreased|improved|declined) to (" + NUM + r")%", standard, re.I)
        if growth:
            sector_metrics.setdefault(symbol,{})["blended_earnings_growth_pct"] = (
                -abs(_number(growth,2)) if growth[1].lower() == "decline" else _number(growth,2))
    if not metrics:
        raise ValueError("no comparable index metrics")
    sentences = []
    for key, label in labels.items():
        if key in metrics:
            unit = "%" if key.endswith("_pct") else "倍"
            sentences.append(f"標普500{label}{metrics[key]:g}{unit}")
    if forecast:
        sentences.append(f"分析師預期{forecast_quarter}盈利按年增長{metrics['next_quarter_earnings_growth_pct']:g}%")
    if "index_close" in metrics:
        sentences.append((f"{price_date} " if price_date else "報告採用的") + f"指數收市點數{metrics['index_close']:,.2f} 點")
    if "forward_eps_usd" in metrics:
        sentences.append(f"預期十二個月每股盈利{metrics['forward_eps_usd']:g}美元")
    for symbol, vals in sector_metrics.items():
        name = SECTORS[symbol][1]
        for key, value in vals.items():
            sentences.append(f"{name}{labels[key]}{value:g}" + ("%" if key.endswith("_pct") else "倍"))
    return _row(url, expected_day.isoformat(), "FactSet", f"FactSet Earnings Insight · {expected_day} · {quarter}",
                f"{quarter}。"+ "。".join(sentences)+"。", source_type="institutional_research", acquisition="dated_research_archive",
                report_date=expected_day.isoformat(), quarter=quarter, forecast_quarter=forecast_quarter, price_date=price_date,
                metrics=metrics, sector_metrics=sector_metrics)


def _report_pdf(day, url, end):
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    raw = _get(url, 8_000_000)
    if not raw.startswith(b"%PDF"):
        raise ValueError("not a PDF")
    try:
        reader = PdfReader(BytesIO(raw))
        if not 1 <= len(reader.pages) <= 75:
            raise ValueError("unexpected report length")
        metadata = reader.metadata
        # A later-modified PDF may contain revisions. Its creation time is not a publication timestamp.
        revised = [v.date() for v in (metadata.creation_date, metadata.modification_date) if v] if metadata else []
        available = max([day, *revised])
        if available > end:
            raise ValueError("later revision")
        row = _parse_report([page.extract_text() for page in reader.pages], day, url)
    except PdfReadError as exc:
        raise ValueError("invalid report PDF") from exc
    row.update(available_at=available.isoformat(), content_sha256=sha256(raw).hexdigest())
    return row


def _factset_reports(end):
    # The publisher's earnings topic index includes reports released ahead of market holidays.
    # Some article buttons point only to the current file. Check dated archive copies and the
    # printed date on page 1. Suffix A is used on some editions.
    days = set()
    first = end - timedelta(days=34)
    try:
        page = _get(FACTSET_INDEX).decode("utf-8")
        for label in re.findall(r"<h6\b[^>]*>\s*(" + DATE + r")\s*</h6>", page, re.I):
            day = datetime.strptime(label,"%B %d, %Y").date()
            if first <= day <= end:
                days.add(day)
    except ERRORS:
        pass
    # Older dates can have dropped off the current topic index. Cover the common
    # Thursday holiday editions and Friday editions, still verifying each actual report.
    days.update(end-timedelta(days=i) for i in range(35) if (end-timedelta(days=i)).weekday() in (3,4))
    rows, failures = [], []
    unavailable = 0
    for day in sorted(days, reverse=True):
        if len(rows) == 2:
            break
        if rows and day >= date.fromisoformat(rows[-1]["report_date"]):
            continue
        for suffix in ("","A"):
            url = f"{FACTSET_ARCHIVE}{day:%m%d%y}{suffix}.pdf"
            try:
                row = _report_pdf(day, url, end)
            except HTTPError as exc:
                exc.close()
                if exc.code not in {404, 410}:
                    failures.append(f"{day} HTTP {exc.code}")
                    unavailable += 1
                else:
                    unavailable = 0
                if unavailable >= 3:
                    break
                continue
            except ERRORS as exc:
                failures.append(f"{day} {type(exc).__name__}")
                if isinstance(exc, (OSError, HTTPException)):
                    unavailable += 1
                if unavailable >= 3:
                    break
                continue
            unavailable = 0
            rows.append(row)
            break
        if unavailable >= 3:
            break
    errors = []
    if len(rows) < 2 or (rows and (end-date.fromisoformat(rows[0]["report_date"])).days > 6):
        errors.append(f"FactSet 截至 {end} 的本期或比較期缺失（已核實 {len(rows)} 期）。")
    if failures:
        errors.append("FactSet 部分候選檔案未能核實：" + "、".join(dict.fromkeys(failures))[:120])
    return rows, errors


COMPANY_LABELS = {"revenue_usd":"營收", "net_income_usd":"淨利", "diluted_eps_usd":"攤薄每股盈利",
        "operating_cash_flow_usd":"經營現金流", "free_cash_flow_usd":"自由現金流",
        "shareholder_distributions_usd":"合計分派", "dividends_usd":"股息", "repurchases_usd":"回購"}


def _company_row(symbol, issuer, sector, period, url, published, metrics, **fields):
    if not metrics:
        raise ValueError("no dated numeric company evidence")
    facts = []
    for key, amount in metrics.items():
        if key == "diluted_eps_usd":
            facts.append(f"{COMPANY_LABELS[key]}{amount:g}美元")
        else:
            facts.append(f"{COMPANY_LABELS[key]}{amount/1e8:g}億美元")
    summary = f"{issuer} {period}，" + "，".join(facts) + "。"
    return _row(url, published[:10], issuer, f"{issuer} ({symbol}) · {period} · 業績",
                summary, source_type="company_filing", acquisition="issuer_archive", symbol=symbol,
                sector_symbol=sector, quarter=period, metrics=metrics, **fields) | {"published_at":published}


def _issuer_candidates(symbol, page, end):
    items = []
    if symbol == "AAPL":
        for attrs in re.findall(r"<a\b[^>]+>", page, re.I):
            match = re.search(r'href="(/newsroom/\d{4}/\d{2}/apple-reports-[a-z-]+quarter-results/)"', attrs)
            posted = re.search(r"Posted on ("+DATE+")", attrs, re.I)
            if match and posted:
                items.append((datetime.strptime(posted[1], "%B %d, %Y").date(),
                              urljoin(ISSUER_INDEX[symbol], match[1])))
    elif symbol == "XOM":
        for when,url in re.findall(r'<time datetime="(\d{4}-\d{2}-\d{2})[^"]*">[^<]*</time>\s*</div>\s*'
                                   r'<h2[^>]*>\s*<a href="(https://investor\.exxonmobil\.com/'
                                   r'company-information/press-releases/detail/\d+/exxonmobil-announces-[^"]+results)"',
                                   page, re.I):
            items.append((date.fromisoformat(when),url))
    elif symbol == "JNJ":
        for block in re.split(r"""class=['"]PagePromo-date['"]>""", page, flags=re.I)[1:]:
            when = re.match(DATE, block)
            # Only the lead card following this date belongs to the release.
            link = re.search(r'href="(https://www\.jnj\.com/media-center/press-releases/[^"]+)"', block)
            if when and link and re.search(r"reports-q[1-4]-\d{4}-results", link[1]):
                items.append((datetime.strptime(when[0], "%B %d, %Y").date(), link[1]))
    return sorted({(day,url) for day,url in items if 0 <= (end-day).days <= 125}, reverse=True)


def _apple_pdf(page, day, article, end):
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    link = re.search(r'href="([^"]*/(?:[^"/]*consolidated[_-]financial[_-]statements|[^"/]*consolidated[_-]data)[^"/]*\.pdf)"',
                     page, re.I)
    if not link:
        raise ValueError("statement link missing")
    url = urljoin(article, unescape(link[1]))
    if urlsplit(url).hostname not in ("www.apple.com","images.apple.com") or urlsplit(url).scheme != "https":
        raise ValueError("unexpected statement host")
    raw = _get(url)
    try:
        pdf = PdfReader(BytesIO(raw))
        dates = [d.date() for d in (pdf.metadata.creation_date, pdf.metadata.modification_date) if d] if pdf.metadata else []
        if not dates or max(dates)>end or not raw.startswith(b"%PDF"):
            raise ValueError("statement version unavailable at cutoff")
        txt = " ".join(pdf.pages[0].extract_text().split())
    except PdfReadError as exc:
        raise ValueError("invalid statement PDF") from exc
    dates_match = re.search(r"Three Months Ended (?:[A-Za-z]+ Months Ended )?("+DATE+r") ("+DATE+r")",txt)
    if not dates_match or "STATEMENTS OF OPERATIONS" not in txt or "(In millions" not in txt:
        raise ValueError("statement units/columns unavailable")
    current = datetime.strptime(dates_match[1], "%B %d, %Y").date()
    prior = datetime.strptime(dates_match[2], "%B %d, %Y").date()
    if current >= day or not 340 <= (current-prior).days <= 380:
        raise ValueError("unexpected financial statement period")
    metrics = {}
    for key, label in (("revenue_usd",r"Total net sales(?: \(\d+\))?"),("net_income_usd","Net income"),("diluted_eps_usd","Diluted")):
        # Dollar markers distinguish EPS from the subsequent diluted share count.
        pattern = label + (r" \$\s*" if key=="diluted_eps_usd" else r"\s+\$?\s*") + "(" + NUM + ")"
        val = re.search(pattern, txt, re.I)
        if val:
            metrics[key] = _number(val) * (1 if key == "diluted_eps_usd" else 1e6)
    return _company_row("AAPL","Apple","XLK",f"截至 {current} 的三個月",url,day.isoformat(),metrics,
                        period_end=current.isoformat(), release_url=article, document_type="quarterly_financial_statements",
                        available_at=max([day,*dates]).isoformat(),
                        content_sha256=sha256(raw).hexdigest())


def _xom_release(page, day, url):
    dated = re.search("Released ("+DATE+")",_plain(page))
    if not dated or datetime.strptime(dated[1],"%B %d, %Y").date()!=day:
        raise ValueError("release date mismatch")
    text = _plain(page)
    lead = re.search(r"(?:ExxonMobil(?: Holdings)? Corporation|ExxonMobil) today announced (first|second|third|fourth)"
                     r"[- ]quarter (\d{4}) earnings of \$\s*(" + NUM + r") billion, or \$\s*(" + NUM + r") per share",text,re.I)
    if not lead:
        raise ValueError("quarterly financial results missing")
    paragraph = text[lead.end():lead.end()+600]
    metrics = {"net_income_usd":_number(lead,3)*1e9, "diluted_eps_usd":_number(lead,4)}
    for key, before, after in (
            ("operating_cash_flow_usd",r"cash flow from operating activities (?:was|of)", ""),
            ("free_cash_flow_usd",r"free cash flow (?:was|of)", ""),
            ("shareholder_distributions_usd",r"shareholder distributions (?:totaled|totalled|of)", ""),
            ("dividends_usd",r"including",r" of dividends"),
            ("repurchases_usd",r"and",r" of share repurchases")):
        m = re.search(before + r" \$\s*(" + NUM + r") billion" + after, paragraph, re.I)
        if m:
            metrics[key] = _number(m)*1e9
    return _company_row("XOM","ExxonMobil","XLE",f"Q{ORDINAL[lead[1].lower()]} {lead[2]}",
                        url,day.isoformat(),metrics, document_type="quarterly_earnings_release",
                        content_sha256=sha256(page.encode()).hexdigest())


def _jnj_release(page, day, url, end):
    published = re.search(r'property="article:published_time" content="(\d{4}-\d{2}-\d{2})', page)
    modified = re.search(r'property="article:modified_time" content="(\d{4}-\d{2}-\d{2})', page)
    if not published or published[1] != day.isoformat():
        raise ValueError("release date mismatch")
    available = max(day, date.fromisoformat(modified[1]) if modified else day)
    if available > end:
        raise ValueError("later issuer revision")
    # The summary table specifies both units and column order. Restrict parsing to
    # its Reported section so adjusted EPS, YTD values and guidance cannot substitute.
    text = " ".join(_plain(page).replace("\u200e","").split())
    title = re.search(r"reports (Q[1-4]) (\d{4}) results", text, re.I)
    table = re.search(r"Overall financial results\s+(Q[1-4])\s*\(\$ in Millions, except EPS\)\s*"
                      r"(\d{4})\s+(\d{4})\s+% Change\s+Reported\s+(.{0,350})", text, re.I)
    if not title or not table or title.groups()!=table.groups()[:2] or int(table[2])-int(table[3])!=1:
        raise ValueError("ambiguous quarter or financial table")
    # Parse standard $x, $(x), and ($x) signs, rejecting an unrecognised line.
    metrics = {}
    reported = re.split(r"\bAdjusted\b",table[4],maxsplit=1,flags=re.I)[0]
    for key,label in (("revenue_usd","Sales"),("net_income_usd","Net Earnings"),("diluted_eps_usd",r"EPS \(diluted\)")):
        value = re.search(label + r"\s+(\(?\s*\$\s*\(?)(" + NUM + r")(\)?)", reported, re.I)
        if value:
            amount = _number(value,2)
            if "(" in value[1]:
                if not value[3]:
                    continue
                amount = -abs(amount)
            metrics[key] = amount * (1 if key=="diluted_eps_usd" else 1e6)
    return _company_row("JNJ","Johnson & Johnson","XLV",f"{table[1]} {table[2]}",url,day.isoformat(),metrics,
                        document_type="quarterly_earnings_release", available_at=available.isoformat(),
                        content_sha256=sha256(page.encode()).hexdigest())


def _issuer_reports(symbol, end):
    index = _get(ISSUER_INDEX[symbol]).decode("utf-8")
    candidates = _issuer_candidates(symbol,index,end)
    if not candidates:
        raise ValueError("no dated issuer archive candidate")
    day,url = candidates[0]
    page = _get(url).decode("utf-8")
    if symbol == "AAPL":
        pub = re.search(r'"datePublished"\s*:\s*"(\d{4}-\d{2}-\d{2})',page)
        if not pub or pub[1]!=day.isoformat():
            raise ValueError("press release date mismatch")
        return [_apple_pdf(page,day,url,end)], []
    if symbol == "JNJ":
        return [_jnj_release(page,day,url,end)], []
    return [_xom_release(page,day,url)], []


def _sec_report(sector, end):
    # Same fair-access identity validated by the news module. Never invent or store a contact.
    from modules.news.early_winter_news.sec_universe import sec_user_agent
    agent = sec_user_agent(os.getenv("SEC_USER_AGENT",""))
    symbol,cik = SEC_CASES[sector]
    padded = f"CIK{cik:010d}"
    submissions = json.loads(_get(f"https://data.sec.gov/submissions/{padded}.json", agent=agent))
    data = submissions["filings"]["recent"]
    for i,form in enumerate(data["form"]):
        if form not in {"10-Q","10-K"}:
            continue
        filed = date.fromisoformat(data["filingDate"][i])
        accepted = datetime.fromisoformat(data["acceptanceDateTime"][i].replace("Z","+00:00"))
        if accepted.tzinfo is None or accepted.astimezone(timezone.utc).date()>end or not 0 <= (end-filed).days <= 125:
            continue
        accn,doc,period_end = data["accessionNumber"][i],data["primaryDocument"][i],data["reportDate"][i]
        if not re.fullmatch(r"\d{10}-\d{2}-\d{6}",accn) or not re.fullmatch(r"[\w.-]+\.htm[l]?",doc,re.I):
            continue
        break
    else:
        raise ValueError("no eligible filing")
    # Look up this accession and exact fiscal end, excluding later restatements.
    # 10-K reports the fiscal year. For 10-Q select quarterly figures only.
    metrics = {}
    start = None
    for key,tag in (("net_income_usd","NetIncomeLoss"),("diluted_eps_usd","EarningsPerShareDiluted")):
        path = f"https://data.sec.gov/api/xbrl/companyconcept/{padded}/us-gaap/{tag}.json"
        try:
            concept = json.loads(_get(path,agent=agent))
        except HTTPError as exc:
            if exc.code == 404:
                continue
            raise
        unit = "USD/shares" if key=="diluted_eps_usd" else "USD"
        values = set()
        for fact in concept["units"].get(unit,()):
            if (fact.get("accn"),fact.get("end"),fact.get("form"),fact.get("filed")) != (accn,period_end,form,filed.isoformat()):
                continue
            duration = (date.fromisoformat(period_end)-date.fromisoformat(fact["start"])).days
            if not (70<=duration<=110 if form=="10-Q" else 340<=duration<=380):
                continue
            amount = fact["val"]
            if isinstance(amount,(int,float)) and not isinstance(amount,bool) and math.isfinite(amount):
                values.add((fact["start"],amount))
        if len(values)==1:
            since,amount = values.pop()
            if start is None or start == since:
                start = since
                metrics[key] = amount
    url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-','')}/{doc}"
    row = _company_row(symbol,submissions["name"],sector,f"{start} 至 {period_end} ({form})",url,
                       accepted.isoformat(),metrics, period_start=start, period_end=period_end,
                       document_type=form, accession=accn)
    row["acquisition"] = "sec_xbrl_filing"
    return [row], []


def _cached_provider(root, key, end, allow_network, fetch):
    path = root / end.isoformat() / f"{key}.json"
    cached = []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if (payload["schema"],payload["week_end"],payload["provider"])!=(SCHEMA,end.isoformat(),key):
            raise ValueError("wrong cache")
        for row in payload["records"]:
            dates = [date.fromisoformat(row[k][:10]) for k in ("published_at","available_at") if row.get(k)]
            host = urlsplit(row["url"]).hostname
            expected_host = ("advantage.factset.com" if key=="FactSet" else "www.sec.gov" if key.startswith("SEC-")
                             else urlsplit(ISSUER_INDEX[key]).hostname)
            if (not dates or max(dates)>end or urlsplit(row["url"]).scheme!="https" or host!=expected_host
                    and not (key=="AAPL" and host=="images.apple.com") or not row["metrics"]):
                raise ValueError("invalid dated source receipt")
            cached.append(row)
        if payload["complete"] and cached:
            return cached,[]
    except ERRORS:
        cached=[]
    if not allow_network:
        return cached,[f"{key} 未有完整的本機來源存檔。"]
    try:
        rows,errors=fetch()
        if cached:
            rows=list({row["url"]:row for row in [*cached,*rows]}.values())
        if rows:
            try:
                write_json(path, {"schema":SCHEMA,"provider":key,"week_end":end.isoformat(),
                                  "complete":not errors,"records":rows})
            except (ValueError,OSError):
                errors.append(f"{key} 證據已取得，未能寫入本機存檔。")
        return rows,errors
    except ERRORS as exc:
        return cached,[f"{key} 原始文件未能核實（{type(exc).__name__}）。"]


def collect_research_sources(week_end, *, sector_symbols=(), allow_network=True, cache_dir=None):
    """Collect two verified FactSet vintages and dated example issuers for the selected sectors."""
    end = date.fromisoformat(week_end)
    if end.isoformat()!=week_end or end.weekday()!=4 or week_end>latest_completed_week():
        raise ValueError("請選擇已結束的星期五。")
    root = Path(cache_dir) if cache_dir is not None else PRIVATE / "weekly_research_source_cache"
    sectors = list(dict.fromkeys(s for s in sector_symbols if s in SECTORS))[:3]
    providers = {"FactSet":lambda: _factset_reports(end)}
    for sector in sectors:
        issuer = ISSUER_SECTORS.get(sector)
        if issuer:
            providers[issuer]=lambda s=issuer: _issuer_reports(s,end)
        if os.getenv("SEC_USER_AGENT") or (root/end.isoformat()/f"SEC-{sector}.json").exists():
            providers["SEC-"+sector]=lambda s=sector: _sec_report(s,end)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda k:_cached_provider(root,k,end,allow_network,providers[k]), providers))
    rows=[r for group,_ in results for r in group]
    errors=[e for _,group in results for e in group]
    for sector in sectors:
        if not any(row.get("sector_symbol")==sector for row in rows):
            contact = ("；SEC 申報擷取需要在環境中提供帶聯絡方式的 SEC_USER_AGENT"
                       if allow_network and not os.getenv("SEC_USER_AGENT") else "")
            errors.append(f"{SECTORS[sector][1]}個別公司缺少可核實的當期披露{contact}。")
    return rows,errors


