"""Offline adapter for attributed public news used by Winter daily research.

Publication gates the event window. The later of captured / ingested / public
availability gates point-in-time use. Retrospective records never imply that
Winter could have traded on a later-captured account at publication time.
"""
from collections import Counter
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
from urllib.parse import urlsplit

from early_winter_news.news_store import canonicalize_url, _signature
from . import a1


UTC = timezone.utc
MODES = ("point_in_time", "retrospective")
VERSION = "0.1.20"
PLAYBOOK_HASH = "39fd1d6991576ba47644cb8009c1173a6de0eb9285f4a0b94661ff3cfc2f2f88"
# Narrow, explicit lookup. Sector ETFs are research proxies only.
ISSUERS = {
    "MSFT": ("XLK", ("Microsoft", "微軟", "微软")),
    "NVDA": ("XLK", ("Nvidia", "英偉達", "英伟达", "輝達", "辉达")),
    "GOOGL": ("XLC", ("Alphabet Inc", "Alphabet earnings", "Google Cloud", "Alphabet 20", "谷歌")),
    "AMD": ("XLK", ("Advanced Micro Devices", "超微半導體", "超微半导体")),
    "AVGO": ("XLK", ("Broadcom", "博通")),
    "WMT": ("XLP", ("Walmart", "沃爾瑪", "沃尔玛")),
    "COST": ("XLP", ("Costco", "好市多")),
    "NKE": ("XLY", ("Nike", "耐克")),
    "AAPL": ("XLK", ("Apple Inc", "Apple reports", "Apple shares", "Apple earnings", "蘋果公司", "苹果公司")),
    "XOM": ("XLE", ("ExxonMobil", "Exxon Mobil", "埃克森美孚")),
    "JNJ": ("XLV", ("Johnson & Johnson", "強生", "强生")),
    "ORCL": ("XLK", ("Oracle Corp", "Oracle Cloud", "甲骨文公司")),
    "AMZN": ("XLY", ("Amazon.com", "Amazon Web Services", "亞馬遜公司", "亚马逊公司")),
    "META": ("XLC", ("Meta Platforms",)),
    "TSLA": ("XLY", ("Tesla", "特斯拉")),
    "JPM": ("XLF", ("JPMorgan Chase", "摩根大通")),
}
_AMBIGUOUS = {"COST", "AMD", "META"}
_PUBLIC_SOURCE_CONFIG = a1.ENGINE / "modules/news/config/news_sources.json"
_WEEKLY_HOSTS = {"AAPL": "apple.com", "XOM": "exxonmobil.com", "FactSet": "factset.com", "JNJ": "jnj.com"}
_RESEARCH_DOMAINS = {"microsoft.com", "abc.xyz", "walmart.com", "nike.com", "nvidia.com",
                     "costco.com", "s201.q4cdn.com", "tipranks.com", "spglobal.com"}


def _stamp(v, *, end=False):
    if isinstance(v, datetime):
        dt = v
    elif isinstance(v, str) and len(v) == 10 and end:
        dt = datetime.combine(date.fromisoformat(v), time.max, UTC)
    elif isinstance(v, str):
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    else:
        raise ValueError("需要附時區的確切時間。 / Supply a timezone-aware timestamp.")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("時間缺少時區。 / Timestamp lacks a timezone.")
    return dt.astimezone(UTC)


def _iso(dt):
    return dt.isoformat()


def _host(url):
    return (urlsplit(url).hostname or "").lower().rstrip(".")


def _public(url):
    if not isinstance(url, str) or len(url) > 3000 or any(c.isspace() for c in url):
        raise ValueError("Invalid public link")
    url = canonicalize_url(url)
    p = urlsplit(url)
    h = _host(url)
    if (p.port not in (None, 80, 443) or "." not in h or h.endswith((".localhost", ".local", ".internal"))
            or not re.fullmatch(r"[a-z0-9.-]+", h) or "\\" in url):
        raise ValueError("Invalid public host")
    try:
        ipaddress.ip_address(h)
    except ValueError:
        pass
    else:
        raise ValueError("Direct IP archives are not public publisher references")
    if re.search(r"(?:^|&)(?:token|access_token|api_key|apikey|signature|key|password)=", p.query, re.I):
        raise ValueError("Secret-bearing source link")
    return url


def _clean(value, limit):
    return " ".join(str(value or "").split())[:limit]


def _private(record):
    return (record.get("private") is True or record.get("is_private") is True
            or str(record.get("visibility", "public")).lower() not in ("public", "shared_public")
            or str(record.get("access", "public")).lower() not in ("public", "open"))


def _digest(obj):
    return sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False,
                             separators=(",", ":")).encode()).hexdigest()


def _match(s, aliases, text):
    # Tickers are case-sensitive. Common words require an unambiguous ticker marker.
    pat = r"(?:\$|\((?="+s+r"\))|(?:NASDAQ|NYSE)\s*:\s*)"+s+r"(?![A-Za-z0-9_])"
    if s not in _AMBIGUOUS:
        pat += r"|(?<![A-Za-z0-9_])"+s+r"(?![A-Za-z0-9_])"
    ticker = re.search(pat, text)
    if ticker:
        return s, ticker.start()
    for alias in aliases:
        # A trailing number prefix is used for Alphabet's dated earnings reports.
        bound = r"(?![A-Za-z0-9])" if alias.isascii() and not alias[-1].isdigit() else ""
        prefix = r"(?<![A-Za-z0-9])" if alias.isascii() else ""
        if found := re.search(prefix + re.escape(alias) + bound, text, re.I):
            return found.group(), found.start()
    return None


def _matches(title, text, url=""):
    rows = []
    issuers = dict(ISSUERS)
    if url and (_host(url) == "apple.com" or _host(url).endswith(".apple.com")):
        issuers["AAPL"] = ("XLK", ("Apple", *ISSUERS["AAPL"][1]))
    for s, (sector, aliases) in {**issuers, **{etf: (etf, ()) for etf in a1.SECTORS}}.items():
        for basis, field in [("title", title), ("archived_text", text)]:
            if m := _match(s, aliases, field):
                term, index = m
                rows.append(dict(symbol=s, sector_etf=sector, basis=basis, term=term,
                                 kind="etf" if s in a1.SECTORS else "company",
                                 snippet=field[max(0, index-45):index+len(term)+60]))
                break
    return sorted(rows, key=lambda r:r["symbol"])


def _record(origin, ref, title, body, url, publisher, publication, public_at,
            captured, available, digest, *, precision="timestamp"):
    url = _public(url)
    title, body = _clean(title, 550), _clean(body, 6000)
    if not title or not re.fullmatch(r"[a-f0-9]{64}", digest or ""):
        raise ValueError("Unverifiable record")
    pub_dt, cap_dt, seen_dt = _stamp(public_at, end=True), _stamp(captured), _stamp(available)
    if not isinstance(publication, str):
        raise ValueError("Undated source")
    day = date.fromisoformat(publication[:10]).isoformat()
    # For an exact timestamp the publisher's local calendar date can be one
    # day ahead of UTC. Keep that printed date alongside the exact UTC instant.
    if precision == "date" and pub_dt.date().isoformat() < day:
        raise ValueError("Invalid release time")
    return dict(id="N-"+_digest([origin, ref, digest, url])[:24], origin=origin,
                reference=ref, source_sha256=digest, title=title, url=url,
                publisher=_clean(publisher, 110) or _host(url), published_at=_iso(pub_dt),
                publication_date=day, publication_precision=precision, captured_at=_iso(cap_dt),
                available_at=_iso(max(pub_dt, cap_dt, seen_dt)), excerpt=body[:300],
                matches=_matches(title, body, url))


def _research(db, reject):
    for ref, available, published, digest, raw in db.execute(
            "SELECT id,available_at,published_at,content_hash,body_json FROM research_sources"):
        try:
            b = json.loads(raw)
            original = b.get("original_publication_date")
            if not original:
                reject["undated"] += 1
                continue
            domain = _host(_public(b["url"]))
            if (_private(b) or not any(domain == h or domain.endswith("." + h) for h in _RESEARCH_DOMAINS)
                    or (b.get("content_scope") != "source_attributed_paraphrase_and_short_quote" and
                        not str(b.get("text_scope", "")).startswith("研究者依連結來源擷取的數值與摘要"))):
                reject["nonpublic_source"] += 1
                continue
            identity = {k: v for k, v in b.items() if k not in ("id","captured_at","ingested_at","content_hash")}
            if (_digest(identity) != digest or b["content_hash"] != digest or b["id"] != ref
                 or sha256(b["text"].encode()).hexdigest() != b["sha256"]
                 or b["available_at"] != available or b["published_at"] != published):
                raise ValueError("Changed research archive")
            gate = max(_stamp(available), _stamp(b["ingested_at"]))
            yield _record("research_archive", ref, b["title"], b["text"], b["url"],
                          _host(b["url"]), original, published, b["captured_at"], gate, digest,
                          precision="date" if len(original) == 10 else "timestamp")
        except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
            reject["invalid"] += 1


@lru_cache(maxsize=1)
def _trusted_ids():
    config = json.loads(_PUBLIC_SOURCE_CONFIG.read_text(encoding="utf-8-sig"))
    return {s["id"] for s in config if s.get("kind") in ("company","research","official","media")
            and _public(s["url"])}


def _articles(db, reject):
    from . import vibe_news_versions as versions
    latest = {}
    for row in versions.read(db, reject):
        key = (row["reference"], row["url"])
        if key not in latest or _stamp(row["available_at"]) > _stamp(latest[key]["available_at"]):
            latest[key] = row
        yield row
    trusted = _trusted_ids() | set(versions.HOSTS)
    # Rebuild from raw supplier metadata, not enriched/private cross-source content.
    for sid, canonical, version, first, last, raw, retained in db.execute(
            "SELECT source_id,canonical_url,content_hash,first_seen,last_seen,raw_metadata_json,"
            "metadata_json FROM article_sources"):
        try:
            if sid not in trusted:
                reject["nonpublic_source"] += 1
                continue
            b, normalized = json.loads(raw), json.loads(retained)
            if _private(b):
                reject["nonpublic_source"] += 1
                continue
            if (_signature(normalized) != version or sid != b["source_id"] or
                    _public(b["url"]) != canonical or _stamp(first) > _stamp(last)):
                raise ValueError("Changed article archive")
            published = b.get("published_at") or ""
            if not published:
                reject["undated"] += 1
                continue
            if sid in versions.HOSTS:
                projection = versions._project(b)
                if not projection:
                    reject["nonpublic_source"] += 1
                    continue
                prev = latest.get((sid, canonical))
                if prev and prev["source_sha256"] == _digest(projection):
                    continue
                digest = _digest(projection)
            else:
                digest = _digest(b)
            # A source can be edited. The first seen time cannot establish
            # availability of its currently retained title/text.
            body = " ".join(_clean(b.get(k), 5000) for k in ("summary","content"))
            yield _record("public_feed", sid, b["title"], body, canonical, b.get("source_name"),
                          published, published, last, last, digest,
                          precision="date" if len(published) == 10 else "timestamp")
        except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
            reject["invalid"] += 1


def _weekly(path, reject):
    for f in sorted(path.glob("????-??-??/*.json")):
        provider = f.stem
        if provider not in _WEEKLY_HOSTS:
            continue
        try:
            b = json.loads(f.read_text(encoding="utf-8-sig"))
            if b.get("schema") != 1 or b.get("provider") != provider:
                raise ValueError("Unknown cache shape")
            rows = b["records"]
            if not isinstance(rows, list):
                raise ValueError("Invalid records")
        except (ValueError, OSError, KeyError, AttributeError):
            reject["invalid"] += 1
            continue
        for x in rows:
            try:
                url = _public(x["url"])
                host = _WEEKLY_HOSTS[provider]
                if (_host(url) != host and not _host(url).endswith("." + host)) or x.get("source_type") not in (
                        "company_filing","institutional_research"):
                    raise ValueError("Unknown source")
                if _private(x):
                    reject["nonpublic_source"] += 1
                    continue
                pub = x["published_at"]
                public_at = _stamp(x.get("available_at") or pub, end=True)
                retrieved = _stamp(x["retrieved_at"])
                yield _record("weekly_source_cache", x["id"], x["title"], x["summary"], url,
                              x["publisher"], pub, pub, retrieved, max(retrieved, public_at), x["content_sha256"],
                              precision="date" if len(pub)==10 else "timestamp")
            except (ValueError, KeyError, TypeError, OverflowError, AttributeError):
                reject["invalid"] += 1


def _sources(articles_db, research_db, weekly_cache):
    records, missing, reject = [], [], Counter()
    for name, path, reader in (("public_feed", articles_db, _articles), ("research_archive", research_db, _research)):
        if not Path(path).is_file():
            missing.append(name)
            continue
        try:
            with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True, timeout=3)) as db:
                records.extend(reader(db, reject))
        except (sqlite3.Error, OSError):
            missing.append(name + ": unreadable")
    if weekly_cache is not False:
        if Path(weekly_cache).is_dir():
            records.extend(_weekly(Path(weekly_cache), reject))
        else:
            missing.append("weekly_source_cache")
    return records, missing, reject


def _paths(articles_db, research_db, weekly_cache):
    return (articles_db if articles_db is not None else a1.ENGINE / "modules/news/data/news.sqlite3",
            research_db if research_db is not None else a1.PRIVATE / "research.sqlite3",
            weekly_cache if weekly_cache is not None else a1.PRIVATE / "weekly_research_source_cache")


def _latest(rows):
    return dict(latest_available_at=max((r["available_at"] for r in rows), key=_stamp, default=None),
                latest_publication_date=max((r["publication_date"] for r in rows), default=None))


def catalog(*, articles_db=None, research_db=None, weekly_cache=None):
    rows, missing, rejected = _sources(*_paths(articles_db, research_db, weekly_cache))
    return dict(_latest(rows), records=len({r["url"] for r in rows}), missing_stores=missing,
                counts=dict(rejected), origins=sorted({r["origin"] for r in rows}))


def scan(as_of, *, days=7, limit=30, mode="point_in_time", articles_db=None, research_db=None, weekly_cache=None):
    if (type(days) != int or not 1 <= days <= 365 or type(limit)!=int or not 1 <= limit <= 100 or mode not in MODES):
        raise ValueError("日期、數量或研究模式無效。 / Expected 1–365 days, 1–100 records and a supported mode.")
    cutoff = _stamp(as_of)
    start = cutoff - timedelta(days=days)
    rows, missing, rejected = _sources(*_paths(articles_db, research_db, weekly_cache))
    # Pick the version known at cutoff BEFORE applying the publication window.
    # Otherwise an out-of-window corrected title/date can resurrect an obsolete version.
    archived = {}
    for r in rows:
        if r["origin"] != "public_feed":
            continue
        k=(r["reference"],r["url"])
        seen=_stamp(r["available_at"])
        if mode=="point_in_time" and seen>cutoff:
            continue
        # Prefer the latest known copy, or just the first later observation in retrospective mode.
        priority=(seen<=cutoff, seen.timestamp() if seen<=cutoff else -seen.timestamp())
        if k not in archived or priority > archived[k][0]:
            archived[k]=(priority,r)
    rows=[r for r in rows if r["origin"]!="public_feed"] + [v[1] for v in archived.values()]
    eligible = []
    for r in rows:
        instant, archive = _stamp(r["published_at"]), _stamp(r["available_at"])
        if instant > cutoff or (mode == "point_in_time" and archive > cutoff):
            continue
        r["captured_after_cutoff"] = archive > cutoff
        eligible.append(r)
    window = [r for r in eligible if (_stamp(r["published_at"]) > start
              and (r["publication_precision"] != "date" or date.fromisoformat(r["publication_date"]) >= start.date()))]
    window.sort(key=lambda r:(_stamp(r["published_at"]), r["publication_date"]), reverse=True)
    # Prefer the latest version demonstrably known by cutoff. In an explicit
    # retrospective, prefer a contemporary copy to any later reconstruction.
    kept = {}
    for r in window:
        other = kept.get(r["url"])
        if (other is None or (not r["captured_after_cutoff"], _stamp(r["available_at"]),r["id"]) >
                (not other["captured_after_cutoff"],_stamp(other["available_at"]),other["id"])):
            kept[r["url"]] = r
    evidence = sorted(kept.values(), key=lambda r:(_stamp(r["published_at"]), r["id"]), reverse=True)[:limit]
    candidates = {}
    for r in evidence:
        for m in r["matches"]:
            item = candidates.setdefault(m["symbol"], dict(symbol=m["symbol"], kind=m["kind"],
                                                           sector_etf=m["sector_etf"], evidence_ids=[]))
            item["evidence_ids"].append(r["id"])
    return dict(as_of=_iso(cutoff), window_start=_iso(start), mode=mode, days=days,
                evidence=evidence, candidates=sorted(candidates.values(), key=lambda c:(-len(c["evidence_ids"]),c["symbol"])),
                coverage=dict(_latest(eligible), missing_stores=missing, counts=dict(rejected),
                              eligible_in_window=len(kept), duplicates_in_window=len(window)-len(kept),
                              omitted_for_limit=len(kept)-len(evidence)),
                upstream=playbook())


def playbook():
    """Use upstream's own loader on the pinned bundled file, never its scheduler."""
    try:
        return json.loads(_playbook_json(a1.ENGINE.resolve()))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return dict(name="Pre-market Brief", version=None, sha256=None, verified=False, capabilities=[],
                    used_capabilities=[], omitted_capabilities=[], execution="winter_archive_only",
                    scheduler_started=False, error="Installed Vibe playbook unavailable or version mismatch")


@lru_cache(maxsize=1)
def _playbook_json(engine):
    python = engine / ".venv-vibe" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    worker = Path(__file__).resolve().with_name("vibe_news_playbook_worker.py")
    safe_env = {k:v for k,v in os.environ.items() if k.upper() in ("SYSTEMROOT","WINDIR","TEMP","TMP")}
    with tempfile.TemporaryDirectory(prefix="winter-brief-") as temp:
        safe_env.update(HOME=temp, USERPROFILE=temp, APPDATA=temp, LOCALAPPDATA=temp)
        p = subprocess.run([str(python), "-I", "-B", "-X", "utf8", str(worker)], cwd=temp, env=safe_env,
                           encoding="utf-8", capture_output=True, timeout=20, check=True,
                           creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    book = json.loads(p.stdout)
    if (book["sha256"] != PLAYBOOK_HASH or book["version"] != VERSION or len(book["capabilities"]) != 5
            or book["verdict_contract"] != "no_calls"):
        raise ValueError("Unexpected playbook installation")
    book.update(verified=True, used_capabilities=[book["capabilities"][2]],
                omitted_capabilities=[x for i,x in enumerate(book["capabilities"]) if i!=2],
                execution="archive_news_only", scheduler_started=False)
    return json.dumps(book, ensure_ascii=False)
