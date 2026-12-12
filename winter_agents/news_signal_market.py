"""Daily, read-only public US equity bars and XNYS schedules for Winter proposal research."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess

from runtime import storage_root
from . import custom_pool_data as pool
from .sector_history_archive import SYMBOLS as SECTOR_SYMBOLS
from .equity_etfs import THEMATIC_PARENTS

SYMBOLS = ("AAPL", "COST", "NVDA")
DB_PATH = storage_root() / "data" / "commander" / "news_signal_market.sqlite3"
NY = pool.NY
LAG = timedelta(minutes=15)
FROZEN_END = date.fromisoformat(pool.END)
PROVIDER = "Yahoo Finance"
CALENDAR_REFERENCE = "https://www.nyse.com/trade/hours-calendars"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS market_snapshots (
 id TEXT PRIMARY KEY, observed_at TEXT NOT NULL, first_session TEXT NOT NULL,
 last_session TEXT NOT NULL, calendar_through TEXT NOT NULL, manifest TEXT NOT NULL,
 UNIQUE(last_session, calendar_through)
);
CREATE TABLE IF NOT EXISTS market_responses (
 snapshot_id TEXT NOT NULL REFERENCES market_snapshots(id), symbol TEXT NOT NULL, raw BLOB NOT NULL,
 PRIMARY KEY(snapshot_id,symbol)
);
"""
_CALENDAR_PROGRAM = """
import exchange_calendars as xc, json, sys
calendar = xc.get_calendar("XNYS", start=sys.argv[1], end=sys.argv[2])
schedule = {d.date().isoformat(): closed.isoformat() for d, closed in calendar.schedule['close'].items()}
opens = {d.date().isoformat(): opened.isoformat() for d, opened in calendar.schedule['open'].items()}
print(json.dumps([xc.__version__, schedule, opens]))
"""


def _json(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(raw):
    return sha256(raw).hexdigest()


def _stamp(value):
    value = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if value.utcoffset() is None:
        raise ValueError("market_timestamp_requires_timezone")
    return value.astimezone(timezone.utc)


@lru_cache(maxsize=4)
def _calendar(today):
    """Build a rolling exchange schedule using Winter's installed research runtime."""
    from .vibe_factors import PYTHON
    start = max(min(today,FROZEN_END) - timedelta(days=42), today - timedelta(days=125))
    end = today + timedelta(days=45)
    env = {k:v for k,v in os.environ.items() if k.upper() in {"TEMP","TMP","WINDIR","SYSTEMROOT"}}
    try:
        p = subprocess.run([str(PYTHON), "-I", "-B", "-c", _CALENDAR_PROGRAM,
                            start.isoformat(), end.isoformat()], check=True, timeout=45,
                           capture_output=True, encoding="utf-8", env=env,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        version, closes, opens = json.loads(p.stdout)
        if len(closes) < 30 or closes.keys() != opens.keys() or not isinstance(version,str) or not version:
            raise ValueError("incomplete_calendar")
        for day, close in closes.items():
            local = _stamp(close).astimezone(NY)
            opening = _stamp(opens[day]).astimezone(NY)
            if (not start <= local.date() <= end or day != local.date().isoformat() or
                    opening.date() != local.date() or opening >= local or
                    local.weekday() > 4 or local.strftime("%H:%M:%S") not in {"13:00:00","16:00:00"}):
                raise ValueError("unrecognized_exchange_session")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        raise ValueError("XNYS_calendar_unavailable") from exc
    return dict(name="XNYS", version=version, start=start.isoformat(), through=end.isoformat(),
                closes=closes, opens=opens, reference=CALENDAR_REFERENCE)


def eligible_sessions(calendar, at):
    """Only finalized regular/early closes, with a 15-minute provider publication allowance."""
    now = _stamp(at)
    day = now.astimezone(NY).date().isoformat()
    if not calendar["start"] <= day <= calendar["through"]:
        raise ValueError("outside_verified_calendar")
    return sorted(d for d, close in calendar["closes"].items() if _stamp(close) + LAG <= now)


def _bars(raw, symbol, days):
    chart, instrument = pool._chart(raw, symbol, "1d")
    if instrument["type"] != ("ETF" if is_equity_etf(symbol) else "EQUITY"):
        raise ValueError("unexpected_instrument_type")
    # The provider sometimes appends a quote after period2. Ignore those prices and
    # reject an archive adjusted for a split later than the requested final session.
    all_days = {datetime.fromtimestamp(t, NY).date().isoformat() for t in chart["timestamp"]}
    dividends, splits = pool._events(chart, all_days)
    if any(day > days[-1] for day in splits):
        raise ValueError("later_split_affects_requested_history")
    bars = {}
    for day, _, row in pool._rows(chart, days[0], days[-1]):
        if day in bars or row["volume"] <= 0:
            raise ValueError("invalid_daily_equity_bar")
        row.update(date=day, symbol=symbol, dividend=dividends.get(day, 0.0), split_on_session=day in splits)
        bars[day] = row
    if sorted(bars) != days:
        raise ValueError("missing_or_unexpected_market_session")
    # Yahoo's OHLC history is split-adjusted. Reconstruct each day's then-current
    # share unit. Risk declines to compute a cross-split ATR.
    multiplier = 1.0
    for day in reversed(days):
        if multiplier != 1.0:
            for field in ("open", "high", "low", "close", "dividend"):
                bars[day][field] *= multiplier
            bars[day]["volume"] /= multiplier
        if day in splits:
            numerator, denominator = splits[day]
            multiplier *= numerator / denominator
    return bars


def _read(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _manifest(row, symbols=SYMBOLS):
    raw = row["manifest"]
    if _digest(raw.encode()) != row["id"]:
        raise ValueError("market_manifest_hash_mismatch")
    result = json.loads(raw)
    keys = ("first_session","last_session","observed_at")
    if (any(result[k] != row[k] for k in keys) or result["calendar"]["through"] != row["calendar_through"]
            or set(result["quotes"]) != set(symbols)):
        raise ValueError("market_snapshot_identity_mismatch")
    return result


def _checked_manifest(db, row, symbols=SYMBOLS):
    manifest = _manifest(row, symbols)
    digests = {symbol: _digest(raw) for symbol, raw in db.execute(
        "SELECT symbol,raw FROM market_responses WHERE snapshot_id=?", (row["id"],))}
    if digests != manifest["quotes"]:
        raise ValueError("equity_quote_hash_mismatch")
    return manifest


def _status(manifest, at, snapshot_id, symbols):
    expected = None
    if manifest:
        try:
            expected = eligible_sessions(manifest["calendar"], at)[-1]
        except (ValueError, IndexError):
            pass
    if not expected:
        expected = eligible_sessions(_calendar(at.astimezone(NY).date()), at)[-1]
    return dict(status=("ready" if manifest["last_session"] == expected else "stale") if manifest else "missing",
                latest_session=manifest["last_session"] if manifest else None, expected_session=expected,
                calendar_through=manifest["calendar"]["through"] if manifest else None,
                calendar_version=manifest["calendar"]["version"] if manifest else None,
                captured_at=manifest.get("quotes_observed_at", manifest["observed_at"]) if manifest else None,
                calendar_updated_at=manifest["observed_at"] if manifest else None, provider=PROVIDER, calendar="XNYS",
                symbols=list(symbols), snapshot_id=snapshot_id)

def _pool_path(symbols):
    if symbols == SECTOR_SYMBOLS:
        return DB_PATH.with_stem(DB_PATH.stem + "_sector")
    if symbols == SYMBOLS:
        return DB_PATH
    if len(symbols) == 1 and symbol_pool(symbols[0]) == symbols:
        return DB_PATH.with_stem(DB_PATH.stem + "_" + symbols[0].lower())
    raise ValueError("unknown_market_pool")


def symbol_pool(symbol):
    if symbol in SYMBOLS:
        return SYMBOLS
    if symbol in SECTOR_SYMBOLS:
        return SECTOR_SYMBOLS
    from .investment_research import STOCK_SYMBOLS
    return (symbol,) if symbol in STOCK_SYMBOLS or symbol in THEMATIC_PARENTS else ()


def is_equity_etf(symbol):
    return symbol in SECTOR_SYMBOLS or symbol in THEMATIC_PARENTS or symbol == "QQQ"

def market_status(*, path=None, now=None, symbols=SYMBOLS):
    """Report latest all-symbol snapshot; never downloads prices or writes a database."""
    at = _stamp(now or datetime.now(timezone.utc))
    target = Path(path or _pool_path(symbols))
    try:
        if target.is_file():
            with closing(_read(target)) as db:
                row = db.execute("SELECT * FROM market_snapshots ORDER BY observed_at DESC LIMIT 1").fetchone()
                if row:
                    return _status(_checked_manifest(db, row, symbols), at, row["id"], symbols)
        return _status(None, at, None, symbols)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, IndexError) as exc:
        return dict(status="invalid", latest_session=None, expected_session=None, captured_at=None,
                    calendar_through=None, calendar_version=None, calendar="XNYS", provider=PROVIDER,
                    symbols=list(symbols), snapshot_id=None, reason=str(exc)[:160])


def refresh_market(*, path=None, now=None, symbols=SYMBOLS):
    """Commit a complete stock or sector snapshot. Each pool retains its own independent history."""
    if not symbols or symbol_pool(symbols[0]) != symbols:
        raise ValueError("unknown_market_pool")
    target = Path(path or _pool_path(symbols))
    start = _stamp(now or datetime.now(timezone.utc))
    calendar = _calendar(start.astimezone(NY).date())
    days = eligible_sessions(calendar, start)
    if len(days) < 15:
        raise ValueError("insufficient_completed_XNYS_sessions")
    current = market_status(path=target, now=start, symbols=symbols)
    if current["status"] == "ready" and current["calendar_through"] == calendar["through"]:
        return current

    quotes = {}
    quote_capture = None
    if current["status"] == "ready" and current["latest_session"] == days[-1]:
        # Weekends and holidays can extend the forward calendar without requesting
        # identical market closes again. Preserve their original observed time.
        with closing(_read(target)) as db:
            old = db.execute("SELECT * FROM market_snapshots WHERE id=?", (current["snapshot_id"],)).fetchone()
            if old and old["first_session"] <= days[0]:
                prior = _checked_manifest(db, old, symbols)
                quotes = dict(db.execute("SELECT symbol,raw FROM market_responses WHERE snapshot_id=?", (old["id"],)))
                quote_capture = prior.get("quotes_observed_at", prior["observed_at"])

    def fetch(symbol):
        raw = pool._download(symbol, "1d", dict(daily_start=days[0], end=days[-1]))
        _bars(raw, symbol, days)
        return raw
    if quotes:
        for symbol, raw in quotes.items():
            _bars(raw, symbol, days)
    else:
        with ThreadPoolExecutor(max_workers=min(4,len(symbols))) as workers:
            quotes = dict(zip(symbols, workers.map(fetch, symbols)))
    completed = _stamp(now or datetime.now(timezone.utc))
    when = completed.isoformat(timespec="microseconds")
    manifest = dict(version=1, observed_at=when, first_session=days[0], last_session=days[-1],
                    calendar=calendar, provider=PROVIDER, quotes={s: _digest(raw) for s, raw in quotes.items()})
    if quote_capture:
        manifest["quotes_observed_at"] = quote_capture
    packed = _json(manifest)
    key = _digest(packed.encode())
    target.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(target, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(_SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT * FROM market_snapshots WHERE last_session=? AND calendar_through=?",
                              (days[-1], calendar["through"])).fetchone()
        if existing:
            try:
                _checked_manifest(db, existing, symbols)
            except ValueError:
                # Restore a damaged local response only when its original hash can be reproduced.
                previous = _manifest(existing, symbols)
                for symbol, raw in quotes.items():
                    if _digest(raw) == previous["quotes"][symbol]:
                        db.execute("INSERT OR REPLACE INTO market_responses VALUES(?,?,?)", (existing["id"],symbol,raw))
                _checked_manifest(db, existing, symbols)
        else:
            db.execute("INSERT INTO market_snapshots VALUES(?,?,?,?,?,?)",
                       (key, when, days[0], days[-1], calendar["through"], packed))
            db.executemany("INSERT INTO market_responses VALUES(?,?,?)", ((key,s,raw) for s,raw in quotes.items()))
    result = market_status(path=target, now=completed, symbols=symbols)
    if result["status"] != "ready":
        raise ValueError(result.get("reason") or "market_session_advanced_retry")
    return result


class SessionPrices(dict):
    """Keep the calendar and its coverage bound to the exact quote snapshot used in risk."""
    def __init__(self, bars, calendar):
        super().__init__(bars)
        self.calendar = calendar


def weekly_entry_open(cutoff):
    """First scheduled regular opening after the frozen Friday news cutoff, holidays included."""
    cutoff = _stamp(cutoff)
    calendar = _calendar(cutoff.astimezone(NY).date())
    for day in sorted(calendar["closes"]):
        opening = (calendar.get("opens") or {}).get(day)
        when = _stamp(opening) if opening else datetime.combine(date.fromisoformat(day), time(9,30), NY).astimezone(timezone.utc)
        if when > cutoff:
            return when
    raise ValueError("no_verified_next_session")


def proposal_session(source, decision_at, expires_at, *, path=None):
    """Evaluate a proposal against its own price receipt's XNYS regular-session schedule."""
    if not isinstance(source, dict) or source.get("archive") != "daily_equity_snapshot":
        return None
    try:
        decision, expiry = _stamp(decision_at), _stamp(expires_at)
        symbols = symbol_pool(source.get("symbol"))
        if not symbols:
            return None
        with closing(_read(path or _pool_path(symbols))) as db:
            row = db.execute("SELECT * FROM market_snapshots WHERE id=?", (source["manifest_sha256"],)).fetchone()
            if not row:
                return None
            manifest = _manifest(row, symbols)
        if source.get("symbol") not in symbols or manifest["quotes"][source["symbol"]] != source.get("sha256"):
            return None
        calendar = manifest["calendar"]
        local_day = decision.astimezone(NY).date().isoformat()
        if not calendar["start"] <= local_day <= calendar["through"]:
            return None
        in_session = False
        for day, close in sorted(calendar["closes"].items()):
            if day < local_day:
                continue
            # First-release calendars recorded the standard 09:30 ET XNYS open implicitly.
            opening = (_stamp(calendar["opens"][day]) if "opens" in calendar else
                       datetime.combine(date.fromisoformat(day), time(9,30), NY).astimezone(timezone.utc))
            if opening <= decision < _stamp(close):
                in_session = True
            if opening > decision:
                return dict(state="open" if in_session else "closed", next_open_at=opening.isoformat(),
                            in_regular_session=in_session,
                            valid_before_expiry=expiry > (decision if in_session else opening))
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        return None
    return None


def prices_as_of(symbol, as_of, *, require_observed=False, path=None):
    """Read one vintage. Historical reconstruction prefers a timely vintage, else the first suitable later capture."""
    symbols = symbol_pool(symbol)
    if not symbols:
        raise ValueError("unknown_market_symbol")
    target = Path(path or _pool_path(symbols))
    cutoff = _stamp(as_of)
    if symbol not in symbols or not target.is_file():
        raise ValueError("daily_equity_snapshot_missing")
    utc = cutoff.isoformat(timespec="microseconds")
    ny_day = cutoff.astimezone(NY).date().isoformat()
    with closing(_read(target)) as db:
        # Include the previous session for a weekend and the most recent closed session before opening.
        start_limit = (cutoff.astimezone(NY).date() - timedelta(days=8)).isoformat()
        rows = db.execute("""SELECT * FROM market_snapshots WHERE first_session<=? AND last_session>=?
            AND calendar_through>=? AND (observed_at<=? OR ?=0)
            ORDER BY CASE WHEN observed_at<=? THEN 0 ELSE 1 END,
                     CASE WHEN observed_at<=? THEN observed_at END DESC, observed_at ASC""",
            (ny_day,start_limit,ny_day,utc,int(require_observed),utc,utc))
        for row in rows:
            manifest = _manifest(row, symbols)
            days = sorted(d for d in manifest["calendar"]["closes"] if manifest["first_session"] <= d <= manifest["last_session"])
            eligible = eligible_sessions(manifest["calendar"], cutoff)
            if not eligible or eligible[-1] > days[-1]:
                continue
            payload = db.execute("SELECT raw FROM market_responses WHERE snapshot_id=? AND symbol=?",
                                 (row["id"], symbol)).fetchone()
            if not payload or _digest(payload[0]) != manifest["quotes"][symbol]:
                raise ValueError("equity_quote_hash_mismatch")
            bars = _bars(payload[0], symbol, days)
            bars = {day: bars[day] for day in eligible if day in bars}
            if not bars:
                continue
            source = dict(symbol=symbol, asset_class="etf" if is_equity_etf(symbol) else "stock", currency="USD", archive="daily_equity_snapshot",
                          provider=PROVIDER, url="https://finance.yahoo.com/quote/"+symbol+"/history/",
                          sha256=manifest["quotes"][symbol], manifest_sha256=row["id"],
                          captured_at=manifest.get("quotes_observed_at", row["observed_at"]),
                          start=min(bars), end=max(bars), calendar="XNYS", calendar_version=manifest["calendar"]["version"],
                          calendar_through=manifest["calendar"]["through"], historical_reconstruction=row["observed_at"] > utc,
                          release_rule="Regular or early XNYS close plus 15 minutes; captured-at checked for automatic decisions")
            return SessionPrices(bars, manifest["calendar"]), source
    raise ValueError("verified_close_not_observed_by_decision" if require_observed else "verified_close_missing")
