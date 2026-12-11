"""Prune transient newsroom records inside the daily retention worker's transaction."""
from datetime import datetime, timezone
import json

from early_winter_news import news_store
from . import vibe_news_versions


def _table(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _legacy_birth(db, source, has_versions):
    """Recover the first observation of the current revision without using a later poll."""
    metadata = json.loads(source["metadata_json"])
    if has_versions:
        try:
            projection = vibe_news_versions._project(json.loads(source["raw_metadata_json"]))
        except (ValueError, TypeError, KeyError):
            # Legacy feed entries may lack a trustworthy publication timestamp.
            projection = None
        if projection:
            latest = None
            signature = news_store._signature(projection)
            for row in db.execute(f"""SELECT public_json,observed_at FROM {vibe_news_versions.TABLE}
                WHERE source_id=? AND url=? ORDER BY observed_at DESC""", (source["source_id"], projection["url"])):
                if news_store._signature(json.loads(row["public_json"])) != signature:
                    if latest is not None:
                        return latest
                    break
                latest = row["observed_at"]
            # Some migrated feeds seeded a single unchanged copy from last_seen. That is not a revision.
    article = db.execute("SELECT canonical_url,metadata_json,content_hash,updated_at FROM articles WHERE id=?",
                         (source["article_id"],)).fetchone()
    if (article and article["canonical_url"] == source["canonical_url"] and article["content_hash"] == source["content_hash"]
            and json.loads(article["metadata_json"]).get("source_id") == metadata.get("source_id")):
        return max(source["first_seen"], article["updated_at"])
    return source["first_seen"]


def _replace_article(db, article_id, fts_enabled):
    retained = db.execute("""SELECT s.*,coalesce(t.first_collected,s.first_seen) AS born FROM article_sources s
        LEFT JOIN inbox_source_ages t USING(source_id,canonical_url) WHERE s.article_id=?
        ORDER BY born DESC,s.source_id,s.canonical_url LIMIT 1""", (article_id,)).fetchone()
    searchable = _table(db, "article_search") and _table(db, "article_facets") and _table(db, "news_schema")
    if retained is None or not searchable:
        for table in ("article_facets", "article_search"):
            if _table(db, table):
                db.execute(f"DELETE FROM {table} WHERE article_id=?", (article_id,))
        if fts_enabled:
            db.execute("DELETE FROM article_fts WHERE article_id=?", (article_id,))
    if retained is None:
        db.execute("DELETE FROM articles WHERE id=?", (article_id,))
        return True
    metadata = json.loads(retained["metadata_json"])
    published = news_store._publication_time(metadata.get("published_at"))
    db.execute("""UPDATE articles SET canonical_url=?,metadata_json=?,fingerprint=?,content_hash=?,published_sort=?,
        first_seen=(SELECT min(coalesce(t.first_collected,s.first_seen)) FROM article_sources s
           LEFT JOIN inbox_source_ages t USING(source_id,canonical_url) WHERE s.article_id=?),
        last_seen=(SELECT max(last_seen) FROM article_sources WHERE article_id=?),updated_at=?,
        status='pending',analysis_json=NULL,analyzed_at=NULL,error=NULL WHERE id=?""",
        (retained["canonical_url"], retained["metadata_json"], news_store._fingerprint(metadata),
         retained["content_hash"], published.isoformat() if published else None, article_id, article_id,
         retained["born"], article_id))
    if searchable:
        news_store.NewsStore.index_on_connection(db, article_id, fts_enabled)
    elif _table(db, "news_schema"):
        db.execute("DELETE FROM news_schema WHERE component IN ('search','search_fts')")
    return False


def _notification_key(source):
    if source["source_id"] == "investat":
        return ("investat", source["canonical_url"].removeprefix("investat:"))
    return ("feed:" + source["source_id"], source["article_id"])


def _same_notification(row, sources):
    payload = json.loads(row["payload_json"])
    for source in sources:
        metadata = json.loads(source["metadata_json"])
        if all(str(payload.get(left) or "").strip() == str(metadata.get(right) or "").strip()
               for left, right in (("title", "title"), ("text", "content"), ("summary", "summary"))):
            return True
    return False


def prune_inbox(db, *, cutoff_utc, now_utc, limit):
    """Use first-local-collection times and keep all surviving source attributions consistent."""
    from .daily_news_retention import mark_expired_inbox_snapshot
    counts = dict(inbox_sources=0, inbox_articles=0, inbox_outbox=0, more_pending=False)
    if not _table(db, "article_sources"):
        return counts
    db.execute("""CREATE TABLE IF NOT EXISTS inbox_source_ages(source_id TEXT NOT NULL,canonical_url TEXT NOT NULL,
        content_hash TEXT NOT NULL,first_collected TEXT NOT NULL,PRIMARY KEY(source_id,canonical_url))""")
    db.execute("CREATE TABLE IF NOT EXISTS inbox_expired_sources(source_key TEXT PRIMARY KEY,fields_json TEXT NOT NULL)")
    has_versions = _table(db, vibe_news_versions.TABLE)
    outbox, fts = _table(db, "notification_outbox"), _table(db, "article_fts")
    now = datetime.fromisoformat(now_utc).timestamp()
    cutoff = datetime.fromisoformat(cutoff_utc)
    candidates = db.execute("""SELECT s.*,t.first_collected AS born FROM article_sources s LEFT JOIN inbox_source_ages t
        ON t.source_id=s.source_id AND t.canonical_url=s.canonical_url AND t.content_hash=s.content_hash
        WHERE winter_retention_before(coalesce(t.first_collected,s.first_seen),?) LIMIT ?""", (cutoff_utc, limit + 1)).fetchall()
    affected = set()
    counts["more_pending"] = len(candidates) > limit
    for source in candidates[:limit]:
        pair = (source["source_id"], source["canonical_url"])
        born = source["born"]
        if born is None:
            born = _legacy_birth(db, source, has_versions)
            if datetime.fromisoformat(born) >= cutoff:
                db.execute("INSERT OR REPLACE INTO inbox_source_ages VALUES(?,?,?,?)", (*pair, source["content_hash"], born))
                continue
        notification = _notification_key(source)
        if outbox:
            sending = db.execute("""SELECT min(lease_until) FROM notification_outbox WHERE source=? AND source_key=?
                AND state='sending' AND lease_until>?""", (*notification, now)).fetchone()[0]
            if sending:
                until = datetime.fromtimestamp(sending,timezone.utc).isoformat()
                counts["deferred_until"] = min(until, counts.get("deferred_until", until))
                counts["more_pending"] = True
                continue
        metadata = json.loads(source["metadata_json"])
        mark_expired_inbox_snapshot(db, source, born)
        db.execute("INSERT OR REPLACE INTO inbox_expired_sources VALUES(?,?)",
                   (news_store._hash(list(pair)), news_store._json(news_store._expired_fingerprint(metadata))))
        db.execute("DELETE FROM inbox_source_ages WHERE source_id=? AND canonical_url=?", pair)
        db.execute("DELETE FROM article_sources WHERE source_id=? AND canonical_url=?", pair)
        counts["inbox_sources"] += 1
        affected.add(source["article_id"])
        if outbox:
            others = list(db.execute("SELECT metadata_json FROM article_sources WHERE article_id=? AND source_id=?",
                                     (source["article_id"], source["source_id"])))
            for notice in db.execute("SELECT id,payload_json FROM notification_outbox WHERE source=? AND source_key=?", notification):
                if not _same_notification(notice, others):
                    db.execute("DELETE FROM notification_outbox WHERE id=?", (notice["id"],))
                    counts["inbox_outbox"] += 1
    for article_id in affected:
        counts["inbox_articles"] += int(_replace_article(db, article_id, fts))
    if outbox:
        # updated_at on an outbox row changes only when a different payload is enqueued.
        # A superseded rendering can remain after a revision even if the new payload is fresh.
        old = db.execute("""SELECT id,updated_at,state,lease_until FROM notification_outbox
            WHERE (source GLOB 'feed:*' OR source='investat') AND
            (updated_at<? OR (created_at<? AND prepared_json IS NOT NULL AND prepared_hash IS NOT payload_hash))
            ORDER BY id LIMIT ?""", (cutoff.timestamp(), cutoff.timestamp(), limit+1)).fetchall()
        counts["more_pending"] |= len(old)>limit
        for row in old[:limit]:
            if row["state"] == "sending" and (row["lease_until"] or 0)>now:
                until = datetime.fromtimestamp(row["lease_until"],timezone.utc).isoformat()
                counts["deferred_until"] = min(until, counts.get("deferred_until", until))
                counts["more_pending"] = True
            elif row["updated_at"] < cutoff.timestamp():
                db.execute("DELETE FROM notification_outbox WHERE id=?", (row["id"],))
                counts["inbox_outbox"] += 1
            else:
                db.execute("UPDATE notification_outbox SET prepared_hash=NULL,prepared_json=NULL WHERE id=?", (row["id"],))
    return counts
