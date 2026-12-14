"""Offline NDX event review. Never modifies the frozen episodes or the PIT store.

This is a comparison with public evidence inspected later. Membership and the
availability of a particular security to trade are deliberately separate.
"""
from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime, time
from hashlib import sha256
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from .evidence_data_ndx import load_reference, snapshot, _REFERENCE_HASH


EVENT_PIN = "92678927dcf6bb4da149cb1b66d5422ed91108ae25d454b4de83f407663e33e6"
ACTION_PIN = "cce53f75db6a3b0a34f946f65a217623471ed4426b5f3a918e97c3fa15fc7907"
FILENAME = "ndx-event-review.json"
_CORPORATE = {"last_trade": "last_trade", "regular_way_start": "session", "split": "session"}
_INDEX = ("index_add", "index_remove")
_ET = ZoneInfo("America/New_York")
_UNRESOLVED = {
    ("EA", "index_remove"), ("VSNT", "index_add"),
    ("VSNT", "index_remove"), ("HONA", "index_add"),
}


def _stamp(value):
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(stamp, datetime) or stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("an explicit UTC offset is required")
    return stamp.astimezone(UTC)


def verify_source(document, supplied):
    """Recheck raw bytes, or the indicated paragraphs copied as rendered text.

    For passages, concatenate the selected paragraphs in reading order.
    Exclude headings, dates in the masthead, tables of contents and footers.
    Do not treat a matched passage as proof of unchanged surrounding text.
    """
    if document["fingerprint_scope"] == "passage":
        if not isinstance(supplied, str):
            raise ValueError("expected rendered text")
        data = re.sub("[^a-z0-9]", "", supplied.lower()).encode("ascii")
        if len(data) != document["normalized_length"]:
            return False
    elif document["fingerprint_scope"] == "file" and isinstance(supplied, bytes):
        data = supplied
    else:
        raise ValueError("expected original document bytes")
    return sha256(data).hexdigest() == document["sha256"]


def _read_pinned(path, root, pin):
    if (not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root)
            or path.stat().st_size > 1024 * 1024):
        raise ValueError("missing or unsafe event attachment")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != pin:
        raise ValueError("event attachment changed")
    return json.loads(raw)


def _inputs(root):
    folder = root / "data" / "evidence_repair"
    source = root / "data" / "evidence_data" / "ndx-reference.json"
    if source.is_symlink() or not source.resolve().is_relative_to(root):
        raise ValueError("unsafe NDX reference")
    reference = load_reference(root)
    if not reference:
        raise ValueError("missing NDX reference")
    return reference, _read_pinned(folder/"actions.json", root, ACTION_PIN)


def _index_changes(documents):
    result = {}
    for key, source in documents.items():
        if source["kind"] != "nasdaq_release":
            continue
        published = datetime.strptime(source["published_et"], "%Y-%m-%dT%H:%M").replace(tzinfo=_ET)
        effective = date.fromisoformat(source["effective_date"])
        if published.date() >= effective:
            raise ValueError("release after the declared index change")
        for side in _INDEX:
            for symbol in source[side]:
                if (symbol, side) in result:
                    raise ValueError("ambiguous index announcement")
                result[symbol, side] = (key, effective.isoformat(), published.astimezone(UTC).isoformat(timespec="minutes"))
    for side in _INDEX:
        result["SOLS", side] = ("report_2025", documents["report_2025"][side], None)
    return result


def reconcile(reference, actions, documents, reviewed_at):
    """Build a deterministic, one-to-one ledger of comparisons, without writes."""
    received = _stamp(reviewed_at)
    for source in documents.values():
        if (source.get("received") and _stamp(source["received"]) > received
                or not re.fullmatch("[0-9a-f]{64}", source["sha256"])):
            raise ValueError("invalid review receipt")
    releases = _index_changes(documents)
    alerts = {v["symbol"]: v for v in actions["events"] if v["record_type"] == "exchange_alert_checked"}
    rows, differences, seen = [], [], set()
    for item in reference["candidate_events"]:
        symbol, side = item["episode"].split(".")[1], item["action"]
        key = symbol, side
        if key in seen:
            raise ValueError("duplicate candidate")
        seen.add(key)
        original = item["effective_date"]
        supporting = []
        if symbol in alerts:
            supporting.append("exchange_"+symbol)
        if "sec_"+symbol in documents:
            supporting.append("sec_"+symbol)
        if symbol in {"SHOP", "MDB", "ANSS", "TRI"} and side in _INDEX:
            supporting.append("report_2025")
        if symbol == "HONA" and side == "index_add":
            supporting.append("esg_2026")
        if side in _CORPORATE:
            source = "exchange_"+symbol
            alert = alerts[symbol]
            if (item["url"] != alert["url"] or documents[source]["sha256"] != alert["sha256"]
                    or (side == "split" and item["ratio"] != alert["new_shares"])):
                raise ValueError("different listing, issue or terms")
            effective, publication = alert[_CORPORATE[side]], None
            timing = "exchange_date"
        elif key in _UNRESOLVED:
            if key in releases:
                raise ValueError("pending case has competing evidence")
            source, effective, publication, timing = None, None, None, None
        else:
            source, effective, publication = releases.pop(key)
            timing = "before_open" if publication else "index_date"
        if publication and _stamp(publication) > received:
            raise ValueError("announcement has not been received yet")
        state = "unresolved" if not effective else "match" if original == effective else "conflict"
        changed = []
        if state == "conflict" and side in _INDEX:
            lo, hi = sorted([original, effective])
            if lo not in reference["sessions"] or hi not in reference["sessions"]:
                raise ValueError("boundary outside case calendar")
            changed = [s for s in reference["sessions"] if lo <= s < hi]
            present = (side == "index_add") == (effective < original)
            for day in changed:
                differences.append(dict(session=day, symbol=symbol, episode=item["episode"],
                                        candidate_id=item["candidate_id"], reviewed_member=present,
                                        reference_member=not present, source=source))
        rows.append(dict(candidate_id=item["candidate_id"], episode=item["episode"], symbol=symbol,
                         action=side, candidate_date=original, source_date=effective, timing=timing,
                         published_at_utc=publication, primary=source, status=state, changed_sessions=changed,
                         supporting=[s for s in supporting if s != source]))
    if (releases or not _UNRESOLVED.issubset(seen) or len(seen) != len(rows)
            or len({(r["episode"], r["session"]) for r in differences}) != len(differences)):
        raise ValueError("incomplete event alignment")
    summary = dict(total=len(rows), by_status=dict(Counter(r["status"] for r in rows)),
                   changed_member_sessions=len(differences), releases_with_minutes=sum(
                       bool(r["published_at_utc"]) for r in rows),
                   sources=dict(Counter(r["kind"] for r in documents.values())))
    return dict(schema="ndx-event-review.v1", reviewed_at=reviewed_at, reference_sha256=_REFERENCE_HASH,
                actions_sha256=ACTION_PIN, point_in_time_verified=False, execution_approved=False,
                documents=documents, summary=summary, rows=rows, differences=differences)


def _read(root):
    root = Path(root).resolve()
    target = root / "data" / "evidence_repair" / "events" / FILENAME
    if not target.exists():
        return None, None
    packet = _read_pinned(target, root, EVENT_PIN)
    ref, alerts = _inputs(root)
    if packet != reconcile(ref, alerts, packet["documents"], packet["reviewed_at"]):
        raise ValueError("inconsistent event review")
    return packet, ref


def load_events(root):
    """Read and recompute the optional review against both immutable inputs."""
    return _read(root)[0]


def overlay(root, session, *, known_at=None):
    """Compare the requested historical session using a later review.

    known_at is the *reviewer's* information cut-off. An earlier cut-off raises
    rather than exposing corrections, the original snapshot or future rows.
    Returns no prices or order instructions. All rows remain research-only.
    """
    packet, ref = _read(root)
    if not packet:
        raise ValueError("missing event review")
    observed = datetime.now(UTC) if known_at is None else _stamp(known_at)
    if observed < _stamp(packet["reviewed_at"]):
        raise ValueError("review not yet available at this cut-off")
    if not isinstance(session, str) or session not in ref["sessions"]:
        raise ValueError("not a session on the supplied calendar")
    if observed < datetime.combine(date.fromisoformat(session), time(9, 30), tzinfo=_ET):
        raise ValueError("session not yet open at this cut-off")
    original = snapshot(ref, session)
    changes = [r for r in packet["differences"] if r["session"] == session]
    members = {r["episode"]: r for r in original["members"]}
    for change in changes:
        episode = change["episode"]
        if (episode in members) != change["reference_member"]:
            raise ValueError("membership does not match evidence")
        if change["reviewed_member"]:
            ref_row = next(r for r in ref["episodes"] if r["episode"] == episode)
            members[episode] = dict(episode=episode, code=ref_row["code"], name=ref_row["name"],
                                    review_required=True, identity_hold=bool(ref_row["identity_hold"]),
                                    reason="membership correction, not authority to trade")
        else:
            members.pop(episode)
    for row in members.values():
        symbol = row["code"].removeprefix("US.")
        row.update(execution_approved=False, corrected=any(c["episode"] == row["episode"] for c in changes))
        if symbol == "ANSS" and session > "2025-07-16":
            row.update(review_required=True, market_state="post_last_trade", identity_hold=True)
        if symbol == "SOLS" and session < "2025-10-30":
            row.update(review_required=True, market_state="when_issued_only", when_issued="SOLSV",
                       identity_hold=True)
        if symbol in {"EA", "VSNT", "HONA"}:
            row.update(review_required=True, pending_index_boundary=True)
    return dict(session=session, reviewed_at=packet["reviewed_at"], known_at=observed.isoformat(),
                members=sorted(members.values(), key=lambda x: x["code"]), total=len(members),
                reference_total=original["total"], differences=changes, retrospective_only=True,
                pending_boundaries=sorted(_UNRESOLVED), execution_approved=False, point_in_time_verified=False)
