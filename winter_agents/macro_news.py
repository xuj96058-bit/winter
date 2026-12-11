"""Local, source-bound news receipts for the macro paper trader."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from itertools import zip_longest
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from uuid import uuid4

from early_winter_news.news_store import NewsStore
from . import daily_news_events as daily, daily_news_events_extract as extract, vibe_news

PUBLIC_SOURCES = frozenset({
    "fed_monetary", "fed_scoos", "fed_z1", "fed_notes", "bls_cpi", "bls_employment", "bea",
    "ecb", "eia", "nbs", "pboc", "hkma", "cftc_press", "cnbc_economy", "ft_global_economy",
    "apollo_daily_spark", "ubs_cio", "blackrock_bii", "jpm_guide", "state_street_signals",
})
YAHOO_SYMBOLS = ("SPY", "TLT", "GLD", "XLE", "EEM")
YAHOO = "macro_yahoo_finance"
FRESH = timedelta(days=7)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS macro_news_tasks(
 task TEXT PRIMARY KEY, next_at TEXT NOT NULL, sequence INTEGER NOT NULL, lease TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS macro_news_reviews(
 source_id TEXT NOT NULL, canonical_url TEXT NOT NULL, version TEXT NOT NULL, born TEXT NOT NULL,
 finished TEXT NOT NULL, event_type TEXT NOT NULL, field TEXT NOT NULL, offset INTEGER NOT NULL,
 length INTEGER NOT NULL, quote_hash TEXT NOT NULL, PRIMARY KEY(source_id,canonical_url));
CREATE TRIGGER IF NOT EXISTS macro_news_remove_review AFTER DELETE ON article_sources
 BEGIN DELETE FROM macro_news_reviews WHERE source_id=OLD.source_id AND canonical_url=OLD.canonical_url; END;
CREATE TRIGGER IF NOT EXISTS macro_news_invalidate_review AFTER UPDATE OF raw_metadata_json ON article_sources
 WHEN OLD.source_id IN ('investat','macro_yahoo_finance') AND OLD.raw_metadata_json<>NEW.raw_metadata_json
 BEGIN DELETE FROM macro_news_reviews WHERE source_id=OLD.source_id AND canonical_url=OLD.canonical_url; END;
"""


def _now():
    return datetime.now(timezone.utc)


def _stamp(value):
    return vibe_news._stamp(value).isoformat(timespec="microseconds")


def _digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _published(value):
    """Require a dated report with an explicit timezone; date-only releases become visible at day-end UTC."""
    try:
        try:
            return vibe_news._stamp(value, end=True).isoformat(timespec="microseconds")
        except ValueError:
            return _stamp(parsedate_to_datetime(value))
    except (TypeError, ValueError, OverflowError):
        return None


def _claim(db, task, now, lease_seconds=300):
    with db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT * FROM macro_news_tasks WHERE task=?", (task,)).fetchone()
        if old and old["next_at"] > _stamp(now):
            return None, json.loads(old["result"])
        token, sequence = uuid4().hex, (old["sequence"] + 1 if old else 0)
        result = json.dumps({"status": "running", "added": 0})
        db.execute("INSERT OR REPLACE INTO macro_news_tasks VALUES(?,?,?,?,?)",
                   (task, _stamp(now + timedelta(seconds=lease_seconds)), sequence, token, result))
        return (token, sequence), None


def _finish(db, task, token, result, delay):
    with db:
        db.execute("UPDATE macro_news_tasks SET next_at=?,result=?,lease='' WHERE task=? AND lease=?",
                   (_stamp(_now() + timedelta(seconds=delay)), json.dumps(result), task, token))


def _investat(store, explicit_token):
    from early_winter_news.investat import get_token, InvestatError
    from early_winter_news.investat_pipeline import collect_investat
    db = store.connection
    if daily._table(db, "collection_schedules"):
        schedule = db.execute("SELECT enabled,last_status FROM collection_schedules WHERE source_id='investat'").fetchone()
        if schedule:
            return dict(status="shared_schedule" if schedule[0] else "paused", collector_status=schedule[1], added=0), 120
    try:
        token = get_token(explicit_token)
    except InvestatError:
        return dict(status="not_configured", added=0), 120
    report = collect_investat(store, token=token, limit=5, max_body_pages=2, timeout=8,
                             incremental=True, queue_notifications=False)
    item = report["sources"][0]
    delay = max(1800, int(item.get("retry_after") or 0), int(item.get("detail_retry_after_seconds") or 0))
    return dict(status=item["status"], added=report["added"], updated=report["updated"],
                selected=item.get("selected", 0), limited=bool(item.get("limited")),
                provider_status=item.get("provider_status_code")), delay


def _yahoo(store, sequence):
    from early_winter.yahoo_mcp import YahooFinanceMCP, fetch_yahoo_news
    symbol = YAHOO_SYMBOLS[sequence % len(YAHOO_SYMBOLS)]
    # The shared newsroom is the retained copy. The general-purpose Yahoo client
    # also caches full wire responses, which this recurring news task does not need.
    with TemporaryDirectory(prefix="winter-macro-news-") as temporary:
        result = fetch_yahoo_news(symbol, limit=5, client=YahooFinanceMCP(cache_dir=temporary, timeout_seconds=20))
    articles = []
    now = _now()
    for source in result.get("sources", []):
        try:
            published = vibe_news._stamp(source["original_published_at"])
            available = vibe_news._stamp(source["available_at"])
            if not now - FRESH <= published <= available <= now:
                continue
            url = vibe_news._public(source["url"])
        except (TypeError, ValueError, KeyError):
            continue
        title = source["title"]
        summary = source["text"].removeprefix(title).strip()
        articles.append(dict(source_id=YAHOO, source_name=source["publisher"], source_kind="media",
                             region="global", title=title, summary=summary, content="", url=url,
                             published_at=_stamp(published), content_scope="attributed_summary" if summary else "title_only"))
    saved = store.ingest(articles, queue_notifications=False) if articles else {"added": 0, "updated": 0}
    return dict(status=result["status"], symbol=symbol, added=saved["added"], updated=saved["updated"],
                selected=len(articles)), 1800


# Read only the current provider attribution. The inbox already owns lifetime, version
# changes and searchable full text. Reviews retain offsets and hashes, not another copy.
_ATTRIBUTIONS = """
 FROM article_sources s LEFT JOIN inbox_source_ages a ON a.source_id=s.source_id
 AND a.canonical_url=s.canonical_url AND a.content_hash=s.content_hash
 LEFT JOIN macro_news_reviews r ON r.source_id=s.source_id AND r.canonical_url=s.canonical_url
 AND r.version=s.content_hash AND r.born=coalesce(a.first_collected,s.last_seen)
 WHERE s.source_id=? AND coalesce(a.first_collected,s.last_seen) BETWEEN ? AND ?
 AND macro_publication(json_extract(s.raw_metadata_json,'$.published_at')) BETWEEN ? AND ?
"""


def _inputs(meta):
    # A bounded first pass through each provider's headline, summary and opening
    # paragraph. A filtered quote must be verifiable against the original field.
    return {field: str(meta.get(field) or "")[:bound] for field, bound in
            (("title", 420), ("summary", 620), ("content", 720))}


def _supplement(db, now, sources):
    bounds = (_stamp(now - FRESH), _stamp(now)) * 2
    for source_id in sources:
        row = db.execute("""SELECT s.canonical_url,s.content_hash,s.raw_metadata_json,
                         coalesce(a.first_collected,s.last_seen) AS born """ + _ATTRIBUTIONS +
                         " AND r.finished IS NULL ORDER BY born DESC, s.canonical_url LIMIT 1",
                         (source_id, *bounds)).fetchone()
        if row is None:
            continue
        meta = json.loads(row["raw_metadata_json"])
        raw = _inputs(meta)
        parts = next(extract.chunks(raw), [])
        if not parts:
            answer = dict(status="completed", event_type="other", facts=[])
        else:
            answer = extract.extract_chunk(raw["title"], parts)
        provider = "yahoo" if source_id == YAHOO else "investat"
        if answer["status"] != "completed":
            return dict(status=answer.get("reason") or answer["status"], provider=provider)
        facts = [fact for fact in answer["facts"] if fact.get("field") in raw and fact.get("quote")]
        # Prefer a substantive source passage over a headline that duplicates it.
        selected = next((fact for fact in facts if fact["field"] != "title"), next(iter(facts), {}))
        quote = selected.get("quote", "")
        field, offset = selected.get("field", ""), selected.get("offset", 0)
        if quote and raw[field][offset:offset + len(quote)] != quote:
            raise ValueError("macro_source_passage_mismatch")
        with db:
            db.execute("""INSERT OR REPLACE INTO macro_news_reviews
                        SELECT ?,?,?,?,?,?,?,?,?,? WHERE EXISTS(
                        SELECT 1 FROM article_sources s WHERE s.source_id=? AND s.canonical_url=?
                        AND s.content_hash=? AND s.raw_metadata_json=?)""",
                       (source_id, row["canonical_url"], row["content_hash"], row["born"], _stamp(_now()),
                        answer["event_type"], field, offset, len(quote), _digest(quote),
                        source_id, row["canonical_url"], row["content_hash"], row["raw_metadata_json"]))
        return dict(status="completed" if quote else "no_selected_passage", provider=provider)
    return None


def _local_step(db, path, sequence):
    prefer_public = sequence % 3 == 0
    preferred = ("investat", YAHOO) if sequence % 3 == 1 else (YAHOO, "investat")
    if not prefer_public and (result := _supplement(db, _now(), preferred)):
        return result
    public = daily.process_batch(db_path=path, max_chunks=1, source_ids=PUBLIC_SOURCES)
    if public["processed_chunks"] or public["inference_calls"]:
        return dict(status=public["status"], provider="winter", completed=public["finished_in_batch"])
    if prefer_public and (result := _supplement(db, _now(), preferred)):
        return result
    return dict(status="empty", provider="winter")


def refresh(news_db=None, *, as_of=None, investat_token=None):
    """Advance bounded collectors and one local inference slot; never invoke a cloud model."""
    path, now = Path(news_db or daily.DEFAULT_DB), _now()
    if as_of is not None and abs((now - vibe_news._stamp(as_of)).total_seconds()) > 300:
        return {name: dict(status="historical", added=0) for name in ("winter", "investat", "yahoo", "qwen")}
    result = {}
    with NewsStore(path) as store:
        db = store.connection
        db.create_function("macro_publication", 1, _published, deterministic=True)
        db.executescript(_SCHEMA)
        for name in ("investat", "yahoo", "qwen"):
            claim, previous = _claim(db, name, _now(), lease_seconds=600)
            if claim is None:
                result[name] = previous
                continue
            token, sequence = claim
            try:
                if name == "investat":
                    value, delay = _investat(store, investat_token)
                elif name == "yahoo":
                    value, delay = _yahoo(store, sequence)
                else:
                    value = _local_step(db, path, sequence)
                    delay = 15 if value["status"] in {"pending", "completed", "complete"} else 60
            except Exception as exc:
                # Provider exceptions may contain raw response bodies. Persist a type only.
                value, delay = dict(status="error", error_type=type(exc).__name__, added=0), 120
            _finish(db, name, token, value, delay)
            result[name] = value
        count = 0
        if daily._table(db, "daily_news_versions"):
            count = db.execute("""SELECT count(*) FROM daily_news_versions WHERE processed_at IS NOT NULL
                               AND source_id IN (SELECT value FROM json_each(?))""",
                               (json.dumps(sorted(PUBLIC_SOURCES)),)).fetchone()[0]
        result["winter"] = dict(status="shared_daily_news", completed=count)
    return result


def _inbox_evidence(db, source_id, now, limit):
    bounds = (_stamp(now - FRESH), _stamp(now)) * 2
    rows = db.execute("""SELECT s.raw_metadata_json,s.canonical_url,r.* """ + _ATTRIBUTIONS +
                      " AND r.finished<=? AND r.length>0 ORDER BY r.born DESC,s.canonical_url LIMIT ?",
                      (source_id, *bounds, _stamp(now), limit))
    for row in rows:
        article = json.loads(row["raw_metadata_json"])
        source = str(article.get(row["field"]) or "")
        quote = source[row["offset"]:row["offset"] + row["length"]]
        if _digest(quote) != row["quote_hash"]:
            continue
        try:
            url = vibe_news._public(article["url"]) if article.get("url") else ""
        except ValueError:
            url = ""
        if not url and source_id != "investat":
            continue
        provider = "yahoo" if source_id == YAHOO else "investat"
        version_id = "MN-" + vibe_news._digest([source_id,row["canonical_url"],row["version"],row["born"],row["quote_hash"]])[:32]
        published = _published(article["published_at"])
        yield dict(id=version_id, source_id=source_id, provider=provider, publisher=article.get("source_name") or provider,
                   title=article["title"], url=url or row["canonical_url"], published_at=published,
                   available_at=max(published, row["born"]), processed_at=row["finished"], event_type=row["event_type"],
                   quote=quote, field=row["field"], offset=row["offset"], symbols=article.get("tickers") or [],
                   content_scope=article.get("content_scope") or "publisher_excerpt")


def _public_evidence(db, now, limit):
    for row in daily.iter_event_versions(now, connection=db, since=now-FRESH, limit=limit,
                                         distinct_events=True, source_ids=PUBLIC_SOURCES):
        if vibe_news._stamp(row["published_at"]) < now - FRESH:
            continue
        facts = [f for f in row["facts"] if f.get("field") in {"summary","content","title"} and f.get("quote")]
        fact = next((f for f in facts if f["field"] != "title"), next(iter(facts), None))
        if fact is None:
            continue
        quote = fact["quote"][:320]
        verified = daily.read_source_version(row["version_id"], now, connection=db, field=fact["field"],
                                            offset=fact["offset"], length=len(quote))
        if not verified or verified["text"] != quote:
            continue
        yield dict(id=row["version_id"], provider="winter", quote=quote, field=fact["field"], offset=fact["offset"],
                   **{key:row[key] for key in ("source_id", "publisher", "title", "url", "published_at", "available_at",
                                               "processed_at", "event_type", "symbols", "content_scope")})


def evidence(news_db=None, *, as_of=None, limit=24):
    """Return recent, source-verifiable Qwen selections without mutating or fetching anything."""
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("macro evidence limit must be 1..100")
    path, now = Path(news_db or daily.DEFAULT_DB), vibe_news._stamp(as_of) if as_of is not None else _now()
    if not path.is_file():
        return []
    with closing(daily._open(path)) as db:
        # Check every receipt against one snapshot while collectors may be committing revisions.
        db.execute("BEGIN")
        streams = [_public_evidence(db, now, limit * 2)]
        if daily._table(db, "macro_news_reviews"):
            db.create_function("macro_publication", 1, _published, deterministic=True)
            streams.extend(_inbox_evidence(db, sid, now, limit * 2) for sid in ("investat", YAHOO))
        seen, items = set(), []
        for group in zip_longest(*streams):
            for row in group:
                if row is None or row["url"] in seen:
                    continue
                items.append(row)
                seen.add(row["url"])
                if len(items) == limit:
                    return items
        return items
