"""Gather two separately attributable public announcements for the research department."""
from datetime import datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from html import unescape
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .equity import _catalogue, _cutoff, _issuer_rows, equity_candidates
from .output_language import wording


_COMPARE = re.compile(r"比較|比较|對比|对比|對照|对照|異同|异同|差異|差异|(?:有何|什[麼么]|哪些|哪[裡里])不同|"
                      r"\b(?:compar(?:e|ing|ison)|contrast|differences?|differ|versus|vs\.?)\b", re.I)
_DISCLOSURE = re.compile(r"公告|財報|财报|業績發布|业绩发布|業績公佈|业绩公布|"
                         r"\b(?:announcements?|disclosures?|filings?|(?:earnings|press|results?) releases?)\b", re.I)
_PAIR = re.compile(r"兩家|两家|兩間|两间|兩個公司|两个公司|另一家|(?:\band\b|\bversus\b|\bvs\.?\b)|"
                   r"\b(?:two|both) (?:firms|companies|issuers)\b|[與与和及、]", re.I)
_DIRECT_TEST = re.compile(r"(?:直接|立即|進行|进行|執行|执行|然後|然后|再|幫我|帮我)?回[測测]|"
                          r"\b(?:run|execute|perform|then|directly)\s+(?:a |the )?(?:historical )?backtest\b|^\s*backtest\b", re.I)
_DRAFT = re.compile(r"草[稿案]|擬[稿定]|拟[稿定]|寫成策略|写成策略|draft|testable hypothes", re.I)
_NO_DRAFT = re.compile(r"(?:不要|不用|不需(?:要)?|無需|无需|別|别|先不|不)[^，,。.;；]{0,8}(?:草[稿案]|策略|擬稿|拟稿)|"
                       r"(?:只|僅|仅)(?:要|需)?(?:比較|比较|對比|对比)|"
                       r"\b(?:only|just) (?:compare|contrast)|\bcomparison only|"
                       r"\b(?:do not|don't|don’t|without|no|skip)\s+(?:a |the |any |writing )?(?:draft|strategy)", re.I)
_ALIASES = {"微軟": "MSFT", "輝達": "NVDA", "英特尔": "INTC", "超微半導體": "AMD", "超微半导体": "AMD",
            "好市多": "COST", "開市客": "COST", "开市客": "COST", "谷歌": "GOOGL", "特斯拉": "TSLA"}
# Issuer-controlled sites supplement EDGAR when a site is known. EDGAR uses the public ticker-to-CIK table.
_IR = {"NVDA": "https://nvidianews.nvidia.com/news?q=earnings",
       "AMD": "https://ir.amd.com/news-events/press-releases", "AAPL": "https://www.apple.com/newsroom/",
       "MSFT": "https://www.microsoft.com/en-us/Investor/earnings/", "INTC": "https://www.intc.com/news-events/press-releases",
       "COST": "https://investor.costco.com/news/", "TSLA": "https://ir.tesla.com/",
       "AMZN": "https://ir.aboutamazon.com/", "GOOGL": "https://abc.xyz/investor/", "GOOG": "https://abc.xyz/investor/",
       "ASML": "https://www.asml.com/en/news/press-releases", "SBUX": "https://investor.starbucks.com/",
       "XOM": "https://corporate.exxonmobil.com/", "JNJ": "https://www.jnj.com/media-center/press-releases"}
_EXTRA_DOMAINS = {"INTC": ("intel.com",), "AMZN": ("amazon.com",)}
_URL = re.compile(r"https?://[^\s<>'\"()\[\]，。！？、；「」『』【】]+", re.I)
_LINK_END = ".,;!?：:"
_LATEST = re.compile(r"最新|最近|近期|latest|newest|most recent|current", re.I)
_QUARTERLY = re.compile(r"季[度報报]|第?[一二三四1-4]季|上季|本季|quarter(?:ly)?|\bq[1-4]\b", re.I)
_RESULTS = re.compile(r"業績|业绩|財報|财报|財務[報报]|财务[報报]|earnings|financial results?", re.I)
_NOT_RESULTS = re.compile(r"proxy statement|def(?:initive)?\s*14a|annual meeting of shareholders|"
                          r"conference call invitation|(?:to|will) (?:report|release|announce) (?:first|second|third|fourth|quarter|financial)|"
                          r"業績發布會通知|业绩发布会通知", re.I)
_RESULTS_TITLE = re.compile(r"業績|业绩|財[報务務]|财[务报]|季[報报]|earnings|(?:fiscal|quarter(?:ly)?|financial|annual|"
                            r"year|q[1-4])\b.{0,70}\bresults\b|results\b.{0,70}\b(?:quarter|fiscal|year)|"
                            r"financial statements?|(?:form )?10-[qk]\b|20-f\b", re.I)


def announcement_urls(text):
    return list(dict.fromkeys(m.group().rstrip(_LINK_END) for m in _URL.finditer(text or "")))


def announcement_symbols(text):
    """Extract share identifiers from what the user wrote, ignoring tickers embedded in URLs."""
    text = _URL.sub(" ", text or "")
    # Model/department names and later conditional strategy details are not comparison subjects.
    text = re.split(r"[,，;；。]\s*(?:如果|假如|如有|若|若有|if\b|then\b)", text, maxsplit=1, flags=re.I)[0]
    for alias, ticker in _ALIASES.items():
        text = text.replace(alias, " " + ticker + " ")
    _, aliases, _ = _catalogue()
    # In a comparison lowercase conventional tickers often flank a conjunction (nvda and amd).
    for term in re.findall(r"(?<![a-z0-9])([a-z]{2,5})(?![a-z0-9])", text, re.ASCII):
        if term.upper() in _IR:
            text = re.sub(r"(?<![a-z0-9])" + term + r"(?![a-z0-9])", term.upper(), text, flags=re.ASCII)
    found = equity_candidates(text)
    found.difference_update({"SEC", "IR", "GAAP", "YOY", "EBIT", "EBITDA"})
    def position(symbol):
        terms = [symbol, *(name for name, ticker in aliases.items() if ticker == symbol)]
        return min((m.start() for term in terms if (m := re.search(r"(?<![a-z0-9])" + re.escape(term) +
                    r"(?![a-z0-9])", text, re.I | re.ASCII))), default=len(text))
    return sorted(found, key=lambda symbol: (position(symbol), symbol))


def announcement_draft_intent(question):
    clauses = re.split(r"[。;；!?！？]|[,，]\s*(?=然後|然后|再|另外|並|并|解[釋释]|如果|若|if\b|then\b)|\b(?:and then|then)\b",
                       question, flags=re.I)
    comparing_disclosures = any(_COMPARE.search(c) and _DISCLOSURE.search(c) for c in clauses)
    followup_comparison = any(_DISCLOSURE.search(a) and _COMPARE.search(b)
                              and re.search(r"指引|展望|兩份|两份|guidance|outlook|\bthem\b", b, re.I)
                              for a, b in zip(clauses, clauses[1:]))
    if not (comparing_disclosures or followup_comparison):
        return None
    actionable = re.sub(r"(?:不要|不用|不需(?:要)?|先不|[別别不])(?:再|先|直接|執行|执行)?回[測测]|"
                        r"\b(?:do not|don't|don’t|without|no|skip) (?:run(?:ning)? |doing )?(?:a |the )?backtest", "", question, flags=re.I)
    direct = re.search(r"(?:直接|立即|執行|执行)回[測测]|\b(?:run|perform|execute)\s+(?:a |the )?backtest", actionable, re.I)
    if direct or (_DIRECT_TEST.search(actionable) and not _DRAFT.search(question)):
        return None
    symbols = announcement_symbols(question)
    # Comparing one issuer's last two reports has its own research path.
    if len(symbols) <= 1:
        named_pair = re.search(r"兩[家間]|两[家间]|另一家|two companies|both companies|another company|other company", question, re.I)
        single_periods = re.search(r"季[報报度].{0,12}[與与和及].{0,7}年[報报度]|年[報报度].{0,12}[與与和及].{0,7}季[報报度]|"
                                   r"(?:quarterly|annual|prior|previous|current|last)\b.{0,16}\band\b", question, re.I)
        if single_periods and not named_pair:
            return None
        if not (named_pair or _PAIR.search(question) or (_DRAFT.search(question) and not symbols)):
            return None
    return {"symbols": symbols, "draft_requested": not bool(_NO_DRAFT.search(question))}


@lru_cache(maxsize=1)
def _issuers():
    return {row["symbol"]: row for row in _issuer_rows()}


def _identity(url, symbol):
    """Return the exact SEC filing or issuer site only when attributable to this company."""
    try:
        p = urlsplit(url)
        if (p.scheme != "https" or not p.hostname or p.username or p.password or p.port not in (None, 443)
                or "\\" in url or any(ord(c) < 32 for c in url) or not p.path.strip("/")):
            return ""
    except (TypeError, ValueError):
        return ""
    if p.hostname in {"www.sec.gov", "sec.gov"}:
        m = re.fullmatch(r"/Archives/edgar/data/(\d+)/(\d{18})/[\w.-]+\.(?:html?|pdf)", p.path, re.I)
        cik = _issuers().get(symbol, {}).get("cik")
        if m and cik and int(m[1]) == int(cik) and not re.search(r"-index\.html?$", p.path, re.I):
            return "sec"
        return ""
    root = urlsplit(_IR.get(symbol, "")).hostname or ""
    base = re.sub(r"^(?:(?:www|ir|investors?|corporate|nvidianews)\.)", "", root)
    for domain in (base, *_EXTRA_DOMAINS.get(symbol, ())):
        if not domain:
            continue
        prefix = p.hostname.removesuffix("." + domain) if p.hostname.endswith("." + domain) else None
        if p.hostname == domain or prefix in {"www", "ir", "investor", "investors", "news", "newsroom", "corporate", "nvidianews"}:
            if not re.search(r"/(?:community|forum|answers|support|learn|discussions?)(?:/|$)", p.path, re.I):
                return "issuer"
    return ""


def _link_key(url):
    from .department_sources import _public_url
    return _public_url(str(url).split("#", 1)[0])


def _passage(text, title, query):
    from early_winter.investment_primary_sources import _body_lines, _substantive
    from early_winter_news.research_quality import select_relevant_passages
    content = _body_lines(str(text or "")[:160000], title)
    if not content or content.strip().casefold() == title.strip().casefold():
        return ""
    if len(content) > 2200:
        chosen = select_relevant_passages(content, query or "revenue earnings outlook guidance sales", max_chars=2200)
        content = "\n".join(content[s["start"]:s["end"]] for s in chosen["spans"])
    # The existing English financial validator also recognises qualitative disclosures.
    # Apply the same fact/assertion rule to Chinese originals.
    chinese = (re.search(r"營收|营收|收入|盈利|利潤|利润|毛利|銷售|销售|指引|展望|需求|訂單|订单|合約|合同|股息|產能|产能|回購|回购", content)
               and re.search(r"\d|預[期計計]|预[期计]|成長|增长|增長|上[調调升]|下[調调降滑]|維持|维持|將|将|批准|簽訂|签订", content))
    return content.strip()[:2400] if _substantive([content]) or chinese else ""


def _local_rows(journal, sources, symbol, cutoff, historical):
    deadline = _cutoff(cutoff)
    name = _issuers().get(symbol, {}).get("name", "")
    aliases = [symbol, re.split(r"\s+(?:Corporation|Corp\.?|Inc\.?|Co\.?|Company)\b", name, flags=re.I)[0].strip(" .,")]
    for term in dict.fromkeys(aliases):
        if not term:
            continue
        if journal is not None:
            for event in journal.events(term, limit=80):
                if historical and _cutoff(event["updated_at"]) > deadline:
                    continue
                for s in event["sources"]:
                    # A reporter linking an issuer is not itself the issuer's document.
                    if s["kind"] != "primary" or (s.get("ticker") and s["ticker"] != symbol):
                        continue
                    if _link_key(s["url"]) != _link_key(s.get("origin_url") or s["url"]):
                        continue
                    yield {"id": s["evidence_id"], "event_id": event["id"], "title": s.get("source_title") or s["title"],
                           "date": s["published_at"], "kind": "primary", "url": s["url"], "publisher": s["publisher"],
                           "excerpt": s["body"], "excerpt_kind": "document_text", "symbol": symbol, "origin": "news_journal"}
        if sources is not None:
            for row in sources.search(term, cutoff, historical=historical, include_excerpts=True):
                if row.get("kind") == "primary" and row.get("symbol") in (None, "", symbol):
                    yield dict(row, symbol=symbol)


def _document_row(doc, symbol):
    data = doc.get("data", {})
    if data.get("symbol") != symbol or doc.get("content_scope") != "official_document_excerpt":
        return None
    url, stamp = doc["url"], doc["available_at"]
    published = str(data.get("publisher_publication") or "")
    # Preserve the original issuer's date. The cutoff can be later for date-only or revised documents.
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T[\d:.]+(?:Z|[+-]\d\d:\d\d))?", published, re.I):
        published = stamp
    digest = sha256((url + "\n" + stamp).encode()).hexdigest()[:24]
    return {"id": "disclosure:" + digest, "event_id": "disclosure:" + digest, "title": doc["title"],
            "symbol": symbol, "publisher": data.get("issuer") or doc["provider"], "date": published, "available_at": stamp, "url": url,
            "kind": "primary", "excerpt": "\n".join(data.get("excerpts") or []), "excerpt_kind": "document_text",
            "form": data.get("form", ""), "origin": "public_disclosure"}


def _discover(symbol, query, cutoff):
    from early_winter.investment_primary_sources import fetch_company_disclosures
    result = fetch_company_disclosures(symbol, query, as_of=_cutoff(cutoff).isoformat(), limit=3,
                                       issuer_website=_IR.get(symbol), index_public_pdfs=False)
    return [_document_row(doc, symbol) for doc in result["documents"]]


def _read_link(symbol, url, query, cutoff):
    from early_winter import investment_primary_sources as primary
    identity = _identity(url, symbol)
    if not identity:
        return None
    reader = primary._Reader(None)
    host = urlsplit(url).hostname
    try:
        if identity == "sec":
            agent = primary.sec_user_agent()
            folder, accession = url.rsplit("/", 1)[0], urlsplit(url).path.split("/")[-2]
            index_url = f"{folder}/{accession[:10]}-{accession[10:12]}-{accession[12:]}-index.htm"
            index = reader.get(index_url, {host}, agent)[0].decode("utf-8", "replace")
            m = re.search(r">Accepted\s*</div>\s*<div[^>]*>\s*(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", index, re.I)
            if not m:
                return None
            stamp = datetime.fromisoformat(m[1]).replace(tzinfo=ZoneInfo("America/New_York"))
            body, mime, final = reader.get(url, {host}, agent)
        else:
            body, mime, final = reader.get(url, {host})
            html = body.decode("utf-8", "replace") if not body.startswith(b"%PDF-") else ""
            links = primary._Links()
            links.feed(html)
            published = primary._issuer_publication(links.meta, html)
            if not published:
                return None
            stamp = primary._timestamp(published, day_end=True)
            revision = links.meta.get("article:modified_time") or links.meta.get("datemodified")
            if not revision:
                m = re.search(r'"dateModified"\s*:\s*"([^"]+)"', html, re.I)
                revision = m[1] if m else None
            if revision:
                stamp = max(stamp, primary._timestamp(revision, day_end=True))
        if stamp > _cutoff(cutoff) or _link_key(final) != _link_key(url):
            return None
        title = ""
        if not body.startswith(b"%PDF-"):
            head = re.search(r"<title\b[^>]*>(.*?)</title>", body[:180000].decode("utf-8", "replace"), re.I | re.S)
            if head:
                title = " ".join(unescape(head[1]).split())[:240]
        title = title or urlsplit(url).path.rsplit("/", 1)[-1]
        issuer = _issuers().get(symbol, {}).get("name") or symbol
        return _document_row(primary._document(body, mime, final, title, stamp, symbol, issuer, "public disclosure",
                                              query, index_public_pdfs=False,
                                              publisher_publication=published if identity == "issuer" else None), symbol)
    except primary.SEC_ERRORS:
        return None


def _matches_subject(row, query, deadline):
    title = row["title"]
    text = title + "\n" + row["excerpt"]
    if re.fullmatch(r"(?:investor relations|newsroom|press releases|financial releases|quarterly results|financial results|"
                    r"新聞中心|新闻中心|[投資资]者[關关][係系]|投資人關係)", title.strip(), re.I):
        return False
    if re.fullmatch(r"/(?:en[-/][a-z]+/)?(?:investor[-/]relations|newsroom|press[-/]releases|"
                    r"news[-/]events/press[-/]releases|news|investors?)/?(?:default\.aspx)?", urlsplit(row["url"]).path, re.I):
        return False
    if _QUARTERLY.search(query) or _RESULTS.search(query):
        if _NOT_RESULTS.search(title) or (not _RESULTS_TITLE.search(title)
                and row.get("form") not in {"8-K", "6-K", "10-K", "10-Q", "20-F", "issuer earnings release"}):
            return False
        if not re.search(r"(?:q[1-4]|quarter|results|earnings|10-[qk]|20-f|6-k|8-k|季度|季報|季报|業績|业绩|財報|财报|財務報告|财务报告)", text, re.I):
            return False
        if _QUARTERLY.search(query) and not re.search(r"\bq[1-4]\b|quarter|10-q|[一二三四1234]季|季[度報报]", text, re.I):
            return False
    quarter = re.search(r"(?<![a-z0-9])q([1-4])(?![a-z0-9])|第([一二三四1-4])季", query, re.I)
    if quarter:
        year_match = re.search(r"20\d{2}", query[max(0, quarter.start()-10):quarter.end()+12])
        num = (quarter[1] or quarter[2]).translate(str.maketrans("一二三四", "1234"))
        words = ("first", "second", "third", "fourth")
        q = rf"(?:q{num}\b|{words[int(num)-1]} quarter|第?[{'一二三四'[int(num)-1]}{num}]季)"
        period = rf"{year_match[0]}.{{0,32}}{q}|{q}.{{0,32}}{year_match[0]}" if year_match else q
        if not re.search(period, text, re.I):
            return False
    days = re.search(r"(?:過去|过去|最近|近|last|past)\s*(\d{1,4})\s*(?:天|日|days?)", query, re.I)
    return not days or _cutoff(row["date"]) >= deadline - timedelta(days=int(days[1]))


def announcement_comparison(journal, symbols, cutoff, workbench_sources=None, *, language="zh-Hant",
                            historical=False, question="", source_urls=None, allow_live=None):
    from .department_queries import _news_artifact
    t = wording(language)
    symbols = list(dict.fromkeys(symbols))
    deadline = _cutoff(cutoff)
    query = question or "company earnings announcement results outlook guidance"
    # On a clarification turn the caller supplies the reconciled URLs; the original question can still contain a rejected link.
    explicit = list(dict.fromkeys(announcement_urls(question) if source_urls is None else source_urls))
    live = not historical and (workbench_sources is not None if allow_live is None else allow_live)
    company_keys = {_issuers().get(s, {}).get("cik") or s for s in symbols}
    needs_companies = len(symbols) != 2 or len(company_keys) != 2
    evidence, missing = [], []
    # A supplied link that cannot be assigned to either issuer needs clarification, even if other sources exist.
    unverified = [u for u in explicit if not any(_identity(u, s) for s in symbols)]
    used, searched, retrieved = set(), [], []
    for symbol in symbols if not needs_companies else []:
        requested = [u for u in explicit if _identity(u, symbol)]
        keys = {_link_key(u) for u in requested}
        def suitable(rows, *, independently_verified=False):
            found = []
            for row in rows:
                if not row or (not independently_verified and not _identity(row["url"], symbol)):
                    continue
                key = _link_key(row["url"])
                if not key or key in used or (keys and key not in keys) or _cutoff(row.get("available_at") or row["date"]) > deadline:
                    continue
                excerpt = _passage(row.get("excerpt"), row["title"], query)
                if excerpt:
                    item = dict(row, excerpt=excerpt)
                    if _matches_subject(item, query, deadline):
                        found.append(item)
            return found
        candidates = suitable(_local_rows(journal, workbench_sources, symbol, cutoff, historical))
        if live and (not candidates or (_LATEST.search(query) and not requested)):
            searched.append(symbol)
            if requested:
                public = suitable((_read_link(symbol, u, query, cutoff) for u in requested[:3]))
            else:
                # The disclosure adapter validates ticker/issuer and publication date, including issuer-referred PDF hosts.
                public = suitable(_discover(symbol, query, cutoff), independently_verified=True)
            if public:
                retrieved.append(symbol)
                candidates.extend(public)
        if candidates:
            row = max(candidates, key=lambda r: _cutoff(r["date"]))
            used.add(_link_key(row["url"]))
            evidence.append(row)
        else:
            missing.append(symbol)
    title = t("兩家公司公告來源", "Company announcement sources")
    result = _news_artifact(title, " / ".join(symbols), evidence, t)
    if needs_companies:
        who = ", ".join(symbols)
        clarification = t((f"已辨認 {who}。" if who else "") + "請指定要比較的兩家公司名稱或股票代號。",
                          (f"I identified {who}. " if who else "") + "Which two companies or stock tickers should I compare?")
    elif missing or unverified:
        who = ", ".join(missing or symbols)
        clarification = t(f"請提供 {who} 的官方公告連結。需要能核對公司、發布日期及公告正文的公司或監管機構頁面。"
                          "若連結無法讀取，可在新聞收集部新增來源，填寫公司代號、原始發布者、日期、官方連結及公告原文，再回覆繼續。",
                          f"Please provide the official announcement URL for {who}, with its issuer, publication date and document text. "
                          "If the link cannot be read, add a primary source in the news department with the ticker, publisher, date, official URL and original text, then reply to continue.")
        if unverified:
            clarification += t(" 未能核對所附連結與公司的關係。", " An attached URL could not be attributed to either issuer.")
    else:
        clarification = ""
    summary = clarification or t(f"已找到 {'、'.join(symbols)} 各一份有發布日期及可引用內容的官方公告。",
                                 f"Located a dated official announcement with attributable content for each of {', '.join(symbols)}.")
    if _LATEST.search(query) and not needs_companies and not explicit:
        unavailable = [s for s in searched if s not in retrieved]
        if unavailable:
            who = ", ".join(unavailable)
            summary += t(f" {who} 的公開查詢未取得合資格公告，該公司的結果限於截止時間前的本機紀錄。",
                         f" The public search returned no qualifying document for {who}; coverage for that issuer is limited to local records as of the cutoff.")
        elif not live:
            summary += t(" 本次查詢範圍為截止時間前的本機紀錄。", " Coverage is limited to local records available by the cutoff.")
        elif retrieved:
            summary += t(" 按可取得的公開公告及本機紀錄選出各公司最近一份相符文件。",
                         " Selected each company's latest match among retrieved public disclosures and local records.")
    citations = []
    for r in evidence:
        label = t("來源摘要", "Source summary") if r.get("excerpt_kind") == "source_summary" else t("原文摘錄", "Document excerpt")
        citations.append(f"- {r['symbol']} · {r['date']} · {r['publisher']} · [{r['title']}]({r['url']})\n  {label} · {r['excerpt']}")
    result.update(symbols=symbols, queries=list(symbols), missing_symbols=missing, needs_companies=needs_companies,
                  ready=not bool(clarification), clarification=clarification, summary=summary,
                  markdown="\n\n".join([summary, *citations]), as_of=str(cutoff), source_urls=explicit,
                  public_search_attempted=searched, public_search_matched=retrieved)
    return result
