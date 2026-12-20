"""The event rules and the local five-department control share a dated evidence set.

All calls run on research books. Nothing is sent to the order or proposal stores.
"""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
from datetime import timedelta
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from . import evidence_forward as f


def read_events(root,day,at):
    from . import vibe_news,news_signal_events
    db=Path(root)/"engine/modules/news/data/news.sqlite3"
    if not db.is_file() or not db.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError("public_feed_missing")
    # No legacy research, private cache or synthetic signals in the observation.
    import sqlite3
    from collections import Counter
    with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True)) as conn:
        rows=list(vibe_news._articles(conn,Counter()))
    versions={}
    for r in rows:
        published=vibe_news._stamp(r["published_at"])
        observed=vibe_news._stamp(r["available_at"])
        if (at-timedelta(hours=72)<published<=observed<=at and r["source_sha256"]
                and not r.get("historical_reconstruction")):
            key=(r["reference"],r["url"])
            previous=versions.get(key)
            if previous and vibe_news._stamp(previous["available_at"])==observed and previous["source_sha256"]!=r["source_sha256"]:
                raise ValueError("ambiguous_news_version")
            if not previous or vibe_news._stamp(previous["available_at"])<observed:
                versions[key]=r
    good={r["id"]:r for r in versions.values()}
    if not any(vibe_news._stamp(r["available_at"])>=f._at(day,16) for r in good.values()):
        raise ValueError("public_feed_stale")
    selected={}
    for r in sorted(good.values(),key=lambda x:(x["available_at"],x["id"])):
        e=news_signal_events._extract(r,managed=True)
        if e.get("direction") in ("buy","sell"):
            selected[e["event_id"]]=e
    # Respect both the replay desk's 24-hour proposal life and the 72-hour
    # publication limit at the first executable regular open, including holidays.
    opening=f._at(f.CAL[f.CAL.index(day)+1],9)+timedelta(minutes=30)
    excluded=[]
    for key,event in list(selected.items()):
        expiry=vibe_news._stamp(event["published_at"])+timedelta(hours=72)
        if expiry<=opening:
            excluded.append(key)
            del selected[key]
        elif at+timedelta(hours=24)<=opening:
            raise ValueError("news_wait_for_valid_open")
        else:
            event["intent_expiry"]=min(expiry,at+timedelta(hours=24)).isoformat()
    if excluded and not selected:
        raise ValueError("news_expired_before_open")
    # A verified pass with zero eligible releases is a real abstention.
    receipt=dict(source="public_feed",available=len(good),as_of=at.isoformat(),
                 opening=opening.isoformat(),expired=excluded,
                 universe_sha256=f.committee.digest(sorted((k,v["source_sha256"]) for k,v in good.items())))
    return list(selected.values()),receipt


def _bars(raw,symbol,day):
    from .news_signal_market import SessionPrices
    dates=sorted(raw)
    calendar=dict(start=dates[0],through=f.CAL[f.CAL.index(day)+1],
                  closes={d:f._at(d,16).isoformat() for d in dates})
    return SessionPrices({d:dict(date=d,symbol=symbol,low=q["low"],high=q["high"],close=q["close"],
                                 split_on_session=q["split"]!=1.) for d,q in raw.items()},calendar)


def _propose(group,inputs,events,book,raw,day,at):
    from . import news_signal_risk as risk, equity_etfs
    held=book["qty"]
    if any(n<0 for n in held.values()):
        raise ValueError("negative_news_position")
    mark={s:v[day]["close"] for s,v in raw.items()}
    positions={s:n*mark[s] for s,n in held.items()}
    cash=max(0.,book["cash"])
    old=next((e["sources"][group] for e in reversed(events) if group in e["sources"]),{})
    protection={}
    for s in held:
        if s in old.get("protection",{}):
            protection[s]={k:v/raw[s][day]["split"] for k,v in old["protection"][s].items()}
    actions=[]
    for s,row in list(protection.items()):
        price=mark[s]
        if price<=row["stop"] or price>=row["take"]:
            actions.append(dict(symbol=s,action="sell",reason="stop_close" if price<=row["stop"] else "take_close"))
            positions.pop(s,None)
            del protection[s]
    changed={a["symbol"] for a in actions}
    for e in inputs:
        s=e["symbol"]
        if s in changed or e["direction"]=="hold":
            continue
        others=sum(v for k,v in positions.items() if k!=s)
        sector=equity_etfs.exposure_group(s)
        related=sum(v for k,v in positions.items() if k!=s and equity_etfs.exposure_group(k)==sector)
        state=dict(cash=cash,held_shares=math.floor(held.get(s,0)),other_exposure=others,related_exposure=related)
        managed=group=="full"
        decision=risk.evaluate_event(e,as_of=at.isoformat(),bars=_bars(raw[s],s,day),portfolio=state,
                                     manager=managed,policy=risk.MANAGED_POLICY if managed else risk.DEFAULT_POLICY)
        result=decision["risk"]
        if (result["status"]=="pending" or (result["status"]=="blocked" and
                result["reason"] not in ("no_long_position","zero_risk_capacity"))):
            raise ValueError("news_risk_unavailable")
        actions.append(dict(symbol=s,action=decision["strategy"]["action"],evidence_id=e["evidence_id"],
                            strategy=decision["strategy"],risk=result))
        if result["status"]!="approved":
            continue
        if result["last_session"]!=day or result["quantity"]<=0:
            raise ValueError("news_risk_stale")
        changed.add(s)
        if e["direction"]=="buy":
            cash-=result["estimated_cash_required"]
            if cash<-.01:
                raise ValueError("news_insufficient_cash")
            positions[s]=positions.get(s,0)+result["quantity"]*mark[s]
            protection[s]=dict(stop=result["stop_loss"],take=result["take_profit"])
        elif result["quantity"]>=state["held_shares"]:
            positions.pop(s,None)
            protection.pop(s,None)
        else:
            positions[s]-=result["quantity"]*mark[s]
    weights={s:v/book["nav"] for s,v in positions.items()} if changed else None
    if weights and (sum(weights.values())>1.000001 or min(weights.values())<0):
        raise ValueError("news_target_limit")
    return weights,dict(protection=protection,actions=actions)


def run(group,batch,events,book,raw,day,at):
    from . import local_trading_desk, news_model_context, news_signal_dispatch
    from .coordinator import Coordinator
    candidates,receipt=batch
    seen={key for e in events for key in e["sources"].get(group,{}).get("event_ids",[])}
    inputs=deepcopy([v for v in candidates if v["event_id"] not in seen])
    evidence=dict(receipt=receipt,event_ids=[x["event_id"] for x in inputs],
                  sources=[dict(id=x["evidence_id"],sha256=x["source_sha256"],published=x["published_at"],
                                available=x["available_at"],expires=x["intent_expiry"],symbol=x["symbol"]) for x in inputs])
    if group=="news":
        target,decision=_propose(group,inputs,events,book,raw,day,at)
        return target,dict(evidence,**decision)
    # An isolated coordinator preserves genuine A5 routing and rule-based tool
    # choice without touching the user's account, proposal journal or cloud.
    with TemporaryDirectory(prefix="winter-control-") as folder, news_model_context.using(None), \
            closing(Coordinator(Path(folder),start_worker=False,daily_limit_usd=0)) as coordinator:
        desk=local_trading_desk.LocalTradingDesk("news",mode="proposals",coordinator=coordinator)
        with desk.activate():
            call=local_trading_desk.dispatch
            payload=dict(as_of=at.isoformat(),count=len(inputs))
            frozen=call("News","news.read_public_snapshot",payload,lambda:deepcopy(inputs))
            review=call("A1","research.review_public_evidence",payload,
                        lambda:news_signal_dispatch.dispatch(frozen,candidates,at,lambda _:None))
            if review["failed"] or review["expired"] or review["reviewed"]!=len(frozen):
                raise ValueError("local_analysis_incomplete")
            rated=call("A3","strategy.evaluate_news_signals",payload,
                       lambda:_propose(group,frozen,events,book,raw,day,at))
            # Risk's per-name sizing above dispatches through the same desk.
            # Also check portfolio exposure on a completed no-trade day.
            def portfolio():
                target,_=rated
                if target and (min(target.values())<0 or sum(target.values())>1.000001):
                    raise ValueError("full_exposure")
                return rated
            approved=call("Risk","risk.validate_research_targets",payload,portfolio)
            target,decision=call("Execution","execution.seal_research_targets",payload,lambda:approved)
            choices=[dict(id=x["evidence_id"],action=x["workflow_action"],reason=x["workflow_reason"],
                          direction=x["direction"]) for x in frozen]
            return target,dict(evidence,**decision,review=review,choices=choices,routes=desk.routes,trace=desk.trace_id)
