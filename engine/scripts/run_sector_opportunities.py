"""Run a bounded sector research scan or watch the existing collected-news inbox."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--max-usd", type=float, default=1.0)
    parser.add_argument("--budget-period",choices=("run","day"),default="run",help="Persistent spending cap; day means an explicit UTC daily cap")
    parser.add_argument("--max-model-requests",type=int,default=700)
    tracking=parser.add_mutually_exclusive_group()
    tracking.add_argument("--chat-tracking",action="store_true",help="Only reevaluate due registered chat cases using public market sources; never open the private knowledge database")
    tracking.add_argument("--all-tracking",action="store_true",help="Check registered chat and sector conditions together; only due cases are reassessed, under one budget and the approved sector procedures")
    parser.add_argument("--refresh-fundamentals",action="store_true",help="Refresh bounded tracked financial metrics, reusing the six-hour provider cache")
    parser.add_argument("--refresh-news",action="store_true",help="Refresh public Yahoo news for up to two tracked symbols; new evidence requests review, never automatically satisfies qualitative conditions")
    parser.add_argument("--fundamental-symbol",action="append",default=[],help="Explicit additional public symbol; stocks, ETFs, index and futures symbols are supported")
    parser.add_argument("--state-dir", type=Path, default=ROOT / "memory_training/private/sector_service")
    parser.add_argument("--database", type=Path, default=ROOT / "memory_training/private/sector_opportunities.sqlite3")
    parser.add_argument("--knowledge-db", type=Path, default=ROOT / "memory_training/private/knowledge.db")
    parser.add_argument("--news-db", type=Path)
    parser.add_argument("--poll-seconds", type=int, default=60)
    parser.add_argument("--max-polls", type=int, default=1440)
    parser.add_argument("--research-profile", choices=("baseline", "skills_v1", "investment_v2"), default="investment_v2",
                        help="Versioned research procedure; baseline preserves the previous reasoning workflow.")
    parser.add_argument("--research-archive", type=Path, help="Dated imported report/provider JSON archive")
    parser.add_argument("--instrument-catalog", type=Path, help="Explicit as-of instrument catalogue")
    parser.add_argument("--offline-news", action="store_true", help="Use only archived news; do not query Yahoo MCP or web-news search")
    parser.add_argument("--news-query", help="Optional public topic to research with the shared news sources")
    parser.add_argument("--news-symbol", action="append", default=[], help="Optional public Yahoo symbol; repeat at most twice")
    args = parser.parse_args()
    if (not 0 < args.max_usd <= 15 or not 15 <= args.poll_seconds <= 21600 or not 1 <= args.max_polls <= 1440
            or len(args.news_symbol)>2 or len(args.fundamental_symbol)>12 or not 1<=args.max_model_requests<=1000):
        parser.error("Invalid bounded worker settings")
    tracking_mode=args.chat_tracking or args.all_tracking
    if tracking_mode and args.research_profile!="investment_v2":
        parser.error("Tracking requires --research-profile investment_v2")
    if args.refresh_news and args.offline_news:
        parser.error("--refresh-news and --offline-news cannot be combined")
    from early_winter.sector_service import (SectorModel, configured_key, dispatch_inbox,bounded_worker_budget,
        refresh_tracked_fundamentals,run_public_chat_tracking_check,tracked_instrument_symbols,
        tracked_instrument_catalog,refresh_tracked_news,run_all_tracking_check)
    from early_winter.sector_opportunities import OpportunityStore
    from early_winter.sector_pricing import fetch_sector_prices, price_context, record_matured_reviews
    from early_winter.workbench.research_api import write_json
    from early_winter_news.paths import data_dir
    news = args.news_db or data_dir(ROOT / "modules/news") / "news.sqlite3"
    catalog = json.loads(args.instrument_catalog.read_text(encoding="utf-8")) if args.instrument_catalog else None
    archive=args.research_archive or (args.state_dir/"market_archive" if tracking_mode else ROOT/"memory_training/private/investment_reports")
    budget=model=None
    with OpportunityStore(args.database) as store:
        for _ in range(args.max_polls if args.watch else 1):
            if (args.state_dir / "stop").exists():
                break
            now = datetime.now(timezone.utc).isoformat()
            current_budget=bounded_worker_budget(args.state_dir,as_of=now,max_usd=args.max_usd,
                max_requests=args.max_model_requests,period=args.budget_period)
            if budget is None or current_budget.path!=budget.path:
                budget=current_budget
                model=SectorModel(configured_key(),budget,args.state_dir/"requests",profile=args.research_profile)
            active_catalog=tracked_instrument_catalog(store,as_of=now,catalog=catalog,chat_only=args.chat_tracking)
            fundamental={}
            if args.refresh_fundamentals:
                fundamental=refresh_tracked_fundamentals(store,as_of=now,
                    symbols=tuple(args.fundamental_symbol or args.news_symbol),chat_only=args.chat_tracking,
                    cache_dir=args.state_dir/"fundamentals",archive_dir=archive,catalog=active_catalog)
                now=datetime.now(timezone.utc).isoformat()
            news_evidence={}
            if args.refresh_news:
                news_evidence=refresh_tracked_news(store,as_of=now,symbols=tuple(args.news_symbol),
                    archive_dir=archive,cache_dir=args.state_dir/"news",chat_only=args.chat_tracking)
                now=datetime.now(timezone.utc).isoformat()
            pricing_catalog=active_catalog
            if tracking_mode:
                from early_winter.investment_data import eligible_instruments
                tracked=set(tracked_instrument_symbols(store,as_of=now,chat_only=args.chat_tracking))
                pricing_catalog=[r for r in eligible_instruments(now,active_catalog) if r["symbol"] in tracked]
            if args.research_profile == "investment_v2":
                from early_winter.investment_data import fetch_investment_prices, instrument_price_context
                prices, errors = fetch_investment_prices(args.state_dir / "prices", as_of=now, catalog=pricing_catalog) if not tracking_mode or pricing_catalog else ({},[])
                now=datetime.now(timezone.utc).isoformat()
                pricing = instrument_price_context(prices, now, catalog=pricing_catalog)
            else:
                prices, errors = fetch_sector_prices(args.state_dir / "prices", now=now)
                pricing = price_context(prices, now)
            reviewed = 0 if tracking_mode else record_matured_reviews(store, prices, as_of=now)
            if args.all_tracking:
                result=run_all_tracking_check(store,model=model,knowledge_db=args.knowledge_db,as_of=now,pricing=pricing,
                    fundamental_evidence=fundamental,news_evidence=news_evidence,research_archive=archive,instrument_catalog=active_catalog)
            elif args.chat_tracking:
                result=run_public_chat_tracking_check(store,model=model,as_of=now,pricing=pricing,
                    fundamental_evidence=fundamental,news_evidence=news_evidence,research_archive=archive,instrument_catalog=active_catalog)
            else:
                result = dispatch_inbox(news_db=news, knowledge_db=args.knowledge_db,
                    store=store, model=model, as_of=now, pricing=pricing,
                    research_profile=args.research_profile, research_archive=archive,
                    instrument_catalog=active_catalog, live_news=not args.offline_news and not args.refresh_news,
                    news_query=args.news_query, news_symbols=tuple(args.news_symbol),fundamental_evidence=fundamental)
            report={"status": result["status"], "as_of": now,"public_chat_only":args.chat_tracking,"all_registered_tracking":args.all_tracking,
                "candidates": len(result.get("candidates", [])), "budget": budget.summary(),
                "budget_period":args.budget_period,"budget_path":str(budget.path),
                "price_gaps": errors, "matured_reviews": reviewed,
                "fundamentals":{k:fundamental.get(k) for k in ("status","requested_symbols","deferred_symbols","coverage","diagnostics")},
                "news_refresh":{k:news_evidence.get(k) for k in ("status","requested_symbols","deferred_symbols","live_fetch_performed","provider_status","paid_search_enabled")},
                "condition_checks": len(result.get("condition_checks", [])),
                "evaluated_case_count":result.get("evaluated_case_count"),
                "evaluated_condition_count":result.get("evaluated_condition_count"),
                "due_review_count":result.get("due_review_count",len(result.get("condition_checks",[]))),
                "tracking_results":result.get("tracking_results",[]),
                "public_evidence_checks":[{k:r.get(k) for k in ("case_id","version","pending_check_ids","source_ids","due_reasons")}
                    for r in result.get("public_evidence_checks",[])],
                "news_queries":result.get("news_retrieval", []),
                "next_check_at":(datetime.now(timezone.utc)+timedelta(seconds=args.poll_seconds)).isoformat() if args.watch else None,
                "recommendations": [{k:c.get(k) for k in ("title","investment_view","action","proxy","review_at")} for c in result.get("candidates",[])]}
            write_json(args.state_dir/"last_check.json",report)
            print(json.dumps(report, ensure_ascii=False), flush=True)
            if result["status"] in {"failed", "started_unresolved"}:
                raise RuntimeError("Research failed; inspect preserved receipt before continuing")
            if not args.watch:
                break
            deadline=time.monotonic()+args.poll_seconds
            while time.monotonic()<deadline and not (args.state_dir/"stop").exists():
                time.sleep(min(5,max(0,deadline-time.monotonic())))


if __name__ == "__main__":
    if hasattr(sys.stdout,"reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as exc:
        print(json.dumps({"status": "stopped", "error_type": type(exc).__name__,
                          "notice": "No automatic retry. Inspect saved request receipts."}))
        raise SystemExit(1)
