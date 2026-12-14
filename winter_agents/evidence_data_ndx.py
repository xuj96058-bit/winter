"""Reproducible daily NDX case. Keep vendor membership outside the PIT ledger.

Calendar dates are evidence, not intraday effective or announcement timestamps.
An issue mapping with original source and publication time must be supplied to
turn a candidate into a ledger event. The ledger always timestamps actual import.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from .evidence_data import _json, _sha, _stamp, _day
from .evidence_data_audit import _bundle, _DAILY, _rows, _flag


_REFERENCE_HASH = "3704e89faac4db03a9a4978c041fd0bca30c63ebaace9ab2e7aed8fe57a6f380"


def _proposal(episode, action, day, basis, url=None, **terms):
    return dict(candidate_id=f"{episode}/{action}/{day}", episode=episode, action=action,
                effective_date=day, day_basis=basis, published_at=None, url=url, **terms)


def make_reference(daily_zip):
    """Rebuild each session from inclusive membership intervals, then compare exact keys."""
    with _bundle(daily_zip, _DAILY) as archive:
        checks = list(_rows(archive, "daily_eligible_527.csv"))
        intervals = list(_rows(archive, "membership_candidate.csv"))
        actions = json.loads(archive.read("actions.json"))
        edits = {r["code"]: r for r in json.loads(archive.read("boundary_edits.json"))}
    sessions = sorted({_day(row["date"]) for row in checks})
    first, last = sessions[0], sessions[-1]
    selected, events, rebuilt = [], [], set()
    for row in intervals:
        code = row["code"]
        symbol = code.removeprefix("US.")
        start = _day(row["start"])
        end = _day(row["end"]) if row["end"] else None
        if start > last or (end and end < first):
            continue
        episode = f"{code}.{start}"
        included = [(d, code) for d in sessions if start <= d and (not end or d <= end)]
        if not included or rebuilt.intersection(included):
            raise ValueError("empty or ambiguous membership range")
        rebuilt.update(included)
        q = actions["quarantine"].get(symbol)
        selected.append(dict(code=code, name=row["name"], episode=episode, first_included=start,
                             last_included=end, identity_hold=q[0] if q else None,
                             identity_url=q[1] if q else None))
        if first <= start <= last:
            events.append(_proposal(episode, "index_add", start, "candidate_start", index="NDX"))
        if end and end < last:
            removal = sessions[sessions.index(included[-1][0]) + 1]
            notice = edits.get(code)
            if notice and (notice["last_included"] != end or notice["preopen_removal"] != removal):
                raise ValueError("inconsistent pre-open removal")
            events.append(_proposal(episode, "index_remove", removal, "preopen_notice" if notice
                                    else "next_session_inferred", notice["source"] if notice else None,
                                    index="NDX"))
        for key in ("last_trade", "regular_way_start"):
            if symbol in actions[key]:
                day, url = actions[key][symbol]
                if first <= day <= last:
                    events.append(_proposal(episode, key, day, "exchange_date", url))
        for sym, day, ratio, url in actions["consolidations"]:
            if sym == symbol and first <= day <= last:
                events.append(_proposal(episode, "split", day, "exchange_date", url, ratio=ratio))
    recorded = {(r["date"], r["code"]) for r in checks}
    if recorded != rebuilt or len(checks) != len(recorded):
        raise ValueError("daily universe differs from membership intervals")
    blocked = Counter(r["code"] for r in checks if not _flag(r["eligible"]))
    counts = Counter(code for _, code in rebuilt)
    holds = {e["code"]: counts[e["code"]] for e in selected if e["identity_hold"]}
    if dict(blocked) != holds:
        raise ValueError("unresolved eligibility reasons")
    return dict(schema=1, source_sha256=_DAILY, retrospective_only=True,
                point_in_time_verified=False, sessions=sessions, episodes=selected,
                candidate_events=sorted(events, key=lambda r: (r["effective_date"], r["candidate_id"])),
                review=actions["review_only"], isolated_sessions=dict(sorted(blocked.items())),
                member_sessions=len(rebuilt), verified_announcements=0,
                exact_membership_key_match=True)


def load_reference(root):
    path = Path(root) / "data" / "evidence_data" / "ndx-reference.json"
    if not path.is_file():
        return None
    if path.stat().st_size > 512 * 1024:
        raise ValueError("invalid NDX reference size")
    obj = json.loads(path.read_bytes())
    if _sha(_json(obj)) != _REFERENCE_HASH:
        raise ValueError("NDX reference changed")
    return obj


def snapshot(reference, session):
    """Research-only candidate view on an exact, supplied trading session."""
    if _day(session) not in reference["sessions"]:
        raise ValueError("outside the case calendar")
    rows = []
    for e in reference["episodes"]:
        if e["first_included"] > session or (e["last_included"] and session > e["last_included"]):
            continue
        symbol = e["code"].removeprefix("US.")
        notes = [note for sym, note, _ in reference["review"] if sym == symbol]
        rows.append(dict(code=e["code"], name=e["name"], episode=e["episode"],
                         identity_hold=bool(e["identity_hold"]), review_required=bool(notes),
                         reason=e["identity_hold"] or " ".join(notes)))
    return dict(session=session, total=len(rows), isolated=sum(r["identity_hold"] for r in rows),
                review_count=sum(r["review_required"] for r in rows), members=rows,
                events=[r for r in reference["candidate_events"] if r["effective_date"] == session],
                point_in_time_verified=False, retrospective_only=True)


def confirmed_events(reference, confirmations):
    """Attach separately sourced evidence. A last trade alone proves no payout."""
    lookup = {r["candidate_id"]: r for r in reference["candidate_events"]}
    out, seen, issue_map = [], set(), {}
    for confirmation in confirmations:
        candidate = confirmation["candidate_id"]
        if candidate in seen or candidate not in lookup:
            raise ValueError("duplicate or unknown NDX candidate")
        seen.add(candidate)
        item = lookup[candidate]
        if item["action"] not in {"index_add", "index_remove", "split"}:
            raise ValueError("trading boundary does not establish an action")
        effective = _stamp(confirmation["effective_at"])
        day = datetime.fromisoformat(effective).astimezone(ZoneInfo("America/New_York")).date().isoformat()
        if day != item["effective_date"]:
            raise ValueError("effective date inconsistent with New York session")
        sid = confirmation["security_id"]
        if issue_map.setdefault(item["episode"], sid) != sid:
            raise ValueError("inconsistent issue mapping")
        if not confirmation["url"].startswith("https://"):
            raise ValueError("original public source required")
        row = dict(kind="action", action=item["action"], security_id=sid,
                   event_id=candidate, source=confirmation["source"], effective_at=effective,
                   published_at=_stamp(confirmation["published_at"]), url=confirmation["url"],
                   vintage="archive")
        if "index" in item:
            row["index"] = item["index"]
        if "ratio" in item:
            if item["ratio"] != confirmation["ratio"]:
                raise ValueError("share conversion differs from reference")
            row["ratio"] = item["ratio"]
        out.append(row)
    return out


def reproduce(daily_zip, intraday_zip):
    """Independent interval reconstruction, boundary cases and per-day coverage."""
    from .evidence_data_audit import audit_legacy
    reference = make_reference(daily_zip)
    if _sha(_json(reference)) != _REFERENCE_HASH:
        raise ValueError("reference differs from installed digest")
    by_day = {}
    for day in reference["sessions"]:
        view = snapshot(reference, day)
        by_day[day] = dict(total=view["total"], isolated=view["isolated"], review_count=view["review_count"])
    if sum(r["total"] for r in by_day.values()) != reference["member_sessions"]:
        raise ValueError("membership replay differs")
    cases = []
    for symbol, day, expected in (("ANSS", "2025-07-17", "isolated"), ("ANSS", "2025-07-18", "absent"),
                                  ("AZN", "2026-01-16", "isolated"), ("AZN", "2026-01-20", "absent"),
                                  ("SNDK", "2026-04-17", "absent"), ("SNDK", "2026-04-20", "candidate"),
                                  ("EA", "2026-08-04", "candidate"), ("EA", "2026-08-05", "absent")):
        member = next((r for r in snapshot(reference, day)["members"] if r["code"] == "US." + symbol), None)
        actual = "absent" if member is None else "isolated" if member["identity_hold"] else "candidate"
        if actual != expected:
            raise ValueError("NDX boundary replay failed")
        cases.append(dict(symbol=symbol, session=day, expected=expected, actual=actual))
    return dict(coverage=audit_legacy(daily_zip, intraday_zip), reference_sha256=_REFERENCE_HASH,
                sessions=len(by_day), episodes=len(reference["episodes"]), cases=cases,
                member_sessions=reference["member_sessions"], quarantined=reference["isolated_sessions"],
                exact_membership_key_match=True, verified_announcements=0,
                candidate_event_counts=dict(Counter(r["action"] for r in reference["candidate_events"])),
                by_day=by_day, point_in_time_verified=False, strategy_replayed=False)
