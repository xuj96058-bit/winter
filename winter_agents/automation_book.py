"""Event-backed long-only paper accounts for daily signals and approved news.

Amounts are USD, shares are integers. This module has no brokerage transport.
All position changes and the corresponding journal rows commit together.
"""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3

from runtime import storage_root

NEWS = "news:forward"
SCHEMA = """
CREATE TABLE IF NOT EXISTS books(account TEXT PRIMARY KEY, body TEXT NOT NULL, digest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS journal(seq INTEGER PRIMARY KEY, account TEXT, event TEXT, kind TEXT,
    stamp TEXT, body TEXT, previous TEXT, digest TEXT, UNIQUE(account,event));
CREATE TABLE IF NOT EXISTS heartbeat(name TEXT PRIMARY KEY, updated_at TEXT, state TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS local_jobs(name TEXT PRIMARY KEY, body TEXT);
"""


def path():
    return storage_root() / "data" / "commander" / "automation.sqlite3"


def now():
    return datetime.now(timezone.utc)


def iso(t):
    if t.utcoffset() is None:
        raise ValueError("timezone_required")
    return t.astimezone(timezone.utc).isoformat(timespec="microseconds")


def stamp(s):
    dt = datetime.fromisoformat(s)
    if dt.utcoffset() is None:
        raise ValueError("timezone_required")
    return dt


def encode(row):
    return json.dumps(row, sort_keys=True, allow_nan=False, ensure_ascii=False, separators=(",", ":"))


def digest(raw):
    return sha256(raw.encode()).hexdigest()


@contextmanager
def connection(*, write=False, registry=None):
    target = path()
    if write:
        target.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(target.absolute().as_uri()+("?mode=rwc" if write else "?mode=ro"),
                                 uri=True, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        if write:
            db.executescript(SCHEMA)
            if registry is not None:
                db.execute("ATTACH DATABASE ? AS registry", (Path(registry).absolute().as_uri()+"?mode=rw",))
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def read(db, account):
    row = db.execute("SELECT body,digest FROM books WHERE account=?", (account,)).fetchone()
    if not row:
        return None
    if digest(row["body"]) != row["digest"]:
        raise ValueError("paper_book_checksum")
    book = json.loads(row["body"])
    if book["account"] != account:
        raise ValueError("paper_account_mismatch")
    last = db.execute("SELECT digest FROM journal WHERE account=? ORDER BY seq DESC LIMIT 1", (account,)).fetchone()
    if not last or last[0] != book["head"]:
        raise ValueError("paper_journal_head")
    return book


def seen(db, book, event):
    return bool(db.execute("SELECT 1 FROM journal WHERE account=? AND event=?",
                           (book["account"],event)).fetchone())


def log(db, book, event, kind, when, **info):
    data = [book["account"], event, kind, iso(when), encode(info), book["head"]]
    head = digest(encode(data))
    db.execute("INSERT INTO journal(account,event,kind,stamp,body,previous,digest) VALUES(?,?,?,?,?,?,?)",
               [*data, head])
    book["head"] = head


def mark(book):
    if set(book["marks"]) != set(book["positions"]):
        raise ValueError("pricing_incomplete")
    value = sum(n * book["marks"][s] for s,n in book["positions"].items())
    book["nav"] = round(book["cash"] + value, 8)
    book["peak"] = max(book["peak"], book["nav"])
    book["drawdown_pct"] = round(100 * (1-book["nav"]/book["peak"]), 6)
    if book["drawdown_pct"] >= book["max_drawdown_pct"]:
        book["halt"] = "drawdown_limit"


def save(db, book):
    mark(book)
    if book["cash"] < 0 or any(type(q) is not int or q <= 0 for q in book["positions"].values()):
        raise ValueError("invalid_paper_balance")
    raw = encode(book)
    db.execute("INSERT OR REPLACE INTO books VALUES(?,?,?)", (book["account"],raw,digest(raw)))


def create(db, account, version, capital, when, cap=40., drawdown=20.):
    if (not math.isfinite(capital) or not 100 <= capital <= 1e8 or
            not 0 < cap <= 100 or not 0 < drawdown <= 100 or read(db, account)):
        raise ValueError("invalid_paper_account")
    book = dict(account=account, version=version, capital=capital, cash=capital, nav=capital, peak=capital,
                positions={}, marks={}, stops={}, last_bar={}, actions={}, pending={}, head="",
                max_position_pct=cap, max_drawdown_pct=drawdown, halt="", enabled=True, since=iso(when),
                last_review=None, last_signal=None, created=iso(when), fees=0.)
    log(db, book, "open", "opened", when, capital=capital, version=version)
    save(db, book)
    return book


def configure_news(enabled, *, confirmed=False, capital=20000., cap=20., drawdown=15.):
    if type(enabled) is not bool or (enabled and confirmed is not True):
        raise ValueError("confirm_news_paper_only")
    from .news_signal_replay import MANAGED_VERSION
    at = now()
    with connection(write=True) as db:
        book = read(db, NEWS)
        if not book:
            if not enabled:
                return
            create(db, NEWS, MANAGED_VERSION, capital, at, cap, drawdown)
            return
        if book["enabled"] == enabled:
            return
        if enabled and (book["halt"] or book["version"] != MANAGED_VERSION):
            raise ValueError("news_account_requires_review")
        book.update(enabled=enabled, since=iso(at))
        if not enabled:
            for key in list(book["pending"]):
                finish(db, book, key, "revoked", at)
        log(db, book, "switch:"+iso(at), "enabled" if enabled else "revoked", at)
        save(db, book)


def finish(db, book, key, status, at):
    order = book["pending"].pop(key)
    log(db, book, "end:"+key, status, at, symbol=order["symbol"], order=key)


def fill(db, book, key, ticker, delta, price, fee_bps, at, *, reason, bar):
    """Cash and holdings never go negative. Every simulated fill has a unique source."""
    if (type(delta) is not int or not delta or not math.isfinite(price) or price <= 0
            or not 0 <= fee_bps <= 100):
        raise ValueError("invalid_paper_fill")
    quantity = book["positions"].get(ticker,0) + delta
    fee = round(abs(delta * price) * fee_bps/10000,8)
    cash = round(book["cash"] - delta*price - fee,8)
    if cash < 0 or quantity < 0:
        raise ValueError("paper_limit_violation")
    log(db, book, "fill:"+key, "fill", at, symbol=ticker, quantity=delta, price=price, fee=fee,
        cash_after=cash, reason=reason, bar=bar, order=key)
    book.update(cash=cash, fees=round(book["fees"]+fee,8))
    if quantity:
        book["positions"][ticker] = quantity
        book["marks"][ticker] = price
    else:
        for name in ("positions","marks","stops","last_bar","actions"):
            book[name].pop(ticker, None)


def reconcile(db, book):
    """Independent full replay binds the book head to cash, fees and quantities."""
    head, cash, fees, held, fills = "", 0., 0., {}, 0
    for row in db.execute("SELECT account,event,kind,stamp,body,previous,digest FROM journal WHERE account=? ORDER BY seq",
                          (book["account"],)):
        if row["previous"] != head or digest(encode(list(row)[:-1])) != row["digest"]:
            raise ValueError("paper_journal_changed")
        head = row["digest"]
        item = json.loads(row["body"])
        if row["kind"] == "opened":
            cash = item["capital"]
        if row["kind"] == "dividend":
            cash = round(cash + item["amount"],8)
        if row["kind"] == "fill":
            symbol, qty = item["symbol"], item["quantity"]
            cash = round(cash - qty*item["price"] - item["fee"],8)
            fees = round(fees+item["fee"],8)
            held[symbol] = held.get(symbol,0) + qty
            if not held[symbol]:
                del held[symbol]
            if held.get(symbol,0) < 0 or cash < 0 or cash != item["cash_after"]:
                raise ValueError("paper_fill_difference")
            fills += 1
    if (cash,held,fees,head) != (book["cash"],book["positions"],book["fees"],book["head"]):
        raise ValueError("paper_account_difference")
    return dict(cash=cash, positions=held, fees=fees, fills=fills, nav=book["nav"])


def snapshot(limit=75):
    if not path().exists():
        return dict(books=[], workers=[], events=[], jobs={})
    with connection() as db:
        books = [read(db,r[0]) for r in db.execute("SELECT account FROM books ORDER BY account")]
        workers = [dict(r) for r in db.execute("SELECT * FROM heartbeat ORDER BY name")]
        jobs = {r[0]:json.loads(r[1]) for r in db.execute("SELECT * FROM local_jobs")}
        events = [dict(r) for r in db.execute("SELECT stamp,account,kind,body FROM journal ORDER BY seq DESC LIMIT ?",(limit,))]
        return dict(books=books,workers=workers,events=events,jobs=jobs)


def current_news():
    from .news_signal_replay import MANAGED_VERSION
    if path().is_file():
        with connection() as db:
            b = read(db, NEWS)
            if b and b["enabled"] and not b["halt"]:
                if b["version"] != MANAGED_VERSION:
                    raise ValueError("news_account_requires_review")
                return b
