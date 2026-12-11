"""Investment-desk research for issuer disclosures and related US equity-sector funds."""
from __future__ import annotations

from datetime import timedelta
from hashlib import sha256
import json
import math
import re
from urllib.parse import unquote, urlsplit


POLICY = "issuer_reported_revenue_yoy_v2"
EVENT_TYPE = "issuer_reported_revenue_yoy"
# Symbols identify the US listing. The ETF column is an industry proxy, not a holdings lookup.
# Issuer CIKs match config/sec_universe.json. EDGAR's common hostname alone is insufficient.
_ISSUERS = {
    "AAPL": ("XLK", 320193, "apple.com", "Apple"),
    "ADBE": ("XLK", 796343, "adobe.com", "Adobe"),
    "AMD": ("XLK", 2488, "amd.com", "Advanced Micro Devices"),
    "AMZN": ("XLY", 1018724, "aboutamazon.com amazon.com", "Amazon"),
    "AVGO": ("XLK", 1730168, "broadcom.com", "Broadcom"),
    "COST": ("XLP", 909832, "costco.com", "Costco"),
    "CRM": ("XLK", 1108524, "salesforce.com", "Salesforce"),
    "CSCO": ("XLK", 858877, "cisco.com", "Cisco"),
    "GOOGL": ("XLC", 1652044, "abc.xyz", "Alphabet"),
    "IBM": ("XLK", 51143, "ibm.com", "IBM"),
    "JNJ": ("XLV", 200406, "jnj.com", "Johnson & Johnson"),
    "JPM": ("XLF", 19617, "jpmorganchase.com", "JPMorgan"),
    "META": ("XLC", 1326801, "atmeta.com fb.com", "Meta Platforms"),
    "MSFT": ("XLK", 789019, "microsoft.com", "Microsoft"),
    "MU": ("XLK", 723125, "micron.com", "Micron"),
    "NKE": ("XLY", 320187, "nike.com", "Nike"),
    "NVDA": ("XLK", 1045810, "nvidia.com", "NVIDIA"),
    "ORCL": ("XLK", 1341439, "oracle.com", "Oracle"),
    "TSLA": ("XLY", 1318605, "tesla.com", "Tesla"),
    "WMT": ("XLP", 104169, "walmart.com", "Walmart"),
    "XOM": ("XLE", 2115436, "exxonmobil.com", "ExxonMobil"),
}
STOCK_SYMBOLS = tuple(_ISSUERS)
SECTOR_BY_SYMBOL = {symbol: detail[0] for symbol, detail in _ISSUERS.items()}
CIK_BY_SYMBOL = {symbol: detail[1] for symbol, detail in _ISSUERS.items()}
_DIRECT_INDUSTRIES = {
    "XLB": r"materials sector|metals producers|mining companies|chemical manufacturers",
    "XLC": r"communication services sector|telecom operators|media companies",
    "XLE": r"energy sector|oil producers|oilfield services companies|refiners",
    "XLF": r"financial sector|banking sector|commercial banks|US banks|U\.S\. banks|insurers",
    "XLI": r"industrials sector|industrial manufacturers|aerospace suppliers|rail operators",
    "XLK": r"technology sector|semiconductor (?:makers|manufacturers|industry)|software companies",
    "XLP": r"consumer staples sector|grocery (?:retailers|chains)|food manufacturers",
    "XLRE": r"real estate sector|equity REITs|property developers",
    "XLU": r"utilities sector|electric utilities|water utilities",
    "XLV": r"health ?care sector|pharmaceutical companies|biotech companies|medical device makers",
    "XLY": r"consumer discretionary sector|automakers|apparel retailers|restaurant chains",
}
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_AMOUNT = rf"(?:US\$|\$|USD\s+)\s*({_NUMBER})\s*(billion|million)\b"
_UP = r"up|rose|grew|increased"
_DOWN = r"down|fell|declined|decreased|dropped"
_YOY = (r"(?:year[- ](?:over|on)[- ]year|from (?:a year ago|the year[- ]ago (?:quarter|period)|"
        r"(?:the )?same (?:quarter|period) (?:last year|a year ago))|versus (?:the )?prior[- ]year quarter)")
_CHANGE = re.compile(rf"\b({_UP}|{_DOWN})\s+(?:by\s+)?({_NUMBER})\s*(?:%|percent)\s+{_YOY}\b", re.I)
_PAIR = re.compile(rf"\b(?:versus|(?:up |down )?from|compared (?:to|with))\s+{_AMOUNT}\s+"
                   r"(?:a year (?:ago|earlier)|(?:in )?the (?:prior[- ]year|year[- ]ago) quarter|"
                   r"(?:in )?the same (?:quarter|period) last year|last year)\b", re.I)
_NEGATIVE = re.compile(r"\b(?:forecast\w*|expect\w*|guidance|could|estimated?|projec(?:t|ts|ted|tion)|"
                       r"would|might|target(?:s|ed)?|pro forma|restat\w*|retract\w*|not|never|denies|denied)\b", re.I)
_SENTENCES = re.compile(r"(?<=[.!?;])\s+(?=[A-Z$])|[\n\r]+")
_REPORTED = re.compile(r"\b(?:earnings|results|10-Q)\b", re.I)
_QUARTER = r"(first|second|third|fourth)[- ]quarter"
_QUARTERS = ("first", "second", "third", "fourth")
_SUBJECT = re.compile(r"^(?:(?:the company|[A-Za-z &.]+?)\s+(?:reported|posted)\s+)?"
                      r"(?:(?:quarterly|total|consolidated|reported|GAAP)\s+)*(?:net )?(?:revenue[s]?|sales)\b", re.I)
_OTHER_METRIC = re.compile(r"\s+(?:and|while|with|but)\s+(?=(?:[A-Za-z-]+\s+){0,5}"
                           r"(?:revenue[s]?|sales|income|margin|EPS|profit)\b)", re.I)


def _digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _named(title, symbol):
    name = _ISSUERS[symbol][3]
    return bool(re.search(r"(?<![\w])" + re.escape(symbol) + r"(?![\w])", title)
                or re.search(r"(?<![\w])" + re.escape(name) + r"(?![\w])", title, re.I))


def _issuer(row):
    """Use both the security named in the title and its IR site or issuer-specific filing path."""
    try:
        uri = urlsplit(row.get("url") or "")
        host = (uri.hostname or "").lower()
        if uri.scheme != "https" or uri.username or uri.password or uri.port not in (None, 443):
            return None
    except ValueError:
        return None
    title = row.get("title") or ""
    if host in {"sec.gov", "www.sec.gov"}:
        match = re.fullmatch(r"/Archives/edgar/data/(\d{1,10})/(\d{18})/[\w.-]+\.(?:htm|html|txt)", uri.path, re.I)
        possibles = [s for s, cik in CIK_BY_SYMBOL.items() if match and cik == int(match[1])]
        channel = row.get("reference") or row.get("source_id")
        if row.get("origin") == "public_feed" and isinstance(channel, str) and channel.startswith("sec_"):
            possibles = [s for s in possibles if channel == "sec_" + s.lower()]
        accession = re.search(r"\b(\d{10}-\d{2}-\d{6})\b", title)
        if accession and (not match or accession[1].replace("-", "") != match[2]):
            return None
    else:
        possibles = [s for s, (_, _, domains, _) in _ISSUERS.items()
                     if any(host == d or host.endswith("." + d) for d in domains.split())]
    names = [s for s in STOCK_SYMBOLS if _named(title, s)]
    return names[0] if len(names) == 1 and names[0] in possibles else None


def _period(row):
    # Calendar publication year is not necessarily the fiscal year. Never substitute it.
    title = row.get("title") or ""
    path = unquote(urlsplit(row.get("url") or "").path)
    text = re.sub(r"[-_/]+", " ", title + " " + path)
    quarters = {int(q) for q in re.findall(r"\bQ([1-4])\b", text, re.I)}
    quarters.update(_QUARTERS.index(q.lower()) + 1 for q in re.findall(_QUARTER, text, re.I))
    years = set(re.findall(r"\b(?:FY|fiscal(?: year)?)\s*(20\d{2})(?!\d)", text, re.I))
    years.update(re.findall(_QUARTER.replace("(first|second|third|fourth)", "(?:first|second|third|fourth)")
                            + r"\s+(20\d{2})\b", text, re.I))
    years.update(re.findall(r"\bQ[1-4]\s+(20\d{2})\b", text, re.I))
    if len(quarters) == len(years) == 1:
        return f"FY{years.pop()}-Q{quarters.pop()}"
    return None


def _number(text):
    return float(text.replace(",", ""))


def _billions(amount, unit):
    return _number(amount) / (1000 if unit.lower() == "million" else 1)


def _facts(excerpt, symbol):
    results = []
    for sentence in _SENTENCES.split(excerpt):
        sentence = sentence.strip()
        subject = _SUBJECT.match(sentence)
        if not subject:
            continue
        predicate = sentence[subject.end():].lstrip()
        if not re.match(r"(?:of\s+(?=US\$|USD\s|\$)|(?:was|were|totalled|totaled|reached|amounted|"
                        r"increased|grew|rose|fell|decreased|declined|dropped)\b)", predicate, re.I):
            continue
        # A competitor's reported results, divisional sales or a forecast cannot certify the issuer.
        lead = subject[0].lower()
        if (" reported " in lead or " posted " in lead) and not (
                lead.startswith("the company ") or _named(subject[0], symbol)):
            continue
        clause = _OTHER_METRIC.split(sentence, maxsplit=1)[0]
        if _NEGATIVE.search(clause) or re.search(r"\b(?:annual|full[- ]year|year[- ]to[- ]date|constant currency|"
                                                r"organic|adjusted)\b", clause, re.I):
            continue
        amount = re.search(_AMOUNT, clause, re.I)
        if not amount:
            continue
        current = _billions(amount[1], amount[2])
        if current <= 0:
            continue
        changes = [(1 if m[1].lower() in _UP.split("|") else -1) * _number(m[2])
                   for m in _CHANGE.finditer(clause)]
        prior_match = _PAIR.search(clause[amount.end():])
        prior = _billions(prior_match[1], prior_match[2]) if prior_match else None
        if prior is not None and prior <= 0:
            continue
        calculated = 100 * (current / prior - 1) if prior is not None else None
        if len(set(changes)) > 1 or (changes and calculated is not None and abs(changes[0]-calculated) > 0.55):
            return None
        change = changes[0] if changes else calculated
        if change is not None and math.isfinite(change) and change >= -100:
            results.append(dict(name="consolidated_revenue_yoy", current_usd_billion=current,
                                prior_usd_billion=prior, change_pct=round(change, 4), quote=clause))
    if results and all((row["current_usd_billion"], row["change_pct"]) ==
                       (results[0]["current_usd_billion"], results[0]["change_pct"]) for row in results):
        return results[0]
    return None


def _verified(row):
    symbol = _issuer(row)
    if not symbol or not _REPORTED.search(row.get("title") or ""):
        return None
    # Existing issuer-specific Apple/NVIDIA feed checks are stricter about source ID and headline.
    # Their expanded coverage is through independently bound EDGAR filings.
    host = (urlsplit(row.get("url") or "").hostname or "").lower()
    if symbol in {"AAPL","NVDA"} and host not in {"sec.gov","www.sec.gov"}:
        return None
    period = _period(row)
    metric = _facts(row.get("excerpt") or "", symbol) if period else None
    return (symbol, period, metric) if metric else None


def enrich_event(event, row):
    """Turn sufficiently sourced issuer news into a stock hypothesis; preserve accepted legacy rules."""
    event = dict(event, **{k: row[k] for k in ("origin", "reference", "publication_precision", "captured_at",
                                               "historical_reconstruction", "time_basis") if k in row})
    if event.get("rule_id") and event.get("reason") != "no_qualified_event":
        return event
    symbol = _issuer(row)
    if not symbol:
        return event
    if not event.get("symbol"):
        event = dict(event, symbol=symbol, issuer=symbol, sector_etf=SECTOR_BY_SYMBOL[symbol])
    match = _verified(row)
    if not match:
        return event
    from . import vibe_news
    symbol, period, metric = match
    pct = metric["change_pct"]
    direction = "buy" if pct >= 10 else "sell" if pct <= -10 else "hold"
    reason = "verified_consolidated_revenue_yoy" if direction != "hold" else "inside_research_threshold"
    try:
        published = vibe_news._stamp(row["published_at"])
        available = vibe_news._stamp(row["available_at"])
        if not published <= available <= published + timedelta(hours=72):
            direction, reason = "hold", "stale_when_observed"
    except (TypeError, KeyError, ValueError):
        direction, reason = "hold", "invalid_observation_time"
    event_id = "EV-" + _digest([symbol, "quarterly_revenue_yoy", period])[:24]
    return dict(event, event_type=EVENT_TYPE, rule_id=POLICY, event_id=event_id, issuer=symbol,
                symbol=symbol, sector_etf=SECTOR_BY_SYMBOL[symbol], period=period, observed_pct=pct,
                current_revenue_usd_billion=metric["current_usd_billion"], reported_metric=metric,
                direction=direction, reason=reason)


def valid_event(event, as_of):
    from . import vibe_news
    try:
        found = _verified(event)
        if not found:
            return False
        symbol, period, metric = found
        published, available, cutoff = (vibe_news._stamp(v) for v in
                                         (event["published_at"], event["available_at"], as_of))
        change = metric["change_pct"]
        return (published <= available <= cutoff <= published + timedelta(hours=72)
                and event["event_type"] == EVENT_TYPE and event["rule_id"] == POLICY
                and event["event_id"] == "EV-" + _digest([symbol, "quarterly_revenue_yoy", period])[:24]
                and event["symbol"] == event["issuer"] == symbol and event["period"] == period
                and event["sector_etf"] == SECTOR_BY_SYMBOL[symbol]
                and event["observed_pct"] == change and event["reported_metric"] == metric
                and bool(event["evidence_id"]) and bool(re.fullmatch(r"[a-f0-9]{64}", event["source_sha256"]))
                and abs(change) >= 10 and event["direction"] == ("buy" if change > 0 else "sell"))
    except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
        return False


_OPERATING_DIRECTION = re.compile(
    r"\b(revenues?|sales|profits?|earnings|net income|margins?|orders|demand|production|shipments?|"
    r"bookings|subscriptions?|costs?|expenses?|losses)\s+(?:(?:was|were|are|have|had|has|also|"
    r"reportedly|net|overall|sharply)\s+){0,3}"
    r"(up|rose|grew|increased|improved|expanded|down|fell|decreased|declined|dropped|contracted)\b", re.I)


def direct_sector_link(row, target, *, supporting=True):
    """Check relevance and reject exclusively adverse operating changes as positive sector support."""
    title, body = row.get("title") or "", row.get("excerpt") or row.get("body") or ""
    if supporting:
        changes = set()
        for fact in _OPERATING_DIRECTION.finditer(body):
            metric, trend = (term.lower() for term in fact.groups())
            positive = trend in {"up","rose","grew","increased","improved","expanded"}
            if metric in {"cost","costs","expense","expenses","losses"}:
                positive = not positive
            changes.add(positive)
        if changes == {False}:
            return False
    if target in {"SMH", "IGV"}:
        from . import equity_etfs
        return equity_etfs.direct_theme_link(row, target)
    if target not in _DIRECT_INDUSTRIES:
        return False
    source = _issuer(row)
    if source:
        if SECTOR_BY_SYMBOL[source] != target:
            return False
        return bool(re.search(r"\b(?:revenue|sales|margin|orders|profits?|earnings|demand|output|shipments?)\b",
                              body, re.I) and _REPORTED.search(title))
    for sentence in _SENTENCES.split(title + ". " + body):
        if (re.search(r"\b(?:" + _DIRECT_INDUSTRIES[target] + r")\b", sentence, re.I)
                and re.search(r"\b(?:sales|profits?|margins?|orders|demand|revenue|earnings|production)\b", sentence, re.I)
                and re.search(r"\b(?:grew|rose|fell|increased|decreased|declined|improved|contracted|dropped)\b",
                              sentence, re.I) and not _NEGATIVE.search(sentence)):
            return True
    return False



def _citation(row):
    fields = ("evidence_id", "publisher", "title", "url", "excerpt", "published_at", "available_at",
              "source_sha256", "origin", "reference", "publication_precision", "captured_at", "historical_reconstruction", "time_basis")
    citation = {k: row.get(k) for k in fields if row.get(k) is not None}
    if row.get("historical_reconstruction") or row.get("origin") in {"weekly_source_cache", "research_archive"}:
        citation["text_basis"] = "已封存的來源摘錄或研究摘要"
    elif str(row.get("reference", "")).startswith("sec_") and row.get("event_type") == EVENT_TYPE:
        citation["text_basis"] = "由 SEC 申報的 XBRL 數字計算"
    elif row.get("origin") == "public_feed":
        citation["text_basis"] = "公開渠道收錄的標題及摘錄"
    elif "text_basis" in row:
        citation["text_basis"] = row["text_basis"]
    return citation


_NEGATIVE_RESULT = re.compile(
    r"\b(?:margin[s]?|net (?:income|earnings)|operating (?:income|profit)|cash flow|demand|orders|"
    r"guidance|outlook)\b.{0,28}?\b(?:fell|down|declined|decreased|cut|contracted|weakened)\b|"
    r"\b(?:cut|lowered|reduced)\b.{0,26}?\b(?:guidance|outlook)\b", re.I)
_POSITIVE_RESULT = re.compile(
    r"\b(?:margin[s]?|net (?:income|earnings)|operating (?:income|profit)|cash flow|demand|orders|"
    r"guidance|outlook)\b.{0,28}?\b(?:rose|up|grew|increased|improved|expanded)\b|"
    r"\b(?:raised|increased)\b.{0,26}?\b(?:guidance|outlook)\b", re.I)


def _causal(row, as_of):
    from . import vibe_news
    try:
        available = vibe_news._stamp(row["available_at"])
        return (vibe_news._stamp(row["published_at"]) <= available
                and (as_of is None or available <= vibe_news._stamp(as_of)))
    except (ValueError, TypeError, KeyError):
        return False


def flag_conflicting_disclosures(events, context, *, as_of=None):
    """Abstain when distinct, already available versions disagree on the same comparable issuer fact."""
    grouped = {}
    for row in context:
        symbol = row.get("symbol")
        period = row.get("period")
        growth = row.get("observed_pct")
        if (not period or not symbol or not isinstance(growth, (float, int)) or not math.isfinite(growth)
                or row.get("rule_id") not in {POLICY, "issuer_quarterly_revenue_yoy_v1", "costco_monthly_net_sales_yoy_v1"}
                or _issuer(row) != symbol):
            continue
        kind = "monthly_sales" if row.get("event_type") == "monthly_net_sales_yoy" else "quarterly_revenue"
        grouped.setdefault((symbol, period, kind), []).append(row)
    for event in events:
        if event.get("direction") not in {"buy", "sell"} or event.get("observed_pct") is None:
            continue
        kind = "monthly_sales" if event.get("event_type") == "monthly_net_sales_yoy" else "quarterly_revenue"
        group = grouped.get((event.get("symbol"), event.get("period"), kind), ())
        threshold = as_of or event.get("available_at")
        current = event.get("current_sales_usd_billion") or event.get("current_revenue_usd_billion")
        conflicts = {}
        for other in group:
            identifier = other.get("evidence_id")
            if not identifier or identifier == event.get("evidence_id") or not _causal(other, threshold):
                continue
            alternative = other.get("current_sales_usd_billion") or other.get("current_revenue_usd_billion")
            # Permit a published percentage rounded to one whole point and dollar amounts rounded to 1%.
            amount_disagrees = (current and alternative and
                                not math.isclose(current, alternative, rel_tol=0.01, abs_tol=0.0005))
            if abs(other["observed_pct"] - event["observed_pct"]) > 0.55 or amount_disagrees:
                conflicts[identifier] = _citation(other)
        if conflicts:
            event.update(direction="hold", reason="conflicting_issuer_disclosures",
                         contrary_evidence=list(conflicts.values()))


def build_report(event, *, as_of=None):
    """Produce a structured research handoff using only text and clocks present in this decision."""
    symbol = event.get("symbol")
    sector = event.get("sector_etf") or SECTOR_BY_SYMBOL.get(symbol)
    weekly = event.get("event_type") == "weekly_sector_news"
    direction = event.get("direction") or "hold"
    period = event.get("period")
    grade = "insufficient"
    thesis = "目前資料不足以建立可交易的個股或板塊論點。"
    risks = []
    metric = None
    cited = []
    contrary = []
    relationship = "待核實個股及所屬行業。"
    if weekly:
        cited = [_citation(row) for row in event.get("evidence") or [] if _causal(row, as_of)]
        contrary = [_citation(row) for row in event.get("contrary_evidence") or [] if _causal(row, as_of)]
        if not contrary:
            contrary = [_citation(row) for row in event.get("assessment") or []
                        if row.get("driver") == "against" and _causal(row, as_of)]
        target = event.get("sector_target") or symbol
        direct = [row for row in cited if direct_sector_link(row, target)]
        verified = False
        if cited and _causal(event, as_of):
            from . import news_sector_strategy
            verified = news_sector_strategy.valid_event(event, as_of or event["available_at"])
        if verified and (direct or target == "CASH"):
            grade = "corroborated_sector"
            thesis = (f"板塊模型選擇 {target}。採用 {len(cited)} 項獨立來源，"
                      f"其中 {len(direct)} 項直接涉及所選行業或發行公司。")
        elif verified:
            thesis = f"模型選擇 {target}，但支持資料與該行業的關聯仍需核實。"
        sector = symbol
        relationship = "行業股票 ETF，單一公司的消息仍須獲獨立板塊證據佐證。"
        risks = ["行業內各公司的營收、成本和盈利可能分化。", "多個消息來源可能反映同一項市場因素。"]
        invalidation = "若新披露與板塊論點相反，或直接支持的資料被修訂，重新評估持倉。"
        horizon = "至下一次每週板塊審議。"
    else:
        if event.get("url") and event.get("excerpt") and _causal(event, as_of):
            cited = [_citation(event)]
        contrary = [_citation(row) for row in event.get("contrary_evidence") or [] if _causal(row, as_of)]
        if symbol and sector:
            relationship = f"{symbol} 是個股，{sector} 是同業比較用的板塊 ETF。成分股及持倉權重須另外核實。"
        if event.get("event_type") == EVENT_TYPE:
            extracted = _verified(event)
            verified = bool(extracted and extracted == (symbol, period, event.get("reported_metric"))
                            and event.get("observed_pct") == extracted[2]["change_pct"] and _causal(event, as_of))
        else:
            verified = (event.get("rule_id") in {"costco_monthly_net_sales_yoy_v1", "issuer_quarterly_revenue_yoy_v1"}
                        and event.get("event_type") in {"quarterly_revenue_yoy","monthly_net_sales_yoy"}
                        and symbol is not None and _issuer(event) == symbol
                        and event.get("observed_pct") is not None and _causal(event, as_of))
        if cited and verified:
            grade = "issuer_primary"
            pct = event["observed_pct"]
            measure = "月度淨銷售額" if event["event_type"] == "monthly_net_sales_yoy" else "季度綜合營收"
            metric = dict(event.get("reported_metric") or dict(
                name=event["event_type"], change_pct=pct,
                current_usd_billion=event.get("current_sales_usd_billion") or event.get("current_revenue_usd_billion"),
                prior_usd_billion=event.get("prior_sales_usd_billion")))
            thesis = f"{symbol} 在 {period} 的{measure}按年變動 {pct:+g}%。"
            if abs(pct) < 10:
                thesis += " 變幅低於現行策略的 10% 研究門檻。"
            elif direction == "hold":
                thesis += " 數字達到門檻，當次決策維持觀察。"
            else:
                thesis += " 變幅達到門檻，交策略及風控審議。"
            pattern = _NEGATIVE_RESULT if pct > 0 else _POSITIVE_RESULT
            reverse_qoq = re.compile(r"\b(?:" + (_DOWN if pct > 0 else _UP) + r")\b[^,;]{0,70}"
                                     r"\b(?:prior quarter|previous quarter|preceding quarter|sequentially|"
                                     r"quarter[- ]over[- ]quarter)\b", re.I)
            for sentence in _SENTENCES.split(event["excerpt"]):
                if pattern.search(sentence) or reverse_qoq.search(sentence):
                    contrary.append(dict(_citation(event), excerpt=sentence))
            if contrary:
                risks.append("請覆核報告引用的相反營運指標、展望或同一期間的披露差異。")
            if event.get("reason") == "conflicting_issuer_disclosures":
                thesis += " 已收錄的同期間數字不一致，須核實修訂公告及會計口徑。"
        elif cited and symbol:
            thesis = f"{symbol} 的資料已收錄。這項消息未能核實符合策略要求的財年、季度、指標及比較基準。"
        risks.append("營收增減尚須與利潤率、估值及市場預期一同檢視。")
        invalidation = "若公司修訂已披露數字、同比期間或指標口徑，須重做個股分析。"
        horizon = "個股事件觀察期自公告起 72 小時，擬單有效期由執行部另計。"
    actionable = direction in {"buy", "sell"} and grade != "insufficient"
    from . import equity_etfs
    related = list(equity_etfs.related_funds(symbol))
    if weekly and symbol:
        related = [symbol]
    return dict(version="investment_desk_research_v2", instrument=symbol, asset_class="etf" if weekly else
                ("stock" if symbol in SECTOR_BY_SYMBOL else "unassigned"), related_etf=sector, related_etfs=related,
                relationship=relationship,
                decision=direction if actionable else "hold", actionability="candidate" if actionable else "watch",
                reason=event.get("reason") or "insufficient_evidence", period=period, thesis=thesis, metric=metric,
                evidence_grade=grade, evidence=cited, contrary_evidence=contrary, risks=risks,
                invalidation=invalidation, horizon=horizon, as_of=(
                    as_of.isoformat() if hasattr(as_of, "isoformat") else as_of or event.get("available_at")))
