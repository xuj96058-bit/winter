"""Dated institutional commentary and policy explanations accompanying market prices."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import re
from pathlib import Path

from .weekly_market_data import PRIVATE
from .weekly_public_releases import _plain, _read, FED, ERRORS
from .workbench.research_api import write_json


def _quote_evidence(url, title, day, publisher, paragraphs):
    if not paragraphs:
        raise ValueError("article contains no usable passages")
    excerpt = " ".join(paragraphs)
    if len(excerpt) > 1900:
        excerpt = _excerpt(excerpt, 1900)
    return {"id": "C-" + sha256(url.encode()).hexdigest()[:14], "title": title, "label": title,
            "published_at": day.isoformat(), "publisher": publisher, "url": url,
            "summary": excerpt, "source_type": "institutional_commentary",
            "retrieved_at": datetime.now(timezone.utc).isoformat(), "acquisition": "publisher_archive"}


def _paragraphs(markup):
    return [_plain(p) for p in re.findall(r"<p\b[^>]*>(.*?)</p\s*>", markup, re.I | re.S)]


def _excerpt(text, limit):
    if len(text) <= limit:
        return text
    ends = [m.end() for m in re.finditer(r'(?<=[a-z0-9])\.(?=\s+[A-Z])', text[:limit])]
    return text[:ends[-1]] if ends else text[:limit].rsplit(" ", 1)[0] + " …"


def _fed_speeches(friday):
    start = friday - timedelta(days=6)
    candidates = {}
    for year in range(start.year, friday.year + 1):
        page = _read(f"{FED}/newsevents/speech/{year}-speeches.htm")
        for match in re.finditer(r'<a\b[^>]*href=["\'](/newsevents/speech/([a-z]+)(\d{8})[a-z]\.htm)["\'][^>]*>(.*?)</a>', page, re.I | re.S):
            path, speaker, stamp, rawtitle = match.groups()
            day = datetime.strptime(stamp, "%Y%m%d").date()
            if start <= day <= friday:
                title = _plain(rawtitle)
                score = sum(word in title.lower() for word in ("monetary", "policy", "economic outlook", "economy", "inflation"))
                candidates[path] = (score, day, title, speaker.capitalize())
    def fetch(item):
        path, (_, day, title, surname) = item
        page = _read(FED + path)
        date_tag = re.search(r'<p\b[^>]*class=["\']article__time["\'][^>]*>(.*?)</p>', page, re.S)
        if not date_tag or datetime.strptime(_plain(date_tag[1]), "%B %d, %Y").date() != day:
            raise ValueError("publication date mismatch")
        body = page[date_tag.end():].split('name="fn1"')[0].split('id="footer"')[0]
        ps = [p for p in _paragraphs(body) if len(p) > 100]
        keywords = ("basis point", "policy rate", "inflation", "productivity", "labor market", "investment")
        def rank(p):
            return (sum(word in p.lower() for word in keywords) + 3 * int("basis point" in p.lower()), len(p) < 1000)
        picked = sorted(sorted(range(len(ps)), key=lambda i:rank(ps[i]), reverse=True)[:3])
        return _quote_evidence(FED+path, f"{surname} — {title}", day, "Federal Reserve Board",
                               [_excerpt(ps[i], 710) for i in picked])
    items = sorted(candidates.items(), key=lambda pair:(pair[1][0], pair[1][1]), reverse=True)[:3]
    rows, gaps = [], []
    for item in items:
        try:
            rows.append(fetch(item))
        except ERRORS:
            gaps.append("聯儲局部分講稿未能核實日期或正文。")
    return rows, list(dict.fromkeys(gaps))


def _lpl_week(friday):
    slug = friday.strftime("%B").lower() + f"-{friday.day}-{friday.year}"
    url = "https://www.lpl.com/research/blog/weekly-market-performance-" + slug + ".html"
    page = _read(url)
    head = re.search(r"<h1\b[^>]*>(.*?)</h1>", page, re.I | re.S)
    if not head:
        raise ValueError("weekly title missing")
    title = _plain(head[1])
    datelabel = f"{friday.strftime('%B')} {friday.day}, {friday.year}"
    modified = re.search(r"Last Updated\s*:\s*<time[^>]*>(.*?)</time>", page, re.I | re.S)
    if datelabel.casefold() not in title.casefold() or not modified or _plain(modified[1]).casefold() != datelabel.casefold():
        raise ValueError("weekly article date unverified or revised")
    relevant = re.compile(r"^(?:U\.?S\.? (Equities|Stocks)|Fixed Income|Treasury Yields|Bonds|US and International Equities|Commodities|International Equities)\s*:", re.I)
    ps = [p for p in _paragraphs(page[head.end():]) if relevant.search(p) and len(p) > 80]
    return [_quote_evidence(url, title, friday, "LPL Research", [_excerpt(p, 660) for p in ps[:3]])], []


def collect_commentary(week_end, *, allow_network=True, cache_dir=None):
    friday = date.fromisoformat(week_end)
    cache = Path(cache_dir or PRIVATE / "weekly_commentary_cache") / week_end
    def collect(spec):
        key, pub, fn = spec
        path = cache / (key + ".json")
        known = []
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if cached["week_end"] == week_end and cached.get("version") == 2:
                rows = cached["rows"]
                first = (friday - timedelta(days=6)).isoformat()
                if isinstance(rows, list) and all(r["publisher"] == pub and first <= r["published_at"] <= week_end
                    and r["url"].startswith(FED + "/newsevents/speech/" if key == "fed" else "https://www.lpl.com/research/blog/")
                    for r in rows):
                    known = rows
                    if cached["complete"]:
                        return rows, []
        except ERRORS:
            pass
        if not allow_network:
            return known, [f"{pub} 的當週原文未完整封存。"]
        try:
            rows, errors = fn(friday)
        except ERRORS:
            return known, [f"{pub} 無法取得適用於本週的具名解讀。"]
        if errors and known:
            rows = list({r["url"]: r for r in [*known, *rows]}.values())
        try:
            write_json(path, {"week_end": week_end, "rows": rows, "complete": not errors, "version": 2})
        except (OSError, ValueError):
            errors.append(f"{pub} 本機快取未能寫入。")
        return rows, errors
    specs = [("fed", "Federal Reserve Board", _fed_speeches), ("lpl", "LPL Research", _lpl_week)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(collect, specs))
    return [r for rows, _ in results for r in rows], [m for _, errors in results for m in errors]
