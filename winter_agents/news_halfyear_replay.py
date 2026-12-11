"""Point-in-time replay of Winter's managed news desks. All fills are local historical matches."""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from math import floor
from pathlib import Path
from time import monotonic, sleep
from zoneinfo import ZoneInfo
import argparse
import inspect
import json

from . import equity_etfs, investment_research as research, news_model_context, news_risk_manager, news_sector_strategy as sector
from . import news_signal_dispatch as dispatch, news_signal_events as extractor, news_signal_market as market
from . import news_signal_replay as ledger, news_signal_risk as risk, vibe_local_model as model, vibe_news
from .local_trading_desk import LocalTradingDesk

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
CAPITAL = 100000.0
BEGIN = date(2025,1,1)
END = date(2025,6,30)


def stamp(s):
    return (datetime.fromisoformat(s.replace("Z","+00:00")) if isinstance(s,str) else s).astimezone(UTC)


def save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",",":"), allow_nan=False),encoding="utf-8")
    tmp.replace(path)


def project(r):
    body = r["body"]
    row = dict(id=r["id"],title=r["title"],url=r["url"], excerpt=body[:300],publisher=r["source"],
               published_at=r["published_at"], available_at=r["available_at"],origin=r["origin"],
               reference=r["reference"],source_sha256=sha256(body.encode()).hexdigest(),
               matches=vibe_news._matches(r["title"],body,r["url"]))
    if stamp(row["published_at"]) > stamp(row["available_at"]):
        raise ValueError("Evidence clock mismatch")
    event=extractor._extract(row,managed=True)
    return dict(event,vintage=r.get("vintage"),origin=row["origin"])


def checked_model():
    backend=news_model_context.current()
    ready=backend.status()
    if not ready.get("available"):
        raise RuntimeError(f"Historical news model {backend.MODEL_NAME} unavailable: {ready.get('reason')}")
    if backend is model and ("9b" not in model.MODEL_NAME.lower() or "3.5" not in model.MODEL_NAME):
        raise RuntimeError("This historical run requires the verified Qwen3.5-9B GPU installation.")
    if backend is not model and (backend.MODEL_NAME != "gpt-6.2-sol" or ready.get("provider") != "openai"):
        raise ValueError("Unsupported historical news provider")
    return ready


def retry_busy(operation, reason):
    deadline=monotonic()+300
    retried_timeout=False
    while True:
        result=operation()
        failure=reason(result)
        if failure=="timeout" and not retried_timeout:
            retried_timeout=True
        elif failure not in ('busy','model_busy') or monotonic()>=deadline:
            return result
        sleep(2)


def fingerprint(directory, policy):
    from . import local_trading_desk
    backend=news_model_context.current()
    modules=[Path(x.__file__) for x in (research,dispatch,market,risk,sector,model,news_risk_manager,ledger,extractor,equity_etfs,local_trading_desk,news_model_context)]
    if backend is not model:
        modules.append(Path(inspect.getfile(type(backend))))
    paths=[directory/"corpus.json",directory/"market.json",Path(__file__),*modules]
    return {"sha256":{p.name:sha256(p.read_bytes()).hexdigest() for p in paths},
            "model":backend.MODEL_NAME,"weights_sha256":backend.MODEL_SHA,"policy":policy,
            **({"provider":"openai","provider_identity":backend.model_identity} if backend is not model else {}),
            "period":[BEGIN.isoformat(),END.isoformat()],"capital":CAPITAL}


class Book:
    def __init__(self, panel, policy):
        self.bars=panel["bars"]
        self.schedule=panel["schedule"]
        self.calendar={"start":min(self.schedule),"through":max(self.schedule),
                       "opens":{d:s[0] for d,s in self.schedule.items()},"closes":{d:s[1] for d,s in self.schedule.items()}}
        self.cash=CAPITAL
        self.policy=policy
        self.fee=policy["cost_bps"]/10000
        self.lots=defaultdict(list)
        self.brackets={}
        self.receivable=0.
        self.orders=[]
        self.fills=[]
        self.trades=[]
        self.daily=[]
        self.seen=set()
        self.pending=[]
        self.ambiguous=0

    def quantity(self,s):
        return sum(lot["quantity"] for lot in self.lots.get(s,()))

    def exposure(self,d,column,*,exclude=None):
        return sum(self.quantity(s)*self.bars[s][d][column] for s in self.lots if s!=exclude)

    def expire(self,when):
        active=[]
        for order in self.pending:
            if stamp(order["expires_at"])<=when:
                order.update(status="expired",reason="intent_lapsed_before_regular_open")
            else:
                active.append(order)
        self.pending=active

    def risk_review(self,e,when):
        s=e["symbol"]
        d=when.isoformat()
        known=market.eligible_sessions(self.calendar,when)
        prev=known[-1]
        available=market.SessionPrices({k:self.bars[s][k] for k in known if k in self.bars[s]},self.calendar)
        reserved=sum(o["reserved_cash"] for o in self.pending)
        group=equity_etfs.exposure_group(s)
        related=sum(self.quantity(h)*self.bars[h][prev]["close"] for h in self.lots if h!=s and equity_etfs.exposure_group(h)==group)
        related+=sum(o["reserved_cash"] for o in self.pending if o["symbol"]!=s and equity_etfs.exposure_group(o["symbol"])==group)
        portfolio={"cash":max(0.,self.cash-reserved),"held_shares":self.quantity(s),
                   "other_exposure":self.exposure(prev,"close",exclude=s)+self.receivable+reserved,
                   "related_exposure":related}
        return risk.evaluate_event(e,as_of=d,bars=available,policy=self.policy,manager=True,portfolio=portfolio)

    def order(self,e,verdict,when):
        v=verdict["risk"]
        strat=verdict["strategy"]
        m=v.get("manager") or {}
        if v["status"]=="pending":
            raise RuntimeError("Managed risk could not decide: "+str(m.get("error") or v["reason"]))
        order=dict(event_id=e["event_id"],evidence_id=e["evidence_id"],evidence_ids=e.get("evidence_ids",[e["evidence_id"]]),
                   decision_at=when.isoformat(),available_at=e["available_at"],published_at=e["published_at"],
                   symbol=e["symbol"],side=strat["action"],channel="sector" if e["event_type"]=="weekly_sector_news" else "stock",
                   strategy_reason=strat["reason"],risk=v,status="blocked",reason=v["reason"],reserved_cash=0.)
        self.orders.append(order)
        if v["status"]!="approved":
            return order
        backend=news_model_context.current()
        if not m or m["model"]!=backend.MODEL_NAME or m["model_sha256"]!=backend.MODEL_SHA or m["status"]!="decided":
            raise RuntimeError("Unverified risk decision")
        if e["event_id"] in self.seen or any(o["symbol"]==e["symbol"] for o in self.pending):
            order["reason"]="duplicate_event_or_outstanding_order"
            return order
        expiry=min(when+timedelta(hours=24),stamp(e["published_at"])+timedelta(hours=self.policy["max_event_age_hours"]))
        order.update(status="proposed",reason="approved",expires_at=expiry.isoformat(),
                     quantity=v["quantity"],reserved_cash=v["estimated_cash_required"] if strat["action"]=="buy" else 0.,
                     stop_loss=v["stop_loss"],take_profit=strat.get("take_profit"),reference_price=v["entry_price"])
        self.seen.add(e["event_id"])
        self.pending.append(order)
        return order

    def sell(self,s,day,px,q,why,event_id=None):
        if not 0<q<=self.quantity(s):
            raise ValueError("Sale exceeds historical holding")
        self.cash+=q*px*(1-self.fee)
        self.fills.append(dict(date=day,symbol=s,side="sell",quantity=q,price=px,fee=q*px*self.fee,reason=why,event_id=event_id))
        remaining=q
        while remaining:
            lot=self.lots[s][0]
            take=min(remaining,lot["quantity"])
            fees=(px+lot["entry"])*take*self.fee
            net=(px-lot["entry"])*take+lot["dividend_per_share"]*take-fees
            self.trades.append(dict(symbol=s,channel=lot["channel"],entry_date=lot["day"],exit_date=day,quantity=take,
                entry=lot["entry"],exit=px,entry_event_id=lot["event_id"],exit_event_id=event_id,exit_reason=why,
                fees=fees,dividends=lot["dividend_per_share"]*take,net_pnl=net))
            remaining-=take
            lot["quantity"]-=take
            if not lot["quantity"]:
                self.lots[s].pop(0)
        if not self.lots[s]:
            del self.lots[s]
            self.brackets.pop(s,None)

    def buy(self,o,day):
        s=o["symbol"]
        px=self.bars[s][day]["open"]
        stop,tp=o["stop_loss"],o["take_profit"]
        if not stop<px<tp:
            o.update(status="blocked",reason="opening_gap_outside_planned_bracket",open=px)
            return
        gross=self.exposure(day,"open")
        held=self.quantity(s)
        nav=self.cash+self.receivable+gross
        per_share=px-stop+self.fee*(px+stop)
        fraction=self.policy[("etf" if market.is_equity_etf(s) else "stock")+"_cap_fraction"]
        limits={"previous_plan":o["quantity"],"cash":floor(self.cash/(px*(1+self.fee))),
                "gross":floor((nav*self.policy["gross_cap_fraction"]-gross)/px),
                "single":floor(nav*fraction/px)-held,"loss":floor(nav*self.policy["risk_fraction"]/per_share)-held}
        q=max(0,min(limits.values()))
        if not q:
            o.update(status="blocked",reason="zero_capacity_at_open",size_limits=limits)
            return
        self.cash-=q*px*(1+self.fee)
        self.lots[s].append(dict(quantity=q,day=day,entry=px,event_id=o["event_id"],dividend_per_share=0.,channel=o["channel"]))
        self.brackets[s]=(stop,tp)
        o.update(status="filled",reason="next_regular_open",filled_quantity=q,fill_price=px,fill_date=day,size_limits=limits)
        self.fills.append(dict(date=day,symbol=s,side="buy",quantity=q,price=px,fee=q*px*self.fee,reason="next_regular_open",event_id=o["event_id"]))

    def match(self,day):
        opening=stamp(self.schedule[day][0])
        self.expire(opening)
        fills_before=len(self.fills)
        for s in list(self.lots):
            bar=self.bars[s][day]
            for lot in self.lots[s]:
                lot["dividend_per_share"]+=bar["dividend"]
                self.receivable+=lot["quantity"]*bar["dividend"]
            stop,tp=self.brackets[s]
            if bar["open"]<=stop or bar["open"]>=tp:
                self.sell(s,day,bar["open"],self.quantity(s),"stop_gap" if bar["open"]<=stop else "target_gap")
        pending,self.pending=self.pending,[]
        for o in sorted(pending,key=lambda x:(x["side"]!="sell",x["decision_at"],x["event_id"])):
            if stamp(o["decision_at"])>=opening or not opening<stamp(o["expires_at"]):
                raise ValueError("Order filled outside its permissible time window")
            s=o["symbol"]
            if o["side"]=="buy":
                self.buy(o,day)
            elif self.quantity(s):
                n=min(o["quantity"],self.quantity(s))
                price=self.bars[s][day]["open"]
                self.sell(s,day,price,n,"strategy_reduce",o["event_id"])
                o.update(status="filled",reason="strategy_reduce",filled_quantity=n,fill_price=price,fill_date=day)
                if self.quantity(s):
                    self.brackets[s]=(o["stop_loss"],self.brackets[s][1])
            else:
                o.update(status="blocked",reason="position_closed_before_execution")
        for s in list(self.lots):
            b=self.bars[s][day]
            stop,tp=self.brackets[s]
            if b["low"]<=stop:
                both=b["high"]>=tp
                self.ambiguous+=int(both)
                self.sell(s,day,stop,self.quantity(s),"stop_first_ambiguous" if both else "stop")
            elif b["high"]>=tp:
                self.sell(s,day,tp,self.quantity(s),"target")
        exposure=self.exposure(day,"close")
        nav=self.cash+self.receivable+exposure
        if self.cash<-.001:
            raise ValueError("Negative available cash")
        record={"date":day,"nav":nav,"cash":self.cash,"dividend_receivable":self.receivable,
                "exposure":exposure,"holdings":{s:self.quantity(s) for s in self.lots}}
        self.daily.append(record)
        return {"as_of":day,"count":len(self.fills)-fills_before,"nav":nav,"holdings":record["holdings"]}


def run(data_dir, *, desk=None, resume=True, provider=None, output_dir=None, policy=None):
    """Replay public inputs in isolation. A cloud comparison requires its own output directory."""
    directory=Path(data_dir).resolve()
    destination=Path(output_dir).resolve() if output_dir is not None else directory
    if provider is not None and provider is not model and destination == directory:
        raise ValueError("Use a separate directory for the cloud news account")
    destination.mkdir(parents=True, exist_ok=True)
    with news_model_context.using(provider):
        return _run(directory, destination, desk=desk, resume=resume, policy=policy)


def _run(directory, destination, *, desk, resume, policy):
    start=monotonic()
    backend=news_model_context.current()
    ready=checked_model()
    policy=ledger.manager_policy() if policy is None else dict(policy)
    fp=fingerprint(directory,policy)
    output=destination/"news_result.json"
    if resume and desk is None and output.is_file():
        saved=json.loads(output.read_bytes())
        if saved.get("fingerprint")==fp:
            return saved
    checkpoint=destination/"news_progress.json"
    progress=json.loads(checkpoint.read_bytes()) if resume and checkpoint.exists() and desk is None else None
    if progress and progress.get("fingerprint")!=fp:
        progress=None
    desk=desk or LocalTradingDesk("news",mode="historical",trace_id=progress['trace_id'] if progress else None)
    if desk.strategy!="news" or desk.mode!="historical":
        raise ValueError("The news replay requires its historical desk")
    book=Book(json.loads((directory/"market.json").read_bytes()),policy)
    raw=json.loads((directory/"corpus.json").read_bytes())
    # The archive is opened once. Every department gets only documents visible on its historical clock.
    groups=defaultdict(list)
    for r in raw:
        when=stamp(r["available_at"])
        morning=datetime.combine(when.date(),datetime.min.time(),UTC)
        if morning<when:
            morning+=timedelta(days=1)
        groups[morning.date()].append(r)
    context=[]
    sectors=[]
    dispatches=[]
    observations=[]
    prior="CASH"
    checked_weeks=set()
    executions=[]
    cursor=BEGIN
    stats=Counter()
    elapsed_previous=0.
    if progress:
        cursor=date.fromisoformat(progress['next_date'])
        desk.routes.update(progress['desk_routes'])
        context,observations,sectors,dispatches,executions=(progress[key] for key in ('context','observations','sectors','dispatches','executions'))
        prior,checked_weeks,stats=progress['prior'],set(progress['checked_weeks']),Counter(progress['stats'])
        elapsed_previous=progress['elapsed_seconds']
        account=progress['account']
        for key in ('cash','receivable','orders','fills','trades','daily','brackets','ambiguous'):
            setattr(book,key,account[key])
        book.lots=defaultdict(list,account['lots'])
        book.seen=set(account['seen'])
        book.pending=[o for o in book.orders if o['status']=='proposed']
    while cursor<=END:
        day=cursor.isoformat()
        if backend is not model:
            backend.set_context(day)
        now=datetime.combine(cursor,datetime.min.time(),UTC)
        book.expire(now)
        if cursor in groups:
            records=groups[cursor]
            args={"as_of":now.isoformat(),"count":len(records),"evidence_ids":[r["id"] for r in records]}
            events=desk.call("News","news.collect_archived_news",args,lambda:[project(row) for row in records])
            assert all(stamp(e["available_at"])<=now for e in events)
            context.extend(events)
            def route():
                # Production dispatch mutates its event objects. Only fresh model results are accepted.
                source_events=deepcopy(events)
                def attempt():
                    for dest,original in zip(events,source_events):
                        dest.clear()
                        dest.update(deepcopy(original))
                    return dispatch.dispatch(events,context,now,lambda _:None)
                result=retry_busy(attempt,lambda res:next((e['workflow_reason'] for e in events if e.get('model_status')=='failed'),None))
                if result.get("failed"):
                    raise RuntimeError("News inference failed: "+str(next((e["workflow_reason"] for e in events if e.get("model_status")=="failed"),result)))
                if any(e.get("model_status")=="completed" and (e.get("model")!=backend.MODEL_NAME or e.get("model_sha256")!=backend.MODEL_SHA) for e in events):
                    raise RuntimeError("Unexpected model weights in news decision")
                return result
            receipt=desk.call("News","news.route_evidence",args,route)
            dispatches.append(dict(as_of=now.isoformat(),**receipt))
            def research_all():
                research.flag_conflicting_disclosures(events,context,as_of=now)
                return [research.build_report(e,as_of=now) for e in events]
            reports=desk.call("A1","research.analyze_asof_evidence",args,research_all)
            def choices():
                return [{"event_id":e["event_id"],"evidence_id":e["evidence_id"],"symbol":e["symbol"],
                         "action":e["direction"],"reason":e["reason"],"model_route":e.get("workflow_action"),
                         "observed_yoy_pct":e["observed_pct"],"evidence_grade":rep["evidence_grade"],"as_of":now.isoformat(),
                         "report":rep,**({"model_tool":e.get("workflow_reason"),"provider_receipt":e.get("provider_receipt")}
                                         if backend is not model else {})} for e,rep in zip(events,reports,strict=True)]
            observed=desk.call("A3","strategy.apply_issuer_rules",args,choices)
            observations.extend(observed)
            candidates=[e for e,v in zip(events,observed,strict=True) if v["action"] in ("buy","sell")]
            stats["known_articles"]+=len(events)
            stats["routed_by_model"]+=receipt["reviewed"]
            stats["expired_before_routing"]+=receipt["expired"]
        else:
            candidates=[]
        weekly=None
        if day in book.schedule:
            cutoff=sector.latest_cutoff(now)
            key=cutoff.isoformat()
            # At the first NYSE session after Friday's review, issue at 08:00 Hong Kong (00:00 UTC).
            issue_session=next((d for d,h in sorted(book.schedule.items()) if stamp(h[0])>cutoff),None)
            if cutoff.date()>=BEGIN and key not in checked_weeks and issue_session==day:
                checked_weeks.add(key)
                in_scope=[e for e in context if stamp(e["available_at"])<=cutoff]
                # Weekly closes at Friday 16:15 ET. Add any Friday publications already public by cutoff
                # even if the daily scanner would have first seen them after Friday on its own 08:00 clock.
                inputs={"as_of":key,"issue_at":now.isoformat(),"count":len(in_scope)}
                sel=desk.call("A3","strategy.select_weekly_sector",inputs,lambda:retry_busy(
                    lambda:sector.select_sector(in_scope,cutoff,require_direct=True),lambda res:res.get('reason')))
                if sel.get("status")=="retry" or sel["model"]!=backend.MODEL_NAME or sel["model_sha256"]!=backend.MODEL_SHA:
                    raise RuntimeError("Weekly sector inference incomplete: "+str(sel.get("reason")))
                weekly=dict(sel,issue_at=now.isoformat(),prior_target=prior,origin="new_model_historical_run")
                sectors.append(weekly)
                target=sel.get("target")
                if sel["status"]=="selected" and target!=prior:
                    sector_events=[]
                    if prior!="CASH":
                        sector_events.append(sector.make_event(sel,now,symbol=prior,direction="sell"))
                    if target!="CASH":
                        sector_events.append(sector.make_event(sel,now))
                    for e in sector_events:
                        detail={"as_of":now.isoformat(),"symbol":e["symbol"],"event_id":e["event_id"],"evidence_ids":e["evidence_ids"]}
                        rep=desk.call("A1","research.review_sector_evidence",detail,lambda:research.build_report(e,as_of=now))
                        weekly.setdefault("research",[]).append(rep)
                    candidates.extend(sector_events)
        for event in sorted(candidates,key=lambda e:(stamp(e["available_at"]),e["evidence_id"])):
            symbol=event["symbol"]
            payload={"as_of":now.isoformat(),"symbol":symbol,"event_id":event["event_id"],"evidence_id":event["evidence_id"],
                     "direction":event["direction"],"held_shares":book.quantity(symbol),"cash":book.cash}
            review=desk.call("Risk","risk.size_news_and_set_stop",payload,lambda:retry_busy(
                lambda:book.risk_review(event,now),lambda res:(res['risk'].get('manager') or {}).get('error')))
            if review["risk"].get("manager",{}).get("status")=="decided":
                stats["risk_manager_inferences"]+=1
            ticket=desk.call("Execution","execution.record_intent",payload,lambda:book.order(event,review,now))
            if weekly and event["event_type"]=="weekly_sector_news" and ticket["status"]=="proposed":
                if ticket["side"]=="buy" or weekly.get("target")=="CASH":
                    prior=weekly["target"]
        if day in book.schedule:
            meta={"as_of":day,"pending_count":len(book.pending),"current_positions":len(book.lots)}
            executions.append(desk.call("Execution","execution.match_historical_prices",meta,lambda:book.match(day)))
        if groups.get(cursor) or weekly:
            print(f"{day} news={stats['known_articles']} weeks={len(sectors)} fills={len(book.fills)} elapsed={monotonic()-start:.1f}s",flush=True)
        cursor+=timedelta(days=1)
        if groups.get(cursor-timedelta(days=1)) or weekly or day in book.schedule:
            account={k:getattr(book,k) for k in ('cash','receivable','orders','fills','trades','daily','brackets','ambiguous','lots')}
            account['seen']=sorted(book.seen)
            save(checkpoint,dict(fingerprint=fp,trace_id=desk.trace_id,desk_routes=desk.routes,
                next_date=cursor.isoformat(),context=context,observations=observations,sectors=sectors,
                dispatches=dispatches,executions=executions,prior=prior,checked_weeks=sorted(checked_weeks),
                stats=dict(stats),account=account,elapsed_seconds=elapsed_previous+monotonic()-start))
    if book.pending:
        for o in book.pending:
            o.update(status="outside_window",reason="no_remaining_in_period_session")
    if not book.daily:
        raise ValueError("Incomplete historical match")
    nav=book.daily[-1]["nav"]
    pnl=nav-CAPITAL
    open_lots=[dict(symbol=s,quantity=lot['quantity'],entry=lot['entry'],mark=book.bars[s][END.isoformat()]['close'],
                    entry_date=lot['day'],entry_event_id=lot['event_id'],channel=lot['channel'],
                    unrealized_net_including_dividends=lot['quantity']*(book.bars[s][END.isoformat()]['close']
                    -lot['entry']*(1+book.fee)+lot['dividend_per_share'])) for s,lots in book.lots.items() for lot in lots]
    realized=sum(t['net_pnl'] for t in book.trades)
    unrealized=sum(lot['unrealized_net_including_dividends'] for lot in open_lots)
    if abs(realized+unrealized-pnl)>.01:
        raise ValueError("FIFO realized and marked P&L do not reconcile to ending equity")
    peak=CAPITAL
    dd=0.
    for d in book.daily:
        peak=max(peak,d["nav"])
        dd=max(dd,100*(1-d["nav"]/peak))
    result={"fingerprint":fp,"trace_id":desk.trace_id,"desk_routes":desk.routes,"runtime":ready,"elapsed_seconds":elapsed_previous+monotonic()-start,
            "summary":{"initial_cash":CAPITAL,"final_nav":nav,"pnl_usd":pnl,"return_pct":100*pnl/CAPITAL,
                       "max_drawdown_pct":dd,"sessions":len(book.daily),"fills":len(book.fills),
                       "closed_lot_matches":len(book.trades),"winning_matches":sum(t["net_pnl"]>0 for t in book.trades),
                       "losing_matches":sum(t["net_pnl"]<0 for t in book.trades),"fees":sum(t["fee"] for t in book.fills),
                       "dividends":book.receivable,"realized_net_pnl":realized,"open_lot_net_pnl":unrealized,
                       "ending_open_lots":open_lots,"ambiguous_stop_target_days":book.ambiguous,
                       "order_status":dict(Counter(o["status"] for o in book.orders)),**dict(stats)},
            "scope":{"start":BEGIN.isoformat(),"end":END.isoformat(),"available_sources":len(raw),"complete_source_coverage":False,
                     "vintage":"Historical source/routing availability reconstructed; no Winter receipt from 2025. SEC and original research archive have different coverage; single SEC domain is one publisher domain for ETF rules.",
                     "matching":"Hong Kong 08:00 daily. New plans limited to 24 hours and evidence to 72 hours. Next regular NYSE open strictly before expiry; gap and affordability checks, downside first for ambiguous daily OHLC, gap stops at opening price. Mark open positions at the June 30 close with no artificial closing fill or fee.",
                     "cost":"10 bps each fill including a cost/slippage allowance; dividends accrued at ex-date and not recycled; independent USD account."},
            "monthly":{"archived_articles":dict(sorted(Counter(stamp(e["available_at"]).strftime("%Y-%m") for e in raw).items())),
                       "matched_articles":dict(sorted(Counter(o["as_of"][:7] for o in observations).items()))},
            "daily":book.daily,"fills":book.fills,"trades":book.trades,"orders":book.orders,"weekly_sector_reviews":sectors,
            "news_observations":observations,"news_dispatch":dispatches,"execution_days":executions}
    if backend is not model:
        result["provider_usage"]=backend.summary()
    save(output,result)
    return result


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("data_dir")
    cli.add_argument("--fresh",action="store_true")
    opts=cli.parse_args()
    outcome=run(opts.data_dir,resume=not opts.fresh)
    print(json.dumps(outcome["summary"],ensure_ascii=False))


