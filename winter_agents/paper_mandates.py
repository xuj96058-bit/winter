"""Opt-in authorization of newly created virtual orders, bound to one local account."""
from datetime import datetime, timedelta
import math

from . import vibe_paper_desk as desk, vibe_paper_quotes as calendar


def _kind(r):
    # Legacy Vibe ledgers predate strategy_kind. Match the desk's default.
    return r.get("strategy_kind", "vibe_factor")


def _eligibility(r):
    if (r.get("mode") != "forward_paper" or _kind(r) not in ("ndxbots", "vibe_factor")
            or r.get("risk_supervision", True) is not True or r.get("safety_lock")
            or r.get("supervision_block_reason") or r.get("end_after_fill") or r.get("deleted_at")
            or r["state"] != "active" or not r.get("account") or r["candidate"]["id"] != r["account"]["strategy_id"]):
        return False
    return True


def invalidate(r, now):
    """Cancel only automatic authority. Preserve manual and already-effective Vibe orders."""
    r.pop("local_mandate", None)
    for order in (r.get("pending") or {}).get("orders", []):
        if not order.get("paper_authority"):
            continue
        if order.get("status") == "approved":
            order.update(status="expired", reason="paper_mandate_changed")
        elif "status" not in order and now < calendar.opens(order["trade_date"]):
            order["approved_at"] = None
            order.pop("paper_authority")
            order.pop("paper_max_usd", None)
            order["id"] = desk._hash({k: v for k, v in order.items() if k not in ("id", "approved_at")})


def configure(key, revision, *, enabled, days=7, max_usd=1000, confirmed=False, allow_short=False):
    if type(enabled) is not bool or type(allow_short) is not bool:
        raise ValueError("invalid_paper_mode")
    if enabled and (confirmed is not True or type(days) is not int or not 1 <= days <= 90
                    or type(max_usd) not in (int, float) or not 0 < max_usd <= 1_000_000):
        raise ValueError("confirm_local_paper_limits")

    def save(r, conn):
        if _kind(r) not in ("ndxbots", "vibe_factor") or r["mode"] != "forward_paper":
            raise ValueError("unsupported_local_account")
        now = desk._now()
        invalidate(r, now)
        if enabled:
            if not _eligibility(r) or not desk._is_realtime_account(r, conn):
                raise ValueError("active_supervised_paper_account_required")
            if _kind(r) == "vibe_factor":
                if allow_short:
                    raise ValueError("vibe_long_only")
                desk._verify_forward(r)
                if desk.forward_risk_notice(r["candidate"]):
                    raise ValueError("risk_recheck_required")
            else:
                from .ndxbots_paper_desk import _native
                _native(r)
            r["local_mandate"] = dict(account=r["id"], version=r["candidate"]["id"],
                issued=now.isoformat(), expires=(now+timedelta(days=days)).isoformat(),
                max_usd=max_usd, allow_short=allow_short, epoch=r.get("resume_at") or r["authorized_at"])
        desk._event(r, "local_paper_enabled" if enabled else "local_paper_disabled",
                    "僅適用新產生的本機模擬委託。" if enabled else "已撤銷自動模擬授權。")
    return desk._commit(key, revision, {"active"} if enabled else {"active","paused","stopped","completed"}, save)


def eligible(r, now):
    m = r.get("local_mandate")
    if not m or not _eligibility(r):
        return None
    if (m["account"] == r["id"] and m["version"] == r["candidate"]["id"]
            and m["epoch"] == (r.get("resume_at") or r["authorized_at"])
            and datetime.fromisoformat(m["issued"]) <= now < datetime.fromisoformat(m["expires"])):
        return m


def apply(r, order, now):
    """Only invoked once at proposal creation. Never convert an outstanding manual order."""
    m = eligible(r, now)
    if not m or order.get("approved_at") or order.get("paper_authority"):
        return
    if _kind(r) == "ndxbots":
        if (order["status"] != "awaiting_confirmation" or order["created_at"] != now.isoformat()
                or order["account_id"] != r["id"] or order["strategy_id"] != m["version"]):
            return
        price = order["limit_price"] or order["sizing_price"]
        amount = order["quantity"] * price
        if order["action"] == "entry" and order["side"] == "SELL" and not m["allow_short"]:
            return
    else:
        if (order["account"] != r["id"] or order["version"] != m["version"]
                or not now < calendar.opens(order["trade_date"]) < datetime.fromisoformat(m["expires"])):
            return
        amount = order["estimated_notional"]
    if not math.isfinite(amount) or not 0 < amount <= m["max_usd"]:
        return
    order["paper_authority"] = desk._hash(m)
    if _kind(r) == "vibe_factor":
        # The open can take effect before the daily ledger settles. Preserve the cap
        # signed with the order even after a post-open mandate change.
        order["paper_max_usd"] = m["max_usd"]
    order["id"] = desk._hash({k:v for k,v in order.items() if k not in ("id","status","approved_at")})
    if "status" in order:
        order["status"] = "approved"
    order["approved_at"] = now.isoformat()


def fill_allowed(r, order, price, at):
    if not order.get("paper_authority"):
        return True
    if _kind(r) == "vibe_factor":
        return 0 < order["shares"] * price <= order.get("paper_max_usd", 0)
    m = eligible(r, at)
    return bool(m and desk._hash(m) == order["paper_authority"] and
                (order["action"] != "entry" or order["side"] != "SELL" or m["allow_short"] is True) and
                0 < order["quantity"] * price <= m["max_usd"])
