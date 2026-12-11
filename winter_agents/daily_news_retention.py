"""Remove expired, locally observed news in bounded transactions shared with the news inbox."""
from __future__ import annotations

from calendar import monthrange
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from . import vibe_news, vibe_news_versions as versions

HK = timezone(timedelta(hours=8))
UTC = timezone.utc
MACRO = "winter_auto_macro_observations"
_CHILDREN = ("daily_news_symbols","daily_news_facts","daily_news_item_retries","daily_news_corrections")
_COUNTS = ("public_versions","daily_versions","daily_symbols","daily_facts","daily_item_retries",
           "daily_corrections","macro_observations")


def _instant(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z","+00:00"))
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Retention requires a timezone-aware timestamp")
    return value.astimezone(UTC)


def cutoff_for(now=None):
    """Start of the first retained Hong Kong day, including end-of-month clipping."""
    now = datetime.now(UTC) if now is None else now
    local_day = now if isinstance(now,date) and not isinstance(now,datetime) else _instant(now).astimezone(HK).date()
    index = local_day.year * 12 + local_day.month - 1 - 4
    year, month0 = divmod(index,12)
    month = month0 + 1
    day = min(local_day.day,monthrange(year,month)[1])
    return datetime.combine(date(year,month,day),time.min,HK).astimezone(UTC)


def _before(stamp, limit):
    # SQLite julianday rounds the final microseconds before midnight into the next day.
    try:
        return _instant(stamp) < _instant(limit)
    except (TypeError,ValueError,OverflowError):
        return False


def _columns(db, table):
    return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def _check(db, table, required):
    columns = _columns(db,table)
    if columns and not set(required) <= columns:
        raise ValueError(f"Unrecognized news retention schema: {table}")
    return bool(columns)


def _tables(db):
    raw = _check(db,versions.TABLE,("source_id","url","observed_at","version_sha256"))
    derived = _check(db,"daily_news_versions",("version_id","raw_row","available_at"))
    macro = _check(db,MACRO,("series_id","period","value","first_seen"))
    return raw,derived,macro


def _active_sql(db, alias):
    cols = _columns(db,"daily_news_versions")
    if not {"lease","retry_at"} <= cols:
        if "lease" in cols:
            return f"{alias}.lease IS NOT NULL"
        return "0"
    # Unknown deadlines are retained; a timed, abandoned ordinary lease expires on its own.
    return f"({alias}.lease IS NOT NULL AND ({alias}.retry_at IS NULL OR winter_retention_before(:now,{alias}.retry_at)))"


def _marker_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS daily_news_expired_versions(source_key TEXT PRIMARY KEY,
               digest TEXT NOT NULL,observed_at TEXT NOT NULL)""")


def _mark_version(db, sid, url, digest, seen):
    db.execute("""INSERT INTO daily_news_expired_versions VALUES(?,?,?)
               ON CONFLICT(source_key) DO UPDATE SET digest=excluded.digest,observed_at=excluded.observed_at
               WHERE excluded.observed_at>daily_news_expired_versions.observed_at""",
               (vibe_news._digest([sid,url]),digest,_instant(seen).isoformat(timespec="microseconds")))


def mark_expired_inbox_snapshot(db, source, first_collected):
    """An unchanged legacy article may have been bridged at last_seen long after its first collection."""
    try:
        public = versions._project(json.loads(source["raw_metadata_json"]))
        if not public or public["url"]!=source["canonical_url"] or public["source_id"]!=source["source_id"]:
            return
        born = _instant(first_collected).isoformat(timespec="microseconds")
    except (KeyError,TypeError,ValueError):
        return
    sid,url,digest = public["source_id"],public["url"],vibe_news._digest(public)
    latest = None
    if _check(db,versions.TABLE,("source_id","url","observed_at","version_sha256")):
        latest = db.execute(f"""SELECT rowid,observed_at,version_sha256 FROM {versions.TABLE}
                             WHERE source_id=? AND url=? ORDER BY observed_at DESC LIMIT 1""",(sid,url)).fetchone()
    if latest is None:
        _marker_table(db)
        _mark_version(db,sid,url,digest,source["last_seen"])
    elif latest[2]==digest and _before(born,latest[1]):
        db.execute("""CREATE TABLE IF NOT EXISTS daily_news_version_birth(
                   raw_row INTEGER PRIMARY KEY,first_collected TEXT NOT NULL)""")
        db.execute("""INSERT INTO daily_news_version_birth VALUES(?,?) ON CONFLICT(raw_row) DO UPDATE
                   SET first_collected=min(first_collected,excluded.first_collected)""",(latest[0],born))


def _raw_birth(db):
    if _columns(db,"daily_news_version_birth"):
        return "coalesce((SELECT first_collected FROM daily_news_version_birth WHERE raw_row=r.rowid),r.observed_at)"
    return "r.observed_at"


def _eligible(db, raw, derived):
    raw_filter = f"winter_retention_before({_raw_birth(db)},:cutoff)"
    orphan_filter = "winter_retention_before(v.available_at,:cutoff)"
    if raw:
        orphan_filter += f" AND NOT EXISTS(SELECT 1 FROM {versions.TABLE} r WHERE r.rowid=v.raw_row)"
    if not derived:
        return raw_filter, orphan_filter, ""
    active = _active_sql(db,"v")
    if raw:
        raw_filter += (" AND NOT EXISTS(SELECT 1 FROM daily_news_versions v WHERE v.raw_row=r.rowid AND "
                       + active + ")")
    return raw_filter, orphan_filter + " AND NOT " + active, active


def _has(db, table, alias, condition, args):
    return bool(db.execute(f"SELECT 1 FROM {table} {alias} WHERE {condition} LIMIT 1",args).fetchone())


def _expired_ids(db, table, alias, condition, args, field):
    return [row[0] for row in db.execute(f"SELECT {alias}.{field} FROM {table} {alias} WHERE {condition} "
                                         f"ORDER BY {alias}.rowid LIMIT :limit",args)]


def _drop_derived(db, ids, counts):
    if not ids:
        return
    bound = (json.dumps(ids),)
    for table in _CHILDREN:
        if _check(db,table,("version_id",)):
            cur = db.execute(f"DELETE FROM {table} WHERE version_id IN (SELECT value FROM json_each(?))",bound)
            counts[table.replace("daily_news_","daily_")] += cur.rowcount
    cur = db.execute("DELETE FROM daily_news_versions WHERE version_id IN (SELECT value FROM json_each(?))",bound)
    counts["daily_versions"] += cur.rowcount


def _prune_versions(db, args):
    raw, derived, macro = _tables(db)
    counts = dict.fromkeys(_COUNTS,0)
    raw_filter, orphan_filter, active = _eligible(db,raw,derived)
    more = False
    if raw:
        ids = _expired_ids(db,versions.TABLE,"r",raw_filter,args,"rowid")
        if ids:
            bound = (json.dumps(ids),)
            # Only the current tail needs an opaque marker. Older revisions of a retained URL cannot
            # be silently re-seeded while its newer version remains in the publisher ledger.
            for sid,url,digest,seen in db.execute(f"""SELECT source_id,url,version_sha256,observed_at FROM {versions.TABLE} r
                    WHERE rowid IN(SELECT value FROM json_each(?)) AND NOT EXISTS(
                      SELECT 1 FROM {versions.TABLE} newer WHERE newer.source_id=r.source_id
                      AND newer.url=r.url AND newer.observed_at>r.observed_at)""",bound):
                _mark_version(db,sid,url,digest,seen)
            if derived:
                children = [row[0] for row in db.execute("""SELECT version_id FROM daily_news_versions
                               WHERE raw_row IN (SELECT value FROM json_each(?))""",bound)]
                _drop_derived(db,children,counts)
            counts["public_versions"] += db.execute(f"DELETE FROM {versions.TABLE} WHERE rowid IN "
                                                     "(SELECT value FROM json_each(?))",bound).rowcount
            if _columns(db,"daily_news_version_birth"):
                db.execute("DELETE FROM daily_news_version_birth WHERE raw_row IN (SELECT value FROM json_each(?))",bound)
            if _check(db,"daily_news_progress",("id","cursor")):
                # SQLite may reuse the largest implicit rowid as soon as a tail page is deleted.
                db.execute(f"""UPDATE daily_news_progress SET cursor=MIN(cursor,
                              COALESCE((SELECT MAX(rowid) FROM {versions.TABLE}),0)) WHERE id=1""")
        more = _has(db,versions.TABLE,"r",raw_filter,args)
    if derived:
        orphan_ids = _expired_ids(db,"daily_news_versions","v",orphan_filter,args,"version_id")
        _drop_derived(db,orphan_ids,counts)
        more |= _has(db,"daily_news_versions","v",orphan_filter,args)
    if macro:
        condition = "winter_retention_before(m.first_seen,:cutoff)"
        ids = _expired_ids(db,MACRO,"m",condition,args,"rowid")
        for sid,period,value in db.execute(f"SELECT series_id,period,value FROM {MACRO} WHERE rowid IN "
                                            "(SELECT value FROM json_each(?))",(json.dumps(ids),)):
            db.execute("INSERT OR IGNORE INTO daily_news_expired_macro VALUES(?)",
                       (vibe_news._digest([sid,period,value]),))
        counts["macro_observations"] = db.execute(f"DELETE FROM {MACRO} WHERE rowid IN "
                                                 "(SELECT value FROM json_each(?))",(json.dumps(ids),)).rowcount
        more |= _has(db,MACRO,"m",condition,args)
    blocked, retry = False, None
    if derived and active != "0":
        age = "winter_retention_before(v.available_at,:cutoff)"
        if raw:
            age = f"""CASE WHEN r.observed_at IS NULL THEN {age}
                       ELSE winter_retention_before({_raw_birth(db)},:cutoff) END"""
        join = f" LEFT JOIN {versions.TABLE} r ON r.rowid=v.raw_row" if raw else ""
        earliest = "MIN(v.retry_at)" if "retry_at" in _columns(db,"daily_news_versions") else "NULL"
        n,retry = db.execute(f"SELECT COUNT(*),{earliest} FROM daily_news_versions v{join} WHERE {active} AND {age}",
                             args).fetchone()
        blocked = bool(n)
    return counts,more,blocked,retry


def _receipt(db, date_key, delta, complete):
    result = dict(delta)
    old = db.execute("SELECT cutoff_date,counts_json FROM daily_news_retention_state WHERE singleton=1").fetchone()
    if old and old[0]==date_key:
        for key,value in json.loads(old[1]).items():
            result[key] = result.get(key,0) + value
    db.execute("""INSERT INTO daily_news_retention_state VALUES(1,?,?,?) ON CONFLICT(singleton) DO UPDATE SET
               cutoff_date=excluded.cutoff_date,counts_json=excluded.counts_json,completed=excluded.completed""",
               (date_key,json.dumps(result),int(complete)))
    return result


def prune_batch(db_path, *, now=None, scheduled_for=None, limit=128):
    """Commit at most limit source rows per store plus their dependent records in one transaction."""
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Retention batch size must be between 1 and 1000")
    now = datetime.now(UTC) if now is None else _instant(now)
    cutoff = cutoff_for(scheduled_for or now)
    day = cutoff.astimezone(HK).date().isoformat()
    args = {"now":now.isoformat(timespec="microseconds"),"cutoff":cutoff.isoformat(timespec="microseconds"),
            "limit":limit}
    base = dict(cutoff_date=day,cutoff_utc=args["cutoff"])
    path = Path(db_path)
    if not path.is_file():
        empty = dict.fromkeys(_COUNTS,0)
        return dict(base,counts=empty,last_batch=empty.copy(),more_pending=False,deferred_until=None)
    from .daily_news_inbox_retention import prune_inbox
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=rw",uri=True,timeout=12)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.create_function("winter_retention_before",2,_before,deterministic=True)
        db.execute("BEGIN IMMEDIATE")
        _marker_table(db)
        db.execute("CREATE TABLE IF NOT EXISTS daily_news_expired_macro(identity_hash TEXT PRIMARY KEY)")
        db.execute("""CREATE TABLE IF NOT EXISTS daily_news_retention_state(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                   cutoff_date TEXT NOT NULL,counts_json TEXT NOT NULL,completed INTEGER NOT NULL)""")
        inbox = dict(prune_inbox(db,cutoff_utc=args["cutoff"],now_utc=args["now"],limit=limit))
        inbox_pending = inbox.pop("more_pending")
        inbox_retry = inbox.pop("deferred_until",None)
        delta,more,blocked,retry = _prune_versions(db,args)
        delta.update(inbox)
        pending = bool(more or blocked or inbox_pending)
        deadlines = [v for v in (inbox_retry,retry) if v]
        deferred = min(deadlines) if deadlines and not more and (not inbox_pending or inbox_retry) else None
        counts = _receipt(db,day,delta,not pending)
        return dict(base,counts=counts,last_batch=delta,more_pending=pending,deferred_until=deferred)


def preview_versions(db_path, *, now=None, scheduled_for=None):
    """Count expired raw versions, jobs and BLS snapshots without creating or modifying tables."""
    now = datetime.now(UTC) if now is None else _instant(now)
    cutoff = cutoff_for(scheduled_for or now)
    totals = dict(public_versions=0,daily_versions=0,macro_observations=0)
    path = Path(db_path)
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            db.create_function("winter_retention_before",2,_before,deterministic=True)
            args={"now":now.isoformat(timespec="microseconds"),"cutoff":cutoff.isoformat(timespec="microseconds")}
            raw,derived,macro = _tables(db)
            eligible,orphan,_ = _eligible(db,raw,derived)
            if raw:
                totals["public_versions"] = db.execute(f"SELECT COUNT(*) FROM {versions.TABLE} r WHERE {eligible}",args).fetchone()[0]
            if derived:
                sql = "SELECT COUNT(*) FROM daily_news_versions v WHERE ("+orphan+")"
                if raw:
                    sql += f" OR v.raw_row IN(SELECT r.rowid FROM {versions.TABLE} r WHERE {eligible})"
                totals["daily_versions"] = db.execute(sql,args).fetchone()[0]
            if macro:
                totals["macro_observations"] = db.execute(f"SELECT COUNT(*) FROM {MACRO} WHERE "
                        "winter_retention_before(first_seen,:cutoff)",args).fetchone()[0]
    return dict(cutoff_date=cutoff.astimezone(HK).date().isoformat(), counts=totals)

