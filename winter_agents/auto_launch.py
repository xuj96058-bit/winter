"""Launch reviewed local paper traders and their research schedules in one action.

No broker, historical run, independent experiment or strategy approval belongs
to this batch. Each subsystem owns its writes and reports its own outcome.
"""
import sqlite3

from . import background_mandate, research_budget, trader_batch

DAILY = "/api/v1/research/daily-news"
ERRORS = (OSError, RuntimeError, ValueError, TypeError, KeyError, sqlite3.Error)


def read_service(api, path):
    try:
        result = api(path)
        return result if isinstance(result, dict) else {}
    except ERRORS:
        return {}


def _research_options():
    return dict(task=research_budget.task_limit(), daily=research_budget.DAILY_LIMIT_USD)


def preview(api):
    """Keep only display data in the callback, never connection secrets."""
    rows = trader_batch.preview()
    has_macro = any(r["strategy_kind"] == "macro" and r["action"] != "blocked" for r in rows)
    cloud = background_mandate.status() if has_macro else {"state": "unused"}
    return dict(rows=rows,
                collection=read_service(api, DAILY), health=read_service(api, "/api/health"),
                cloud=cloud, budget=_research_options() if has_macro else {})


def _enable(api, path, reviewed):
    if type(reviewed) is not bool:
        return "unavailable"
    # A deliberate pause in another tab takes precedence over a stale view.
    state = api(path)
    if not isinstance(state, dict) or type(state.get("enabled")) is not bool:
        return "unavailable"
    if state["enabled"]:
        return "unchanged"
    if reviewed:
        return "changed"
    return "enabled" if api(path, {"enabled": True}).get("enabled") is True else "failed"


def _cloud(plan, approve, grant_cloud):
    previous = plan["cloud"]
    current = background_mandate.status()
    if current.get("state") == "authorized":
        return "unchanged"
    if not approve or grant_cloud is None:
        return "approval"
    if previous != current or plan["budget"] != _research_options():
        return "changed"
    if current.get("state") not in ("off", "expired", "budget_changed"):
        return "unavailable"
    result = grant_cloud()
    return "enabled" if result.get("state") == "authorized" else "failed"


def launch(api, plan, *, confirmed=False, cloud_consent=False, grant_cloud=None,
           max_usd=1000., days=7, allow_short=False):
    """Never issue a second run request or widen a valid grant on retry."""
    if confirmed is not True or type(cloud_consent) is not bool or type(allow_short) is not bool:
        raise ValueError("confirm_batch")
    if (type(days) is not int or not 1 <= days <= 90 or type(max_usd) not in (float, int)
            or not 1 <= max_usd <= 1_000_000):
        raise ValueError("invalid_batch_limits")
    results = {}
    try:
        results["collection"] = _enable(api, DAILY, plan["collection"].get("enabled"))
    except ERRORS:
        results["collection"] = "failed"

    rows = list(plan["rows"])
    if plan["cloud"]["state"] != "unused":
        try:
            # Never persist paid access on behalf of a removed or changed trader.
            reviewed = {r["id"]: r["revision"] for r in rows
                        if r["strategy_kind"] == "macro" and r["action"] != "blocked"}
            valid = any(r["strategy_kind"] == "macro" and r["action"] != "blocked"
                        and reviewed.get(r["id"]) == r["revision"] for r in trader_batch.preview())
            results["cloud"] = _cloud(plan, cloud_consent, grant_cloud) if valid else "changed"
        except ERRORS:
            results["cloud"] = "failed"
    outcomes, eligible = [], []
    for row in rows:
        if (row["strategy_kind"] == "macro" and row["action"] != "blocked"
                and results.get("cloud") not in ("enabled", "unchanged")):
            outcomes.append(dict(id=row["id"], agent_name=row["agent_name"],
                                 status="blocked", reason="cloud"))
        else:
            eligible.append(row)
    try:
        outcomes.extend(trader_batch.start_all(eligible, confirmed=True, grant=True,
                                               max_usd=max_usd, days=days, allow_short=allow_short))
    except ERRORS:
        outcomes.extend(dict(id=r["id"], agent_name=r["agent_name"], status="failed", reason="recheck")
                        for r in eligible)
    return dict(services=results, traders=outcomes)
