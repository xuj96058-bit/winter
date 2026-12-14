"""Acquire issuer disclosures for an A1 question from EDGAR or a trusted issuer website."""
from __future__ import annotations

from datetime import date, datetime, time as daytime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from html.parser import HTMLParser
import json
import re
import sqlite3
import time
from io import BytesIO
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree

import certifi
import urllib3

from modules.news.early_winter_news.research_quality import select_relevant_passages
from modules.news.early_winter_news.research_retrieval import _ArticleDocument, _public_addresses, _safe_url
from modules.news.early_winter_news.sec_universe import SEC_TICKERS_URL, normalize_symbol, sec_user_agent
from .weekly_research_sources import ISSUER_INDEX

SEC_HOSTS = {"www.sec.gov", "data.sec.gov"}
MAX_BYTES = 12 * 1024 * 1024
FILENAME = re.compile(r"[A-Za-z0-9_.-]+\.(?:html?|pdf)$", re.I)
DOCUMENT = re.compile(r"(?:\bQ[1-4]\b|quarter|fiscal|annual|full.year).{0,70}(?:results|earnings|reports?)|"
                      r"(?:results|earnings).{0,70}(?:quarter|fiscal|\bQ[1-4]\b)|earnings release\b", re.I)
PREVIEW = re.compile(r"conference call|will (?:report|release)|to (?:report|release)|schedule|webcast|transcript|supplemental data", re.I)
HUB = re.compile(r"financial releases|quarterly results|quarterly earnings|press releases|press center|newsroom|investor relations|financial results|our company", re.I)
HUB_TITLE = re.compile(r"(?:quarterly (?:earnings|results)|financial (?:results|press releases)|"
                       r"earnings releases|press releases|annual reports)(?: archive)?", re.I)
PERIOD_RELEASE = re.compile(r"(?:\bq[1-4]\b|\b(?:first|second|third|fourth) quarter\b|"
                            r"\b(?:fiscal|full) year\b|\b20\d{2}\b).{0,90}\b(?:earnings|results|press release)\b|"
                            r"\b(?:earnings|results|press release)\b.{0,90}(?:\bq[1-4]\b|\b20\d{2}\b)", re.I)
# Expand common Chinese questions into expressions appearing in English issuer disclosures.
CONCEPTS = (
    (r"客流|來客|客人|客户|交易量|交易筆數|traffic|transaction", "comparable transactions traffic"),
    (r"平均客單|客單價|客单|定價|定价|提價|提价|pricing|ticket", "average ticket pricing price mix"),
    (r"同店|可比|comparable|same.store", "comparable store sales comparable coffeehouse sales"),
    (r"利潤率|利润率|毛利|margin", "operating margin gross margin operating income"),
    (r"指引|展望|guidance|outlook", "guidance outlook expected fiscal"),
    (r"會員|会员|續約|续约|membership", "members renewal retention membership"),
    (r"庫存|库存|存貨|inventory", "inventory inventories"),
    (r"現金流|现金流|cash.flow", "cash flow capital expenditures"),
    (r"負債|债务|債務|debt", "debt interest expense maturities"),
)
SEC_FORMS = {"8-K", "10-Q", "10-K", "20-F", "6-K"}
SEC_ERRORS = (OSError, ValueError, KeyError, TypeError, IndexError, urllib3.exceptions.HTTPError)


def _url(value, allowed):
    try:
        parts = urlsplit(value)
        if (len(value) > 2048 or parts.scheme != "https" or parts.hostname not in allowed or parts.username is not None
                or parts.password is not None or parts.port not in (None, 443)
                or any(ord(c) < 32 or c == "\\" for c in value)):
            return None
        return urlunsplit(("https", parts.hostname, parts.path or "/", parts.query, ""))
    except (TypeError, ValueError):
        return None


class _Reader:
    """Bound the whole call. Connect to the vetted IP while checking the hostname's certificate."""
    def __init__(self, fetch, *, index_public_pdfs=True):
        self.fetch = fetch
        self.index_public_pdfs = index_public_pdfs
        self.deadline = time.monotonic() + 35
        self.remaining = 18
        self.next_sec = 0.0

    def get(self, url, hosts, identity="Winter Research/1.0"):
        hosts = set(hosts)
        for _ in range(4):
            target = _url(url, hosts)
            if not target or self.remaining <= 0 or time.monotonic() >= self.deadline:
                raise ValueError("url_or_fetch_limit")
            self.remaining -= 1
            if self.fetch:
                body, mime = self.fetch(target)
                if len(body) > MAX_BYTES:
                    raise ValueError("document_size_limit")
                return body, mime, target
            parts = urlsplit(target)
            if parts.hostname in SEC_HOSTS:
                time.sleep(max(0, self.next_sec - time.monotonic()))
                self.next_sec = time.monotonic() + 0.22
            addr = _public_addresses(parts.hostname)[0][4][0]
            budget = min(7, max(0.1, self.deadline - time.monotonic()))
            pool = urllib3.HTTPSConnectionPool(addr, port=443, assert_hostname=parts.hostname,
                server_hostname=parts.hostname, cert_reqs="CERT_REQUIRED", ca_certs=certifi.where(),
                timeout=urllib3.Timeout(connect=min(3, budget), read=budget))
            response = None
            try:
                response = pool.urlopen("GET", urlunsplit(("", "", parts.path, parts.query, "")),
                    headers={"Host": parts.hostname, "User-Agent": identity, "Accept-Encoding": "identity"},
                    retries=False, redirect=False, preload_content=False)
                if response.status in (301, 302, 303, 307, 308) and response.headers.get("Location"):
                    url = urljoin(target, response.headers["Location"])
                    linked = urlsplit(url)
                    # A Q4-served issuer may publish its official PDF on its numbered content host.
                    if (parts.path.lower().endswith(".pdf") and linked.path.lower().endswith(".pdf")
                            and re.fullmatch(r"s[0-9]+\.q4cdn\.com", linked.hostname or "")):
                        hosts.add(linked.hostname)
                    continue
                if response.status != 200:
                    raise ValueError("http_" + str(response.status))
                body = bytearray()
                for chunk in response.stream(65536):
                    body.extend(chunk)
                    if len(body) > MAX_BYTES or time.monotonic() > self.deadline:
                        raise ValueError("document_size_or_time_limit")
                return bytes(body), response.headers.get("Content-Type", ""), target
            finally:
                if response is not None:
                    response.close()
                pool.close()
        raise ValueError("redirect_limit")


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.meta = [], {}
        self.href = None
        self.label = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self.href, self.label = attrs.get("href"), [attrs.get("aria-label") or attrs.get("title") or ""]
        if tag == "link" and "rss" in str(attrs.get("type", "")).lower() and attrs.get("href"):
            self.links.append((attrs["href"], "Financial releases RSS"))
        if tag == "meta" and attrs.get("content"):
            self.meta[str(attrs.get("property") or attrs.get("itemprop") or attrs.get("name")).lower()] = attrs["content"]

    def handle_data(self, data):
        if self.href:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            self.links.append((self.href, " ".join("".join(self.label).split())))
            self.href = None


def _timestamp(value, *, day_end=False):
    value = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        day = date.fromisoformat(value)
        # A date-only disclosure may have been issued anywhere on Earth.
        zone = timezone(timedelta(hours=-12)) if day_end else timezone.utc
        return datetime.combine(day, daytime.max, zone).astimezone(timezone.utc)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        if not day_end:
            raise ValueError("publication_timezone_absent")
        parsed = parsed.replace(tzinfo=timezone(timedelta(hours=-12)))
    return parsed.astimezone(timezone.utc)


def _pdf_text(body):
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    try:
        reader = PdfReader(BytesIO(body))
        if reader.is_encrypted or len(reader.pages) > 250:
            raise ValueError("invalid_or_oversize_pdf")
        chunks, size = [], 0
        deadline = time.monotonic() + 9
        for page in reader.pages:
            raw = page.extract_text(extraction_mode="layout", layout_mode_space_vertically=False) or ""
            # Keep tables readable; PDF render coordinates otherwise generate enormous runs of spaces.
            page_text = "\n".join(re.sub(r"[ \t]{2,}", " | ", line.strip()) for line in raw.splitlines())
            size += len(page_text)
            if size > 1_500_000 or time.monotonic() > deadline:
                raise ValueError("pdf_extraction_limit")
            chunks.append(page_text)
        return "\n\n".join(chunks).strip()
    except (PdfReadError, OverflowError, RuntimeError):
        raise ValueError("invalid_pdf") from None


class _DisclosureHTML(_ArticleDocument):
    # Some issuer sites wrap the entire visible release in a Web Forms POST element.
    # Controls, head metadata, and scripts contain no report copy.
    _HIDDEN = (_ArticleDocument._HIDDEN - {"form"}) | {"head", "title", "button", "select", "textarea",
                                                      "label", "datalist", "iframe"}


def _body_lines(content, title):
    title_words = set(re.findall(r"\w+", title.casefold()))
    kept = []
    for line in content.splitlines():
        words = set(re.findall(r"\w+", line.casefold()))
        # Drop a headline (also repeated in shorter h1 form) while preserving blank
        # delimiters around prose and financial tables for the passage selector.
        if words and words <= title_words:
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def _substantive(excerpts):
    text = " ".join(excerpts)
    # An earnings headline, quarter, fiscal year, address or publication date is not
    # a reported result. Allow both numerical observations and qualitative disclosures.
    measures = (r"\b(?:revenues?|sales|income|earnings|EPS|profit\w*|margins?|expenses?|costs?|"
                r"operating|cash|debt|assets?|inventor(?:y|ies)|units?|transactions?|ticket|prices?|"
                r"pricing|demand|orders?|guidance|outlook|dividends?|stores?|members?\w*|volumes?|"
                r"subscribers?|production|capacity|backlog|capital|supply|customers?|employees?|"
                r"shares?|pricing|per.share|restructuring|acquisition|agreement|contract)\b")
    if not re.search(measures, text, re.I):
        return False
    number = re.search(r"[$€£¥]\s*[\d.,]+|\d(?:[\d,.]*)\s*(?:%|percent|million|billion|"
                       r"basis points?|per share|units?|stores?)\b|\d(?:[\d,.]*)\s*%", text, re.I)
    assertion = re.search(r"\b(?:was|were|is|are|has|have|will|expect\w*|grew|rose|fell|"
                          r"remain\w*|increase\w*|decrease\w*|declin\w*|improv\w*|soften\w*|"
                          r"strengthen\w*|reduc\w*|driven|expand\w*|raise\w*|launch\w*|enter\w*|"
                          r"suspend\w*|authoriz\w*|approv\w*|agre\w*|complet\w*)\b", text, re.I)
    table_values = "|" in text and re.search(r"\|\s*\(?-?(?!20\d{2}\b)\d[\d,.]*\)?(?:\s*\||\s*$)", text)
    return bool(number or table_values or (assertion and len(text.split()) >= 5))


def pdf_page_evidence(hit):
    return {"doc_id": hit["doc_id"], "page": hit["page"], "excerpt": hit["excerpt"],
            "kind": hit["kind"], "parser": hit["parser"],
            "warnings": [message[:360] for message in hit.get("warnings", [])[:3]]}


def _document(body, mime, url, title, stamp, symbol, issuer, form, query, *, extracted=None, index_public_pdfs=True, **fields):
    if extracted is not None:
        content = extracted
    elif body.startswith(b"%PDF-"):
        content = _pdf_text(body)
    else:
        if "html" not in mime.lower() and b"<html" not in body[:8192].lower():
            raise ValueError("expected_html_or_pdf")
        parser = _DisclosureHTML()
        if form=="10-K" and fields.get("report_date"):
            from .analyst_models_segments import segment_fields
            fields.update(segment_fields(body,symbol,fields["report_date"],url))
        # Inline XBRL facts in the visible filing must remain; omit only its hidden metadata.
        html = re.sub(r"<ix:header\b[^>]*>.*?</ix:header\s*>", "", body.decode("utf-8", "replace"),
                      flags=re.I | re.S)
        parser.feed(html)
        content = parser.text.strip()
        if form == "issuer earnings release":
            from .issuer_financial_tables import issuer_financial_rows
            rows = issuer_financial_rows(html, query)
            if rows:
                fields["financial_table_rows"] = rows
    terms = " ".join(words for pattern, words in CONCEPTS if re.search(pattern, query, re.I))
    if index_public_pdfs and body.startswith(b"%PDF-"):
        from .document_library import index_pdf, search_pages

        filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
        if not filename.lower().endswith(".pdf"):
            filename = f"{symbol}-{stamp.date()}.pdf"
        try:
            doc_id = index_pdf(body, filename, source_url=url, published_at=stamp.isoformat())
            hits = search_pages((query + " " + terms).strip(), doc_id=doc_id, limit=4)
        except (ValueError, OSError, sqlite3.Error):
            # A local indexing failure must not discard a previously readable official disclosure.
            hits = []
        pages = [pdf_page_evidence(hit) for hit in hits if hit["excerpt"] and _substantive([hit["excerpt"]])]
        if pages:
            return {"title": title, "url": url, "available_at": stamp.isoformat(), "provider": issuer,
                    "content_scope": "official_document_excerpt",
                    "data": {"symbol": symbol, "issuer": issuer, "form": form,
                             "excerpts": [page["excerpt"] for page in pages], "pdf_pages": pages,
                             "document_sha256": sha256(body).hexdigest(), **fields}}
    content = _body_lines(content, title)
    for topic in ((query + " " + terms).strip(), "revenue earnings net sales operating income outlook"):
        selected = select_relevant_passages(content, topic, max_chars=5400)
        excerpts = [content[s["start"]:s["end"]] for s in selected["spans"]]
        if _substantive(excerpts):
            break
    else:
        raise ValueError("no_substantive_disclosure_body")
    return {"title": title, "url": url, "available_at": stamp.isoformat(), "provider": issuer,
            "content_scope": "official_document_excerpt",
            "data": {"symbol": symbol, "issuer": issuer, "form": form, "excerpts": excerpts,
                     "excerpt_spans": selected["spans"], "document_sha256": sha256(body).hexdigest(), **fields}}


def _sec(reader, symbol, query, cutoff, limit, identity, docs, issues):
    def get(url):
        return reader.get(url, SEC_HOSTS, identity)
    tickers = json.loads(get(SEC_TICKERS_URL)[0])
    ciks = {int(row["cik_str"]) for row in tickers.values() if row.get("ticker", "").upper() == symbol.replace(".", "-")}
    if len(ciks) != 1:
        raise ValueError("symbol_not_in_sec_ticker_map")
    cik = ciks.pop()
    submissions = json.loads(get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")[0])
    if int(submissions["cik"]) != cik or symbol.replace(".", "-") not in {
            str(t).upper().replace(".", "-") for t in submissions.get("tickers", [])}:
        raise ValueError("issuer_ticker_mismatch")
    issuer = submissions["name"]
    rows = submissions["filings"]["recent"]
    candidates = []
    for i, form in enumerate(rows["form"]):
        if form not in SEC_FORMS:
            continue
        stamp = _timestamp(rows["acceptanceDateTime"][i])
        if stamp > cutoff or (cutoff - stamp).days > 450:
            continue
        if form == "8-K" and "2.02" not in str(rows["items"][i]):
            continue
        if form == "6-K" and not DOCUMENT.search(str(rows["primaryDocDescription"][i])):
            continue
        candidates.append((stamp, i, form))
    want_annual=bool(re.search(r"10-?K\b|segments?\b|分部|SOTP",query,re.I|re.ASCII))
    ordered=sorted(candidates,key=lambda item:(want_annual and item[2]=="10-K",item),reverse=True)
    for stamp, i, form in ordered[:6]:
        accession, filename = rows["accessionNumber"][i], rows["primaryDocument"][i]
        if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession) or not FILENAME.fullmatch(filename):
            continue
        directory = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/"
        try:
            if form == "8-K":
                index = get(directory + accession + "-index.htm")[0].decode("utf-8", "replace")
                files = []
                for row in re.findall(r"<tr\b[^>]*>.*?</tr\s*>", index, re.I | re.S):
                    if not re.search(r">\s*EX-99(?:\.0?1)?\s*<", row, re.I):
                        continue
                    links = _Links()
                    links.feed(row)
                    for href, label in links.links:
                        if FILENAME.fullmatch(label) and label.lower() != filename.lower():
                            candidate_url = urljoin(directory, href)
                            if candidate_url == directory + label or (
                                    urlsplit(candidate_url).path == "/ix" and
                                    unquote(urlsplit(candidate_url).query) == "doc=" + urlsplit(directory + label).path):
                                files.append(label)
                if not files:
                    raise ValueError("earnings_exhibit_missing")
                filename = files[0]
            body, mime, url = get(directory + filename)
            docs.append(_document(body, mime, url, f"{issuer} · {form} · {filename}", stamp, symbol,
                issuer, form, query, index_public_pdfs=reader.index_public_pdfs, accession=accession, report_date=rows["reportDate"][i],
                availability_basis="SEC acceptance timestamp"))
            if len(docs) >= limit:
                break
        except SEC_ERRORS as exc:
            issues.append(f"{form} {accession}: {_reason(exc)}")


def _reason(exc):
    return str(exc) if type(exc) is ValueError and re.fullmatch(r"[a-z0-9_]{3,60}", str(exc)) else "source_unavailable"

def _rss(body, hosts, cutoff):
    if len(body) > 2_000_000 or b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
        return []
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        return []
    items = []
    for node in root.findall(".//item")[:100]:
        label = node.findtext("title") or ""
        target = _url(node.findtext("link") or "", hosts)
        if not target or not DOCUMENT.search(label) or PREVIEW.search(label):
            continue
        try:
            stamp = parsedate_to_datetime(node.findtext("pubDate") or "")
        except (TypeError, ValueError):
            continue
        if stamp.tzinfo is not None and stamp <= cutoff:
            items.append((target, label, stamp))
    return items


def _pdf_release(body, label, known_stamp, query, symbol, issuer, url, cutoff, *, index_public_pdfs=True):
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    text = _pdf_text(body)
    # Report dates and copyright years are not publication dates. Use the feed's timestamp
    # or a press-release dateline, with later PDF revision metadata taking precedence.
    match = re.search(r"\b(?:For Immediate Release\s*[:–—-]?\s*|[A-Z][A-Z .,]{2,45}[,;–—-]\s*)"
                      r"([A-Z][a-z]+\s+\d{1,2},\s+20\d{2})\b", text[:1900].replace(" | ", " "))
    if known_stamp is not None:
        stamp, basis = known_stamp, "issuer RSS publication timestamp"
    elif match:
        stamp = _timestamp(datetime.strptime(match[1], "%B %d, %Y").date(), day_end=True)
        basis = "issuer release dateline, conservative end-of-day (UTC-12)"
    else:
        return None
    try:
        meta = PdfReader(BytesIO(body)).metadata
        revisions = [d for d in (meta.creation_date, meta.modification_date) if d] if meta else []
    except (ValueError, OverflowError, PdfReadError):
        return None
    for revision in revisions:
        newer = _timestamp(revision, day_end=True)
        if newer > stamp:
            stamp, basis = newer, "later PDF version timestamp"
    if stamp > cutoff:
        return None
    return _document(body, "application/pdf", url, label, stamp, symbol, issuer,
                     "issuer earnings release", query, extracted=text, index_public_pdfs=index_public_pdfs, accession=None,
                     report_date=None, availability_basis=basis)


def _issuer_publication(meta, html):
    for key in ("article:published_time", "datepublished", "published_time"):
        if meta.get(key):
            return meta[key]
    match = re.search(r'"datePublished"\s*:\s*"([^"]+)"', html, re.I)
    if match:
        return match[1]
    # Some issuer CMSs namespace the date explicitly as a publication date.
    # Distinct, conflicting fields require another source to identify the date.
    candidates = {value for key, value in meta.items()
                  if re.search(r"(?:^|[_:-])(?:publishdate|datepublished|publication_date|published_date)(?:$|[_:-])", key)}
    if candidates:
        return candidates.pop() if len(candidates) == 1 else None
    # Newsroom articles can publish a visible dateline with no machine-readable timestamp.
    datelines = re.findall(r'''<(?:div|span|time)\b[^>]*\bclass=["'][^"']*\barticle[-_]date\b[^"']*["'][^>]*>\s*
                              ([A-Za-z]+\s+\d{1,2},\s+\d{4})\s*</(?:div|span|time)>''', html, re.I | re.X)
    if datelines and len(set(datelines)) == 1:
        try:
            return datetime.strptime(datelines[0], "%B %d, %Y").date().isoformat()
        except ValueError:
            pass
    # A fiscal-period or event <time> elsewhere on the page is insufficient.
    semantic = re.search(r'''<(?:div|span|p)\b[^>]{0,600}(?:class|id)=["'][^"']*(?:publish(?:ed)?|publication)[-_ ]?(?:date|time)[^"']*["'][^>]*>
                              \s*<time\b[^>]{0,400}\bdatetime=["']([^"']+)["']''', html, re.I | re.X)
    return semantic[1] if semantic else None


def _issuer(reader, symbol, query, cutoff, limit, website, docs, issues):
    # Only a provider-attributed issuer website may be handed in by the caller.
    parts = urlsplit(website)
    if parts.scheme == "http":
        website = parts._replace(scheme="https").geturl()
    host = parts.hostname or ""
    base = re.sub(r"^(?:www|ir|investor|investors)\.", "", host.lower(), count=1)
    if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", base) or not re.search(r"[a-z]{2,}$", base):
        raise ValueError("issuer_domain_invalid")
    hosts = {base, host, *[prefix + "." + base for prefix in ("www", "ir", "investor", "investors", "about", "news", "newsroom", "corporate")]}
    start = _url(website, hosts)
    if not start:
        raise ValueError("issuer_url_invalid")
    queue, visited, feed_dates = [(3, 0, start, "")], set(), {}
    referrals = {}
    # Public issuer releases may use a separate news site or omit all visible article links
    # on the IR home. Reuse the established issuer directory and the standard Q4 RSS entry.
    archive = ISSUER_INDEX.get(symbol)
    if archive and _url(archive, hosts):
        queue.append((4, 0, archive, ""))
    rss_host = host if host.startswith(("ir.", "investor.", "investors.")) else "investor." + base
    queue.append((2, 0, f"https://{rss_host}/rss/pressrelease.aspx", ""))
    for _ in range(11):
        if not queue or len(docs) >= limit:
            break
        queue.sort(key=lambda row: (row[0], row[1]), reverse=True)
        _, _, current, label = queue.pop(0)
        if current in visited:
            continue
        visited.add(current)
        try:
            body, mime, final = reader.get(current, hosts)
            visited.add(final)
            if body.startswith(b"%PDF-") and DOCUMENT.search(label) and not PREVIEW.search(label):
                doc = _pdf_release(body, label, feed_dates.get(current), query, symbol, host, final, cutoff,
                                   index_public_pdfs=reader.index_public_pdfs)
                if doc:
                    docs.append(doc)
                continue
            if "xml" in mime and (b"<rss" in body[:2048] or b"<feed" in body[:2048]):
                for idx, (target, heading, date_stamp) in enumerate(_rss(body, hosts, cutoff)):
                    feed_dates[target] = date_stamp
                    if target not in visited:
                        queue.append((8, -idx, target, heading))
                continue
            if "html" not in mime.lower():
                continue
            html = body.decode("utf-8", "replace")
            links = _Links()
            links.feed(html)
            title = links.meta.get("og:title") or label
            if DOCUMENT.search(title) and not PREVIEW.search(title) and not HUB_TITLE.fullmatch(title.strip()):
                raw = _issuer_publication(links.meta, html)
                basis = "issuer publication timestamp"
                if not raw and current in feed_dates:
                    raw = feed_dates[current].isoformat()
                    basis = "issuer RSS publication timestamp"
                if not raw:
                    match = re.search(r'<(?:span|div|p|time)\b[^>]*(?:class|id)=["\'][^"\']*(?:news[-_]?date|module_date|lblDate|published)[^"\']*["\'][^>]*>\s*(?:<[^>]+>\s*)*([A-Za-z]+\s+\d{1,2},\s+\d{4}|\d{1,2}/\d{1,2}/\d{4})', html, re.I)
                    if match:
                        pattern = "%m/%d/%Y" if "/" in match[1] else "%B %d, %Y"
                        raw = datetime.strptime(match[1], pattern).date().isoformat()
                if raw:
                    if len(raw) == 10:
                        basis = "issuer publication day, conservative end-of-day (UTC-12)"
                    elif datetime.fromisoformat(raw.replace("Z", "+00:00")).tzinfo is None:
                        basis = "issuer publication time, conservative timezone (UTC-12)"
                    stamp = _timestamp(raw, day_end=True)
                    changed = (links.meta.get("article:modified_time") or links.meta.get("datemodified")
                               or links.meta.get("modified_time"))
                    if not changed:
                        changed_match = re.search(r'"dateModified"\s*:\s*"([^"]+)"', html, re.I)
                        changed = changed_match[1] if changed_match else None
                    revised = _timestamp(changed, day_end=True) if changed else None
                    if revised and revised > stamp:
                        stamp, basis = revised, "issuer revision timestamp"
                    if stamp <= cutoff:
                        docs.append(_document(body, mime, final, title, stamp, symbol, host,
                            "issuer earnings release", query, accession=None, report_date=None,
                            availability_basis=basis, publisher_publication=raw, publisher_revision=changed))
                    continue
            for idx, (href, text) in enumerate(links.links):
                target = urljoin(final, href)
                ir_navigation = bool(re.fullmatch(r"investors?|investor relations(?: homepage)?|investor cent(?:er|re)|"
                                                  r"投資者關係|投資人關係|投资者关系", text.strip(), re.I))
                # Only the provider-identified issuer's own landing page can delegate trust.
                # A release, advertisement or search result cannot extend the allowed domains.
                if current == start and ir_navigation and len(referrals) < 2:
                    try:
                        public = _safe_url(target, resolve=False, public_domains=True)
                        linked_host = urlsplit(public).hostname
                        if linked_host not in hosts and linked_host.split(".", 1)[0] in {
                                "ir", "investor", "investors", "investorrelations"}:
                            hosts.add(linked_host)
                            referrals[linked_host] = {"issuer_homepage": final, "investor_relations_url": public}
                    except ValueError:
                        continue
                candidate = _url(target, hosts)
                if not candidate or candidate in visited or any(x[2] == candidate for x in queue):
                    continue
                slug = unquote(urlsplit(candidate).path.rsplit("/", 1)[-1]).replace("-", " ").replace("_", " ")
                hint = text + " " + slug
                candidate_label = text
                if text == "Financial releases RSS":
                    priority = 7
                elif PERIOD_RELEASE.search(text) and not PREVIEW.search(hint):
                    # A named quarter's release takes precedence over generic index
                    # links and attachments gathered earlier in navigation order.
                    priority = 8
                elif re.fullmatch(r"(?:financial|earnings) (?:press |news )?releases", text.strip(), re.I):
                    # A list of dated original announcements usually supplies
                    # the prior quarter as well as the one linked on the homepage.
                    priority = 6
                elif HUB_TITLE.fullmatch(text.strip()):
                    priority = 4
                elif DOCUMENT.search(hint) and not PREVIEW.search(hint):
                    priority = 5
                    if not DOCUMENT.search(text) and candidate.lower().endswith(".pdf"):
                        candidate_label = (text + " " + slug).strip()
                elif ir_navigation:
                    priority = 4
                elif HUB.search(text):
                    priority = 4 if re.search("financial releases|press center|quarterly results", text, re.I) else 3
                else:
                    continue
                queue.append((priority, -idx, candidate, candidate_label))
        except SEC_ERRORS as exc:
            issues.append(f"issuer website: {_reason(exc)}")
    for doc in docs:
        referral = referrals.get(urlsplit(doc["url"]).hostname)
        if referral:
            doc["data"]["issuer_referral"] = referral


def fetch_company_disclosures(symbol, query, as_of=None, *, limit=2, issuer_website=None, fetch=None, index_public_pdfs=True):
    """Return dated official excerpts. issuer_website is trusted ticker metadata, never a model argument.

    Optional fetch(url) -> (bytes, MIME) supplies captured responses for deterministic tests.
    Only a real configured SEC identity is sent to EDGAR. Issuer websites need no identity.
    """
    docs, issues = [], []
    try:
        original = symbol
        symbol = normalize_symbol(symbol)
        if "." in original:
            symbol = original.strip().upper()
        if type(limit) is not int or not 1 <= limit <= 3 or not isinstance(query, str) or not query.strip():
            raise ValueError("invalid_disclosure_query")
        cutoff = min(_timestamp(as_of) if as_of else datetime.now(timezone.utc), datetime.now(timezone.utc))
        reader = _Reader(fetch, index_public_pdfs=index_public_pdfs)
        try:
            identity = sec_user_agent()
        except ValueError:
            identity = None
            issues.append("SEC_USER_AGENT 未設定有效聯絡方式。")
        if identity:
            try:
                _sec(reader, symbol, query[:1200], cutoff, limit, identity, docs, issues)
            except SEC_ERRORS as exc:
                issues.append("EDGAR: " + _reason(exc))
        website = issuer_website or ISSUER_INDEX.get(symbol)
        if not docs and website:
            _issuer(reader, symbol, query[:1200], cutoff, limit, website, docs, issues)
        if not docs:
            issues.append("截止時間前未取得相關公司公告原文。")
    except SEC_ERRORS as exc:
        issues.append(_reason(exc))
    docs.sort(key=lambda d: d["available_at"], reverse=True)
    return {"status": ("partial" if issues else "ok") if docs else "unavailable",
            "documents": docs, "diagnostics": list(dict.fromkeys(issues))}

