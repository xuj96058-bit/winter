"""Owner-entered long-only allocation snapshots and their on-request aggregate."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sqlite3

from .daily_news_retrieval import _DB, _codes
from .equity import _cutoff


_SCALE = 10_000  # Integer units of 0.0001 percentage point.
_TABLE = "daily_news_allocations"


def _now():
    return datetime.now(timezone.utc)


def _exists(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _view(db, cutoff):
    view = dict(status="missing_weights", weights={}, cash_percent=None, saved_at=None, revision=0)
    if not _exists(db, _TABLE):
        return view
    row = db.execute(f"SELECT id,saved_at,list_id,weights FROM {_TABLE} WHERE saved_at<=? "
                     "ORDER BY id DESC LIMIT 1", (cutoff,)).fetchone()
    if row is None:
        return view
    rev, stamp, list_id, encoded = row
    view.update(revision=rev, saved_at=stamp)
    if encoded is None:
        return view
    units = json.loads(encoded)
    # A holdings change invalidates these weights even if the old tickers were later restored.
    # A watchlist-only edit leaves the recorded allocation valid.
    if not _exists(db, "daily_news_personal_lists"):
        return dict(view, status="holdings_changed")
    lists = db.execute("SELECT holdings FROM daily_news_personal_lists WHERE id>=? AND saved_at<=? ORDER BY id",
                       (list_id, cutoff))
    first = next(lists, None)
    if first is None or set(json.loads(first[0])) != set(units) or any(
            set(json.loads(item[0])) != set(units) for item in lists):
        return dict(view, status="holdings_changed")
    return dict(view, status="available", weights={symbol: value / _SCALE for symbol, value in units.items()},
                cash_percent=(100 * _SCALE - sum(units.values())) / _SCALE)


def _at(db_path, cutoff):
    path = Path(db_path or _DB)
    if not path.is_file():
        return dict(status="missing_weights", weights={}, cash_percent=None, saved_at=None, revision=0)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        return _view(db, cutoff)


def settings_weights(*, db_path=None):
    return _at(db_path, _now().isoformat())


def _validated(weights):
    if not isinstance(weights, dict) or not weights or len(weights) > 500:
        raise ValueError("請為每項持倉填寫佔整個組合的百分比。 / Enter weights for all holdings.")
    result = {}
    for raw, value in weights.items():
        if not isinstance(raw, str) or len(codes := _codes([raw])) != 1:
            raise ValueError("持倉代號無效。 / Invalid holdings ticker.")
        symbol = codes.pop()
        if symbol in result:
            raise ValueError("持倉代號重複。 / Duplicate holdings ticker.")
        try:
            number = Decimal(str(value))
        except (ValueError, InvalidOperation):
            raise ValueError("權重必須為有效數字。 / Enter a valid weight.") from None
        if not number.is_finite() or not 0 < number <= 100:
            raise ValueError("權重必須大於零並小於或等於 100%。 / Each weight must be in (0, 100].")
        if number != number.quantize(Decimal("0.0001")):
            raise ValueError("百分比最多四位小數。 / Use at most four decimal places.")
        result[symbol] = int(number * _SCALE)
    if sum(result.values()) > 100 * _SCALE:
        raise ValueError("總權重超過 100%。 / Total weight exceeds 100%.")
    return result


def save_weights(weights, *, db_path=None, expected_revision=None):
    """Replace the entire allocation, or pass None to stop using these weights."""
    units = None if weights is None else _validated(weights)
    path = Path(db_path or _DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(f"""CREATE TABLE IF NOT EXISTS {_TABLE} (
            id INTEGER PRIMARY KEY, saved_at TEXT NOT NULL, list_id INTEGER, weights TEXT)""")
        stamp = _now().isoformat()
        current = _view(db, stamp)
        if expected_revision is not None and current["revision"] != expected_revision:
            raise ValueError("權重已更新，請重新載入。 / Reload the changed allocation.")
        roster = None
        if units is not None:
            if _exists(db, "daily_news_personal_lists"):
                roster = db.execute("SELECT id,holdings FROM daily_news_personal_lists ORDER BY id DESC LIMIT 1").fetchone()
            if roster is None or set(json.loads(roster[1])) != set(units):
                raise ValueError("權重須與已儲存的持倉名單完全相符。 / Weights must match all saved holdings.")
        if units is None and current["status"] == "missing_weights":
            return current
        db.execute(f"INSERT INTO {_TABLE}(saved_at,list_id,weights) VALUES (?,?,?)",
                   (stamp, roster[0] if roster else None, json.dumps(units, sort_keys=True) if units else None))
        return _view(db, stamp)


def aggregate_exposure(affected_symbols, *, as_of, db_path=None):
    """The only allocation projection intended for the research model."""
    if not affected_symbols:
        return {"status": "no_matching_events"}
    cutoff = min(_cutoff(as_of), _now()).astimezone(timezone.utc).isoformat()
    view = _at(db_path, cutoff)
    if view["status"] != "available":
        return {"status": view["status"]}
    symbols = _codes(affected_symbols)
    if not symbols:
        return {"status": "no_matching_events"}
    weight = sum(Decimal(str(view["weights"][symbol])) for symbol in symbols & view["weights"].keys())
    return dict(status="available", affected_weight_pct=float(weight), weights_as_of=view["saved_at"])
