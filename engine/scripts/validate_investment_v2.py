"""Bounded actual-model behavioral demonstration using clearly synthetic evidence.

This is not a historical return backtest. The real method knowledge and adapted
skills run through the real model adapter, immutable ledger and condition engine.
No existing production ledger, stopped replay or trading account is modified.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "tests")]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Explicitly enable up to three paid model requests, shared US$1 cap")
    parser.add_argument("--case", choices=("lifecycle", "raw-inbox"), default="lifecycle")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--knowledge-db", type=Path, default=ROOT / "memory_training/private/knowledge.db")
    args = parser.parse_args()
    if not args.live:
        parser.error("Use unittest for offline validation; --live explicitly enables this bounded demonstration")
    from early_winter.sector_service import SectorModel, configured_key
    from early_winter.sector_opportunities import OpportunityStore, run_cycle
    from early_winter.sector_knowledge import build_method_context, validate_method_context
    from early_winter.sector_conditions import collect_due_reviews, condition_history
    from early_winter.investment_data import instrument_price_context, price_observations
    from early_winter.workbench.research_api import Budget, write_json
    from test_investment_advice import CATALOG, prices

    folder = args.output.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    budget = Budget(folder / "budget.json", max_usd=0.68 if args.case=="raw-inbox" else 1.0,
        max_requests=1 if args.case=="raw-inbox" else 3, timeout_seconds=900)
    model = SectorModel(configured_key(), budget, folder / "requests", profile="investment_v2")
    base = {"id":"SIM-SURVEY-1", "title":"SYNTHETIC CASE: industrial demand and costs",
        "text":"SYNTHETIC TEST INPUT, NOT REAL MARKET DATA. Industrial orders index rose from 49 to 56; 70 of 100 surveyed manufacturers report volume growth. Backlog cancellations fell, delivery lead times normalized, and input costs declined. The benchmark industrial-sector survey is broad, not a single issuer. Orders-to-revenue conversion remains the key uncertainty. Other supplied sectors have no equivalent confirmation. This does not establish fair value or analyst consensus.",
        "url":"https://example.com/synthetic/industrial-survey", "published_at":"2022-02-27T12:00:00Z",
        "available_at":"2022-02-27T12:00:00Z", "scope":"sector", "sector":"industrials",
        "entities":["Synthetic broad industry survey"], "provenance_status":"attributed_summary",
        "provenance":"Explicit synthetic behavioral test fixture; financial claims are invented for this test."}
    counter = {**base,"id":"SIM-COUNTER-1","url":"https://example.com/synthetic/cost-risk",
        "title":"SYNTHETIC CASE: counterevidence", "text":"SYNTHETIC TEST INPUT. Wage costs remain elevated; some orders can be delayed. There is no verified sector consensus EPS or valuation series in this fixture. Lower input costs improve the operating mechanism but do not guarantee investment return. The price ceiling comes from the simulated mandate, not a fair-value estimate."}
    stages = [("waiting", "2022-03-01T00:00:00Z", "2022-02-28",100,56),
              ("entry_condition_met", "2022-03-03T00:00:00Z", "2022-03-02",94,56),
              ("thesis_deterioration", "2022-03-10T00:00:00Z", "2022-03-09",92,44)]
    if args.case == "raw-inbox":
        base.update(scope="unknown", sector="unclassified", entities=[])
        counter.update(scope="unknown", sector="unclassified", entities=[])
        stages = [("raw_inbox_without_sector_tags", "2022-03-01T00:00:00Z", "2022-02-28",94,56)]
    result = {"kind":"synthetic_actual_model_behavioral_test", "created_at":datetime.now(timezone.utc).isoformat(),
        "model":"gpt-6.1-sol", "not_performance_backtest":True, "stages":[]}
    with OpportunityStore(folder / "ledger.sqlite3") as store:
        for label, as_of, session, close, orders in stages:
            news = [base,counter]
            if orders == 44:
                news.append({**base,"id":"SIM-SURVEY-2", "published_at":session+"T12:00:00Z", "available_at":session+"T12:00:00Z",
                    "title":"SYNTHETIC CASE: broad orders reversal", "url":"https://example.com/synthetic/reversal",
                    "text":"SYNTHETIC TEST INPUT. The broad industrial orders index fell to 44 from56; 70 of100 firms now report cancellation increases. Input-cost relief has reversed. This contradicts the original orders-to-cash mechanism. No fresh evidence indicates imminent recovery. Do not interpret the lower ETF price alone as improved business value."})
            series=prices(close,session)
            pricing=instrument_price_context(series,as_of,CATALOG)
            obs=price_observations(series,as_of,CATALOG)
            sid="SIM-SURVEY-2" if orders==44 else "SIM-SURVEY-1"
            stamp=session+"T12:00:00Z" if orders==44 else base["available_at"]
            obs.append({"metric":"orders_index","subject":"industrial-survey","unit":"index", "value":orders,
                "as_of":stamp,"available_at":stamp,"source_id":sid})
            due=collect_due_reviews(store,obs,as_of,{r["id"] for r in news}|{p["id"] for p in pricing.values()})
            case_map={c["case_id"]:c for c in store.latest(as_of)}
            due=[{**r,"sector":case_map[r["case_id"]]["sector"],"topic_key":case_map[r["case_id"]]["topic_key"]} for r in due]
            methods=build_method_context(args.knowledge_db,as_of=as_of,mode="current_method_transfer")
            cycle=run_cycle(news,as_of,model,methods,store,pricing=pricing, instrument_catalog=CATALOG,
                observations=obs,due_reviews=due,max_followups=0,research_profile="investment_v2",
                method_validator=lambda ctx:validate_method_context(ctx,db_path=args.knowledge_db),
                portfolio_context={"simulation":True,"mandate":"Synthetic policy: no initial XLI entry above a close of95 USD. This ceiling is an entry constraint, not an estimated intrinsic value. Consider phased allocation only when the industrial thesis still holds. Use the supplied orders_index observation for fundamental monitoring when useful. Select the action yourself based on available evidence; no action or outcome is prescribed."})
            result["stages"].append({"label":label,"inputs":{"close":close,"orders_index":orders},"result":cycle})
            result["budget"]=budget.summary()
            write_json(folder/"result.json",result)
            print(json.dumps({"stage":label,"status":cycle["status"],"errors":cycle.get("errors"),
                "candidates":[{k:c.get(k) for k in ("case_id","investment_view","thesis_status","action","intended_action","actionability_reasons")} for c in cycle.get("candidates",[])],
                "budget":result["budget"]},ensure_ascii=False),flush=True)
            if cycle["status"]!="completed":
                break
        result["histories"]={c["case_id"]:{"revisions":store.history(c["case_id"]),"conditions":condition_history(store,c["case_id"])} for c in store.latest()}
        result["budget"]=budget.summary()
        write_json(folder/"result.json",result)
    return 0 if len(result["stages"])==len(stages) and all(s["result"]["status"]=="completed" for s in result["stages"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
