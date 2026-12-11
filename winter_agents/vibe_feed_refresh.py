"""Fetch a fixed set of public feeds into Winter's inbox. Never fetch article URLs."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import time
from urllib.parse import urlsplit

from . import a1


FEEDS = (
    ("apple", "Apple Newsroom", "https://www.apple.com/newsroom/rss-feed.rss", "company"),
    ("nvidia", "NVIDIA Newsroom", "https://nvidianews.nvidia.com/cats/press_release.xml", "company"),
    ("fed_monetary", "Federal Reserve", "https://www.federalreserve.gov/feeds/press_monetary.xml", "official"),
)
MAX_BYTES = 2 * 1024 * 1024


def _fetch(source):
    import requests
    from early_winter_news.feeds import parse_feed
    with requests.Session() as session:
        # Do not read proxy credentials or .netrc. No user query, cookies, or private fields are sent.
        session.trust_env = False
        agent = "Winter-Research/1.0 (public RSS reader)"
        with session.get(source.url, headers={"User-Agent": agent}, allow_redirects=False,
                         timeout=(4, 6), stream=True) as resp:
            if resp.status_code != 200:
                raise ValueError(f"HTTP {resp.status_code}")
            buf = bytearray()
            started = time.monotonic()
            for part in resp.iter_content(32768):
                buf.extend(part)
                if len(buf) > MAX_BYTES or time.monotonic()-started > 15:
                    raise ValueError("Response exceeded the size or time limit")
            return parse_feed(source, bytes(buf))


def refresh(*, path=None, fetch=None):
    from early_winter_news.feeds import Source
    from early_winter_news.news_store import NewsStore
    sources = [Source(s,n,u,k,"us") for s,n,u,k in FEEDS]
    current = datetime.now(timezone.utc)
    path = path or a1.ENGINE / "modules/news/data/news.sqlite3"
    result = {"sources": [], "added": 0, "updated": 0, "duplicates": 0,
              "checked_at": current.isoformat(), "window_days": 30}
    with ThreadPoolExecutor(max_workers=3) as pool, NewsStore(path) as db:
        jobs = [pool.submit(fetch or _fetch, s) for s in sources]
        for s, job in zip(sources, jobs):
            try:
                payload = job.result()
                items = []
                for article in payload:
                    entry = article.to_dict()
                    try:
                        dt = datetime.fromisoformat(entry["published_at"].replace("Z","+00:00"))
                        link = urlsplit(entry["url"])
                    except (ValueError, AttributeError, TypeError):
                        continue
                    if (dt.tzinfo is None or not current-timedelta(days=30) <= dt <= current
                            or link.scheme != "https" or link.username or link.password or not link.hostname
                            or len(entry["title"].strip()) < 3):
                        continue
                    items.append(entry)
                items.sort(key=lambda x: x["published_at"], reverse=True)
                from . import vibe_news_versions
                with db.connection:
                    vibe_news_versions.capture(db.connection, items[:30], datetime.now(timezone.utc))
                    counts = db.ingest(items[:30])
                result["sources"].append(dict(name=s.name, url=s.url, status="ok", returned=len(payload),
                                              eligible=min(len(items),30), **counts))
                for k in counts:
                    result[k] += counts[k]
            except Exception as exc:
                reason = str(exc) if isinstance(exc, ValueError) and str(exc).startswith("HTTP ") else type(exc).__name__
                result["sources"].append(dict(name=s.name, url=s.url, status="unavailable", added=0, reason=reason[:60]))
    return result
