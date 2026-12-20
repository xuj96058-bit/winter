"""Rebuild the selected history, ledgers and C decisions using the dev receipts only. Never train or dispatch."""
from __future__ import annotations
import json,gzip,sys,math,argparse
from pathlib import Path
from collections import Counter
if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    import runtime
    runtime.configure()
from winter_agents.alpha_lab import registry,protocol
from winter_agents.fusion_research import (learning_memory as lm,diagnostic as dg,execution_lab as ex,
    guarded,crosswalk,wide_retest,method_trial as mt,choice_engine as ce,inquiry,notebook,
    laboratory,modeling,boundary as b,schedule_probe as sp,retest,forecast_probe)
from winter_agents.fusion_research.boundary import require
import numpy as np

def get_blocks(d,order):
    rows=json.loads(b.artifact(d,'blocks.json').read_bytes())
    for row in rows:
        require(set(row['cash'])==set(mt.menu(order)) and set(row['signals'])==set(order),'arbitrary action')
        row['cash']={k:row['cash'][k] for k in mt.menu(order)}
        row['signals']={k:row['signals'][k] for k in order}
    return rows
def verify_rolling(d,order,revision=False):
    blocks=get_blocks(d,order)
    trials=d['details']['trials'] if revision else d['trials']
    require(len(blocks)==len(trials)+1,'missing block')
    for i,t in enumerate(trials,1):
        past=blocks[:i]
        begin=blocks[i]['begin']
        require(begin>past[-1]['end'] and begin==t['begin'],'overlapping calendar')
        original=mt.choose(past,order,begin)
        packed=dict(plan=original,signature=protocol.digest(original))
        require(json.loads(b.artifact(d,'before-'+begin+'.json').read_bytes())==packed,'predecision changed')
        if revision:
            pick=guarded.choose(past,order,begin,d['details']['opening'])
            require(json.loads(b.artifact(d,'guard-'+begin+'.json').read_bytes())==pick and
                    guarded.outcome(pick,blocks[i])==t,'revised assignment differs')
        else:require(mt.observe(packed,blocks[i],past)==t,'observation does not match')
    if revision:require(guarded.grade(trials)==d['details']['comparisons'],'revised grades differ')
    else:require(mt.contrasts(trials)==d['method_score'],'C grades differ')
    return len(trials)
def ledger(row):
    series=row['series']
    require(row['max_error']<1.e-4 and 0<=len(series)<=row['days'],'ledger boundary failure')
    if not row['complete']:
        require(all(row[k] is None for k in ('net','fee','gross','drawdown','exposure')),'incomplete account was valued')
        return False
    require(len(series)==row['days'] and row['first']==series[0][0] and row['last']==series[-1][0]
        and row['first_gap'] is None and not row['unresolved'],'full account conditions not met')
    nav=peak=ex.POLICY['capital']
    dd=fees=exposure=0.
    last=''
    for date,mark,net,held,cost,_,_ in series:
        require(date>last and 0<=held<=1.00000001 and abs(mark/nav-1-net)<1e-9 and cost>=0,
             'nonmonotonic or broken daily mark')
        nav=mark
        last=date
        peak=max(peak,nav)
        dd=max(dd,1.-nav/peak)
        fees+=cost
        exposure+=held
    capital=ex.POLICY['capital']
    require(abs(nav/capital-1-row['net'])<1e-8 and abs(fees/capital-row['fee'])<1e-8 and
          abs((nav+fees)/capital-1-row['gross'])<1e-8 and abs(dd-row['drawdown'])<1e-8 and
          abs(exposure/row['days']-row['exposure'])<1e-8 and
          abs(sum(x['realized'] for x in row['exits'].values())/capital-row['net'])<1.e-7,
          'daily, funding, fee, drawdown or exits do not reconcile')
    return True
def check_accounts(d):
    counts=Counter()
    for fn in ('accounts.jsonl.gz','books.jsonl.gz','offsets.jsonl.gz','shuffle.jsonl.gz'):
        if fn not in d['artifacts']:continue
        with gzip.open(b.artifact(d,fn),'rt',encoding='utf8') as f:
            for line in f:
                row=json.loads(line)
                counts['paths']+=1
                counts['sessions']+=len(row['series'])
                if ledger(row):counts['complete']+=1
                else:counts['unvalued']+=1
    return counts
def offset_test(d):
    x=d['details']
    rows={(r['offset'],r['name'],r['rule'],r['pressure']):r for r in x['rows']}
    require(len(rows)==x['accounts']==120,'missing offset account')
    for case in sp.SPEC['cost']:
        for m in ('price','relative'):
            pairs=[(rows[(o,m,x['rule'],case)],rows[(o,m,'base',case)]) for o in x['offsets']]
            require(sp.compare(pairs)==x[m][case],'mismatched starting offset')
        for r in ('base',x['rule']):
            pairs=[(rows[(o,'relative',r,case)],rows[(o,'price',r,case)]) for o in x['offsets']]
            require(sp.compare(pairs)==x['comparisons'][r][case],'price pairing changed')
def inspect():
    state=laboratory.available()
    require(state is not None,'missing research notebook')
    s=lm.sources()
    c=inquiry.identity(s)
    require(c==state['campaign'],'evidence release mismatch')
    expected=inquiry.prior(c,state)
    documents=list(s.values())
    require(len(state['decisions'])==len(expected)+1,'finish feedback first')
    for i,item in enumerate(state['decisions']):
        d=ce.validate(registry.read(item['proof']),s,expected[:i])
        documents.append(d)
    n_rolled=verify_rolling(s['small'],crosswalk.GROUP)+verify_rolling(s['wide'],wide_retest.METHODS)
    hypotheses=set()
    for event in expected:
        d=dg.verified(registry.read(event['run']),'fusion_probe')
        require(d['plan']==d['registration']['design']['proposal'] and d['plan']['key'] not in hypotheses
            and d['plan']['key']==protocol.digest(d['plan']['design']),'unplanned rerun')
        hypotheses.add(d['plan']['key'])
        design=d['plan']['design']
        family=design['family']
        if family=='review':n_rolled+=verify_rolling(d,crosswalk.GROUP,True)
        elif family=='schedule':offset_test(d)
        else:
            require(family in forecast_probe.ALLOWED and d['lesson']==forecast_probe.assess(design,d['details']['windows']),
                'unrecognized hypothesis or decision')
            for k,report in d['details']['windows'].items():
                with np.load(b.artifact(d,k+'-forecast.npz'),allow_pickle=False) as archive:
                    require(modeling.fingerprint_array(archive['score'])==report['score_hash'],'forecast mismatch')
                require(all(r['last_label']<r['price_cutoff']<r['first_forecast'] for r in report['training']['folds']),
                        'train and score overlap')
        documents.append(d)
    account_checks=Counter()
    for d in documents:
        require(not d['gate']['selection_permitted'] and not d['gate']['passed'] and
            d['registration']['code']==d['code']==b.fingerprint(d['registration']['modules']) and
            d['boundary']['witness_quotes']==0 and not d['boundary'].get('independent_quotes',0)
            and d['paid_usd']==0 and not d['cloud'] and not d['execution_authorized'],'unauthorized source')
        for fn in d['artifacts']:b.artifact(d,fn)
        account_checks.update(check_accounts(d))
    initial=0
    for k in dg.ORDER:
        retest.vectors(s[k])
        for name,summary in s[k]['results'].items():
            if summary['replayed']:
                original=dg.verified(registry.read(summary['replayed']),'fusion_followup')
                require(summary['score_hash']==original['scores_hash'] and summary['criteria']==original['outcome']['criteria']
                   and summary['original_cases']['strict']['ledger_hash']==original['cash']['strict']['ledger_hash'],'original replay mismatch')
                initial+=1
    return dict(campaign=c,receipts=len(documents),decisions=len(state['decisions']),probes=len(hypotheses),
           memory=len(state['claims']),observations=dict(Counter(r['status'] for r in state['claims'])),
           model_replays=initial,rolling_choices=n_rolled,cash=dict(account_checks),
           execution=False,paid=0,independent=False,verified=True)
if __name__=='__main__':
    dg.offline()
    p=argparse.ArgumentParser()
    p.add_argument('--output',type=Path)
    args=p.parse_args()
    result=inspect()
    if args.output:
        with args.output.open('x',encoding='utf8') as f:json.dump(result,f,ensure_ascii=False,indent=2)
    print(protocol.encode(result))
