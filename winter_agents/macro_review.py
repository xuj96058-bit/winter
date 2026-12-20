"""Audited NY session boundaries for one local macro paper account.

No HTTP, model, broker or generic job dispatch. A missing monitor interval remains
visible after recovery. Closing a day never replays expired bars or invents marks.
"""
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from math import isclose, isfinite
import sqlite3

from . import macro_paper as paper, vibe_paper_desk as desk, vibe_paper_quotes as cal, macro_coverage as coverage

_MINUTE = timedelta(minutes=1)
_GRACE = timedelta(minutes=15)


def _schema(db):
    # Never executescript inside the caller's transaction. Quote observations,
    # protective mode and simulated fills must commit together.
    db.execute("""CREATE TABLE IF NOT EXISTS macro_polls(
        account_id TEXT NOT NULL, session TEXT NOT NULL, first_at TEXT NOT NULL,
        last_at TEXT NOT NULL, checks INTEGER NOT NULL, PRIMARY KEY(account_id,session))""")
    db.execute("""CREATE TABLE IF NOT EXISTS macro_incidents(
        account_id TEXT NOT NULL, session TEXT NOT NULL, reason TEXT NOT NULL, symbol TEXT NOT NULL,
        first_at TEXT NOT NULL, last_at TEXT NOT NULL, occurrences INTEGER NOT NULL,
        PRIMARY KEY(account_id,session,reason,symbol))""")
    db.execute("""CREATE TABLE IF NOT EXISTS macro_daily(
        account_id TEXT NOT NULL, session TEXT NOT NULL, outcome TEXT NOT NULL,
        closed_at TEXT NOT NULL, body BLOB NOT NULL, digest TEXT NOT NULL,
        PRIMARY KEY(account_id,session))""")


def _incident(db, key, day, at, reason, symbol=""):
    stamp = at.astimezone(timezone.utc).isoformat()
    db.execute("""INSERT INTO macro_incidents VALUES(?,?,?,?,?,?,1)
                  ON CONFLICT(account_id,session,reason,symbol) DO UPDATE SET
                  occurrences=occurrences+1,last_at=excluded.last_at
                  WHERE excluded.last_at>last_at""", (key, day, reason, symbol, stamp, stamp))


def _regular_start(record, opening):
    return max(opening, paper._timestamp(record.get("resume_at") or record["authorized_at"]))


def observe(db, record, now, ticks, errors):
    """Log worker coverage separately from price continuity. Never fill across stale data."""
    current = now.astimezone(cal.NY)
    day = current.date().isoformat()
    if not cal.session(current.date()):
        return False
    opening, closing = cal.opens(day), paper._closing(day)
    if not opening <= current <= closing + paper.FRESHNESS:
        return False
    _schema(db)
    key = record["id"]
    stamp = now.astimezone(timezone.utc).isoformat()
    start = _regular_start(record, opening)
    old = db.execute("SELECT last_at FROM macro_polls WHERE account_id=? AND session=?", (key,day)).fetchone()
    if not old or now > paper._timestamp(old[0]):
        coverage.append(db, key, day, now, ticks, errors)
    last_poll = max(start, paper._timestamp(old[0])) if old else start
    if now - last_poll > paper.FRESHNESS + _MINUTE:
        _incident(db, key, day, now, "monitor_gap")
    db.execute("""INSERT INTO macro_polls VALUES(?,?,?,?,1)
                  ON CONFLICT(account_id,session) DO UPDATE SET checks=checks+1,last_at=excluded.last_at
                  WHERE excluded.last_at>last_at""", (key,day,stamp,stamp))
    for symbol in errors:
        _incident(db, key, day, now, "quote_error", symbol)

    # A discontinuity on an open position cannot be silently cleared by a fresh
    # later bar. Its protective exit can still execute on a current eligible bar.
    account = record["account"]
    held = set(account["positions"])
    changed = False
    if held.intersection(errors):
        # A different symbol may already have an executable entry in this batch.
        # Apply the hold BEFORE the fill loop, in the same ledger transaction.
        changed = paper._hold_entries(record, "quote_error")
    times = {}
    for at, symbol, _ in ticks:
        times.setdefault(symbol, []).append(at)
    for symbol in held:
        last = account["last_bars"].get(symbol)
        expected = max(opening, paper._timestamp(last) + _MINUTE) if last else opening
        missing = False
        for at in sorted(times.get(symbol, ())):
            if at > expected:
                missing = True
            expected = max(expected, at + _MINUTE)
        if missing or min(now, closing) - expected > paper.FRESHNESS + _MINUTE:
            _incident(db, key, day, now, "position_quote_gap", symbol)
            changed |= paper._hold_entries(record, "position_quote_gap")
    return changed


def failure(key, now):
    """Even an exception that rolls back the fill transaction leaves an incident."""
    with desk._conn(True) as db:
        record = desk._read(db, key)
        paper._native(record)
        if record.get("deleted_at") or record["state"] != "active":
            return
        _schema(db)
        _incident(db, key, now.astimezone(cal.NY).date().isoformat(), now, "monitor_error")
        if record["account"]["positions"] and paper._hold_entries(record, "monitor_error"):
            paper._write(db, record)


def _near(a, b):
    return all(type(x) in (float, int) and isfinite(x) for x in (a,b)) and isclose(a,b,rel_tol=1e-10,abs_tol=1e-6)


def _day(stamp):
    return paper._timestamp(stamp).astimezone(cal.NY).date().isoformat()


def reconcile(record):
    """Replay ledger identities and amounts independently, including splits and income."""
    paper._native(record)
    account = record["account"]
    cash, fees, realized = account["initial_cash"], 0., 0.
    positions, basis, issues = {}, {}, set()
    if not _near(cash, paper.INITIAL_CASH) or account["currency"] != "USD":
        issues.add("opening_balance")
    timeline = [(_day(f["bar_start"]), 1, i, f) for i, f in enumerate(record["journal"])]
    timeline.extend((d["day"], 0, i, d) for i, d in enumerate(account["distributions"]))
    plans = {p["id"]: p for p in record["macro_plans"]}
    if len(plans) != len(record["macro_plans"]):
        issues.add("duplicate_plan")
    for day, is_fill, _, row in sorted(timeline):
        symbol = row["symbol"]
        held = positions.get(symbol, 0)
        if not is_fill:
            ratio = row["split_ratio"]
            if (ratio <= 0 or not held or not _near(held * ratio, row["shares"])
                    or not _near(row["amount"], row["shares"] * row["dividend"])):
                issues.add("corporate_action")
                continue
            positions[symbol] = row["shares"]
            basis[symbol] /= ratio
            cash += row["amount"]
            continue
        qty, price = row["quantity"], row["price"]
        if (row["side"] not in ("buy", "sell") or type(qty) is not int or qty <= 0 or
                not isfinite(price) or price <= 0 or plans.get(row["plan_id"], {}).get("symbol") != symbol):
            issues.add("fill_identity")
            continue
        fee = price * qty * paper.FEE
        if not _near(row["fee"], fee):
            issues.add("fee")
        fees += fee
        if row["side"] == "buy":
            if held:
                issues.add("duplicate_entry")
            positions[symbol] = held + qty
            basis[symbol] = price * (1 + paper.FEE)
            cash -= qty * price + fee
        else:
            if qty > held:
                issues.add("oversold")
                continue
            pnl = qty * (price - basis[symbol]) - fee
            if not _near(pnl, row["realized_pnl"]):
                issues.add("fill_pnl")
            realized += pnl
            cash += qty * price - fee
            if held == qty:
                del positions[symbol], basis[symbol]
            else:
                positions[symbol] = held - qty
        if not _near(cash, row["cash_after"]) or cash < -1e-6:
            issues.add("fill_cash")
    if positions != account["positions"]:
        issues.add("positions")
    open_plans = [p for p in record["macro_plans"] if p["status"] == "open"]
    if Counter(p["symbol"] for p in open_plans) != Counter(positions.keys()):
        issues.add("unprotected_position")
    for p in open_plans:
        if not _near(p["cost_basis"], basis.get(p["symbol"])) or not 0 < p["stop_loss"] < p["take_profit"]:
            issues.add("protection_terms")
    if any(not _near(account[k], amount) for k, amount in (
            ("cash", cash), ("total_fees", fees), ("realized_pnl", realized))):
        issues.add("cash_fees_or_pnl")
    if any(s not in account["marks"] or account["marks"][s] <= 0 for s in positions):
        issues.add("missing_mark")
    elif not _near(cash + sum(n * account["marks"][s] for s,n in positions.items()), account["nav"]):
        issues.add("nav")
    return sorted(issues)


def _research(key, day, until):
    """Aggregate reason codes only. No narrative or secrets enter the monitoring feed."""
    path = desk._db().with_name("macro_research.sqlite3")
    if not path.is_file():
        return {}
    begin = datetime.fromisoformat(day).replace(tzinfo=cal.NY).astimezone(timezone.utc).isoformat()
    end = until.astimezone(timezone.utc).isoformat()
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='macro_decisions'").fetchone():
            return {}
        return dict(db.execute("""SELECT reason,count(*) FROM macro_decisions WHERE account_id=?
                                  AND at>=? AND at<=? GROUP BY reason""",(key,begin,end)))

def begin(db, key, now):
    """Existing installations begin coverage on upgrade, without inventing earlier outages."""
    _schema(db)
    db.execute("""CREATE TABLE IF NOT EXISTS macro_tracking(
        account_id TEXT PRIMARY KEY, started_at TEXT NOT NULL)""")
    db.execute("INSERT OR IGNORE INTO macro_tracking VALUES(?,?)",
               (key, now.astimezone(timezone.utc).isoformat()))


def _incidents(db, key, day):
    return [dict(reason=r, symbol=s, first_at=f, last_at=l, occurrences=n)
            for r,s,f,l,n in db.execute("""SELECT reason,symbol,first_at,last_at,occurrences
                FROM macro_incidents WHERE account_id=? AND session=? ORDER BY last_at DESC""", (key,day))]


def _close(db, record, day, now, live_snapshot):
    key, account = record["id"], record["account"]
    end = paper._closing(day)
    row = db.execute("SELECT first_at,last_at,checks FROM macro_polls WHERE account_id=? AND session=?",
                     (key,day)).fetchone()
    if not row:
        _incident(db, key, day, now, "session_missed")
    elif end - paper._timestamp(row[1]) > paper.FRESHNESS:
        _incident(db, key, day, now, "close_poll_missing")
    # A later day's position must never be presented as an earlier day's NAV.
    usable = bool(row and live_snapshot)
    issues = reconcile(record) if usable else []
    stale = []
    if usable:
        for symbol in account["positions"]:
            last = account["last_bars"].get(symbol)
            if not last or paper._timestamp(last) + _MINUTE != end:
                stale.append(symbol)
                _incident(db, key, day, now, "close_mark_missing", symbol)
    if issues:
        _incident(db, key, day, now, "reconciliation_failed")
    if issues or (account["positions"] and (not usable or stale)):
        reason = "reconciliation_failed" if issues else "unverified_position_close"
        if paper._hold_entries(record, reason):
            paper._write(db, record)
    try:
        decisions = _research(key, day, end)
    except (OSError, sqlite3.Error):
        # An unavailable research store cannot disable protective exit processing.
        _incident(db, key, day, now, "research_ledger_unavailable")
        decisions = {}
    incident_rows = _incidents(db,key,day)
    fills = [f for f in record["journal"] if _day(f["bar_start"]) == day]
    plans = [p for p in record["macro_plans"] if _day(p["created_at"]) == day and
             paper._timestamp(p["created_at"]) <= end]
    hold = sum(decisions.get(s, 0) for s in ("research_hold", "strategy_hold"))
    blocked = [r for r in decisions if r not in {
        "no_current_evidence", "no_current_qwen_evidence", "no_new_evidence_versions", "next_news_review", "cloud_request",
        "research_hold", "strategy_hold", "paper_plan_registered"}]
    if not row:
        outcome = "missed"
    elif issues:
        outcome = "failed"
    elif incident_rows or not usable:
        outcome = "degraded"
    elif fills:
        outcome = "traded"
    elif plans:
        outcome = "watched"
    elif hold:
        outcome = "held"
    elif blocked or not decisions or set(decisions) == {"cloud_request"}:
        outcome = "blocked"
    else:
        outcome = "no_signal"
    report = dict(account_id=key, session=day, outcome=outcome, closed_at=now.isoformat(),
                  first_poll=row[0] if row else None, last_poll=row[1] if row else None,
                  polls=row[2] if row else 0, decisions=decisions, blocked_reasons=sorted(blocked),
                  incidents=incident_rows, issues=issues, stale_marks=sorted(stale),
                  reconciled=(not issues) if usable else None, fill_count=len(fills),
                  entry_count=sum(f["side"]=="buy" for f in fills),
                  exit_count=sum(f["side"]=="sell" for f in fills),
                  fees=sum(f["fee"] for f in fills), realized_pnl=sum(f["realized_pnl"] or 0.0 for f in fills),
                  exits=dict(Counter(f["reason"] for f in fills if f["side"]=="sell")),
                  plan_ids=[p["id"] for p in plans],
                  nav=account["nav"] if usable and not (issues or stale) else None,
                  cash=account["cash"] if usable and not issues else None,
                  positions=account["positions"].copy() if usable and not issues else None)
    report["monitor"] = coverage.measure(db,key,day)
    db.execute("INSERT INTO macro_daily VALUES(?,?,?,?,?,?)",
               (key,day,outcome,report["closed_at"],*desk._pack(report)))


def close_due(db, record, now):
    """Run before the next fill, in the same transaction. One immutable row per exchange date."""
    key = record["id"]
    begin(db, key, now)
    started = db.execute("SELECT started_at FROM macro_tracking WHERE account_id=?",(key,)).fetchone()[0]
    tracking = paper._timestamp(started).astimezone(cal.NY)
    previous = db.execute("SELECT MAX(session) FROM macro_daily WHERE account_id=?", (key,)).fetchone()[0]
    day = date.fromisoformat(previous)+timedelta(days=1) if previous else tracking.date()
    today = now.astimezone(cal.NY).date()
    while day <= today:
        if cal.session(day):
            session = day.isoformat()
            end = paper._closing(session)
            if end + _GRACE > now:
                break
            if tracking < end:
                # Through the following opening the prior book is still available.
                live_snapshot = day == today or now <= cal.opens(cal.following(session)) + _MINUTE
                _close(db, record, session, now, live_snapshot)
        day += timedelta(days=1)


def snapshot(key, limit=30):
    """A read-only view. Opening the UI never bootstraps or advances an account."""
    if type(limit) is not int or not 1 <= limit <= 365:
        raise ValueError("Invalid review window")
    path = desk._db()
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        db.row_factory = sqlite3.Row
        record = desk._read(db,key)
        paper._native(record)
        now = paper._timestamp(desk._now())
        day = _day(now)
        initialized = db.execute("SELECT 1 FROM sqlite_master WHERE name='macro_daily'").fetchone()
        reports, incidents, last_tick, total = [], [], None, 0
        if initialized:
            for row in db.execute("""SELECT body,digest,session,outcome,closed_at FROM macro_daily
                                     WHERE account_id=? ORDER BY session DESC LIMIT ?""", (key,limit)):
                item = desk._unpack(row)
                if (item["account_id"], item["session"], item["outcome"], item["closed_at"]) != (key,*tuple(row)[2:]):
                    raise ValueError("Macro review identity mismatch")
                reports.append(item)
            last_tick = db.execute("SELECT MAX(last_at) FROM macro_polls WHERE account_id=?", (key,)).fetchone()[0]
            incidents = [dict(r) for r in db.execute("""SELECT session,reason,symbol,first_at,last_at,occurrences
                         FROM macro_incidents WHERE account_id=? ORDER BY last_at DESC LIMIT ?""", (key,limit))]
            total = db.execute("SELECT COUNT(*) FROM macro_incidents WHERE account_id=?", (key,)).fetchone()[0]
        monitors = coverage.history(db,key,limit)
    return dict(entry_paused=bool(record.get("entry_paused")), pause_reason=record.get("entry_pause_reason"), coverage=monitors,
                last_tick=last_tick, latest=reports[0] if reports else None, reports=reports,
                incident_count=total, incidents=incidents, research_today=_research(key,day,now))
