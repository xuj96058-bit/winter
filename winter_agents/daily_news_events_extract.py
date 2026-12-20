"""Index exact news passages with deterministic rules, without model calls or credentials."""
from __future__ import annotations

import re

from early_winter_news.entities import normalize_ticker
from . import vibe_news

# These are search labels only. Research consumes the original quoted evidence.
_WARNING = r"\bprofit warnings?\b|盈利警告|盈警|[虧亏][損损][預预]警"
_GUIDANCE = r"\b(?:guidance|outlook|forecasts?|projects?|expects?)\b|指引|展望|[預预][計计測测期]"
_RESULTS = r"\b(?:earnings|eps|net (?:income|loss|profit)|profits?|results?)\b|[業业][績绩]|[財财][報报]|盈利|[淨净]利"
_SALES = r"\bsales\b|[銷销]售|[銷销]量"
_EVENT_RULES = {
    "profit_warning": _WARNING,
    "merger": r"\b(?:mergers?|merg(?:e[sd]?|ing)|acqui(?:sitions?|re[sd]?|ring)|takeover)\b|收[購购]|[併并][購购]|合[併并]",
    "capital_action": r"\b(?:dividends?|buybacks?|repurchases?|stock split|share offering|financing)\b|派息|回[購购]|股息|融[資资]",
    "macro": r"\b(?:fed|federal reserve|fomc|central bank|ecb|pboc|hkma|bo[je]|cpi|pce|ppi|gdp|pmi|inflation|"
             r"monetary|(?:interest|target|policy) rates?|treasur(?:y|ies)|yields?|(?:un)?employment|payrolls?|jobs|"
             r"retail sales|consumer prices|economic|economy|tariffs?|crude|energy|credit conditions|spreads?)\b|"
             r"央行|[聯联][儲储準准]|加息|降息|減息|利率|通[脹胀膨]|就[業业]|失[業业]|非[農农]|[經经][濟济]|[關关][稅税]|原油",
    "guidance": _GUIDANCE,
    "sales": _SALES,
    "earnings": _RESULTS,
    "regulatory": r"\b(?:regulator[sy]?|antitrust|lawsuit|sec|10-[kq]|8-k)\b|[監监]管|反[壟垄][斷断]|[訴诉][訟讼]",
    "company": r"\b(?:ceo|cfo|appoints?|launches?|resigns?|layoffs?)\b|任命|裁[員员]|[辭辞][職职]",
}
_FACT_RULES = {
    "guidance": _WARNING + "|" + _GUIDANCE,
    "margin": r"\bmargins?\b|毛利率|利[潤润]率",
    "cash_flow": r"\bcash[- ]?flows?\b|[現现]金流",
    "revenue": r"\brevenues?\b|[營营]收|收入",
    "sales": _SALES,
    "earnings": _RESULTS,
}
_SKIP = re.compile(r"^(?:https?://|subscribe\b|sign up\b|click here\b|read more\b|advertisement\b|"
                   r"all rights reserved|©|[訂订][閱阅]|[點点][擊击]|[廣广]告)|"
                   r"\b(?:forward[- ]looking statements?|safe harbor|privacy policy)\b", re.I)
_MAJOR = re.compile(r"profit warning|guidance|outlook|earnings|financial results|reports? .{0,22}sales|"
                    r"acqui[rs]|merger|8-K|10-[KQ]|盈利警告|盈警|業績|业绩|收購|收购|指引", re.I)
_MONTHS = ("January February March April May June July August September October November December").split()
_QUARTERS = ["first", "second", "third", "fourth"]
_QUALIFIED = re.compile(r"\b(?:NASDAQ|NYSE|NYSEARCA)\s*:\s*([A-Z]{1,6}(?:[.-][A-Z])?)\b"
                       r"|(?<!\w)\$([A-Z]{1,6}(?:[.-][A-Z])?)\b")
_VALUE = re.compile(r"(?<![a-zA-Z0-9_.])(?:US\$|HK\$|[$€£¥]|(?:USD|HKD|CNY)\s+)?[+\-−]?\d+(?:,\d{3})*(?:\.\d+)?"
                    r"(?:\s?(?:%|％|percent(?:age points?)?|basis points?|billion|million|trillion|億|亿|萬|万))?", re.I)


def symbols_for(raw):
    from .equity import _catalogue
    title = raw["title"]
    sid = raw["source_id"]
    explicit = []
    if sid.startswith("sec_") and sid != "sec_press":
        explicit.append(sid[4:].upper())
    if sid == "hkex_announcements" and (match := re.match(r"^\s*(\d{4,5})\b", title)):
        explicit.append(normalize_ticker(match[1] + ".HK"))
    explicit.extend(a or b for a, b in _QUALIFIED.findall(title))
    # The local listing catalogue also covers firms beyond the issuer-feed shortlist.
    # Free text such as "A", "IT" or a year is not a share-class identifier.
    _, aliases, pattern = _catalogue()
    explicit.extend(aliases[m.group().casefold()] for m in pattern.finditer(title)
                    if not m.group().isdigit() and (len(m.group()) >= 4 or not m.group().isascii()))
    explicit.extend(item["symbol"] for item in vibe_news._matches(title, "", raw["url"])
                    if item["kind"] == "company")
    if sid in {"nvidia", "apple", "costco_ir"}:
        explicit.append({"nvidia":"NVDA", "apple":"AAPL", "costco_ir":"COST"}[sid])
    return sorted(set(filter(None, explicit)))


def period_for(raw):
    text = (raw["title"] + " " + raw["summary"][:400]).strip()
    for pattern, year_first in (
        (r"\bFY\s*(20\d\d)[ -]+Q([1-4])\b", True),
        (r"\bQ([1-4])\s+(?:FY\s*)?(20\d\d)\b", False),
        (r"\b([1-4])Q\s*(20\d\d)\b", False),
    ):
        if match := re.search(pattern, text, re.I):
            year, quarter = match.groups() if year_first else match.groups()[::-1]
            return f"FY{year}-Q{quarter}"
    match = re.search(r"\b(first|second|third|fourth) quarter (?:of )?fiscal(?: year)? (20\d\d)\b", text, re.I)
    if match:
        return f"FY{match[2]}-Q{1 + _QUARTERS.index(match[1].lower())}"
    month_names = "|".join(_MONTHS)
    match = re.search(rf"\b({month_names}) (20\d\d) (?:sales|results)", text, re.I)
    if match:
        return f"{match[2]}-{1 + _MONTHS.index(match[1].title()):02d}"
    match = re.search(rf"Reports ({month_names}) Sales Results", raw["title"], re.I)
    if match:
        month = 1 + _MONTHS.index(match[1].title())
        pub = vibe_news._stamp(raw["published_at"], end=True)
        return f"{pub.year - int(month > pub.month):04d}-{month:02d}"
    return None


def document_parts(raw):
    """Retain exact source offsets; a decimal point is not a sentence boundary."""
    fields = ["title"]
    if raw["summary"] and raw["summary"].strip() not in raw["content"]:
        fields.append("summary")
    if raw["content"]:
        fields.append("content")
    for field in fields:
        source = raw[field]
        start = 0
        while start < len(source):
            if source[start].isspace():
                start += 1
                continue
            end = min(start + 320, len(source))
            sample = source[start:end]
            boundary = re.search(r"(?<=[。！？])|(?<=[.!?])(?=\s)|\n", sample)
            if boundary:
                end = start + boundary.start()
            elif end < len(source) and (space := sample.rfind(" ")) > 120:
                end = start + space
            end = max(start + 1, end)
            quote = source[start:end].rstrip()
            if quote:
                yield {"field": field, "offset": start, "quote": quote}
            start = end


def chunks(raw):
    batch, size = [], 0
    for part in document_parts(raw):
        additional = len(part["quote"].encode())
        if batch and (size + additional > 2100 or len(batch) >= 9):
            yield batch
            batch, size = [], 0
        batch.append(part)
        size += additional
    if batch:
        yield batch


def _label(text, rules, default):
    return next((label for label, pattern in rules.items() if re.search(pattern, text, re.I)), default)


def extract_chunk(title, parts):
    """Only annotate original spans. Preserve the same chunk boundaries for in-flight versions."""
    facts, seen = [], set()
    for part in parts:
        quote = part["quote"]
        key = " ".join(quote.split())
        if not key or key in seen or _SKIP.search(key) or not re.search(r"\w", key):
            continue
        seen.add(key)
        facts.append(dict(part, label=_label(quote, _FACT_RULES, "event"),
                          values=[m.group() for m in _VALUE.finditer(quote)]))
    return dict(status="completed", event_type=_label(title[:420], _EVENT_RULES, "other"), facts=facts)


def notice_metadata(raw):
    """Resolve only the SEC collector's exact empty-body issuer/accession notice."""
    from .investment_research import CIK_BY_SYMBOL
    if raw["source_kind"] != "official" or raw["summary"].strip() or raw["content"].strip():
        return None
    match = re.fullmatch(r"([A-Z]+) · SEC (8-K|10-[QK])(/A)? · (\d{10}-\d{2}-\d{6})", raw["title"])
    if not match:
        return None
    symbol, form, amendment, accession = match.groups()
    cik = CIK_BY_SYMBOL.get(symbol)
    expected = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/"
    if (not cik or raw["source_id"] != "sec_" + symbol.lower() or
            not re.fullmatch(re.escape(expected) + r"[A-Za-z0-9_.-]+\.html?", raw["url"])):
        return None
    form += amendment or ""
    return dict(status="completed",event_type="filing_notice",facts=[
        dict(label="filing_form", field="title", offset=match.start(2), quote=form, values=[]),
        dict(label="filing_date", field="published_at", offset=0, quote=raw["published_at"], values=[])])


def analyst_price_target(raw):
    if raw["source_kind"] not in {"media","research"}:
        return False
    return bool(re.search(r"\b(?:cut(?:ting|s)?|lower(?:ing|s|ed)?|rais(?:ing|es?|ed)|hik(?:ing|es?|ed)|"
                          r"trim(?:ming|s|med)?|lift(?:ing|s|ed)?|boost(?:ing|s|ed)?)\b"
                          r"[^.!?]{0,85}\bprice targets?\b|"
                          r"\bprice targets?\b[^.!?]{0,35}\b(?:cut|lowered|raised|hiked|trimmed|lifted|boosted)\b",
                          raw["title"],re.I))


def guidance_anchors(text):
    """A shared movement and two reported amounts distinguish coverage of a particular revision."""
    if not re.search(r"guidance|forecast|outlook|指引|預測|预测|盈警|預警|预警", text, re.I):
        return None
    up = bool(re.search(r"\b(?:rais(?:e[ds]?|ing)|lift(?:s|ed)?|hik(?:e[ds]?|ing))\b|上[調调修]", text,re.I))
    down = bool(re.search(r"\b(?:cut(?:s|ting)?|lower(?:ed|s)?|slash(?:ed|es)?)\b|下[調调修]", text,re.I))
    if up == down:
        return None
    quantities = {re.sub(r"[\s,]", "", v.group()).casefold() for v in _VALUE.finditer(text)
                  if re.search(r"[%％$€£¥]|billion|million|trillion|percent|億|亿|萬|万",v.group(),re.I)}
    return (up, quantities) if len(quantities) >= 2 else None


def event_identity(raw, symbols, event_type, period, article_id):
    # A shared reporting period and issuer permit joining independently worded earnings/sales releases.
    # Guidance can change several times in one fiscal period; preserve its source identity.
    if len(symbols) == 1 and period and event_type in {"earnings", "sales"}:
        key = [symbols[0], event_type, period]
    else:
        key = ["article", article_id or raw["url"]]
    return "DE-" + vibe_news._digest(key)[:24]

