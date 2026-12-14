"""Local analyst forecast register. No model, network, position, or order access.

The chain detects accidental corruption and local edits. It isn't a remote timestamp
or a signature: someone with write access to the entire database could replace it.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
from statistics import fmean

from .analyst_roster import ANALYST_PROFILES
from .analyst_track_market import BENCHMARK, Market, clock, digest, encoded, read_object, settled, window

_DEFAULT_DAYS = 63
_EMPTY = "0" * 64
_NATIVE = re.compile(r"winter-[0-9a-f]{64}")
_INVALID = (KeyError, ValueError, TypeError, OSError, OverflowError, AttributeError, RecursionError)
_METHOD = {
    "version": 1, "benchmark": BENCHMARK,
    "window": "XNYS 2015–2028. Next NY session close after decision to close N sessions later. Wait 15 min.",
    "prices": "Exact same-panel adjusted closes. No fill, interpolation or inferred delisting proceeds.",
    "monitor_default_days": _DEFAULT_DAYS,
    "eligibility": "First forecast per analyst/ticker/entry/horizon/origin. Latest review within one run. "
                   "Archive outcomes are retrospective and excluded from prospective analyst statistics.",
    "direction": "Bullish requires a positive return, bearish a negative return. Flat misses. Neutral unscored.",
    "excess_pp": "Stock minus QQQ in percentage points. Signed excess reverses this for bearish signals.",
    "confidence": "Ordinal model score, not probability. Calibration shows observed hits by score band only.",
    "regime": "Latest settled QQQ 20-session change known at research cutoff. Above +3%, below -3%, or range.",
    "sample": "Rates withheld below 20 scored and 5 distinct entry sessions. Overlapping windows may be dependent.",
    "limitations": "Research monitoring only. No trade costs, portfolio return, probability forecast or proof of skill.",
}


def _paths(engine_root, db_path):
    private = Path(engine_root).resolve() / "memory_training" / "private"
    default = private / "analyst_track.sqlite3"
    db = Path(db_path) if db_path is not None else default
    if db.is_symlink():
        raise ValueError("unsafe_track_db")
    return private / "investment_agent_runs", db.resolve(), default.resolve()


def _read_events(con):
    rows = con.execute("SELECT seq, payload, sha FROM analyst_events ORDER BY seq")
    tail, events = _EMPTY, []
    for seq, payload, sha in rows:
        if seq != len(events) + 1 or digest(tail.encode() + payload.encode()) != sha:
            raise ValueError("analyst_track_integrity_failure")
        events.append(json.loads(payload))
        tail = sha
    if con.execute("SELECT sha FROM analyst_head WHERE id=1").fetchone() != (tail,):
        raise ValueError("analyst_track_integrity_failure")
    return events, tail


def _append(con, events, tail, event):
    payload = encoded(event).decode()
    sha = digest(tail.encode() + payload.encode())
    con.execute("INSERT INTO analyst_events(payload,sha) VALUES(?,?)", (payload, sha))
    con.execute("UPDATE analyst_head SET sha=? WHERE id=1", (sha,))
    events.append(event)
    return sha


def _open_register(con, mode, now):
    con.execute("BEGIN IMMEDIATE")
    # Concurrent native runs may acquire their write locks in either order.
    if now is None:
        now = datetime.now(timezone.utc)
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
        con.execute("CREATE TABLE analyst_events(seq INTEGER PRIMARY KEY, payload TEXT NOT NULL, sha TEXT UNIQUE)")
        con.execute("CREATE TABLE analyst_head(id INTEGER PRIMARY KEY CHECK(id=1), sha TEXT NOT NULL)")
        con.execute("INSERT INTO analyst_head VALUES(1,?)", (_EMPTY,))
        _append(con, [], _EMPTY, {"kind": "register", "mode": mode, "version": 1, "at": now.isoformat()})
    events, tail = _read_events(con)
    if not events or events[0].get("mode") != mode or events[0].get("version") != 1:
        raise ValueError("analyst_track_mode_mismatch")
    if clock(events[-1]["at"]) > now:
        raise ValueError("analyst_track_clock_regression")
    return events, tail, now


def _valid_ids(ids):
    return (type(ids) is list and 1 <= len(ids) <= 200
            and all(type(k) is str and re.fullmatch(r"E[1-9][0-9]{0,7}", k) for k in ids)
            and len(set(ids)) == len(ids))


def _evidence(folder, result, review, cutoff):
    cited = review["evidence_ids"]
    supplied = review.get("supplied_evidence_ids", cited)
    if not (_valid_ids(cited) and _valid_ids(supplied) and set(cited) <= set(supplied)):
        raise ValueError("invalid_evidence_ids")
    directory = folder / "evidence"
    if directory.is_symlink() or directory.resolve().parent != folder.resolve():
        raise ValueError("unsafe_evidence_path")
    references = {}
    for source in result.get("sources", []):
        key = source["id"]
        if key in references:
            raise ValueError("ambiguous_source")
        references[key] = source
    receipts = {}
    for key in supplied:
        source = read_object(directory / (key + ".json"))
        sha = digest(encoded(source["data"]))
        stamp = clock(source["available_at"])
        if stamp > cutoff:
            raise ValueError("future_evidence")
        if source["id"] != key or source["sha256"] != sha:
            raise ValueError("invalid_source")
        if key in references:
            ref = references[key]
            if ref["sha256"] != sha or clock(ref["available_at"]) != stamp:
                raise ValueError("source_conflict")
        receipts[key] = {"sha256": sha, "available_at": stamp.isoformat(),
                         "receipt_sha256": digest(encoded(source))}
    return receipts


def _forecast(folder, result, item, review_id, cutoff, decision, origin):
    analyst = item["analyst"]
    ticker = item.get("ticker") or item["subject"]
    if (analyst not in ANALYST_PROFILES or item.get("scope", "company") != "company"
            or not re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?", ticker)
            or ticker == BENCHMARK or item.get("subject", ticker) != ticker):
        raise ValueError("unsupported_subject")
    signal, confidence = item["signal"], item["confidence"]
    if (signal not in ("bullish", "bearish", "neutral")
            or type(confidence) not in (int, float) or not 0 <= confidence <= 100):
        raise ValueError("invalid_signal")
    horizon = item.get("horizon_days")
    if horizon is not None and (type(horizon) is not int or not 1 <= horizon <= 2520):
        raise ValueError("invalid_horizon")
    evidence = _evidence(folder, result, item, cutoff)
    source = "review" if horizon else "missing"
    if horizon is None and origin == "prospective":
        horizon, source = _DEFAULT_DAYS, "monitor_default"
    dates = window(decision, horizon) if horizon else None
    row = {
        "review_id": review_id, "review_sha256": digest(encoded(item)), "analyst": analyst, "ticker": ticker,
        "evidence_ids": item["evidence_ids"], "evidence": evidence, "signal": signal, "confidence": confidence,
        "confidence_band": ("<50" if confidence < 50 else "50–<70" if confidence < 70 else
                            "70–<85" if confidence < 85 else "85–100"),
        "horizon_days": horizon, "horizon_source": source, "origin": origin, "benchmark": BENCHMARK,
        "entry_date": dates[0] if dates else None, "due_date": dates[1] if dates else None,
        "research_as_of": cutoff.isoformat(), "decision_at": decision.isoformat(),
        "completed_at": clock(result["completed_at"]).isoformat(),
        "version_sha256": digest(encoded([item.get(k) for k in ("upstream_version", "model", "prompt_key")])),
    }
    if not dates:
        row.update(status="unscored", reason="missing_horizon" if not horizon else "calendar_unavailable")
    return row


def _access(receipts, runs):
    """Match the native public projection's current access policy. Never copy private context."""
    if not receipts:
        return True
    try:
        from .investment_agent import _receipts_valid

        return _receipts_valid(receipts, runs.parent / "knowledge.db")
    except (ImportError, sqlite3.Error, *_INVALID):
        return False


def _revoked(events, runs, now):
    denied = set()
    for event in events:
        if not event.get("requires_knowledge") or clock(event["at"]) > now:
            continue
        try:
            name = event["native_run_id"]
            folder = runs / name
            if (_NATIVE.fullmatch(name) and folder.resolve().parent == runs.resolve()
                    and not folder.is_symlink()):
                result = read_object(folder / "result.json")
                if (digest(encoded(result)) == event["result_sha256"]
                        and _access(result["knowledge_receipts"], runs)):
                    continue
        except _INVALID:
            pass
        denied.add(event["run_id"])
    return denied


def _live_window(result,cutoff,completed,now):
    """Confirm a fresh report and keep fixed-cutoff reconstructions out of forward scoring."""
    if not cutoff<=completed<=now or now-completed>timedelta(minutes=15):
        return False
    if "research_clock" not in result:
        # Legacy live reports called the wall clock twice at submission.
        return completed-cutoff<=timedelta(minutes=1)
    window=result["research_clock"]
    try:
        start=clock(window["started_at"])
        budget=window["timeout_seconds"]
        return (window["mode"]=="live" and type(budget) in (int,float) and 30<=budget<=1800
                and start<=cutoff==completed and completed-start<=timedelta(seconds=budget))
    except (ValueError,KeyError,TypeError,OverflowError):
        return False


def _load_run(folder, now, direct, seen, hashes, diagnostics, runs):
    if folder.is_symlink() or folder.resolve().parent != folder.parent.resolve():
        raise ValueError("unsafe_run")
    result = read_object(folder / "result.json")
    reviews = result.get("company_reviews")
    if not reviews:
        return None
    if result.get("status") != "completed":
        diagnostics["incomplete_run"] += 1
        return None
    cutoff, completed = clock(result["as_of"]), clock(result["completed_at"])
    if cutoff > completed or completed > now:
        diagnostics["invalid_research_time"] += 1
        return None
    if type(reviews) is not list or len(reviews) > 500:
        raise ValueError("invalid_reviews")
    key, sha = digest(folder.name.encode()), digest(encoded(result))
    if key in seen and seen[key] != sha:
        diagnostics["registered_run_changed"] += 1
        return None
    repeat = key in seen or sha in hashes
    native = (folder.name if _NATIVE.fullmatch(folder.name)
              and folder.resolve().parent == runs.resolve() else None)
    receipts = result.get("knowledge_receipts", [])
    if receipts and (not native or not _access(receipts, runs)):
        diagnostics["knowledge_unavailable"] += 1
        return None
    # A timestamp from historical reconstruction can never move an entry before completion.
    fresh = direct and _live_window(result,cutoff,completed,now)
    origin = "prospective" if fresh else "archive"
    decision = now if fresh else completed
    rows, prior, latest = [], {}, {}
    for index, item in enumerate(reviews, 1):
        rid = item.get("review_id", f"R{index}")
        if not re.fullmatch(r"R[1-9][0-9]{0,7}", rid) or rid in prior:
            raise ValueError("ambiguous_review")
        subject = (item.get("analyst"), item.get("ticker") or item.get("subject"))
        parents = item.get("reassessment_of")
        if parents is not None and (parents not in prior or prior[parents] != subject):
            raise ValueError("invalid_revision")
        prior[rid] = subject
        if subject in latest:
            latest.pop(subject).update(status="unscored", reason="superseded", superseded_by=rid)
        if item.get("status") != "reviewed":
            diagnostics["abstained" if item.get("status") == "abstained" else "not_reviewed"] += 1
            continue
        try:
            row = _forecast(folder, result, item, rid, cutoff, decision, origin)
        except _INVALID as exc:
            diagnostics["unverified_review"] += 1
            reason = str(exc)
            if reason not in ("invalid_evidence_ids", "unsafe_evidence_path", "ambiguous_source",
                              "invalid_source", "source_conflict", "unsupported_subject",
                              "invalid_signal", "invalid_horizon", "future_evidence"):
                reason = "missing_or_malformed_receipt"
            diagnostics["rejected_" + reason] += 1
            continue
        if parents:
            row["reassessment_of"] = parents
        row.update(id=digest(encoded([sha, rid])), run_id=key, native_run_id=native,
                   result_sha256=sha, registered_at=now.isoformat())
        rows.append(row)
        latest[subject] = row
    if repeat or not rows:
        return None
    hashes.add(sha)
    seen[key] = sha
    return {"kind": "run", "at": now.isoformat(), "run_id": key, "result_sha256": sha,
            "native_run_id": native, "requires_knowledge": bool(receipts),
            "completed_at": completed.isoformat(), "records": rows}


def _cohort(row):
    return tuple(row[k] for k in ("origin", "analyst", "ticker", "entry_date", "horizon_days"))


def _stats(records):
    scored = [r for r in records if r["status"] == "scored"]
    counts = Counter(r["status"] for r in records)
    n = len(scored)
    days = len({r["entry_date"] for r in scored})
    hits = sum(r["hit"] for r in scored)
    enough = n >= 20 and days >= 5
    return {
        "total": len(records), "pending": counts["pending"], "due": counts["due"],
        "observed": counts["observed"], "unscored": counts["unscored"], "scored": n,
        "neutral": sum(r["signal"] == "neutral" for r in records),
        "hits": hits, "misses": n - hits, "entry_sessions": days,
        "hit_rate_pct": round(100 * hits / n, 4) if enough else None,
        "mean_excess_pp": round(fmean(r["excess_pp"] for r in scored), 6) if enough else None,
        "mean_signed_excess_pp": round(fmean(r["signed_excess_pp"] for r in scored), 6) if enough else None,
        "relative_hits": sum(r["relative_hit"] for r in scored),
        "sample_status": "descriptive" if enough else "insufficient",
    }


def _groups(records, *fields):
    buckets = defaultdict(list)
    for r in records:
        buckets[tuple(r[f] for f in fields)].append(r)
    return [{**dict(zip(fields, key)), **_stats(rows)} for key, rows in buckets.items()]


def _report(events, now, diagnostics=None, denied=()):
    visible = [event for event in events if clock(event["at"]) <= now]
    records, results, last_scan = [], {}, {}
    for event in visible:
        if event["kind"] == "run" and event["run_id"] not in denied:
            records.extend(dict(r) for r in event["records"])
        elif event["kind"] == "outcome":
            results[event["id"]] = event
        elif event["kind"] == "diagnostics":
            last_scan = event["counts"]
    for r in records:
        if r.get("status") == "unscored":
            continue
        if r["id"] in results:
            outcome = results[r["id"]]
            r.update(outcome["data"], evaluated_at=outcome["at"])
        elif settled(date.fromisoformat(r["due_date"])) > now:
            r.update(status="pending", reason="not_mature")
        else:
            r.update(status="due", reason="awaiting_verified_closes")
    records.sort(key=lambda r: (r["completed_at"], r["review_id"]), reverse=True)
    forward = [r for r in records if r["origin"] == "prospective"]
    archive = [r for r in records if r["origin"] == "archive"]
    analysts = _groups(forward, "analyst")
    stats = _stats(records)
    counts = {k: stats[k] for k in ("total", "pending", "due", "scored", "unscored", "observed", "neutral", "hits")}
    counts.update(missed=stats["misses"], insufficient=sum(r["sample_status"] == "insufficient" for r in analysts),
                  prospective=len(forward), archive=len(archive))
    notices = dict(last_scan if diagnostics is None else diagnostics)
    if denied:
        notices["withheld_runs"] = len(denied)
    return {
        "status": "ok" if records else "empty", "as_of": now.isoformat(), "counts": counts,
        "mode": visible[0]["mode"] if visible else "empty", "method": dict(_METHOD),
        "analysts": analysts, "archive_analysts": _groups(archive, "analyst"),
        "by_horizon": _groups(records, "origin", "analyst", "horizon_source", "horizon_days"),
        "by_regime": _groups(records, "origin", "analyst", "regime"),
        "by_confidence": _groups(records, "origin", "analyst", "confidence_band"),
        "by_direction": _groups(records, "origin", "analyst", "signal"),
        "by_version": _groups(records, "origin", "analyst", "version_sha256"),
        "errors": dict(Counter(r["reason"] for r in records if r.get("hit") is False)),
        "records": records, "diagnostics": notices, "event_count": len(visible),
    }


def analyst_track_report(engine_root, *, as_of=None, db_path=None):
    """Read only. Results registered after the requested instant are invisible."""
    now = clock(as_of) if as_of is not None else datetime.now(timezone.utc)
    runs, db, _ = _paths(engine_root, db_path)
    if not db.exists():
        return _report([], now)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=10)) as con:
        con.execute("BEGIN")
        events, _ = _read_events(con)
        return _report(events, now, denied=_revoked(events, runs, now))


def sync_analyst_track(engine_root, *, run_dir=None, as_of=None, db_path=None,
                       market_dir=None, snapshots=None):
    """Register a completed run, or import the archive. Check all due outcomes.

    Injected test data requires a separate DB, e.g. snapshots=[{"captured_at":
    "2026-01-12T22:00:00Z", "prices":{"MSFT":{"2026-01-12":100},"QQQ":{"2026-01-12":50}}}].
    Simulations and real panels cannot share a ledger.
    """
    current = datetime.now(timezone.utc)
    now = clock(as_of) if as_of is not None else current
    runs, db, default = _paths(engine_root, db_path)
    if db == default and (snapshots is not None or now > current or current - now > timedelta(minutes=15)):
        raise ValueError("analyst_track_requires_isolated_db")
    mode = "simulation" if snapshots is not None else "local"
    market_dir = Path(market_dir) if market_dir is not None else Path(engine_root).resolve().parent / "data" / "ndxbots_market"
    diagnostics = Counter()
    db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db, timeout=10)) as con, con:
        events, tail, now = _open_register(con, mode, now if as_of is not None else None)
        denied = _revoked(events, runs, now)
        seen = {e["run_id"]: e["result_sha256"] for e in events if e["kind"] == "run"}
        hashes = set(seen.values())
        records = [r for e in events if e["kind"] == "run" and e["run_id"] not in denied for r in e["records"]]
        scored = {e["id"] for e in events if e["kind"] == "outcome"}
        folders = ([Path(run_dir)] if run_dir is not None else
                   sorted(path.parent for path in runs.glob("*/result.json")))
        pending = []
        for folder in folders:
            try:
                if db == default and (not _NATIVE.fullmatch(folder.name) or folder.resolve().parent != runs.resolve()):
                    diagnostics["non_native_run"] += 1
                    continue
                event = _load_run(folder, now, run_dir is not None, seen, hashes, diagnostics, runs)
            except _INVALID:
                diagnostics["invalid_run"] += 1
                continue
            if event:
                pending.append(event)
        symbols = {r["ticker"] for e in pending for r in e["records"]}
        symbols.update(r["ticker"] for r in records if r["id"] not in scored)
        market = Market(market_dir, snapshots, now, symbols)
        cohorts = {_cohort(r): r["id"] for e in events if e["kind"] == "run"
                   for r in e["records"] if "status" not in r}
        for event in sorted(pending, key=lambda e: (e["completed_at"], e["run_id"])):
            for r in event["records"]:
                r.update(market.regime(clock(r["research_as_of"])))
                if "status" not in r:
                    key = _cohort(r)
                    if key in cohorts:
                        r.update(status="unscored", reason="duplicate_window", duplicate_of=cohorts[key])
                    else:
                        cohorts[key] = r["id"]
                records.append(r)
            tail = _append(con, events, tail, event)
        for r in records:
            if "status" in r or r["id"] in scored or settled(date.fromisoformat(r["due_date"])) > now:
                continue
            outcome = market.outcome(r)
            if outcome is not None:
                tail = _append(con, events, tail, {"kind": "outcome", "id": r["id"],
                                                   "at": now.isoformat(), "data": outcome})
        diagnostics.update(market.diagnostics)
        if run_dir is None:
            previous = next((e["counts"] for e in reversed(events) if e["kind"] == "diagnostics"), {})
            if diagnostics != previous:
                _append(con, events, tail, {"kind": "diagnostics", "at": now.isoformat(),
                                            "counts": dict(diagnostics)})
        return _report(events, now, diagnostics, denied)
