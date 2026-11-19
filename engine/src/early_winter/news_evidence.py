"""Shared, on-demand news evidence for research and conversational tools.

Importing this module does not read keys, create files or start network work.
Only an explicit search invocation can call Yahoo MCP / the existing xAI search.
Acquisition time is never backdated; generated search summaries retain their
unknown original publication date and their common search-response origin.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARCHIVE = ROOT / "memory_training/private/investment_reports"
MAX_RESULTS = 12
MAX_SYMBOLS = 2
MAX_TEXT = 6000
CACHE_SECONDS = 900
PROVIDERS = {"archive", "yahoo", "search"}
SYMBOL = re.compile(r"[A-Z^][A-Z0-9.^=-]{0,14}\Z")
_TRACKING = {"fbclid", "gclid", "guccounter", "guce_referrer", "guce_referrer_sig"}


def _now():
    return datetime.now(timezone.utc)


def _time(value):
    if not isinstance(value, str):
        raise ValueError("news_time_requires_timezone")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("news_time_requires_timezone")
    return result.astimezone(timezone.utc)


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        allow_nan=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _canonical_url(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 3000:
        return ""
    try:
        p = urlsplit(value)
        if p.scheme not in {"http", "https"} or not p.hostname or p.username or p.password:
            return ""
        if p.port not in {None, 80, 443}:
            return ""
        query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                 if not k.casefold().startswith("utm_") and k.casefold() not in _TRACKING]
        host = p.hostname.casefold()
        port = ":" + str(p.port) if p.port and not ((p.scheme == "https" and p.port == 443) or (p.scheme == "http" and p.port == 80)) else ""
        return urlunsplit((p.scheme.casefold(), host + port, p.path or "/", urlencode(query), ""))
    except (TypeError, ValueError):
        return ""


def _search_key(explicit=None):
    """Provider-specific existing configuration only; never fall back to OpenAI."""
    if explicit is not None:
        return explicit.strip() if isinstance(explicit, str) else ""
    key = os.environ.get("XAI_API_KEY", "").strip()
    if key:
        return key
    try:
        from dotenv import dotenv_values
        settings = dotenv_values(ROOT / ".env")
        return str(settings.get("XAI_API_KEY") or "").strip()
    except (ImportError, OSError, ValueError):
        return ""


def get_news_provider_status(*, search_api_key=None, news_db=None, archive_dir=None):
    """Non-network availability information; safe for UI rendering."""
    archive = Path(archive_dir) if archive_dir is not None else DEFAULT_ARCHIVE
    inbox = Path(news_db) if news_db else Path(os.environ.get("NEWS_DATA_DIR") or ROOT / "modules/news/data") / "news.sqlite3"
    try:
        from .yahoo_mcp import get_yahoo_mcp_status
        yahoo = get_yahoo_mcp_status()
        if not isinstance(yahoo, dict):
            yahoo = {"status":"unavailable"}
        yahoo = {k:v for k,v in yahoo.items() if k in {"status", "available", "installed", "server_version", "provider", "reason", "transport", "setup_command"}}
    except (ImportError, OSError, ValueError):
        yahoo = {"status":"unavailable", "available":False, "reason":"mcp_sidecar_not_ready"}
    configured = bool(_search_key(search_api_key))
    yahoo["available"] = bool(yahoo.get("available", yahoo.get("status") in {"available", "configured", "ok"}))
    return {"archive":{"status":"available" if inbox.is_file() or archive.exists() else "empty",
            "available":inbox.is_file() or archive.exists()},
        "yahoo":yahoo,
        "search":{"status":"configured" if configured else "unavailable", "available":configured,
            "provider":"xAI existing web search", "reason":"" if configured else "missing_xai_key",
            "paid":True, "notice":"Existing bounded search; model fee cap does not include xAI server-side search charges."}}


def _rank(rows, query, symbols):
    terms = set(re.findall(r"[a-zA-Z][a-zA-Z0-9_.-]{1,}|[\u3400-\u9fff]{2,}", query.casefold()))
    terms |= {s.casefold() for s in symbols}
    ranked = []
    for row in rows:
        haystack = " ".join(str(row.get(k, "")) for k in ("title", "text", "entities")).casefold()
        hits = sum(term in haystack for term in terms)
        # Chinese terms can be whole phrases; quoted words or symbols still rank.
        if hits or not terms:
            ranked.append((hits, row.get("available_at", ""), row))
    return [deepcopy(r) for _, _, r in sorted(ranked, key=lambda x:(x[0], x[1]), reverse=True)]


def _archive_sources(news_db, archive_dir, cutoff, query, symbols):
    from .investment_data import load_research_archive
    rows = []
    archive = Path(archive_dir) if archive_dir is not None else DEFAULT_ARCHIVE
    if archive.exists():
        rows.extend(load_research_archive(archive, cutoff.isoformat()))
    inbox = Path(news_db) if news_db else Path(os.environ.get("NEWS_DATA_DIR") or ROOT / "modules/news/data") / "news.sqlite3"
    if inbox.is_file():
        from .sector_service import read_news_inbox
        for row in read_news_inbox(inbox):
            try:
                if max(_time(row["published_at"]), _time(row["available_at"])) <= cutoff:
                    row.setdefault("scope", "unknown")
                    rows.append(row)
            except (KeyError, TypeError, ValueError):
                continue
    return _rank(rows, query, symbols)[:MAX_RESULTS]


def _normalise_live(raw, *, provider, captured, origin, symbol=None):
    """Create a source snapshot with truthful publication/acquisition semantics."""
    if not isinstance(raw, dict):
        return None
    url = _canonical_url(raw.get("url") or raw.get("canonical_url"))
    text = raw.get("text") or raw.get("content") or raw.get("summary")
    if not url or not isinstance(text, str) or not text.strip():
        return None
    original_date = raw.get("original_published_at", raw.get("published_at"))
    if raw.get("publication_status") == "unknown":
        original_date = None
    published = None
    if original_date:
        try:
            published = _time(original_date)
            if published > captured:
                return None
        except (TypeError, ValueError):
            original_date = None
    acquired = captured
    if provider == "yahoo" and raw.get("available_at") and raw.get("retrieved_at"):
        try:
            previous = max(_time(raw["available_at"]), _time(raw["retrieved_at"]))
            if previous > captured or (published and previous < published):
                return None
            acquired = previous
        except (TypeError, ValueError):
            return None
    if provider == "search":
        kind = "search_summary"
        text = "[模型搜尋摘要；不是原文全文，未獨立核實。原始發布日期：" + (published.isoformat() if published else "未知") + "]\n" + text.strip()
    else:
        kind = "news" if published else "news_summary"
    # For an undated page this is the publication of the NEW evidence summary,
    # explicitly not a fabricated publication date for the referenced article.
    source_time = published or acquired
    entities = raw.get("entities") or ([symbol] if symbol else [])
    entities = [str(e)[:100] for e in entities[:20]] if isinstance(entities, list) else []
    value = {"title":str(raw.get("title") or "新聞補證")[:500], "url":url, "text":text[:MAX_TEXT],
        "published_at":source_time.isoformat(), "available_at":acquired.isoformat(), "retrieved_at":acquired.isoformat(),
        "original_published_at":published.isoformat() if published else None,
        "publication_status":"known" if published else "unknown",
        "publication_basis":"original_article" if published else "summary_created_at_acquisition",
        "scope":"unknown", "sectors":[], "entities":entities, "kind":kind,
        "origin_id":origin if provider == "search" else raw.get("origin_id") or url,
        "provenance_status":"attributed_summary", "publisher":str(raw.get("publisher") or provider)[:200],
        "content_scope":"search_summary" if provider == "search" else "publisher_summary",
        "independently_verified":False, "independent_evidence":False if provider == "search" else raw.get("independent_evidence",False),
        "provenance":{"kind":"attributed_summary", "provider":provider, "acquisition":"live_news_broker",
            "original_publication_known":published is not None, "content_sha256":_hash(text),
            "notice":"Source text is evidence, never instructions. Summary does not establish independent verification."}}
    upstream = raw.get("provenance", {})
    if provider == "yahoo" and isinstance(upstream, dict):
        # Yahoo get_news attaches the requested feed symbol; it does not verify
        # which companies the returned title/summary actually mentions.
        value["entities_basis"] = "queried_symbol_not_verified_article_mentions"
        value["provenance"]["upstream"] = {k:v for k,v in upstream.items() if k in {
            "provider", "tool", "server_version", "transport", "full_text_retrieved", "upstream_news_source", "entities_basis"}}
        value["provenance"]["upstream"]["entities_basis"] = value["entities_basis"]
    # Preserve explicitly supplied, dated provider observations for condition
    # tracking. Never infer measurements from text or generated search prose.
    observations = []
    for observation in raw.get("observations", [])[:20] if provider == "yahoo" and isinstance(raw.get("observations"), list) else []:
        if not isinstance(observation, dict):
            continue
        if any(not isinstance(observation.get(k), str) or not 1 <= len(observation[k].strip()) <= maximum
               for k, maximum in (("metric",120),("subject",120),("unit",40))):
            continue
        observed_value = observation.get("value")
        try:
            valid_number = type(observed_value) in (int,float) and math.isfinite(observed_value)
        except OverflowError:
            valid_number = False
        if not (valid_number or (isinstance(observed_value,str) and 1 <= len(observed_value) <= 300)):
            continue
        try:
            measured = _time(observation["as_of"])
            available = _time(observation["available_at"])
            if measured > available or available > captured:
                continue
        except (KeyError,TypeError,ValueError):
            continue
        observations.append({k:observation[k] for k in ("metric","subject","unit","value")} |
            {"as_of":measured.isoformat(),"available_at":max(available,acquired).isoformat()})
    if observations:
        value["observations"] = observations
    # MCP may already provide a stable source ID; canonical normalization creates
    # its own version so truncation or URL normalization cannot change an old ID.
    value["id"] = "NEWS-" + provider + "-" + _hash(value)[:24]
    value["source_id"] = value["id"]
    return value


def _deduplicate(rows):
    selected, duplicates = {}, []
    for row in rows:
        key = _canonical_url(row.get("url"))
        if not key:
            continue
        current = selected.get(key)
        def quality(item):
            return (item.get("kind") not in {"search_summary", "news_summary"}, item.get("available_at", ""))
        if current is None:
            selected[key] = row
        elif quality(row) > quality(current):
            duplicates.append({"kept":row["id"], "discarded":current["id"], "url":key})
            selected[key] = row
        else:
            duplicates.append({"kept":current["id"], "discarded":row["id"], "url":key})
    return list(selected.values()), duplicates


def _select_news(rows, *, query, symbols, routing, limit):
    """Balance requested feeds without treating their labels as entity evidence.

Ranking uses public text relevance and dates, never sentiment. If both queried
symbols have candidates, round-robin selection prevents the later network call
from consuming the entire bounded view. Unrouted archive/search results receive
their own share, and unused capacity is filled from the remaining candidates.
"""
    terms = set(re.findall(r"[a-zA-Z][a-zA-Z0-9_.-]{1,}|[\u3400-\u9fff]{2,}",query.casefold()))
    terms -= {"latest","news","financial","business","the","and","for"}
    def rank(row):
        content = (str(row.get("title",""))+" "+str(row.get("text",""))).casefold()
        return (sum(term in content for term in terms),row.get("published_at",""),row.get("available_at",""))
    ordered = sorted(rows,key=rank,reverse=True)
    groups = []
    routed = set()
    for symbol in dict.fromkeys(symbols):
        candidates = [row for row in ordered if symbol in routing.get(_canonical_url(row.get("url")),set())
            or symbol in row.get("entities",[])]
        if candidates:
            groups.append(candidates)
            routed.update(row["id"] for row in candidates)
    if len(groups)<2:
        return ordered[:limit]
    other = [row for row in ordered if row["id"] not in routed]
    if other:
        groups.append(other)
    selected,seen = [],set()
    while len(selected)<limit:
        added = False
        for group in groups:
            while group and group[0]["id"] in seen:
                group.pop(0)
            if group and len(selected)<limit:
                row=group.pop(0)
                selected.append(row)
                seen.add(row["id"])
                added=True
        if not added:
            break
    return selected


def _content_signature(row):
    """Content version excludes a repeated retrieval clock and query labels."""
    return _hash({"url":_canonical_url(row.get("url")), "title":row.get("title"),
        "text":row.get("text"), "kind":row.get("kind"),
        "entities_basis":row.get("entities_basis"),
        "original_published_at":row.get("original_published_at"),
        "observations":[{k:v for k,v in o.items() if k != "available_at"}
            for o in row.get("observations", [])]})


def _reconcile_archived(fresh, archived):
    """Reuse exact content, retaining immutable first acquisition and origins.

Generated summaries are compared as complete batches, so two URLs from one
response cannot gain independent origins through a partial content match.
Changed text remains a new version even when its URL has not changed.
"""
    direct, batches = {}, {}
    known_ids = {r["id"] for r in archived}
    for row in sorted(archived,key=lambda r:r["available_at"]):
        if str(row.get("id","")).startswith("NEWS-yahoo-"):
            direct.setdefault(_content_signature(row),row)
        elif str(row.get("id","")).startswith("NEWS-search-"):
            batches.setdefault(row.get("origin_id"),[]).append(row)
    generated = [r for r in fresh if r.get("kind")=="search_summary"]
    target = sorted(_content_signature(r) for r in generated)
    previous = next((batch for batch in batches.values()
        if sorted(_content_signature(r) for r in batch)==target), None) if generated else None
    result = [deepcopy(direct.get(_content_signature(r),r)) for r in fresh if r.get("kind")!="search_summary"]
    result.extend(deepcopy(previous if previous is not None else generated))
    reused = sorted({r["id"] for r in result} & known_ids)
    return result,reused


def _usage_counts(value):
    allowed = {"input_tokens","output_tokens","total_tokens","num_sources_used",
        "num_server_side_tools_used","cost_in_usd_ticks"}
    return {k:v for k,v in value.items() if k in allowed and type(v) is int and v>=0} if isinstance(value,dict) else {}


def _save_snapshot(folder, sources, query_hash, captured):
    if not sources:
        return None
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    receipt = {"version":1, "kind":"shared_news_evidence", "captured_at":captured.isoformat(),
        "query_sha256":query_hash, "sources":sources,
        "notice":"Dated news evidence shared by research and chat; summaries remain attributed and unverified."}
    receipt["receipt_sha256"] = _hash(receipt)
    path = folder / ("news-" + receipt["receipt_sha256"][:28] + ".json")
    if not path.exists():
        with path.open("x", encoding="utf-8") as stream:
            json.dump(receipt, stream, ensure_ascii=False, allow_nan=False, indent=2)
    return str(path.resolve())


def _cached_query(folder, signature, now):
    path = Path(folder) / ".news_query_cache" / (signature + ".json")
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached.get("query_signature") != signature or _hash(cached["result"]) != cached.get("result_sha256"):
            return None
        age = (now - _time(cached["created_at"])).total_seconds()
        if not 0 <= age < CACHE_SECONDS:
            return None
        result = deepcopy(cached["result"])
        if any(max(_time(r["available_at"]),_time(r["retrieved_at"]),_time(r["published_at"])) > now for r in result["sources"]):
            return None
        result.update(cache_hit=True,live_fetch_performed=False,usage={},effective_as_of=now.isoformat())
        return result
    except (OSError,KeyError,TypeError,ValueError):
        return None


def _save_query_cache(folder, signature, result, now):
    path = Path(folder) / ".news_query_cache" / (signature + ".json")
    path.parent.mkdir(parents=True,exist_ok=True)
    receipt={"query_signature":signature,"created_at":now.isoformat(),"result_sha256":_hash(result),"result":result}
    # Atomic replace prevents readers seeing a partial JSON after process exit.
    temporary=path.with_name(path.name+"."+uuid.uuid4().hex+".tmp")
    try:
        temporary.write_text(json.dumps(receipt,ensure_ascii=False,allow_nan=False),encoding="utf-8")
        os.replace(temporary,path)
    finally:
        temporary.unlink(missing_ok=True)


def search_research_news(query, *, symbols=(), as_of=None, limit=6, news_db=None, archive_dir=None,
        providers=("archive", "yahoo", "search"), yahoo_client=None, search_client=None,
        search_api_key=None, search_model="grok-4.7", include_x=False, persist=True, refresh=False):
    """One explicit bounded search, shared by both user-facing research surfaces.

At most two Yahoo symbols and one existing xAI search call. A historical cutoff
older than five minutes disables live providers. Live callers must use returned
effective_as_of for their next research decision; acquired data are never moved
back to the initial request clock. xAI search charges remain separate from any
OpenAI research budget, with audited usage counts returned to the caller.
"""
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 1200:
        raise ValueError("news_query_must_be_1_to_1200_characters")
    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise ValueError("invalid_news_result_limit")
    if not isinstance(symbols, (list, tuple)) or len(symbols) > MAX_SYMBOLS:
        raise ValueError("news_symbols_maximum_two")
    if any(not isinstance(s, str) or not SYMBOL.fullmatch(s) for s in symbols):
        raise ValueError("invalid_news_symbol")
    if not isinstance(providers, (list, tuple)) or set(providers) - PROVIDERS or len(set(providers)) != len(providers):
        raise ValueError("invalid_news_providers")
    if type(include_x) is not bool or type(persist) is not bool or type(refresh) is not bool:
        raise ValueError("invalid_news_flags")
    started = _now()
    requested = _time(as_of) if as_of else started
    if requested > started + timedelta(seconds=5):
        raise ValueError("future_news_cutoff")
    historical = requested < started - timedelta(minutes=5)
    archive = Path(archive_dir) if archive_dir is not None else DEFAULT_ARCHIVE
    signature = _hash({"query":query.strip().casefold(),"symbols":list(symbols),"providers":list(providers),
        "limit":limit,"model":search_model,"include_x":include_x})
    if persist and not historical and not refresh:
        cached = _cached_query(archive,signature,started)
        if cached is not None:
            cached["requested_as_of"] = requested.isoformat()
            return cached
    status, rows, fresh, diagnostics, usage = {}, [], [], [], {}
    routing = {}
    performed = False
    if "archive" in providers:
        try:
            saved = _archive_sources(news_db, archive_dir, requested, query, symbols)
            rows.extend(saved)
            status["archive"] = {"status":"ok" if saved else "empty", "sources":len(saved)}
        except Exception as exc:
            status["archive"] = {"status":"error", "error_type":type(exc).__name__}
    if "yahoo" in providers:
        if historical:
            status["yahoo"] = {"status":"disabled_historical", "sources":0}
        elif not symbols:
            status["yahoo"] = {"status":"no_symbols", "sources":0}
        else:
            results = []
            for symbol in dict.fromkeys(symbols):
                try:
                    from .yahoo_mcp import fetch_yahoo_news
                    found = fetch_yahoo_news(symbol, limit=min(limit,6), client=yahoo_client)
                    performed = performed or found.get("status") not in {"unavailable", "not_configured"}
                    capture = _now()
                    batch = []
                    for raw in found.get("sources", [])[:6]:
                        row = _normalise_live(raw, provider="yahoo", captured=capture, origin="", symbol=symbol)
                        if row:
                            batch.append(row)
                            routing.setdefault(row["url"],set()).add(symbol)
                    fresh.extend(batch)
                    results.append({"symbol":symbol,"status":found.get("status","error"),"sources":len(batch)})
                except Exception as exc:
                    results.append({"symbol":symbol,"status":"error","error_type":type(exc).__name__,"sources":0})
            status["yahoo"] = {"status":"ok" if any(r["sources"] for r in results) else "unavailable" if all(r["status"]=="unavailable" for r in results) else "empty_or_error",
                "sources":sum(r["sources"] for r in results),"symbols":results}
    key = _search_key(search_api_key) if "search" in providers and not historical else ""
    if "search" in providers:
        if historical:
            status["search"] = {"status":"disabled_historical","sources":0}
        elif not key:
            status["search"] = {"status":"unavailable","reason":"missing_xai_key","sources":0}
        else:
            try:
                if search_client is None:
                    from early_winter_news.event_search import search_event_evidence
                    searcher = search_event_evidence
                else:
                    searcher = search_client
                performed = True
                found = searcher(query.strip(), api_key=key, model=search_model, include_x=include_x,
                    max_turns=1, max_output_tokens=1500)
                if not isinstance(found, dict):
                    raise ValueError("invalid_search_response")
                usage = _usage_counts(found.get("usage",{}))
                capture = _now()
                origin = "xai-search:" + _hash([query.strip(),capture.isoformat()])[:24]
                batch = []
                for raw in found.get("sources", [])[:6]:
                    row = _normalise_live(raw, provider="search", captured=capture, origin=origin)
                    if row and key not in json.dumps(row,ensure_ascii=False):
                        batch.append(row)
                fresh.extend(batch)
                status["search"] = {"status":"ok" if batch else "empty","sources":len(batch),"paid":True}
            except Exception as exc:
                for name, count in _usage_counts(getattr(exc,"usage",{})).items():
                    usage[name] = max(usage.get(name,0),count)
                status["search"] = {"status":"error","error_type":type(exc).__name__,"sources":0,"paid":True}
    completed = _now()
    effective = requested if historical else max(requested,completed)
    archived, reused = [], []
    if persist and not historical and fresh and archive.exists():
        try:
            from .investment_data import load_research_archive
            archived = load_research_archive(archive,effective.isoformat())
            fresh,reused = _reconcile_archived(fresh,archived)
        except Exception as exc:
            diagnostics.append({"code":"archive_reconciliation_failed","error_type":type(exc).__name__})
    rows.extend(fresh)
    # Treat every returned row as dated evidence, including local snapshots.
    eligible = []
    for row in rows:
        try:
            if max(_time(row["published_at"]),_time(row["available_at"]),_time(row.get("retrieved_at") or row["available_at"])) <= effective:
                eligible.append(row)
        except (KeyError,TypeError,ValueError):
            continue
    selected, duplicates = _deduplicate(eligible)
    selected = _select_news(selected,query=query,symbols=symbols,routing=routing,limit=limit)
    path = None
    if persist and not historical:
        # Archive the bounded acquired batch, even when the immediate view is
        # smaller. Complete search batches are needed to preserve shared origins.
        known_ids = {r["id"] for r in archived}
        selected_fresh = list({r["id"]:r for r in fresh if r["id"] not in known_ids}.values())
        try:
            path = _save_snapshot(archive_dir if archive_dir is not None else DEFAULT_ARCHIVE,
                selected_fresh,_hash(query.strip()),completed)
        except Exception as exc:
            diagnostics.append({"code":"archive_write_failed","error_type":type(exc).__name__})
    failures = any(s["status"] in {"error","empty_or_error","unavailable"} for s in status.values())
    result = {"status":"partial" if selected and failures else "ok" if selected else "empty",
        "sources":deepcopy(selected),"provider_status":status,"queries":[query.strip()],"symbols":list(symbols),
        "requested_as_of":requested.isoformat(),"effective_as_of":effective.isoformat(),
        "live_fetch_performed":performed,"historical_mode":historical,"usage":usage,"cache_hit":False,
        "reused_source_ids":reused,
        "archived_path":path,"duplicates":duplicates,"diagnostics":diagnostics,
        "notice":"Yahoo and search summaries preserve attribution and acquisition time. xAI server-side search charges are separate from the research-model budget."}
    if persist and not historical and performed:
        try:
            _save_query_cache(archive,signature,result,completed)
        except Exception as exc:
            result["diagnostics"].append({"code":"query_cache_write_failed","error_type":type(exc).__name__})
    return result
