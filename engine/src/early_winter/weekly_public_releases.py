"""Collect dated US government press releases for a completed market week."""
from __future__ import annotations

import html
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from http.client import HTTPException
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from .weekly_market_data import PRIVATE, latest_completed_week
from .workbench.research_api import write_json


BLS = "https://www.bls.gov"
FED = "https://www.federalreserve.gov"
BLS_LABELS = {"cpi": "Consumer Price Index", "ppi": "Producer Price Index", "empsit": "Employment Situation"}
DATE_PATTERN = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}"
ERRORS = (OSError, HTTPException, ValueError, IndexError, KeyError, TypeError)


def _plain(fragment):
    text = re.sub(r"<[^>]+>", " ", fragment)
    return " ".join(html.unescape(text).split())


def _read(url):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 (Earlywinter market research)"})
    with urlopen(request, timeout=10) as response:
        raw = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("release too large")
    return raw.decode("utf-8-sig", errors="replace")


def _publication(day, text):
    clock = re.search(r"\b(\d{1,2}):(\d{2})\s*([ap])\.?m\.?\s*(?:\(ET\)|E[SD]T|ET\b)", text, re.I)
    if not clock:
        return day.isoformat()
    h, m = int(clock[1]) % 12 + 12 * (clock[3].lower() == "p"), int(clock[2])
    return datetime(day.year, day.month, day.day, h, m, tzinfo=ZoneInfo("America/New_York")).isoformat()


def _archive_links(provider, first, last):
    entries = {}
    if provider == "Fed":
        for year in range(first.year, last.year + 1):
            page = _read(f"{FED}/newsevents/pressreleases/{year}-press.htm")
            paths = re.findall(r'href=["\'](/newsevents/pressreleases/(?:monetary|bcreg|other)(\d{8})[a-z]\.htm)["\']', page, re.I)
            if not paths:
                raise ValueError("Fed archive index unavailable")
            for path, stamp in paths:
                day = datetime.strptime(stamp, "%Y%m%d").date()
                if first <= day <= last:
                    entries[FED + path] = (day, "Fed", FED + path)
    else:
        months = {(first.year, first.month), (last.year, last.month)}
        for year, month in sorted(months):
            page = _read(f"{BLS}/schedule/{year}/{month:02d}_sched_list.htm")
            rows = [_plain(row) for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.I | re.S)]
            if not any(re.search(DATE_PATTERN, row) for row in rows):
                raise ValueError("BLS release calendar unavailable")
            for row in rows:
                match = re.search(DATE_PATTERN, row)
                if not match:
                    continue
                day = datetime.strptime(match[0], "%B %d, %Y").date()
                if not first <= day <= last:
                    continue
                for kind, label in BLS_LABELS.items():
                    if re.search(r"\b" + re.escape(label) + r"\s+for\b", row, re.I):
                        url = f"{BLS}/news.release/archives/{kind}_{day:%m%d%Y}.htm"
                        entries[url] = (day, kind, url)
    return sorted(entries.values())


def _article(entry):
    day, kind, url = entry
    page = _read(url)
    if kind == "Fed":
        day_tag = re.search(r'<p\s+class=["\']article__time["\'][^>]*>(.*?)</p>', page, re.I | re.S)
        title_tag = re.search(r'<h3\s+class=["\']title["\'][^>]*>(.*?)</h3>', page, re.I | re.S)
        if not day_tag or not title_tag or datetime.strptime(_plain(day_tag[1]), "%B %d, %Y").date() != day:
            raise ValueError("Federal Reserve release date/title mismatch")
        title = _plain(title_tag[1])
        body = page[title_tag.end():].split('id="footer"')[0]
        paragraphs = [_plain(p) for p in re.findall(r"<p\s*>(.*?)</p>", body, re.I | re.S)]
        summary = " ".join(p for p in paragraphs[:3] if len(p) >= 30)
        clock = _plain(body[:500])
        publisher = "Federal Reserve Board"
    else:
        section = re.search(r"<pre\b[^>]*>(.*?)</pre>", page, re.I | re.S)
        if not section:
            raise ValueError("BLS release text missing")
        body = _plain(section[1])
        embargo = re.search(r"embargoed until.{0,160}?(" + DATE_PATTERN + ")", body, re.I)
        if not embargo or datetime.strptime(embargo[1], "%B %d, %Y").date() != day:
            raise ValueError("BLS embargo date mismatch")
        leads = {"cpi": r"The Consumer Price Index for All Urban Consumers",
                 "ppi": r"The Producer Price Index for final demand",
                 "empsit": r"Total nonfarm payroll employment"}
        lead = re.search(leads[kind], body, re.I)
        if not lead:
            raise ValueError("BLS release lead missing")
        summary = body[lead.start():lead.start() + 1200]
        title = BLS_LABELS[kind] + " · " + day.isoformat()
        clock, publisher = embargo[0], "U.S. Bureau of Labor Statistics"
    if not summary.strip():
        raise ValueError("empty release")
    # Avoid cutting a sentence off if the source contains a long release.
    if len(summary) > 900:
        tail = summary.rfind(". ", 200, 900)
        summary = summary[:tail + 1] if tail >= 0 else summary[:899] + "…"
    return {"id": "R-" + sha256(url.encode()).hexdigest()[:12], "title": title, "summary": summary,
            "publisher": publisher, "url": url, "published_at": _publication(day, clock),
            "source_type": "official_release", "acquisition": "official_archive",
            "retrieved_at": datetime.now(timezone.utc).isoformat()}


def collect_releases(week_end, *, allow_network=True, cache_dir=None):
    """Return (release receipts, diagnostics) for the Saturday–Friday publication window."""
    end = date.fromisoformat(week_end)
    if week_end != end.isoformat() or end.weekday() != 4 or week_end > latest_completed_week():
        raise ValueError("請選擇已結束的星期五。")
    start = end - timedelta(days=6)
    cache = (Path(cache_dir) if cache_dir is not None else PRIVATE / "weekly_release_cache") / week_end

    def collect(provider):
        path = cache / (provider + ".json")
        rows = {}
        errors = []
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            prefix = BLS + "/news.release/archives/" if provider == "BLS" else FED + "/newsevents/pressreleases/"
            if cached["week_end"] != week_end or cached["provider"] != provider:
                raise ValueError("wrong cache edition")
            for row in cached["records"]:
                pubdate = date.fromisoformat(row["published_at"][:10])
                if not (start <= pubdate <= end and row["url"].startswith(prefix) and row["summary"].strip()):
                    raise ValueError("incompatible cache entry")
                rows[row["url"]] = row
            if cached["complete"]:
                return list(rows.values()), []
        except ERRORS:
            rows = {}
        if not allow_network:
            return list(rows.values()), [f"{provider} 的本機存檔未涵蓋這一整週。"]
        try:
            entries = _archive_links(provider, start, end)
        except ERRORS as exc:
            return list(rows.values()), [f"{provider} 公告索引未能讀取（{type(exc).__name__}）。"]

        def read_entry(entry):
            try:
                return _article(entry), ""
            except ERRORS as exc:
                return None, f"{provider} {entry[0].isoformat()} 公告未能核實（{type(exc).__name__}）。"

        with ThreadPoolExecutor(max_workers=4) as pool:
            for row, error in pool.map(read_entry, [entry for entry in entries if entry[2] not in rows]):
                if row:
                    rows[row["url"]] = row
                if error:
                    errors.append(error)
        try:
            write_json(path, {"week_end": week_end, "provider": provider, "complete": not errors,
                              "records": list(rows.values())})
        except (ValueError, OSError):
            errors.append(f"{provider} 公告已取得，本機快取未能寫入。")
        return list(rows.values()), errors

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(collect, ("BLS", "Fed")))
    records = sorted((row for rows, _ in results for row in rows), key=lambda r: (r["published_at"], r["id"]))
    return records, [item for _, errors in results for item in errors]
