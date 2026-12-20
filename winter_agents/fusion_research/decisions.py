"""Daily policy adapter: all fills, inventory and cash are owned by Phase 11."""
from __future__ import annotations
from collections import Counter
import math
from ..phase11 import clearing,experiments as ex,portfolio,portfolio_risk as risk
from ..position_review import rules
from .boundary import require

POLICY=dict(score_buy='isolated round-trip net value versus cash',
    score_hold='prospective payoff less immediate liquidation value, incl. both sale fee estimates',
    replace='rank feasible positive entrants against incumbents plus 10bp uncertainty margin',
    sell='nonpositive hold thesis at anchor or earlier mandatory reduction',
    risk='Phase 11 regime, 20% headroom, reduce risk when fee and adaptive models disagree',
    missing='no score no addition',exposure='between anchors never increase',
    calendar='10 sessions and original refill state machine',execution='no same opening cash reuse')
def forecast(view,buy,keep,ten):
    own=view['weights']
    candidates={s:float(v) for s,v in buy.items() if math.isfinite(v) and v>0 and s not in own}
    # Both target definitions are relative to selling an incumbent at the next opening.
    incumbents={s:float(keep.get(s,0.)) for s in own}
    rank={s:max(0.,v-.001) for s,v in candidates.items()}
    rank.update({s:v for s,v in incumbents.items() if v>0})
    cap={s:(1. if ten.get(s,0)>0 and buy.get(s,0)>0 else .5) for s in rank}
    return rank,cap,incumbents,candidates
def exercise(ds,case,admitted,*,multiplier=1.):
    cal,pressure=ex.CASES[case]
    events=ds.calendars[cal]
    account=clearing.Account(scenario=pressure)
    trace=[]
    counts=Counter()
    prior=None
    for step,day in enumerate(ds.days):
        if step%32==0:ds.run.tick()
        view=account.advance(day,ds.prices[day],events.get(day,()))
        state,sector=ds.after[day],ds.sectors[day]
        chosen=None
        if step<len(ds.days)-2 and view['nav']>0:
            if step:view['brake']=prior
            rank,size,incumbents,entrants=forecast(view,*(admitted[k][day] for k in ('adaptive','keep','fee_target')))
            decision=portfolio.decide('regime',state,rank,sector,view,step)
            prior=decision['brake']
            guarded=rules.target(decision,view,state,sector,False)
            old=view['weights']
            reason=decision['reason']
            candidate=old if guarded is None else guarded
            review=decision['rebalance'] or decision['refill']
            plan={}
            for s,w in candidate.items():
                cap=old.get(s,0.)
                if review:
                    limit=size.get(s,1.)*multiplier
                    w=min(w,risk.MAX_NAME*rules.RESERVE*limit)
                    vol=state['stocks'].get(s,{}).get('vol')
                    if vol is not None and vol>0:w=min(w,rules.SINGLE*limit/vol)
                    if s in old and admitted['adaptive'][day].get(s,0.)<=0:w=min(w,cap)
                if w>risk.EPS:plan[s]=w
                if w>cap+risk.EPS:
                    require(review and decision['can_increase'] and rank.get(s,0.)>0 and
                            admitted['adaptive'][day].get(s,0.)>0,'不可越過已登記的增持限制')
            audit=portfolio.audit(state,plan,sector)
            buys=math.fsum(max(w-old.get(s,0.),0.) for s,w in plan.items())
            require(audit['risk_limits'] and buys<=view['cash']/view['nav']+risk.EPS and
                    len(set(plan)|set(old))<=risk.SLOTS and audit['gross']<=decision['gross_cap']+risk.EPS,'新決策超越風險預算')
            actions=portfolio._actions(old,plan)
            changed=any(v!='hold' for v in actions.values())
            if guarded is not None or changed:
                if reason=='hold':reason='mandatory_reduction'
                account.submit(day,plan,reason)
            if view['valid']:
                counts.update(actions.values())
                counts['swaps']+=decision['swaps']
                if review:
                    counts['reviews']+=1
                    counts['assessed_entries']+=len(entrants)
                    counts['assessed_holds']+=len(incumbents)
                    counts['reduced_uncertainty']+=sum(size.get(s,1.)<1 for s in plan)
            notes={s:dict(buy=admitted['adaptive'][day].get(s),hold=incumbents.get(s),
                   priority=rank.get(s),ten=admitted['fee_target'][day].get(s),capacity_scale=size.get(s)) for s in sorted(set(old)|set(plan))}
            chosen=dict(reason=reason,brake=decision['brake_reason'],cap=decision['gross_cap'],
                     proposed_gross=audit['gross'],risk_limits=audit['risk_limits'],neutral=audit['neutral'],
                     full_neutral=audit['full_neutral'],actions=actions,rejections=decision['rejections'],
                     rebalance=decision['rebalance'],refill=decision['refill'],swaps=decision['swaps'],
                     plan=plan,utilities=notes if review else {})
        elif step==len(ds.days)-2:account.submit(day,{},'final_exit')
        trace.append(ex._settled(day,view,state,sector,chosen))
    book=account.report()
    summary=ex._summary(book,trace)
    book['decisions']=trace
    return book,summary,dict(counts)
