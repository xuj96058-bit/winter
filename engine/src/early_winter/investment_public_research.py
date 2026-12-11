"""Discover public leads and capture the separately retrieved text as A1 evidence."""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from xml.etree import ElementTree

from modules.news.early_winter_news.research_quality import select_relevant_passages
from modules.news.early_winter_news.research_retrieval import (
    MAX_DOCUMENT_CHARS, RetrievalError, _capture, _extract, _safe_url,
)
from .investment_primary_sources import _DisclosureHTML, _Links, _body_lines, _timestamp
from .workbench.task_tools import _definition, _text_schema


TOOL = "research_public_sources"


def public_research_definition():
    return _definition(TOOL,
        "自由搜尋公開來源線索，或讀取指定 HTTPS 網址的正文。search 用自由關鍵詞（可用 site:）且 url 留空；"
        "read 用完整網址及想核對的問題。只有實際讀取的正文才有 E 編號；搜尋標題、日期和頁內連結都是待核線索。"
        "可按發現查供應商、客戶、監管機構、行業組織或其他來源。用來源原文語言的關鍵詞有助定位段落。",
        {"mode": {"type": "string", "enum": ["search", "read"]},
         "query": _text_schema(400), "url": _text_schema(2048, minimum=0)})


def _url(value):
    # Leads are only validated syntactically here. The transport verifies and pins the
    # public IP, TLS hostname and each redirect immediately before it makes a request.
    return _safe_url(value, resolve=False, public_domains=True)


def _read_bytes(url):
    return _capture(url, public_domains=True)


def _lead(title, url, stamp=None):
    if not isinstance(title, str) or not title.strip():
        return None
    try:
        url = _url(url)
    except RetrievalError:
        return None
    return {"title": " ".join(title.split())[:300], "url": url,
            "provider_date": stamp.isoformat() if stamp else None}


def _bing(query, cutoff):
    params = urlencode({"q": query, "format": "rss", "setlang": "en-US"})
    body, _, _ = _read_bytes("https://www.bing.com/news/search?" + params)
    feed = ElementTree.fromstring(body)
    if feed.find("channel") is None:
        raise ValueError("not_rss")
    for item in feed.findall("./channel/item")[:40]:
        url = item.findtext("link") or ""
        parts = urlsplit(url)
        if parts.hostname in {"bing.com", "www.bing.com"}:
            url = parse_qs(parts.query).get("url", [""])[0]
        try:
            stamp = parsedate_to_datetime(item.findtext("pubDate") or "")
            if stamp.tzinfo is None:
                stamp = None
        except (ValueError, TypeError, OverflowError):
            stamp = None
        yield _lead(item.findtext("title"), url, stamp)


def _gdelt(query, cutoff):
    params = {"query": query, "mode": "ArtList", "format": "json", "maxrecords": 12}
    if cutoff:
        params["enddatetime"] = cutoff.strftime("%Y%m%d%H%M%S")
    body, _, _ = _read_bytes("https://api.gdeltproject.org/api/v2/doc/doc?" + urlencode(params))
    for item in json.loads(body).get("articles", [])[:12]:
        try:
            seen = datetime.strptime(item.get("seendate", ""), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            seen = None
        yield _lead(item.get("title"), item.get("url"), seen)


def _search(query, cutoff):
    diagnostics = []
    for name, search in (("Bing News RSS", _bing), ("GDELT DOC", _gdelt)):
        leads = {}
        try:
            for lead in search(query, cutoff):
                if lead and (not cutoff or (lead["provider_date"] and _timestamp(lead["provider_date"]) <= cutoff)):
                    leads.setdefault(lead["url"], lead)
                if len(leads) == 8:
                    break
        except (RetrievalError, OSError, ValueError, TypeError, AttributeError, ElementTree.ParseError) as exc:
            diagnostics.append({"provider": name, "reason": getattr(exc, "reason", "search_unavailable")})
            continue
        if leads:
            return {"status": "leads_only", "provider": name, "leads": list(leads.values()),
                    "evidence_ids": [], "diagnostics": diagnostics}
        diagnostics.append({"provider": name, "reason": "no_matching_leads"})
    return {"status": "unavailable", "leads": [], "evidence_ids": [], "diagnostics": diagnostics}


class _PageInfo(_Links):
    def __init__(self):
        super().__init__()
        self.title, self.jsonld = [], []
        self.in_title = self.in_jsonld = False

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if tag == "title":
            self.in_title = True
        if tag == "script" and (dict(attrs).get("type") or "").lower() == "application/ld+json":
            self.in_jsonld = True

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag == "title":
            self.in_title = False
        if tag == "script":
            self.in_jsonld = False

    def handle_data(self, data):
        super().handle_data(data)
        if self.in_title:
            self.title.append(data)
        if self.in_jsonld and len(data) <= 100000:
            self.jsonld.append(data)


class _NonLinkBody(_DisclosureHTML):
    _HIDDEN = _DisclosureHTML._HIDDEN | {"a"}


def _dates(info, final):
    values = [info.meta.get(key) for key in ("article:published_time", "article:modified_time",
              "og:updated_time", "datepublished", "datemodified", "dcterms.issued", "dcterms.modified")]
    page_url = final.split("#", 1)[0].rstrip("/")
    for raw in info.jsonld:
        try:
            parsed = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        rows = parsed if isinstance(parsed, list) else [parsed]
        for row in rows:
            if not isinstance(row, dict):
                continue
            graph = row.get("@graph", [])
            for node in [row, *(graph if isinstance(graph, list) else [])]:
                if not isinstance(node, dict):
                    continue
                target = node.get("url") or node.get("mainEntityOfPage") or node.get("@id")
                if isinstance(target, dict):
                    target = target.get("@id")
                if target and (not isinstance(target, str) or
                               urljoin(final, target).split("#", 1)[0].rstrip("/") != page_url):
                    continue
                if node is not row and not target:
                    continue
                kind = node.get("@type", "")
                if isinstance(kind, str) and kind.casefold() in {
                        "article", "newsarticle", "report", "pressrelease", "webpage", "blogposting"}:
                    values.extend((node.get("datePublished"), node.get("dateModified")))
    stamps = [_timestamp(value, day_end=True) for value in values if value]
    return max(stamps) if stamps else None


def _capture_document(url, query, cutoff):
    body, mime, final = _read_bytes(_url(url))
    fetched = datetime.now(timezone.utc)
    parts = urlsplit(final)
    host = parts.hostname
    if ((host in {"www.bing.com", "www.google.com", "news.google.com"} and "search" in parts.path.split("/"))
            or (host == "api.gdeltproject.org" and parts.path.startswith("/api/"))):
        raise RetrievalError("search_results_are_leads")
    info = _PageInfo()
    if "html" in mime.lower() or b"<html" in body[:4000].lower():
        decoded = body.decode("utf-8", errors="replace")
        info.feed(decoded)
        parser = _DisclosureHTML()
        parser.feed(decoded)
        text = parser.text
        if len(text) > MAX_DOCUMENT_CHARS:
            raise RetrievalError("text_limit")
        substantive = _NonLinkBody()
        substantive.feed(decoded)
        if len(substantive.text.strip()) < 80:
            raise RetrievalError("insufficient_body")
        kind = "html"
    else:
        text, kind = _extract(body, mime)
    title = (" ".join("".join(info.title).split()) or info.meta.get("og:title") or host)[:350]
    text = _body_lines(text, title).strip()
    if len(text) < 80:
        raise RetrievalError("insufficient_body")
    dated = _dates(info, final)
    if not dated and cutoff:
        raise RetrievalError("historical_availability_unknown")
    stamp = dated or fetched
    if stamp > (cutoff or fetched):
        raise RetrievalError("publication_or_update_after_cutoff")
    selected = select_relevant_passages(text, query, max_chars=5400)
    spans = selected["spans"]
    if not spans:
        raise RetrievalError("no_matching_passages")
    links = {}
    for href, label in info.links:
        lead = _lead(label, urljoin(final, href))
        if lead and lead["url"] != final and len(lead["title"]) >= 4:
            links.setdefault(lead["url"], lead)
    query_terms = set(re.findall(r"\w{3,}", query.casefold()))
    ordered_links = sorted(links.values(), key=lambda item: len(query_terms.intersection(
        re.findall(r"\w{3,}", (item["title"] + " " + item["url"]).casefold()))), reverse=True)
    evidence = {"document_type": kind, "document_sha256": sha256(body).hexdigest(),
                "origin_url": final, "excerpt_spans": spans,
                "excerpts": [text[s["start"]:s["end"]] for s in spans],
                "retrieved_at": fetched.isoformat(),
                "availability_basis": "publisher_metadata_latest" if dated else "observed_at_retrieval"}
    return title, final, stamp, evidence, ordered_links[:8]


def research_public_sources(runtime, args):
    query = args["query"].strip()
    url = args["url"].strip()
    if not query or len(query) > 400:
        raise ValueError("public_research_requires_query")
    cutoff = _timestamp(runtime.as_of) if runtime.as_of else None
    if args["mode"] == "search":
        if url:
            raise ValueError("public_search_requires_empty_url")
        return _search(query, cutoff)
    if args["mode"] != "read":
        raise ValueError("unknown_public_research_mode")
    try:
        url = _url(url)
        key = (TOOL, url, query, runtime.as_of)
        if key in runtime.cache:
            return {**runtime.cache[key], "cached": True}
        title, final, stamp, data, links = _capture_document(url, query, cutoff)
        identity = (TOOL, final, data["document_sha256"], tuple(data["excerpts"]))
        if identity not in runtime.cache:
            receipt = runtime._add_evidence(TOOL, {"url": final}, {"captured_at": stamp.isoformat(),
                "data": data, "source_url": final, "provider": urlsplit(final).hostname},
                title=title, scope="public_document_excerpt")
            runtime.cache[identity] = (receipt["id"], stamp.isoformat())
        identifier, available_at = runtime.cache[identity]
    except (RetrievalError, OSError, ValueError, OverflowError) as exc:
        return {"status": "unavailable", "evidence_ids": [],
                "diagnostics": [{"reason": getattr(exc, "reason", "document_unavailable")}]}
    result = {"status": "ok", "evidence_ids": [identifier], "title": title, "url": final,
              "available_at": available_at, "availability_basis": data["availability_basis"],
              "excerpts": data["excerpts"], "linked_leads": links, "diagnostics": []}
    runtime.cache[key] = result
    return result
