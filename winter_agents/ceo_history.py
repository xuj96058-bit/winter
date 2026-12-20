"""Optional dashboard observations, separate from exchange close ledgers.

Only one verified observation per portfolio and Hong Kong date is retained.
Reading old closing reports never manufactures dashboard samples.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import math
import sqlite3

from runtime import storage_root
from . import ceo_accounts

_HK = timezone(timedelta(hours=8))
_ALLOWED = {"no_curve", "entry_paused", "risk_halt", "supervision_off"}
_SCHEMA = """CREATE TABLE IF NOT EXISTS observations(
    portfolio TEXT NOT NULL, day TEXT NOT NULL, observed_at TEXT NOT NULL,
    nav REAL NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(portfolio, day))"""


def _path():
    return storage_root() / "data" / "dashboard" / "ceo_history.sqlite3"


def _checksum(parts):
    data = json.dumps(parts, separators=(",",":"), ensure_ascii=False, allow_nan=False)
    return sha256(data.encode("utf-8")).hexdigest()


def _utc(stamp):
    t = datetime.fromisoformat(stamp) if isinstance(stamp,str) else stamp
    if not isinstance(t,datetime) or t.utcoffset() is None:
        raise ValueError("timezone_required")
    return t.astimezone(timezone.utc)


def _day(stamp):
    return stamp.astimezone(_HK).date().isoformat()


def _verified(snapshot, now):
    """Bind the observation to an exact, fully valued membership and snapshot time."""
    if (snapshot["currency"] != "USD" or not snapshot["accounts"]
            or not set(snapshot["issues"]) <= _ALLOWED):
        raise ValueError("portfolio_unverified")
    at = _utc(snapshot["snapshot_at"])
    if not timedelta() <= now-at <= timedelta(minutes=1) or _day(now) != _day(at):
        raise ValueError("snapshot_expired")
    membership = {}
    fields = ("capital","nav","cash","pnl","exposure")
    for row in snapshot["accounts"]:
        key = row["id"]
        if (row["kind"] not in ("ndxbots", "macro", "vibe_factor")
                or not isinstance(key,str) or not key or key in membership or row["currency"] != "USD"
                or not set(row["issues"]) <= _ALLOWED):
            raise ValueError("account_unverified")
        opened, priced = _utc(row["opened_at"]), _utc(row["as_of"])
        if not opened <= priced <= at or (row["positions"] and ceo_accounts._stale(priced,at)):
            raise ValueError("valuation_unverified")
        for field in fields:
            ceo_accounts._value(row[field])
        ceo_accounts._same(row["pnl"],row["nav"]-row["capital"])
        if row["capital"] <= 0 or row["exposure"] < 0 or bool(row["positions"]) != bool(row["exposure"]):
            raise ValueError("balance_unverified")
        membership[key] = (opened.isoformat(),float(row["capital"]))
    for field in fields:
        ceo_accounts._same(snapshot[field],math.fsum(r[field] for r in snapshot["accounts"]))
    return _checksum(sorted(membership.items())), at, float(snapshot["nav"])


def _digest(scope, day, stamp, nav):
    return _checksum([scope, day, stamp, nav or 0.])


def observe(accounts_snapshot, now):
    """Call only from an open dashboard. Failure returns no points, never a partial series."""
    try:
        scope, at, nav = _verified(accounts_snapshot,_utc(now))
        day, stamp = _day(at), at.isoformat(timespec="microseconds")
        path = _path()
        path.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(path, timeout=.8)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(_SCHEMA)
            days = {}
            latest = None
            for d, ts, value, digest in db.execute(
                    "SELECT day,observed_at,nav,digest FROM observations WHERE portfolio=? ORDER BY day", (scope,)):
                old = _utc(ts)
                if _day(old) != d or _digest(scope,d,ts,value) != digest:
                    raise ValueError("observation_changed")
                latest = old
                if old <= at:
                    days[d] = value
            # Serialize competing tabs and refuse late writes, including earlier HK dates.
            if latest is None or at > latest:
                db.execute("""INSERT INTO observations VALUES(?,?,?,?,?)
                    ON CONFLICT(portfolio,day) DO UPDATE SET observed_at=excluded.observed_at,
                    nav=excluded.nav,digest=excluded.digest""",
                    (scope,day,stamp,nav,_digest(scope,day,stamp,nav)))
                days[day] = nav
            return [{"day":d,"nav":days[d]} for d in sorted(days)]
    except (ValueError, KeyError, AttributeError, TypeError, ArithmeticError, OSError, sqlite3.Error):
        return []
