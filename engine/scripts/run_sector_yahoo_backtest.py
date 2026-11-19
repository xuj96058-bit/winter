"""Separate monthly Yahoo supplement using the original experiment's budget.

The original runner, runtime, protocol and cohort remain unchanged. This entry
point calls their helpers explicitly; it does not patch module globals. Only
the original budget.json can reserve or settle API spending.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from scripts import run_sector_skill_backtest as base
from early_winter.workbench.research_api import Budget, write_json

SHARED_LIMITS = {"max_usd": 15.0, "max_requests": 200, "timeout_seconds": 14400}


def build_monthly_events(news):
    """Predefined calendar; trigger only sources first available since last review."""
    events = []
    previous = datetime(2024, 12, 16, 23, tzinfo=timezone.utc)
    for month in range(1, 13):
        cutoff = datetime(2025, month, 16, 23, tzinfo=timezone.utc)
        trigger_ids = sorted(item["id"] for item in news
            if previous < max(base.timestamp(item["published_at"]), base.timestamp(item["available_at"])) <= cutoff)
        events.append({"as_of": cutoff.isoformat(), "trigger_ids": trigger_ids, "monthly_review": True})
        previous = cutoff
    return events


def runtime_hashes():
    return {**base.runtime_hashes(), "scripts/run_sector_yahoo_backtest.py": base.sha(__file__)}


def original_protocol(args):
    original = args.original_run.resolve()
    out = args.out.resolve()
    if out == original or original in out.parents or out in original.parents:
        raise ValueError("Supplement output must be separate from the original run")
    plan = base.read(original / "protocol.json")
    if base.digest({k: v for k, v in plan.items() if k != "protocol_sha256"}) != plan["protocol_sha256"]:
        raise ValueError("Original protocol changed")
    if base.runtime_hashes() != plan["runtime_hashes"]:
        raise ValueError("Original frozen runtime changed")
    if (plan["api_budget_usd"], plan["api_request_limit"], plan["timeout_seconds"]) != (15, 200, 14400):
        raise ValueError("Unexpected original shared budget limits")
    return plan


def validate_cohort(news, original_news):
    old = {n["id"]: n for n in original_news}
    current = {n["id"]: n for n in news}
    if len(old) != 63 or len(news) != 87 or len(current) != len(news):
        raise ValueError("Expected unchanged original63 plus24 distinct Yahoo articles")
    if any(sid not in current or base.digest(current[sid]) != base.digest(row) for sid, row in old.items()):
        raise ValueError("Original news rows must remain unchanged in the supplement")
    extra = [row for sid, row in current.items() if sid not in old]
    months = Counter()
    for row in extra:
        host = (urlsplit(row["url"]).hostname or "").lower()
        if host != "finance.yahoo.com" and not host.endswith(".finance.yahoo.com"):
            raise ValueError("Additional article must use a Yahoo Finance source URL")
        published = base.timestamp(row["published_at"])
        available = base.timestamp(row["available_at"])
        if published.year != 2025 or available < published:
            raise ValueError("Invalid Yahoo source publication or availability")
        cutoff = datetime(2025, published.month, 16, 23, tzinfo=timezone.utc)
        if available > cutoff:
            raise ValueError("Yahoo article is unavailable at its fixed monthly review")
        months[published.strftime("%Y-%m")] += 1
    if dict(months) != {f"2025-{m:02}": 2 for m in range(1, 13)}:
        raise ValueError("The supplement requires two Yahoo articles per month")
    return {"original_sources": len(old), "yahoo_sources": len(extra),
            "yahoo_by_publication_month": dict(sorted(months.items())),
            "yahoo_source_ids": sorted(row["id"] for row in extra)}


def prepare(args):
    original = original_protocol(args)
    original_data = Path(original["data_dir"])
    if base.sha(original_data / "news.json") != original["data_hashes"]["news.json"]:
        raise ValueError("Original frozen news changed")
    news = base.read(args.data_dir / "news.json")
    cohort = validate_cohort(news, base.read(original_data / "news.json"))
    if base.sha(args.data_dir / "prices_flat.json") != original["data_hashes"]["prices_flat.json"]:
        raise ValueError("Supplement must use the original frozen prices")
    selections = sorted(args.data_dir.glob("selection_plan*.json"))
    if not selections:
        raise ValueError("Freeze a selection_plan*.json before preparing the supplement")
    selection_hashes = {path.name: base.sha(path) for path in selections}
    # The base prepares the same method snapshot and input validation. Its
    # provisional event calendar is replaced before any paid request is allowed.
    with redirect_stdout(io.StringIO()):
        base.prepare(args)
    plan = base.read(args.out / "protocol.json")
    plan.update(
        events=build_monthly_events(news), runtime_hashes=runtime_hashes(),
        cohort_label="original63_plus24_yahoo_monthly_supplement",
        cohort=cohort, selection_plan_hashes=selection_hashes,
        original_run=str(args.original_run.resolve()),
        original_protocol_sha256=original["protocol_sha256"],
        shared_budget_path=str((args.original_run / "budget.json").resolve()),
        decision_schedule="Twelve fixed reviews at 23:00UTC on the16th of each2025month; every review covers all11sectors.",
        news_selection="Unchanged original63 plus exactly2 Yahoo Finance articles per publication month, available by that month's review; selected and frozen before supplement calls.",
    )
    plan["limitations"] = [
        item.replace("preselected official-announcement cohort", "preselected original-announcement plus Yahoo-news cohort")
        for item in plan["limitations"]]
    plan["limitations"] += [
        "This separate developmental supplement was added at the user's request during the original run; it is not an independent heldout evaluation or a return-based selection exercise.",
        "Only12 fixed monthly decisions are made. Late-month news waits until the next review; news after December16 cannot affect decisions, while holdings are marked at year-end.",
        "Comparison across this supplement and the original changes both the news cohort and calendar, so it does not isolate a Yahoo-news causal effect.",
        "No new API allowance is created: all original and supplement requests use the sameUSD15/200-request/4-hour budget ledger and start time.",
    ]
    plan["protocol_sha256"] = base.digest({k: v for k, v in plan.items() if k != "protocol_sha256"})
    write_json(args.out / "protocol.json", plan)
    print(json.dumps({"status": "prepared", "events_per_profile": 12, "news": len(news),
                      "shared_budget_path": plan["shared_budget_path"], "protocol_sha256": plan["protocol_sha256"]}), flush=True)


def load_sealed(args):
    original = original_protocol(args)
    plan = base.read(args.out / "protocol.json")
    if base.digest({k: v for k, v in plan.items() if k != "protocol_sha256"}) != plan["protocol_sha256"]:
        raise ValueError("Supplement protocol changed")
    if plan["original_protocol_sha256"] != original["protocol_sha256"]:
        raise ValueError("Supplement belongs to a different original protocol")
    if (Path(plan["original_run"]).resolve() != args.original_run.resolve()
            or Path(plan["data_dir"]).resolve() != args.data_dir.resolve()
            or Path(plan["shared_budget_path"]).resolve() != (args.original_run / "budget.json").resolve()):
        raise ValueError("Supplement path identity changed")
    if plan["runtime_hashes"] != runtime_hashes():
        raise ValueError("Supplement runtime changed after freeze")
    for name, expected in {**plan["data_hashes"], **plan["selection_plan_hashes"]}.items():
        if base.sha(args.data_dir / name) != expected:
            raise ValueError("Supplement frozen data or selection rules changed")
    methods = base.read(args.out / "methods.json")
    if base.digest(methods) != plan["methods_sha256"]:
        raise ValueError("Frozen methods changed")
    base.validate_method_context(methods, db_path=plan["knowledge_db"])
    return plan, methods, base.read(args.data_dir / "news.json"), base.read(args.data_dir / "prices_flat.json")


def shared_budget(args, plan, *, require_completed):
    """The sole budget factory; never creates a supplement spending allowance."""
    original = original_protocol(args)
    expected = (args.original_run / "budget.json").resolve()
    if Path(plan["shared_budget_path"]).resolve() != expected or not expected.is_file():
        raise ValueError("Existing original shared budget is required")
    if (args.out / "budget.json").exists():
        raise ValueError("A second budget ledger is not permitted in supplement output")
    if require_completed:
        comparison = base.read(args.original_run / "comparison.json")
        if (comparison.get("status") != "completed"
                or comparison.get("protocol", {}).get("protocol_sha256") != original["protocol_sha256"]):
            raise ValueError("Finish the original paired experiment before running the supplement")
    budget = Budget(expected, **SHARED_LIMITS)
    summary = budget.summary()
    if require_completed and summary["unknown_requests"]:
        raise ValueError("Unsettled shared request: preserve ledger and do not retry")
    return budget


def validate_start_receipt(receipt, plan, state):
    count = receipt.get("requests_before")
    if type(count) is not int or not 0 <= count <= len(state["entries"]):
        raise ValueError("Invalid supplement start request count")
    prefix = state["entries"][:count]
    if (receipt.get("receipt_sha256") != base.digest({k: v for k, v in receipt.items() if k != "receipt_sha256"})
            or receipt["protocol_sha256"] != plan["protocol_sha256"]
            or receipt["original_protocol_sha256"] != plan["original_protocol_sha256"]
            or receipt["shared_budget_path"] != plan["shared_budget_path"]
            or [entry["id"] for entry in prefix] != receipt["entry_ids_before"]
            or sum(entry["charged_upper_usd"] for entry in prefix) != receipt["cost_before_usd"]):
        raise ValueError("Supplement start receipt or original budget lineage changed")
    return receipt


def start_receipt(args, plan, budget):
    path = args.out / "supplement_start.json"
    state = base.read(args.original_run / "budget.json")
    entry_ids = [entry["id"] for entry in state["entries"]]
    if path.exists():
        return validate_start_receipt(base.read(path), plan, state)
    summary = budget.summary()
    if summary["unknown_requests"]:
        raise ValueError("Cannot start with unresolved shared spending")
    receipt = {"started_at": datetime.now(timezone.utc).isoformat(),
        "protocol_sha256": plan["protocol_sha256"], "original_protocol_sha256": plan["original_protocol_sha256"],
        "shared_budget_path": plan["shared_budget_path"], "entry_ids_before": entry_ids,
        "requests_before": len(entry_ids), "cost_before_usd": summary["estimated_upper_usd"]}
    receipt["receipt_sha256"] = base.digest(receipt)
    write_json(path, receipt)
    return receipt


def budget_report(args, plan, budget):
    summary = budget.summary()
    path = args.out / "supplement_start.json"
    start = validate_start_receipt(base.read(path), plan, base.read(args.original_run / "budget.json")) if path.exists() else None
    return {**summary, "shared_budget_path": plan["shared_budget_path"],
            "cost_before_usd": start["cost_before_usd"] if start else None,
            "incremental_cost_usd": summary["estimated_upper_usd"] - start["cost_before_usd"] if start else None,
            "incremental_requests": summary["requests"] - start["requests_before"] if start else None,
            "cost_scope": "Total original-plus-supplement conservative token estimate; incremental cost since supplement start, not provider billing."}


def run(args):
    plan, methods, news, prices = load_sealed(args)
    budget = shared_budget(args, plan, require_completed=True)
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise ValueError("Explicitly authorized process OPENAI_API_KEY required")
    histories = {p: base.read(args.out / p / "cycles.json") if (args.out / p / "cycles.json").exists() else [] for p in base.PROFILES}
    if any(c["status"] != "completed" for history in histories.values() for c in history):
        raise ValueError("Failed cycle requires review; no automatic paid retry")
    start_receipt(args, plan, budget)
    try:
        for index, event in enumerate(plan["events"], 1):
            done = {p: next((c for c in histories[p] if c["as_of"] == event["as_of"]), None) for p in base.PROFILES}
            for profile in base.PROFILES:
                if done[profile] is not None:
                    continue
                folder = args.out / profile
                model = base.SectorModel(key, budget, folder / "requests", profile=profile, model=plan["model"])
                account = base.account_context(prices, histories[profile], event["as_of"])
                news_rows = base.news_at(news, event)
                pricing = base.prices_at(prices, event["as_of"])
                write_json(folder / "inputs" / (event["as_of"][:10] + ".json"),
                    {"as_of": event["as_of"], "news_ids": sorted(n["id"] for n in news_rows),
                     "news_sha256": base.digest(news_rows), "pricing": pricing, "portfolio": account})
                with base.OpportunityStore(folder / "opportunities.sqlite3") as store:
                    result = base.run_cycle(news_rows, event["as_of"], model, methods, store,
                        pricing=pricing, max_followups=0, monthly_review=True,
                        method_validator=lambda c: base.validate_method_context(c, db_path=plan["knowledge_db"]),
                        research_profile=profile, portfolio_context=account)
                histories[profile].append(result)
                write_json(folder / "cycles.json", histories[profile])
                done[profile] = result
                if result["status"] != "completed" or budget.summary()["unknown_requests"]:
                    raise RuntimeError("Stopped on failed or unresolved cycle; paid retries disabled")
            progress = {"event": index, "event_count": 12, "as_of": event["as_of"],
                "statuses": {p: done[p]["status"] for p in base.PROFILES},
                "directions": {p: dict(Counter(c["direction"] for c in done[p].get("candidates", []))) for p in base.PROFILES},
                "budget": budget_report(args, plan, budget)}
            write_json(args.out / "progress.json", progress)
            print(json.dumps(progress, ensure_ascii=True), flush=True)
    finally:
        write_json(args.out / "shared_budget_snapshot.json", budget_report(args, plan, budget))
    return report(args)


def report(args):
    from early_winter.sector_backtest import simulate_portfolio, buy_and_hold_benchmark
    plan, methods, news, prices = load_sealed(args)
    budget = shared_budget(args, plan, require_completed=False)
    profiles = {}
    for profile in base.PROFILES:
        path = args.out / profile / "cycles.json"
        cycles = base.read(path) if path.exists() else []
        portfolio = simulate_portfolio(prices, cycles)
        candidates = [case for cycle in cycles for case in cycle.get("candidates", [])]
        profiles[profile] = {"cycles": len(cycles), "completed_cycles": sum(c["status"] == "completed" for c in cycles),
            "directions": dict(Counter(c["direction"] for c in candidates)),
            "fundamental_directions": dict(Counter(c.get("fundamental_direction", "not_recorded") for c in candidates)),
            "gate_reasons": dict(Counter(g for c in candidates for g in c.get("gate_reasons", []))), "portfolio": portfolio}
        write_json(args.out / profile / "portfolio.json", portfolio)
    audit = base.audit_receipts(args.out)
    cost = budget_report(args, plan, budget)
    result = {"protocol": plan,
        "status": "completed" if all(p["completed_cycles"] == 12 for p in profiles.values()) and audit["passed"] else "incomplete",
        "profiles": profiles, "benchmark": buy_and_hold_benchmark(prices, "SPY"),
        "temporal_audit": audit, "budget": cost}
    write_json(args.out / "shared_budget_snapshot.json", cost)
    write_json(args.out / "comparison.json", result)
    print(json.dumps({"status": result["status"], "profiles": {p: {"cycles": v["completed_cycles"],
        "directions": v["directions"], "nav": v["portfolio"]["nav"]} for p, v in profiles.items()},
        "audit": audit, "budget": cost}, ensure_ascii=True), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run", "report"))
    parser.add_argument("--original-run", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--knowledge-db", type=Path, default=ROOT / "memory_training/private/knowledge.db")
    args = parser.parse_args()
    {"prepare": prepare, "run": run, "report": report}[args.command](args)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(json.dumps({"status": "stopped", "error_type": type(error).__name__,
                          "notice": "Inspect retained receipts; original shared budget preserved and paid retries disabled."}), flush=True)
        raise SystemExit(1)
