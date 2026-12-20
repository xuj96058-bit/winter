"""Minute-level evidence for the existing NY paper monitor. No order or quote APIs."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import math
import sqlite3

from . import vibe_paper_quotes as cal


def _at(stamp):
    value = datetime.fromisoformat(stamp) if isinstance(stamp, str) else stamp
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Missing time zone")
    return value.astimezone(timezone.utc)


def _span(day):
    start = cal.opens(day)
    stop = start.replace(hour=13 if day in cal.EARLY else 16, minute=0)
    return start, stop, int((stop-start).total_seconds() // 60)


def append(db, key, day, now, ticks, errors):
    """One row per actual NY minute. Retry and delayed timestamps cannot fill history."""
    from .macro_paper import FRESHNESS
    now = _at(now)
    start, stop, _ = _span(day)
    if not start <= now <= stop + FRESHNESS:
        return False
    db.execute("""CREATE TABLE IF NOT EXISTS macro_monitor_minutes(
        account_id TEXT NOT NULL, session TEXT NOT NULL, minute INTEGER NOT NULL,
        first_at TEXT NOT NULL, last_at TEXT NOT NULL, polls INTEGER NOT NULL,
        max_ticks INTEGER NOT NULL, error_seen INTEGER NOT NULL,
        PRIMARY KEY(account_id,session,minute))""")
    last = db.execute("""SELECT last_at FROM macro_monitor_minutes WHERE account_id=? AND session=?
                         ORDER BY minute DESC LIMIT 1""", (key,day)).fetchone()
    if last and now <= _at(last[0]):
        return False
    stamp = now.isoformat(timespec="microseconds")
    offset = int((now-start).total_seconds() // 60)
    db.execute("""INSERT INTO macro_monitor_minutes VALUES(?,?,?,?,?,1,?,?)
        ON CONFLICT(account_id,session,minute) DO UPDATE SET last_at=excluded.last_at,
        polls=polls+1,max_ticks=MAX(max_ticks,excluded.max_ticks),
        error_seen=MAX(error_seen,excluded.error_seen)""",
        (key,day,offset,stamp,stamp,len(ticks),int(bool(errors))))
    return True


def measure(db, key, day):
    """Checked frequency is distinct from quote availability or a profitable result."""
    from .macro_paper import FRESHNESS
    start, end, expected = _span(day)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='macro_monitor_minutes'").fetchone():
        return None
    rows = db.execute("""SELECT minute,first_at,last_at,polls,max_ticks,error_seen
                         FROM macro_monitor_minutes WHERE account_id=? AND session=? ORDER BY minute""",
                      (key,day)).fetchall()
    if not rows:
        return None
    observed, ticks, faults, count = set(), 0, 0, 0
    previous, longest, receipt = start, 0., False
    for minute, first, last, checks, n, error in rows:
        a, b = _at(first), _at(last)
        if (not previous <= a <= b <= end + FRESHNESS or checks < 1 or n < 0 or error not in (0,1)
                or any(int((x-start).total_seconds() // 60) != minute for x in (a,b))):
            raise ValueError("Invalid minute evidence")
        longest = max(longest,(a-previous).total_seconds())
        previous = b
        if minute < expected:
            observed.add(minute)
        else:
            receipt = True
        ticks += int(n > 0)
        faults += error
        count += checks
    gaps, opened = [], None
    def clock(i):
        return (start+timedelta(minutes=i)).strftime("%H:%M")
    for i in range(expected+1):
        if i not in observed and i < expected:
            if opened is None:
                opened = i
        elif opened is not None:
            gaps.append(dict(start=clock(opened), end=clock(i), minutes=i-opened))
            opened = None
    tail = max(0.,(end-previous).total_seconds())
    return dict(revision=1, expected=expected, observed=len(observed), missing=expected-len(observed),
                poll_count=count, receipt=receipt, tick_minutes=ticks, error_minutes=faults,
                gaps=gaps, longest_between_buckets_seconds=round(max(longest,tail),3),
                opening=_at(start).isoformat(), closing=_at(end).isoformat(),
                latest=rows[-1][2], earliest=rows[0][1],
                complete=(receipt and len(observed)==expected and faults==0))


def describe(row, detail=None):
    """Legacy counters give only a bound on missing time. Never fabricate minute history."""
    start, end, expected = _span(row["session"])
    first, last = row.get("first_poll"), row.get("last_poll")
    total = int(row.get("polls") or 0)
    tail = math.ceil(max(0., (end - _at(last)).total_seconds()) / 60) if last else expected
    opening = math.floor(max(0., (_at(first)-start).total_seconds()) / 60) if first else expected
    signed = row.get("monitor")
    proof = signed if detail is None else detail
    verified = bool(signed and proof and signed==proof and proof.get("revision")==1 and
                    proof["expected"]==expected and proof["poll_count"]==total and
                    first and last and _at(first)==_at(proof["earliest"]) and _at(last)==_at(proof["latest"]))
    complete = bool(verified and proof["complete"] and proof["observed"]==expected and
                    proof["receipt"] and not proof["missing"] and not proof["gaps"] and not proof["error_minutes"])
    eligible = bool(complete and row.get("reconciled") is True and not row.get("incidents") and
                    not row.get("stale_marks") and not row.get("issues") and
                    row.get("outcome") in {"no_signal","held","watched","traded"} and
                    type(row.get("nav")) in (float,int) and math.isfinite(row["nav"]) and row["nav"]>0)
    return dict(session=row["session"], outcome=row["outcome"], first_ny=_at(first).astimezone(cal.NY).strftime("%H:%M:%S") if first else None,
                last_ny=_at(last).astimezone(cal.NY).strftime("%H:%M:%S") if last else None,
                checks=total, late_start_min=min(opening,expected), tail_min_ceil=min(tail,expected),
                expected=expected, minutes=proof["observed"] if verified else None,
                missing=proof["missing"] if verified else None, exact=verified,
                close_receipt=proof["receipt"] if verified else None, complete=complete,
                forward_eligible=eligible, reasons=sorted({i["reason"] for i in row.get("incidents",[])}))


def history(db, key, limit=180):
    from . import vibe_paper_desk as desk
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Review window out of range")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='macro_daily'").fetchone():
        return []
    result = []
    for day, status, stamp, body, digest in db.execute("""SELECT session,outcome,closed_at,body,digest
            FROM macro_daily WHERE account_id=? ORDER BY session DESC LIMIT ?""", (key,limit)):
        row = desk._unpack((body,digest))
        if (row["account_id"], row["session"], row["outcome"], row["closed_at"]) != (key,day,status,stamp):
            raise ValueError("Macro coverage identity mismatch")
        fresh = measure(db,key,day) if row.get("monitor") else None
        if fresh != row.get("monitor"):
            raise ValueError("Changed minute evidence")
        result.append(describe(row,fresh))
    return result


def audit(limit=180):
    """Read-only compact view. No names, private plan IDs, quotes, or credentials."""
    from . import vibe_paper_desk as desk
    path = desk._db()
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='macro_daily'").fetchone():
            return []
        keys = [k[0] for k in db.execute("SELECT DISTINCT account_id FROM macro_daily ORDER BY account_id")]
        return [dict(account_order=i,days=history(db,key,limit)) for i,key in enumerate(keys,1)]


def warnings(db, key, now, tables, record):
    """Warn during a relevant session, including a distinct missing close receipt."""
    from .macro_paper import FRESHNESS
    day = _at(now).astimezone(cal.NY).date()
    if not cal.session(day):
        return []
    stamp = day.isoformat()
    opening, close, _ = _span(stamp)
    since = record.get("resume_at") or record.get("authorized_at")
    start = max(opening,_at(since)) if since else opening
    if start >= close or now < start:
        return []
    last = db.execute("SELECT last_at FROM macro_polls WHERE account_id=? AND session=?",
                      (key,stamp)).fetchone() if "macro_polls" in tables else None
    if now <= close + FRESHNESS:
        if last and _at(last[0]) > now + timedelta(seconds=60):
            return [("macro_clock", "監察時鐘超前，請核對系統時間。")]
        if now-max(start,_at(last[0]) if last else start) > FRESHNESS+timedelta(minutes=1):
            return [("macro_poll_stalled", "美股交易時段超過四分鐘未見宏觀監察，請查核電源、網絡與工作者。")]
        return []
    alerts = []
    if not last or _at(last[0]) < close:
        alerts.append(("macro_receipt_missing", "收市後仍未見宏觀收市確認，本日不可用作前瞻比較。"))
    if now >= close + timedelta(minutes=20) and ("macro_daily" not in tables or not db.execute(
            "SELECT 1 FROM macro_daily WHERE account_id=? AND session=?", (key,stamp)).fetchone()):
        alerts.append(("macro_seal_missing", "宏觀帳戶超過收市二十分鐘仍未封存日結。"))
    return alerts
