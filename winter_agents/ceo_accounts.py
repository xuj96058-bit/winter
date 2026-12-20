"""Read-only trader portfolio and separately valued strategy experiments.

USD figures only. P&L is measured from the opening capital of each current
account. Portfolio history uses only common, independently recorded NY closes.
"""
from contextlib import closing
from datetime import datetime, timedelta
import json
import math
import sqlite3
import zlib

from . import automation_book as book, macro_review, vibe_paper_desk as desk, vibe_paper_quotes as cal

_MIN = timedelta(minutes=1)
_ERRORS = (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, IndexError,
           sqlite3.Error, OSError, zlib.error)


def _require(ok):
    if not ok:
        raise ValueError("invalid_ledger")


def _value(x):
    _require(type(x) in (float, int) and math.isfinite(x))
    return float(x)


def _same(x, y):
    _require(math.isclose(_value(x), _value(y), abs_tol=1e-6, rel_tol=1e-10))


def _close(day):
    return cal.opens(day).replace(hour=13 if day in cal.EARLY else 16, minute=0)


def _stale(mark, now):
    local = now.astimezone(cal.NY)
    day = local.date().isoformat()
    if cal.session(local.date()) and local >= cal.opens(day) + _MIN:
        end = _close(day)
        if local < end + 3 * _MIN:
            return mark < max(cal.opens(day) + _MIN, local - 3 * _MIN)
        return mark < end
    return mark < _close(cal.latest(now))


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def _row(key, name, kind, state, opening):
    return dict(id=key, name=name, kind=kind, state=state, currency="USD", opened_at=opening,
                pnl_period="since_inception", capital=None, nav=None, pnl=None, cash=None, exposure=None,
                as_of=None, positions={}, issues=[], _days={})


def _value_account(row, account, now, *, as_of=None, bars=None):
    """Use the oldest held mark, never a newer heartbeat or an unrelated symbol."""
    opened = book.stamp(row["opened_at"])
    _require(opened <= now)
    capital = _value(account.get("initial_cash", account.get("capital")))
    _require(capital > 0)
    cash = _value(account["cash"])
    positions = account.get("positions", account.get("holdings"))
    _require(isinstance(positions, dict))
    for key, qty in positions.items():
        _require(isinstance(key, str) and _value(qty) != 0 and (row["kind"] == "ndxbots" or qty > 0))
    row.update(capital=capital, cash=cash, positions=dict(positions))
    if positions and bars is not None:
        if any(not bars.get(s) for s in positions):
            row["issues"].append("missing_price")
            return
        stamps = [book.stamp(bars[s]) + _MIN for s in positions]
        _require(max(stamps) <= now)
        as_of = min(stamps)
    if positions and as_of is None:
        row["issues"].append("missing_price")
        return
    stamp = as_of or opened
    _require(opened <= stamp <= now)
    row["as_of"] = stamp.isoformat()
    nav = _value(account["nav"])
    if row["kind"] == "vibe_factor":
        # The native long-only ledger records the aggregate close but no per-symbol marks.
        due = _value(account["dividend_receivable"])
        _require(due >= 0)
        exposure = nav - cash - due
        if positions:
            _require(exposure > 0)
        else:
            _same(exposure, 0.)
            exposure = 0.
    else:
        marks = account["marks"]
        if any(s not in marks or _value(marks[s]) <= 0 for s in positions):
            row["issues"].append("missing_price")
            return
        values = [qty * marks[s] for s, qty in positions.items()]
        exposure = math.fsum(abs(v) for v in values)
        _same(nav, cash + math.fsum(values))
    if positions and _stale(stamp, now):
        row["issues"].append("stale_price")
        return
    row.update(exposure=_value(exposure), nav=nav, pnl=_value(nav-capital))


def _check_ndx(record):
    """Rebuild signed inventory and cash with corporate actions before that day's fills."""
    account = record["account"]
    cash, held = account["initial_cash"], {}
    events = [(book.stamp(f["filled_at"]).astimezone(cal.NY).date().isoformat(), 1, i, f)
              for i, f in enumerate(record["journal"])]
    events += [(e["date"], 0, i, e) for i, e in enumerate(account["distributions"])]
    for _, fill, _, event in sorted(events):
        symbol = event["code"]
        qty = held.get(symbol, 0)
        if fill:
            _require(event["side"] in ("BUY", "SELL") and event["quantity"] > 0)
            delta = event["quantity"] * (1 if event["side"] == "BUY" else -1)
            qty += delta
            cash -= delta * event["price"] + event["fee"]
            _same(cash, event["cash_after"])
        else:
            _same(qty * event["split_ratio"], event["shares"])
            qty = event["shares"]
            _same(qty * event["dividend"], event["amount"])
            cash += event["amount"]
        if qty:
            held[symbol] = qty
        else:
            held.pop(symbol, None)
    _require(held == account["positions"])
    _same(cash, account["cash"])


def _history(db, row, record, now):
    key, kind = row["id"], row["kind"]
    opening = book.stamp(row["opened_at"])
    points = {}
    if kind == "macro" and _table(db, "macro_daily"):
        for day, outcome, closed, body, digest in db.execute(
                "SELECT session,outcome,closed_at,body,digest FROM macro_daily WHERE account_id=?", (key,)):
            data = desk._unpack((body, digest))
            _require((data["account_id"], data["session"], data["outcome"], data["closed_at"])
                     == (key, day, outcome, closed))
            if data["reconciled"] is True and not data["stale_marks"] and not data["issues"]:
                _require(_close(day) <= book.stamp(closed) <= now)
                points[day] = _value(data["nav"])
    elif kind == "vibe_factor":
        for item in record["journal"]:
            _require(item["mode"] == "forward_paper" and item["strategy_id"] == record["account"]["strategy_id"])
            _require(item["date"] not in points)
            points[item["date"]] = _value(item["nav"])
    elif kind in ("news", "strategy"):
        for event, stamp, body in db.execute(
                "SELECT event,stamp,body FROM journal WHERE account=? AND kind='reconciled'", (key,)):
            data = json.loads(body)
            day = data["session"]
            _require(event == "day:" + day and not data["stale"] and _close(day) <= book.stamp(stamp) <= now)
            points[day] = _value(data["nav"])
    _require(all(opening <= _close(day) <= now for day in points))
    return points


def _desk_accounts(db):
    rows = []
    names = desk._agent_names(db)
    claims, removed = desk._realtime_claims(db), desk._removed_agents(db)
    reserved = set()
    for key, body, digest in db.execute("SELECT id,body,digest FROM desks ORDER BY rowid DESC"):
        record = desk._unpack((body, digest))
        if record.get("mode") is None and record.get("account") is None:
            # Configured strategies reserve an executor before any cash is issued.
            reserved.add(key)
        if (record.get("mode") != "forward_paper" or record.get("demo") or record.get("deleted_at")
                or key.startswith("DEMO-")):
            continue
        _require(record["id"] == key)
        desk._bind_agent(record)
        rows.append(record)
    selected = desk._realtime_choices(rows, claims, removed)
    _require(all(key in reserved or (agent in selected and selected[agent]["id"] == key)
                 for agent, key in claims.items()))
    for agent, record in selected.items():
        key = record["id"]
        kind = record.get("strategy_kind", "vibe_factor")
        account = record["account"]
        opened = account.get("opened_at") or record["authorized_at"]
        row = _row(key, names.get(agent) or desk._default_agent_name(record), kind, record["state"], opened)
        yield row, account, record


def _book_accounts(db):
    for key, in db.execute("SELECT account FROM books ORDER BY account"):
        if key != book.NEWS and not key.startswith("strategy:"):
            continue
        kind = "news" if key == book.NEWS else "strategy"
        try:
            account = book.read(db, key)
            state = "halted" if account["halt"] else "active" if account["enabled"] else "disabled"
            row = _row(key, key, kind, state, account["created"])
            row["enabled"] = account["enabled"]
            _require(isinstance(account["pending"], dict))
            row["pending_count"] = len(account["pending"])
        except _ERRORS:
            # Preserve the other experiments even if a single book fails verification.
            row = _row(key, key, kind, None, None)
            account = None
        yield row, account, None


def _desk_values(db, row, account, record, now):
    kind = row["kind"]
    if record.get("entry_paused"):
        row["issues"].append("entry_paused")
    if record.get("safety_lock") or record.get("supervision_block_reason"):
        row["issues"].append("risk_halt")
    if record.get("risk_supervision") is False:
        row["issues"].append("supervision_off")
    last = None
    if _table(db, "forward_monitor_status"):
        status = db.execute("SELECT last_success_at,error IS NOT NULL FROM forward_monitor_status WHERE account_id=?",
                            (row["id"],)).fetchone()
        if status:
            if status[1]:
                row["issues"].append("monitor_error")
            if status[0]:
                last = book.stamp(status[0])
    bars = None
    if kind == "vibe_factor":
        _require(account["mode"] == "forward_paper" and account["engine"] == desk.book.VERSION)
        _require(account["state_sha256"] == desk.book._hash({k:v for k,v in account.items() if k != "state_sha256"}))
        _require(account["cursor"] == len(record["journal"]))
        if account["cursor"]:
            item = record["journal"][-1]
            _require(account["last_day"] == item["date"] and account["holdings"] == item["holdings"])
            _same(item["nav"],account["nav"])
            last = _close(account["last_day"])
    elif kind == "macro":
        _require(account["currency"] == "USD" and not macro_review.reconcile(record))
        bars = account["last_bars"]
        if not account["positions"] and record["journal"]:
            last = max([book.stamp(record["journal"][-1]["at"])] + ([last] if last else []))
    elif kind == "ndxbots":
        _require(account["currency"] == "USD")
        _check_ndx(record)
        last = book.stamp(account["marked_at"]) if account.get("marked_at") else None
        if not account["positions"] and record["journal"]:
            last = max(book.stamp(record["journal"][-1]["observed_at"]),last or book.stamp(row["opened_at"]))
    else:
        raise ValueError("unsupported_engine")
    _value_account(row, account, now, as_of=last, bars=bars)


def _book_values(db, row, account, now):
    book.reconcile(db, account)
    opening = db.execute("SELECT stamp,body FROM journal WHERE account=? AND event='open' AND kind='opened'",
                         (row["id"],)).fetchone()
    _require(opening and opening[0] == account["created"])
    receipt = json.loads(opening[1])
    _same(receipt["capital"],account["capital"])
    _require(receipt["version"] == account["version"])
    if account["halt"]:
        row["issues"].append("risk_halt")
    last = db.execute("SELECT stamp FROM journal WHERE account=? ORDER BY seq DESC LIMIT 1",(row["id"],)).fetchone()
    _value_account(row, account, now, as_of=book.stamp(last[0]), bars=account["last_bar"])
    if account.get("split_symbols") or account["halt"] == "split_review_required":
        row.update(nav=None, pnl=None, exposure=None)
        row["issues"].append("missing_price")


def _portfolio(path, read, now):
    """Only ledgers in this group can contribute to its totals, alerts and common closes."""
    rows, issues = [], set()
    try:
        if path.is_file():
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.4)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                for row, account, record in read(db):
                    if account is not None and account.get("currency","USD") != "USD":
                        issues.add("unsupported_currency")
                        continue
                    try:
                        _require(account is not None)
                        if record is None:
                            _book_values(db, row, account, now)
                        else:
                            _desk_values(db, row, account, record, now)
                    except _ERRORS:
                        row.update(nav=None, capital=None, pnl=None, exposure=None, cash=None, positions={})
                        row["issues"].append("ledger_invalid")
                    else:
                        # A retired, flat news ledger is history only. It remains
                        # available in the full ledger view without a dashboard card.
                        if (row["kind"] == "news" and row["enabled"] is False
                                and not row["positions"] and not row["pending_count"]):
                            continue
                        try:
                            row["_days"] = _history(db, row, record, now)
                        except _ERRORS:
                            row["issues"].append("history_invalid")
                    rows.append(row)
                    issues.update(row["issues"])
    except _ERRORS:
        issues.add("ledger_invalid")

    if not rows:
        issues.add("no_accounts")
    reliable = bool(rows) and "ledger_invalid" not in issues
    fields = ("nav","capital","pnl","exposure","cash")
    totals = {k: math.fsum(r[k] for r in rows) if reliable and all(r[k] is not None for r in rows) else None
              for k in fields}
    days = [r.pop("_days") for r in rows]
    common = set.intersection(*(set(d) for d in days)) if reliable else set()
    curve = [dict(day=day,nav=math.fsum(d[day] for d in days)) for day in sorted(common)]
    if len(curve) < 2:
        issues.add("no_curve")
    return dict(accounts=rows, currency="USD", pnl_period="since_inception", curve=curve,
                issues=sorted(issues), snapshot_at=now.isoformat(), **totals)


def snapshot(now):
    """Use only the execution roster for trader NAV. Never transfer or modify funds."""
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("timezone_required")
    traders = _portfolio(desk._db(), _desk_accounts, now)
    traders["experiments"] = _portfolio(book.path(), _book_accounts, now)
    return traders
