"""Local append-only evidence. No network, provider secrets or trading actions.

published_at is the provider timestamp. The ledger supplies received_at itself.
Both are required for strict as-of queries, even for a backfilled SEC amendment.
security_id denotes a stable issue (not a company or a reusable ticker).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit


_BASE = {"kind", "source", "published_at", "url", "vintage", "security_id"}
_FIELDS = {
    "price": "symbol session open high low close volume currency basis",
    "announcement": "event_id title text level full_sha256",
    "action": ("event_id action effective_at symbol cash currency ratio successor_id index"),
    "financial": "period_start period_end metric unit value accession",
    "estimate": "period_end metric unit value horizon",
    "expectation": "target event_id session window_start due_at",
}
_ACTIONS = {"list", "rename", "halt", "resume", "split", "dividend", "delist",
            "merger", "index_add", "index_remove"}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS evidence(
 seq INTEGER PRIMARY KEY, digest TEXT NOT NULL UNIQUE, received TEXT NOT NULL,
 kind TEXT NOT NULL, subject TEXT NOT NULL, published TEXT NOT NULL,
 payload TEXT NOT NULL, seal TEXT NOT NULL, expectation TEXT UNIQUE);
CREATE INDEX IF NOT EXISTS evidence_time ON evidence(received, published);
CREATE INDEX IF NOT EXISTS evidence_subject ON evidence(subject, kind);
CREATE TRIGGER IF NOT EXISTS evidence_no_update BEFORE UPDATE ON evidence
 BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS evidence_no_delete BEFORE DELETE ON evidence
 BEGIN SELECT RAISE(ABORT, 'append only'); END;
"""


def _now():
    return datetime.now(UTC)


def _stamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("timestamp with timezone required")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("expected YYYY-MM-DD")
    return value


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w.:%+][\w.:%+/@-]{0,199}", value):
        raise ValueError("invalid identifier")
    return value


def _text(value, limit=500):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise ValueError("invalid text")
    return value


def _num(value):
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ValueError("expected a finite number")
    return float(value)


def _action(row):
    action = row["action"]
    if action not in _ACTIONS:
        raise ValueError("unknown corporate action")
    row["effective_at"] = _stamp(row["effective_at"])
    _id(row["event_id"])
    permitted = {"list": {"symbol"}, "rename": {"symbol"}, "split": {"ratio"},
                 "dividend": {"cash", "currency"}, "index_add": {"index"}, "index_remove": {"index"},
                 "merger": {"cash", "currency", "ratio", "successor_id"},
                 "delist": {"cash", "currency", "ratio", "successor_id"}}
    if row.keys() - _BASE - {"event_id", "action", "effective_at"} - permitted.get(action, set()):
        raise ValueError("fields inconsistent with action")
    if action.startswith("index_"):
        _id(row["index"])
    if action in ("list", "rename"):
        _id(row["symbol"])
    if action in ("dividend", "delist", "merger") and ("cash" in row or action == "dividend"):
        row["cash"] = _num(row["cash"])
        if row["cash"] < 0 or not re.fullmatch(r"[A-Z]{3}", row["currency"]):
            raise ValueError("invalid per-share cash")
    if action in ("merger", "delist") and "successor_id" in row:
        if _id(row["successor_id"]) == row["security_id"]:
            raise ValueError("successor cannot be self")
    if action == "split" or "successor_id" in row:
        row["ratio"] = _num(row["ratio"])
        if row["ratio"] <= 0:
            raise ValueError("invalid share conversion")
    if action != "split" and "ratio" in row and "successor_id" not in row:
        raise ValueError("stock consideration needs a successor issue")


def _normalize(raw, received):
    if not isinstance(raw, dict) or raw.get("kind") not in _FIELDS:
        raise ValueError("unsupported evidence type")
    row = dict(raw)
    kind = row["kind"]
    if row.keys() - _BASE - set(_FIELDS[kind].split()):
        raise ValueError("unexpected evidence fields")
    _id(row["source"])
    row["published_at"] = _stamp(row["published_at"])
    if row["published_at"] > received:
        raise ValueError("publication in the future")
    if row.setdefault("vintage", "snapshot") not in {"snapshot", "backfill", "archive"}:
        raise ValueError("unsupported vintage")
    if "security_id" in row or kind not in ("announcement", "expectation"):
        _id(row["security_id"])
    if row.get("url"):
        url = urlsplit(_text(row["url"], 4096))
        if url.scheme not in {"https", "http"} or not url.hostname or url.username or url.password:
            raise ValueError("invalid public source URL")
        # The ECA bulletin identifier is its own evidence key, not an API query.
        public_id = (url.hostname == "www.nasdaqtrader.com" and url.path == "/TraderNews.aspx"
                     and re.fullmatch(r"id=ECA\d{4}-\d{1,6}", url.query))
        row["url"] = url._replace(query=url.query if public_id else "", fragment="").geturl()
    else:
        row.pop("url", None)
    if kind == "price":
        if _day(row["session"]) > row["published_at"][:10]:
            raise ValueError("price precedes session")
        if "symbol" in row:
            _id(row["symbol"])
        if row.setdefault("basis", "raw") not in {"raw", "adjusted"}:
            raise ValueError("invalid price basis")
        if not re.fullmatch(r"[A-Z]{3}", row.setdefault("currency", "USD")):
            raise ValueError("invalid currency")
        for f in ("open", "high", "low", "close", "volume"):
            if f != "volume" or f in row:
                row[f] = _num(row[f])
        if (not 0 < row["low"] <= min(row["open"], row["close"])
                or row["high"] < max(row["open"], row["close"]) or row.get("volume", 0) < 0):
            raise ValueError("inconsistent OHLCV")
    elif kind == "announcement":
        _id(row["event_id"])
        _text(row["title"], 2048)
        if row["level"] not in {"title", "summary", "excerpt", "full"}:
            raise ValueError("invalid announcement level")
        if row["level"] == "title" and not row.get("text"):
            row.pop("text", None)
        if "text" in row or row["level"] != "title":
            _text(row["text"], 1_000_000)
        if "full_sha256" in row and (row["level"] != "full" or _sha(row["text"]) != row["full_sha256"]):
            raise ValueError("document checksum mismatch")
        if row["level"] == "full" and row["text"].strip() == row["title"].strip():
            raise ValueError("title cannot be full text")
    elif kind == "action":
        _action(row)
    elif kind in ("financial", "estimate"):
        _id(row["metric"])
        _text(row["unit"], 80)
        row["value"] = _num(row["value"])
        end = _day(row["period_end"])
        if kind == "financial":
            _id(row["accession"])
            if end > row["published_at"][:10] or ("period_start" in row and _day(row["period_start"]) > end):
                raise ValueError("invalid fiscal dates")
        else:
            _id(row["horizon"])
    else:
        if row["target"] not in {"source", "announcement", "price"}:
            raise ValueError("unsupported expectation")
        row["window_start"] = _stamp(row["window_start"])
        row["due_at"] = _stamp(row["due_at"])
        if not row["window_start"] < row["due_at"]:
            raise ValueError("empty observation window")
        if row["target"] == "price":
            _id(row["security_id"])
            _day(row["session"])
        elif row["target"] == "announcement":
            _id(row["event_id"])
    return row


def _path(root):
    base = Path(root).resolve()
    path = base / "data" / "evidence_data" / "ledger.sqlite3"
    if path.is_symlink() or not path.resolve().is_relative_to(base):
        raise ValueError("ledger path outside Winter")
    return path


def _key(row):
    target = row["target"]
    if target == "price":
        return (target, row["source"], row["security_id"], row["session"])
    if target == "source":
        return (target, row["source"], row["window_start"])
    return (target, row["source"], row["event_id"])


def ingest(root, rows):
    """Atomic, idempotent batch. A committed deadline cannot be relaxed on retry."""
    path = _path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=12)) as db, db:
        db.executescript(_SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        received = _stamp(_now())
        last = db.execute("SELECT received FROM evidence ORDER BY seq DESC LIMIT 1").fetchone()
        if last and last[0] > received:
            raise ValueError("system clock rollback")
        total = inserted = 0
        for total, raw in enumerate(rows, 1):
            try:
                row = _normalize(raw, received)
                expectation = None
                if row["kind"] == "expectation":
                    expectation = _json(_key(row))
                    prior = db.execute("SELECT payload FROM evidence WHERE expectation=?", (expectation,)).fetchone()
                    if prior:
                        original = json.loads(prior[0])
                        if (original["window_start"], original["due_at"]) != (row["window_start"], row["due_at"]):
                            raise ValueError("attempt to change a locked deadline")
                        continue
                    if received > row["window_start"]:
                        raise ValueError("register observation windows before their start")
                payload = _json(row)
                digest = _sha(payload)
                seal = _sha(digest + "|" + received)
                cur = db.execute("""INSERT INTO evidence(digest, received, kind, subject,
                    published, payload, seal, expectation) VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(digest) DO NOTHING""",
                    (digest, received, row["kind"], row.get("security_id", ""), row["published_at"],
                     payload, seal, expectation))
                inserted += cur.rowcount
            except (KeyError, ValueError, TypeError, OverflowError) as exc:
                detail = str(exc) if type(exc) is ValueError and len(str(exc)) <= 65 else "invalid or missing field"
                raise ValueError(f"row {total}: {detail}") from exc
    return dict(inserted=inserted, duplicates=total-inserted, total=total, received_at=received)


def _visible(root, as_of=None, *, kind=None, security_id=None):
    """Yield locally observed versions through the cutoff, in receipt order."""
    path = _path(root)
    if not path.is_file():
        return
    cutoff = min(_stamp(_now()), _stamp(as_of)) if as_of is not None else _stamp(_now())
    where, params = ["received<=?", "published<=?"], [cutoff, cutoff]
    for field, value in (("kind", kind), ("subject", security_id)):
        if value is not None:
            where.append(field + "=?")
            params.append(value)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        for digest, received, payload, seal, typ, subject, published in db.execute(
                "SELECT digest, received, payload, seal, kind, subject, published FROM evidence WHERE " + " AND ".join(where)
                + " ORDER BY seq", params):
            if digest != _sha(payload) or seal != _sha(digest + "|" + received):
                raise ValueError("ledger checksum mismatch")
            row = json.loads(payload)
            if (typ, subject, published) != (row["kind"], row.get("security_id", ""), row["published_at"]):
                raise ValueError("ledger metadata mismatch")
            yield dict(row, received_at=received, sha256=digest)


def history(root, as_of=None, *, kind=None, security_id=None):
    """Return all locally observed versions through the cutoff, in receipt order."""
    return list(_visible(root, as_of, kind=kind, security_id=security_id))


def _latest(rows, fields):
    result = {}
    for row in rows:
        key = tuple(row.get(name) for name in fields)
        if key not in result or row["published_at"] >= result[key]["published_at"]:
            result[key] = row
    return list(result.values())


def fundamentals(root, security_id, as_of):
    """Keep sources, periods, horizons, units and restated vintages distinct."""
    rows = history(root, as_of, security_id=security_id)
    return _latest((r for r in rows if r["kind"] in {"financial", "estimate"}),
                   ("kind", "source", "metric", "unit", "period_start", "period_end", "horizon"))


def sec_financials(document, security_id):
    """Convert Winter filing_financials metric documents without changing periods."""
    if document.get("content_scope") != "official_filing_financials":
        raise ValueError("expected a Winter SEC financial metric")
    data = document["data"]
    rows = []
    for value in data["periods"].values():
        sources = value["sources"]
        if not sources:
            raise ValueError("missing SEC provenance")
        primary = max(sources, key=lambda s: _stamp(s["accepted_at"]))
        intermediary = str(document.get("provider","")).startswith("PtData") or any(
            str(s.get("tag","")).startswith("PtData.") for s in sources)
        row = dict(kind="financial", source="PtData_SEC" if intermediary else "SEC", security_id=security_id, vintage="archive",
                   period_end=value["end"], metric=data["metric"], unit=data["unit"], value=value["value"],
                   accession=primary["accession"], url=primary["url"],
                   published_at=max(_stamp(primary["accepted_at"]), _stamp(document["available_at"])))
        if value.get("start"):
            row["period_start"] = value["start"]
        rows.append(row)
    return rows


def estimate_rows(snapshot, security_id, horizons):
    """Use only current consensus averages. Callers supply actual fiscal period ends."""
    if snapshot.get("status") != "available":
        raise ValueError("missing estimate snapshot")
    if "snapshot_sha256" in snapshot and snapshot["snapshot_sha256"] != _sha(
            _json({k: v for k, v in snapshot.items() if k != "snapshot_sha256"})):
        raise ValueError("estimate snapshot checksum mismatch")
    stamp = max(_stamp(snapshot["captured_at"]), _stamp(snapshot["available_at"]))
    rows = []
    for table, metric in (("earnings_estimate", "eps"), ("revenue_estimate", "revenue")):
        for target, values in snapshot["tables"].get(table, {}).items():
            if target not in horizons or values.get("avg") is None:
                continue
            horizon = horizons[target]
            rows.append(dict(kind="estimate", source="yfinance", security_id=security_id,
                             period_end=_day(horizon["period_end"]), metric=metric,
                             unit=horizon[metric + "_unit"], value=values["avg"],
                             published_at=stamp, horizon=target))
    return rows


def universe(root, as_of, *, index=None):
    """Apply only announced, locally received AND effective events.

    A listing event establishes the permanent identity. Re-use of a ticker
    requires a new identity after the prior one is retired.
    """
    cutoff = min(_stamp(as_of), _stamp(_now()))
    events = _latest(history(root, cutoff, kind="action"), ("source", "security_id", "event_id"))
    states = {}
    seen = {}
    for row in sorted(events, key=lambda r: (r["effective_at"], r["action"] != "list")):
        if row["effective_at"] > cutoff:
            continue
        sid, event = row["security_id"], row["action"]
        state = states.setdefault(sid, dict(security_id=sid, symbol=None, listed=False, halted=False,
                                             retired=False, indices=[], split_factor=1.0, payouts=[], gaps=[]))
        signature = (sid, row["effective_at"], event, row.get("index"))
        terms = {k: row[k] for k in ("symbol", "ratio", "successor_id", "cash", "currency") if k in row}
        if signature in seen:
            if terms != seen[signature]:
                state["gaps"].append("conflicting_action")
            continue
        seen[signature] = terms
        if state["retired"] and event != "index_remove":
            state["gaps"].append("event_after_retirement")
            continue
        if event == "list":
            if state["listed"]:
                state["gaps"].append("issue_relisted")
            state.update(symbol=row["symbol"], listed=True)
        elif event == "rename":
            state["symbol"] = row["symbol"]
        elif event in ("halt", "resume"):
            state["halted"] = event == "halt"
        elif event == "split":
            state["split_factor"] *= row["ratio"]
        elif event in ("merger", "delist", "dividend"):
            state["payouts"].append(dict(terms, event=event, effective_at=row["effective_at"],
                                         shares_per_initial_share=state["split_factor"]))
            if event != "dividend":
                state.update(retired=True, listed=False, indices=[])
                if "cash" not in row and "successor_id" not in row:
                    state["gaps"].append("unknown_terminal_consideration")
        elif event == "index_add" and row["index"] not in state["indices"]:
            state["indices"].append(row["index"])
        elif event == "index_remove" and row["index"] in state["indices"]:
            state["indices"].remove(row["index"])
    symbols = Counter(r["symbol"] for r in states.values() if r["listed"])
    for state in states.values():
        if not state["listed"] and not state["retired"]:
            state["gaps"].append("listing_missing")
        if state["listed"] and symbols[state["symbol"]] > 1:
            state["gaps"].append("ambiguous_symbol")
        state["member"] = index in state["indices"] if index else None
        state["eligible"] = bool(state["listed"] and not state["halted"] and not state["gaps"]
                                 and (not index or state["member"]))
    return states


def _price_check(prices, state=None):
    if not prices:
        return "missing"
    if len({p["currency"] for p in prices}) != 1:
        return "currency_conflict"
    if any(p.get("symbol") and state and p["symbol"] != state["symbol"] for p in prices):
        return "symbol_conflict"
    for name in ("open", "high", "low", "close"):
        values = [p[name] for p in prices]
        if max(values) / min(values) > 1.001 + 1e-12:
            return "ohlc_conflict"
    return "single_source" if len(prices) == 1 else "matched"


def price_gate(root, security_id, session, as_of, *, index=None, max_age_hours=36):
    """Conservative research check on a specified session. Never forward-fill."""
    cutoff = min(_stamp(as_of), _stamp(_now()))
    expected = _day(session)
    state = universe(root, cutoff, index=index).get(security_id)
    rows = history(root, cutoff, kind="price", security_id=security_id)
    rows = _latest((r for r in rows if r["session"] == expected and r["basis"] == "raw"), ("source",))
    status = _price_check(rows, state)
    gaps = []
    if not state or not state["eligible"]:
        gaps.append("identity_or_membership_blocked")
    if status != "matched":
        gaps.append(status)
    if any(r.get("volume") == 0 for r in rows):
        gaps.append("no_volume")
    age = datetime.fromisoformat(cutoff) - datetime.fromisoformat(expected).replace(tzinfo=UTC, hour=23,
                                                                                  minute=59, second=59)
    if not 0 < _num(max_age_hours) <= 168:
        raise ValueError("expected a positive freshness window of at most seven days")
    if age > timedelta(hours=max_age_hours):
        gaps.append("stale_session")
    return dict(security_id=security_id, session=session, as_of=cutoff, status=status, source_count=len(rows),
                eligible=not gaps, gaps=gaps, hashes=[r["sha256"] for r in rows])


def register_source_windows(root, sources, days=30):
    """Freeze future per-source daily windows at Winter's 08:00 HK boundary."""
    if type(days) is not int or not 1 <= days <= 120:
        raise ValueError("expected 1–120 days")
    now = _now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return ingest(root, (dict(kind="expectation", source=source, target="source", published_at=now,
                              window_start=start+timedelta(days=i), due_at=start+timedelta(days=i+1))
                         for source in sorted(set(sources)) for i in range(days)))


def _receipts(root, start, cutoff):
    path = Path(root) / "engine" / "modules" / "news" / "data" / "news.sqlite3"
    if not path.is_file():
        return [], "unavailable"
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
            db.execute("PRAGMA query_only=ON")
            attempts = db.execute("""SELECT source_id,run_at,status,gap,limited FROM collection_runs
                WHERE julianday(run_at) BETWEEN julianday(?) AND julianday(?) ORDER BY id""", (start, cutoff))
            results = [(sid, _stamp(stamp), status in ("ok", "empty") and not gap and not limited)
                       for sid, stamp, status, gap, limited in attempts]
    except (sqlite3.Error, ValueError, TypeError, OSError, OverflowError):
        return [], "unreadable"
    return results, "read_only"


def source_status(root, days=30):
    """Only public run status columns. Deliberately no settings or request arguments."""
    if type(days) is not int or not 1 <= days <= 120:
        raise ValueError("expected 1–120 days")
    now = _now()
    start = _stamp(now - timedelta(days=days))
    cutoff = _stamp(now)
    attempts, state = _receipts(root, start, cutoff)
    sources = {}
    for source, stamp, complete in sorted(attempts, key=lambda item: item[1]):
        if not start <= stamp <= cutoff:
            continue
        row = sources.setdefault(source, dict(source=source, attempts=0, complete=0, last_success=None))
        row["attempts"] += 1
        row["last_attempt"] = stamp
        if complete:
            row["complete"] += 1
            row["last_success"] = stamp
        row["recent_complete"] = bool(row["last_success"] and
                                      row["last_success"] >= _stamp(now - timedelta(hours=24)))
    return dict(as_of=cutoff, coverage_days=days, state=state, sources=[sources[k] for k in sorted(sources)])


def _metric(count, total, threshold):
    return dict(met=count, due=total, pct=round(count * 100 / total, 3) if total else None,
                threshold=threshold, passed=count * 100 >= total * threshold if total else None)


def quality_report(root, as_of=None):
    """Use only preregistered denominators and evidence visible in each locked window."""
    cutoff = min(_stamp(as_of), _stamp(_now())) if as_of is not None else _stamp(_now())
    rows = _visible(root, cutoff)
    counts = Counter()
    expected = []
    received = defaultdict(list)
    quotes = defaultdict(list)
    for r in rows:
        kind, source = r["kind"], r["source"]
        counts[kind] += 1
        if kind == "expectation":
            expected.append(r)
        elif kind == "announcement":
            received[("announcement", source, r["event_id"])].append(
                {name: r.get(name) for name in ("level", "received_at", "url", "full_sha256")})
        elif kind == "price" and r["basis"] == "raw":
            received[("price", source, r["security_id"], r["session"])].append(r)
            quotes[(r["security_id"], r["session"])].append(r)
    source_windows = [e["window_start"] for e in expected if e["target"] == "source"]
    state = "no_windows"
    if source_windows:
        attempts, state = _receipts(root, min(source_windows), cutoff)
        for sid, stamp, complete in attempts:
            if complete:
                received[("source", sid)].append({"received_at": stamp})
    pending, totals, successes, gaps = 0, Counter(), Counter(), []
    for e in expected:
        if e["due_at"] > cutoff:
            pending += 1
            continue
        target = e["target"]
        key = _key(e)
        totals[target] += 1
        start, end = e["window_start"], e["due_at"]
        hits = [r for r in received[key[:2] if target == "source" else key] if start <= r["received_at"] < end]
        reason = "" if hits else "missing_or_late"
        if target == "source" and state != "read_only":
            reason = "receipts_unavailable"
        if hits and target == "announcement":
            if not any(r["level"] == "full" and r.get("full_sha256") and r.get("url") for r in hits):
                reason = "full_text_unverified"
        elif hits and target == "price":
            prices = _latest((r for r in quotes[key[2:]] if r["received_at"] < end), ("source",))
            status = _price_check(prices)
            if status not in ("matched", "single_source"):
                reason = status
        if reason:
            gaps.append(dict(target=target, source=e["source"], due_at=end,
                             key=" ".join(key[2:]), reason=reason))
        else:
            successes[target] += 1
    metrics = {k: _metric(successes[k], totals[k], limit)
               for k, limit in (("source", 98), ("announcement", 95), ("price", 99.5))}
    if state in {"unavailable", "unreadable"}:
        metrics["source"].update(met=None, pct=None, passed=None)
    return dict(as_of=cutoff, records=dict(counts), pending=pending, metrics=metrics, gaps=gaps,
                receipt_state=state, complete=all(m["passed"] is True for m in metrics.values()))
