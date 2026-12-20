"""Rebuild all offsets of a frozen signal on all costs. Keep original rights gaps visible."""
from __future__ import annotations
import sys,statistics as st,math
if __name__=='__main__':
    import runtime
    runtime.configure()
import numpy as np
import pandas as pd
from . import (boundary as b,execution_lab as ex,method_trial as mt,diagnostic as dg,probe_core as core,
     learning_memory as lm,wide_retest as wr,issuer_clock,issuer_study,challenge,breadth,broad_pool)
from .boundary import require
MODULES=sorted(set(['schedule_probe',*core.MODULES]))
SPEC=dict(terms=wr.DESIGN,offsets=list(range(10)),objective='one factor changed per cell. For each start and cost compare relative using candidate rule vs original; repeat with price as a negative control.',
    records='separate full-period accounts from first decision plus 0..9 sessions through same last date, no repairs after scoring',
    cost=['base','double','thin'],paired='same start, same end. Unknown settlement means no credit and no paired delta. No concatenation, no independent offsets.',
    support='all complete, each stress has a positive mean and majority of wins, mean drawdown does not rise, excluding initial and best dates remains positive, no extrapolation.')
def prepare(run,s):
    w=s['wide']
    origin=wr.campaign.checked(breadth.KIND)
    require(w['registration']['design']['upstream']==origin['signature'] and run.signed['design']['upstream']==origin['signature'],'擴展樣本版本不同')
    challenge.reserve_archived(run,origin,broad_pool.preflight())
    dates=pd.DatetimeIndex(run.cal)
    known,flagged,logs,audit=issuer_clock.signals(run,dates)
    panel,member,info=breadth.panel_for(run)
    liq=breadth.Liquidity(panel,dates)
    ds=breadth.features(panel,member,dates,run.names,liq,challenge.no_external_features())
    combined=issuer_study.masks(ds.eligible,known,flagged,ds.vol)['combined']
    with np.load(b.artifact(w,'eligible.npz'),allow_pickle=False) as z:
        require(np.array_equal(z['screened'],combined) and np.array_equal(z['original'],ds.eligible),'即時可用股票有變')
    with np.load(b.artifact(w,'annual.npz'),allow_pickle=False) as z:
        forecasts={m:z[m] for m in wr.METHODS}
    start=run.cal.index(w['years'][0])
    require(len(run.names)==537 and run.cal[-1]==w['years'][-1] and run.boundary['witness_quotes']==0,'股票或日期有變')
    return wr.Feed(run,panel,liq,start,ds,member),wr.scores(run,forecasts,combined,start),start
def compare(pairs):
    rows=[ex.diff(z,a) for z,a in pairs]
    ok=[d for d in rows if d['net'] is not None]
    net=[u['net'] for u in ok]
    test=[u['net'] for u in rows[1:] if u['net'] is not None]
    return dict(n=len(pairs),complete=len(ok),mean=dg.mean(net),median=st.median(net) if net else None,
        wins=sum(t>1.e-12 for t in net),losses=sum(t< -1.e-12 for t in net),exclude_first=dg.mean(test),
        exclude_best=dg.mean(sorted(net)[:-1]),worst=min(net,default=None),maximum=max(net,default=None),
        change_dd=dg.mean(t['drawdown'] for t in ok),change_fee=dg.mean(t['fee'] for t in ok),
        exposure=dg.mean(t['exposure'] for t in ok),turnover=dg.mean(t['turnover'] for t in ok),
        challenger_full=sum(z['complete'] for z,a in pairs),control_full=sum(a['complete'] for z,a in pairs),
        challenger_positive=sum(dg.plus(z['net']) for z,a in pairs),control_positive=sum(dg.plus(a['net']) for z,a in pairs))
def success(report):
    return (report['n']==report['complete'] and report['wins']>report['n']/2 and report['change_dd'] is not None and
        report['change_dd']<=0 and all(dg.plus(report[q]) for q in ('mean','exclude_first','exclude_best')))
def work(run,plan,s,proof,choice):
    d=plan['design']
    w=s['wide']
    rule=d['rule']
    require(d['offsets']==SPEC['offsets'] and rule in mt.POLICIES[1:] and d['universe']=='combined','不同的調倉問題')
    feed,signals,start=prepare(run,s)
    table={}
    claims=[]
    rows=[]
    count=0
    with ex.stream(run,'offsets.jsonl.gz') as f:
        for offset in SPEC['offsets']:
            run.note(.15+.078*offset,'保持分數，起點順延 '+str(offset)+' 日，逐個核實完整帳戶和壓力情境')
            for m in wr.METHODS:
                for act in ('base',rule):
                    for case in SPEC['cost']:
                        x=ex.path(feed,signals[m],act,start=start+offset,pressure=case,tick=run.tick,trace=True)
                        if offset==0 and (act=='base' or case=='base'):
                            original=w['span']['combined'][m][case if act=='base' else act]
                            require(all(x[k]==original[k] for k in ('ledger','decisions','complete','net','first_gap')),'原始起點交易未能重現')
                        ex.write(f,dict(offset=offset,method=m,**x))
                        table[(offset,m,act,case)]=ex.compact(x)
                        count+=1
    require(count==len(SPEC['offsets'])*len(wr.METHODS)*2*len(SPEC['cost']),'交易對照不完整')
    def view(m,act,baseline,bact):
        return {case:compare([(table[(off,m,act,case)],table[(off,baseline,bact,case)]) for off in SPEC['offsets']]) for case in SPEC['cost']}
    effects={m:view(m,rule,m,'base') for m in wr.METHODS}
    models={a:view('relative',a,'price',a) for a in ('base',rule)}
    target=effects['relative']
    for cost,report in target.items():
        msg=f"同一排名，{report['complete']}/{report['n']} 組交收可比，改善 {report['wins']} 組。累計差 {lm.pp(report['mean'])}，回撤差 {lm.pp(report['change_dd'])}。"
        rows.append(dict(情境=cost,比較=msg))
        lm.put(claims,'keep' if success(report) else 'open' if report['complete']!=report['n'] else 'reject',
               proof,'relative','wide',ex.RULES[rule]+' · '+cost,msg,'identity' if report['complete']!=report['n'] else 'execution',details=report)
        lm.put(claims,'open' if models[rule][cost]['complete']!=report['n'] else 'keep' if success(models[rule][cost]) else 'reject',
            proof,'relative','wide','相同規則下的價格對照 · '+cost,
            f"相對價格模型有 {models[rule][cost]['complete']}/10 個可核對的完整起點。",'identity' if models[rule][cost]['complete']!=report['n'] else 'signal',
            details=models[rule][cost])
    base=target['base']
    stress=target['double']
    supported=all(success(r) for r in target.values())
    state='keep' if supported else 'blocked' if not base['complete'] else 'pause' if not dg.plus(base['mean']) or not dg.plus(stress['mean']) else 'open'
    lesson=dict(state=state,prioritize=['review','blend'] if not supported else ['target','review'],
           short=f"排名交易改動在 {base['wins']}/{base['complete']} 個完整配對起點改善，平均差 {lm.pp(base['mean'])}，雙倍摩擦 {lm.pp(stress['mean'])}。",
           strong=supported,why='不同起點共用歷史。任何交收缺口都不能以完整部分的盈利補足。',verified=base['complete'])
    return dict(relative=target,price=effects['price'],comparisons=models,accounts=count,offsets=SPEC['offsets'],
                 rows=[dict(offset=k[0],name=k[1],**v) for k,v in table.items()],rule=rule),lesson,claims,rows,count+12

def execute(expected):
    # The broad data contract requires the original breadth receipt at top level in the precommit.
    from ..alpha_lab import registry
    from . import inquiry,notebook,campaign
    choice=dg.verified(registry.read(expected),inquiry.KIND)
    s=core.seal(choice,expected)
    plan=choice['next']
    c=choice['campaign']
    n=choice['iteration']
    require(plan['design']['family']=='schedule' and not inquiry.registered(inquiry.PROBE,c,n)
        and core.attempts(c,plan['key'])<core.LIMITS['max_per_design'],'排程不可重覆執行')
    design=dict(campaign=c,iteration=n,design_key=plan['key'],choice=expected,choice_signature=choice['signature'],
             proposal=plan,limits=core.LIMITS,spec=SPEC,origins=choice['origins'],promotion=False,net_access=False,
             upstream=s['wide']['registration']['design']['upstream'])
    with campaign.registered(inquiry.PROBE,'自主反證 '+str(n+1)+' · 調倉起點',s['wide']['config'],expected,design,MODULES,500) as run:
        core.guard(run)
        core.seal(choice,expected)
        require(0<core.attempts(c,plan['key'])<=core.LIMITS['max_per_design'] and not inquiry.registered(inquiry.PROBE,c,n),'排程已完成')
        details,lesson,claims,tables,used=work(run,plan,s,dict(id=run.rid,signature=run.protocol_hash),choice)
        require(claims and all(z['source']==run.rid and z['proof']==run.protocol_hash and not z['eligible'] for z in claims),'證據不符')
        run.note(.99,'核對相同的逐日分數、不同的帳戶起點及所有交收缺口')
        out=campaign.close(run,dict(campaign=c,iteration=n,decision=expected,decision_signature=choice['signature'],
            plan=plan,lesson=lesson,findings=claims,details=details,summary=lesson['short'],public_rows=tables,
            claim_proof='protocol_hash',feedback_only=True),int(used))
    doc=dg.verified(registry.read(out['id']),inquiry.PROBE)
    notebook.post_outcome(doc)
    print(lesson['state'],lesson['short'],flush=True)
    return doc
if __name__=='__main__':
    dg.offline()
    execute(sys.argv[1])
