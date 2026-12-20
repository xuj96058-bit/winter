"""Batch controls for the existing local paper roster only.

The rows shown at review time are the scope of the request. No fresh agent,
independent ledger, historical replay, broker or cloud permission is added.
"""
from datetime import datetime
import sqlite3
import zlib

from . import paper_mandates, vibe_paper_desk as desk

_ERRORS = (ValueError, KeyError, TypeError, OSError, RuntimeError, sqlite3.Error, zlib.error,
           ArithmeticError, AttributeError, ImportError)
_BINDING = ("id", "agent_id", "strategy_version", "strategy_kind", "revision", "state",
            "mode", "action", "needs_grant", "authorized", "capital", "issued",
            "expires", "max_usd", "allow_short")


def _action(record, kind):
    state = record["state"]
    if state in ("stopped", "completed"):
        return "blocked", state
    if record.get("end_after_fill") or record.get("settlement_pending"):
        return "blocked", "settling"
    if record.get("safety_lock") or record.get("supervision_block_reason"):
        return "blocked", "safety_lock"
    if record.get("risk_supervision", True) is not True:
        return "blocked", "risk_off"
    if record.get("entry_paused"):
        return "blocked", "entry_paused"
    if kind == "vibe_factor":
        if not desk.has_recorded_approval(record):
            return "blocked", "review"
    elif kind not in ("ndxbots", "macro"):
        return "blocked", "invalid"
    if record.get("mode") == "forward_paper" and record.get("account"):
        if state == "active":
            return "active", ""
        if state == "paused":
            return "resume", ""
    initial = "passed" if kind == "vibe_factor" else "configured"
    if state == initial and record["mode"] is None and record["account"] is None:
        return "start", ""
    return "blocked", "invalid"


def _preview(row, now):
    record = desk.get(row["id"])
    if record["revision"] != row["revision"] or record.get("deleted_at"):
        raise desk.StaleRevisionError("changed")
    kind = row["strategy_kind"]
    action, reason = _action(record, kind)
    account = record.get("account") or {}
    capital = account.get("initial_cash", account.get("capital", record["candidate"].get("capital")))
    if kind == "ndxbots" and action == "start":
        from ndxbots.config import load_settings
        capital = float(load_settings().initial_cash)
    mandate = record.get("local_mandate") or {}
    if mandate and action == "resume" and datetime.fromisoformat(mandate["epoch"]) >= now:
        # A repeated clock value must not reactivate an old epoch on resume.
        action, reason = "blocked", "invalid"
    authorized = action == "active" and bool(paper_mandates.eligible(record, now))
    pending = record.get("pending") or {}
    if pending.get("closed"):
        pending = {}
    orders = [o for o in pending.get("orders", []) if o.get("status") in (None, "approved", "awaiting_confirmation")
              and not o.get("outcome")]
    waiting = sum(not o.get("approved_at") for o in orders)
    plans = [p for p in record.get("macro_plans", []) if p["status"] == "pending"]
    notionals = [leg.get("notional") or 0 for leg in (pending.get("plan") or {}).get("legs", [])]
    notionals.extend(o.get("estimated_notional") or 0 for o in orders)
    return dict(row, action=action, reason=reason, entry_paused=bool(record.get("entry_paused")),
                capital=capital, nav=account.get("nav"), positions=len(account.get("positions", account.get("holdings", {}))),
                pending=len(orders) + len(plans), awaiting_confirmation=waiting, largest_leg=max(notionals, default=0),
                authorized=authorized, needs_grant=kind != "macro" and action != "blocked" and not authorized,
                max_usd=mandate.get("max_usd"), allow_short=mandate.get("allow_short", False),
                issued=mandate.get("issued"), expires=mandate.get("expires"))


def preview():
    """Return each assigned trader once, including holds that need individual attention."""
    now = desk._now()
    rows = []
    for row in desk.realtime_records():
        try:
            rows.append(_preview(row, now))
        except _ERRORS:
            rows.append(dict(row, action="blocked", reason="invalid", entry_paused=False, capital=None,
                             nav=None, positions=0, pending=0, awaiting_confirmation=0, largest_leg=0,
                             authorized=False, needs_grant=False, max_usd=None, allow_short=False,
                             issued=None, expires=None))
    return rows


def grant_terms(row, *, max_usd, days, allow_short=False):
    """An explicit new grant may renew but never widen a previous account's scope."""
    short = allow_short and row["strategy_kind"] == "ndxbots"
    if row["issued"] is not None or row["expires"] is not None:
        duration = datetime.fromisoformat(row["expires"]) - datetime.fromisoformat(row["issued"])
        days = min(days, duration.days)
        max_usd = min(max_usd, row["max_usd"])
        short = short and row["allow_short"] is True
    return dict(max_usd=max_usd, days=days, allow_short=short)


def _activate(row):
    key, rev, kind = row["id"], row["revision"], row["strategy_kind"]
    if kind == "macro":
        from . import macro_paper as service
    elif kind == "ndxbots":
        from . import ndxbots_paper_desk as service
    else:
        service = desk
    if row["action"] == "resume":
        return service.resume(key, rev, confirmed=True)
    if kind == "vibe_factor":
        return desk.authorize(key, "forward_paper", rev, confirmed=True)
    return service.start(key, rev, confirmed=True)


def _start(row, grant, terms):
    if row["action"] == "blocked":
        return "blocked", row["reason"]
    status, revision = "unchanged", row["revision"]
    if row["action"] != "active":
        activated = _activate(row)
        revision = activated["revision"]
        status = "started" if row["action"] == "start" else "resumed"
    if grant and row["needs_grant"]:
        try:
            paper_mandates.configure(row["id"], revision, enabled=True, confirmed=True, **grant_terms(row, **terms))
        except _ERRORS:
            # Activation may have committed; a retry must use the fresh active row.
            return "failed", "grant_failed"
        if status == "unchanged":
            status = "granted"
    return status, ""


def start_all(rows, *, confirmed=False, grant=False, max_usd=1000., days=7, allow_short=False):
    """Apply only the reviewed versions, reporting each independent outcome.

    'confirmed' is consent to start/resume paper monitoring. 'grant' is the
    separate explicit approval for new local orders under the displayed caps.
    """
    if confirmed is not True or type(grant) is not bool or type(allow_short) is not bool:
        raise ValueError("confirm_local_paper_start")
    if grant and (type(days) is not int or not 1 <= days <= 90 or
                  type(max_usd) not in (float, int) or not 0 < max_usd <= 1_000_000):
        raise ValueError("confirm_local_paper_limits")
    terms = dict(max_usd=max_usd, days=days, allow_short=allow_short)
    current = {row["id"]: row for row in preview()}
    results = []
    for reviewed in rows:
        key = reviewed["id"]
        row = current.pop(key, None)
        if (not row or type(reviewed.get("revision")) is not int
                or any(row[field] != reviewed.get(field) for field in _BINDING)):
            status, reason = "stale", "changed"
        else:
            try:
                status, reason = _start(row, grant, terms)
            except desk.StaleRevisionError:
                status, reason = "stale", "changed"
            except _ERRORS:
                status, reason = "failed", "recheck"
        results.append(dict(id=key, agent_name=reviewed["agent_name"], status=status, reason=reason))
    return results
