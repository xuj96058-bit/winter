"""Separate the research, decision and settlement evidence of an existing development experiment."""
from __future__ import annotations
import csv, gzip, json, math, statistics
from collections import Counter,defaultdict
from datetime import date
if __name__=='__main__':
    import runtime
    runtime.configure()
from ..alpha_lab import registry,protocol
from . import boundary as b, campaign,mission,followup,agenda
from .boundary import require
KIND='fusion_diagnosis'
ORDER=('legacy','daily','primary')
METHODS=('cost','quality','relative')
NAMES={'cost':'成本門檻 XGBoost','quality':'財務品質 LightGBM','relative':'費後相對排名 XGBoost','price':'價格基準',
       'sector':'行業調整','reversal':'反轉','simplify':'簡化','risk':'風險','rate':'利率','insider':'內部人','stability':'模型共識','factor':'因子'}
LABELS={'settlement':'交收或行情未核實','statistical':'不確定性仍大','unstable':'跨期反轉或時期不足','gain':'選股有相對增益',
        'inferior':'未勝價格基準','underwater':'帳戶費前已虧損','fee_flip':'成本使毛利轉虧','losing':'費後虧損',
        'positive':'帳戶正回報','ineligible':'只供探索','single_period':'剔除最佳一期後優勢不穩',
        'single_stock':'對單股敏感','missed_peak':'最佳配對時點受風控限制','timing':'部分機會未形成持股目標',
        'risk':'風控平倉需要對照','unpriced':'有效樣本不足','stress':'費用或容量敏感','cash_only':'全期空倉',
        'neutral':'行業及風險調整後缺乏增益','reference':'次要對照未過','drawdown':'超過回撤限制'}
SPEC=dict(version=1,method='per-axis, never a single reason; original 13 tests retained',
    objective='separate positive signal, negative implementation, and unresolved observations',
    confidence='same original block interval; leave-one-best-anchor descriptive, not a new hypothesis test',
    grading='L0 invalid, L1 phenomenon, L2 preliminary rank evidence, L3 executable candidate, L4 frozen only after separate adjudication, L5 independent, L6 prospective',
    exit_reason='group accounting by recorded reason; does not identify the effect of alternative exits',
    memory=['supported_components','failures','open_questions'],next='compare on the same dates changing one intervention',
    limits=agenda.LIMITS,strict='incomplete is unassessed, never a zero return',feedback='development only')
MODULES=['diagnostic',*followup.MODULES]
def offline():
    import os,sys
    from ..alpha_lab.worker import _offline
    require(os.environ.get('WINTER_ISOLATED_TEST')!='1','隔離測試不得接觸正式資料')
    sys.addaudithook(_offline)

def mean(seq):
    arr=[x for x in seq if x is not None and math.isfinite(x)]
    return statistics.fmean(arr) if arr else None
def plus(x):
    return x is not None and math.isfinite(x) and x>0
def pct(x):
    return '待核實' if x is None else f'{x:+.2%}'
def bp(x):
    return '待核實' if x is None else f'{x*10000:+.2f}'
def verified(d,kind=None):
    require((kind is None or d['kind']==kind) and d['state']=='completed' and d['research_only'] is True
         and d['fusion']==b.EXPECTED and not d['gate']['passed'] and not d['gate']['selection_permitted']
         and d['boundary']['witness_quotes']==0 and not d['boundary'].get('independent_quotes',0)
         and not any(d.get(k,True) for k in ('allow_witness','execution_authorized','independent_release','independent_test','cloud','paper_orders','paid_usd'))
         and d['registration']['code']==d['code']==b.fingerprint(d['registration']['modules']),
         '開發證據的來源、版本或權限失效')
    return d
def records(project=None):
    doc=mission.status(project)
    require(doc and doc['topics'] and not doc['project']['current'],'需要一輪沒有執行中課題的已登記研究')
    ready=[]
    for t in doc['topics']:
        if t['state']!='completed':continue
        d=verified(registry.read(t['registered']),'fusion_followup')
        require(d['commit']==t['signature'] and d['topic']==t['id'] and d['method']==t['branch']
            and d['signature']==t['development']['signed'] and d['project']==doc['project']['id']
            and d['registration']['design']['plan']==t['plan'] and d['registration']['design']['owner']==followup.code(),
            '課題的凍結設計不一致')
        ready.append((t,d))
    require(ready,'未找到完整的研究收據')
    return doc,ready
def attribution(closed):
    by_reason=defaultdict(list)
    by_name=Counter()
    for row in closed:
        by_reason[row['reason']].append(row)
        by_name[row['origin']]+=row['profit']
    exits={}
    for reason,items in sorted(by_reason.items()):
        paid=sum(r['paid'] for r in items)
        exits[reason]=dict(lots=len(items),realized=math.fsum(float(r['profit']) for r in items),
            paid=paid,weighted_days=sum(r['paid']*r['holding_days'] for r in items)/paid if paid else None)
    return dict(exits=exits,net_closed=math.fsum(x['realized'] for x in exits.values()),
               best=by_name.most_common(3),worst=list(reversed(by_name.most_common()[-3:])))
def concordance(events,decisions):
    planned={r['day']:r for r in decisions if r['valid'] and r.get('intended')}
    complete=[z for z in events if z['status']=='paired']
    if not complete:return {}
    require(len({z['day'] for z in complete})==len(complete),'決策重複')
    valid=[z for z in complete if z['day'] in planned]
    funded=[z for z in valid if planned[z['day']]['intended']['proposed_gross']>0]
    waived=[z for z in valid if planned[z['day']]['intended']['proposed_gross']<=0]
    best=max(complete,key=lambda z:float(z['delta']))
    choice=planned.get(best['day'],{}).get('intended',{})
    remaining=[float(z['delta']) for z in complete if z['day']!=best['day']]
    return dict(n=len(complete),best_date=best['day'],best_delta=float(best['delta']),best_brake=choice.get('brake'),
       best_target=choice.get('proposed_gross'),deleted_best=mean(remaining),valid_decisions=len(valid),targeted=len(funded),
       no_target=len(waived),missing_decisions=len(complete)-len(valid),
       positive=sum(float(z['delta'])>0 for z in complete),median=statistics.median(float(z['delta']) for z in complete),
       funded_gap=mean(float(z['delta']) for z in funded),empty_gap=mean(float(z['delta']) for z in waived),
       model=mean(float(z['model_net']) for z in complete),benchmark=mean(float(z['base_net']) for z in complete))
def axes(q,cash,link,exit_info,checks,stress_net=None):
    net=cash.get('net')
    gross=cash.get('gross')
    usable=cash.get('performance_usable',False) and net is not None
    delta=q['average_delta']
    flags=[]
    if not usable:flags+=['settlement' if cash.get('first_gap') or cash.get('unresolved') else 'cash_only']
    if q['pairs']<20:flags.append('unpriced')
    if delta is not None:flags.append('gain' if plus(delta) else 'inferior')
    if not checks['confidence']:flags.append('statistical')
    if not checks['cross_years']:flags.append('unstable')
    if not checks['admissible']:flags.append('ineligible')
    if not checks['neutral']:flags.append('neutral')
    if not checks['alternative']:flags.append('reference')
    if plus(delta) and not checks['concentration']:flags.append('single_stock')
    if plus(delta) and link.get('deleted_best') is not None and link['deleted_best']<.25*delta:flags.append('single_period')
    if link.get('no_target'):flags.append('timing')
    if link.get('best_target')==0 and link.get('best_brake') not in (None,'normal'):flags.append('missed_peak')
    if usable:
        flags.append('positive' if plus(net) else 'losing')
        if net<=0 and gross is not None:flags.append('fee_flip' if gross>0 else 'underwater')
        if not checks['gross_dd']:flags.append('drawdown')
        if plus(net) and stress_net is not None and stress_net<=0:flags.append('stress')
        if any(v.get('realized',0)<0 for k,v in exit_info.get('exits',{}).items()
               if k in ('regime_stop','drawdown_5','drawdown_8','drawdown_stop','probe_stop','daily_stop')):
            flags.append('risk')
    if not q.get('pairs'):tier=0
    elif not plus(delta) or not checks['parity']:tier=1
    elif usable and plus(net) and checks['stress'] and checks['gross_dd'] and checks['admissible']:tier=3
    else:tier=2
    supported=[z for z in flags if z in ('gain','positive')]
    issues=[z for z in flags if z not in ('gain','positive','risk','timing','missed_peak','statistical','settlement')]
    questions=[z for z in flags if z in ('risk','timing','missed_peak','statistical','settlement')]
    if 'gain' in supported and 'losing' in issues:questions.append('rank_to_cash')
    if 'positive' in supported and 'inferior' in issues:questions.append('market_vs_selection')
    return dict(tier='L'+str(tier),flags=flags,kept=supported,failed=issues,unresolved=questions,
         signal='missing' if delta is None else 'positive' if plus(delta) else 'nonpositive',
         account='unknown' if not usable else 'positive' if plus(net) else 'nonpositive',
         old_screen=all(checks.values()),independent=False)
def assess(t,d):
    require(d['id']==t['registered'],'未知課題')
    raw=b.artifact(d,'opportunities.csv').read_text(encoding='utf-8-sig')
    events=list(csv.DictReader(raw.splitlines()))
    ledger=json.loads(gzip.decompress(b.artifact(d,'cash_strict.json.gz').read_bytes()))
    q,cash,verdict=d['pairs'],d['cash']['strict'],d['outcome']
    link=concordance(events,ledger['decisions'])
    require(link['n']==q['pairs'] and len(events)==q['calendar'] and
        abs((link['model']-link['benchmark'])-q['average_delta'])<1e-10 and
        cash['matched']==ledger['summary']['matched'],'配對或帳戶不一致')
    stats=attribution(ledger['closed'])
    if cash['performance_usable']:
        require(abs(ledger['daily'][-1]['nav']/ledger['summary']['capital']-1-cash['net'])<1e-9 and
            abs(stats['net_closed']/ledger['summary']['capital']-cash['net'])<1e-8,'平倉與總額不符')
    checks=verdict['criteria']
    require(len(checks)==13 and all(checks.values())==verdict['credible_development'],'原驗收不一致')
    result=axes(q,cash,link,stats,checks,d['cash']['double']['net'])
    return dict(ordinal=t['ordinal'],method=d['method'],window=d['window'],run=d['id'],signature=d['signature'],
        question=t['question'],old=verdict['classification'],criteria=checks,link=link,axis=result,
        cash={k:cash[k] for k in ('net','gross','first_gap','drawdown','invested_days','mean_gross','cost_usd','unresolved_symbols','risk_verified_days','risk_compliant_days')},
        paired={k:q[k] for k in ('pairs','raw_delta','average_delta','min_deleted','stress_delta','interval','annual','neutral','ic')},
        attribution=stats if cash['performance_usable'] else None,interrupted_prefix_only=not cash['performance_usable'],
        training={'blocks':d['training']['blocks'],'algorithm':d['training']['algorithm'],'goal':d['training']['label']},
        false_legacy_rejection=verdict['classification']=='no_prediction' and plus(q['average_delta']),
        reopened_for_analysis=(verdict['classification']!='credible_dev' and plus(q['average_delta']) and
                              (checks['confidence'] or sum(checks.values())>=10)))
def public(a):
    return {'序號':a['ordinal'],'期間':a['window'],'方法':NAMES.get(a['method'],a['method']),
        '層級':a['axis']['tier'],'配對差額 bp':bp(a['paired']['average_delta']),
        '剔除最佳期 bp':bp(a['link']['deleted_best']),'嚴格費後':pct(a['cash']['net']),
        '原有門檻':str(sum(a['criteria'].values()))+'/13','分項觀察':'、'.join(LABELS[k] for k in a['axis']['flags'])}
def evaluate(project=None):
    doc,ready=records(project)
    wide=campaign.checked('fusion_breadth')
    design=dict(SPEC,project=doc['project']['id'],parents=[d['signature'] for t,d in ready],owner=followup.code(),
               requested=list(METHODS),expansion=wide['signature'])
    with campaign.registered(KIND,'逐項檢查選股、風控和現金結果',wide['config'],ready[-1][1]['id'],design,MODULES,len(ready)) as run:
        run.boundary=dict(witness_quotes=0,independent_quotes=0,derived_only=True,new_market_rows=0)
        results=[]
        for i,(t,d) in enumerate(ready):
            run.note(.08+.84*i/len(ready),'核對開發課題 '+str(t['ordinal'])+' 的訊號、持倉、費用及平倉')
            results.append(assess(t,d))
        flags=Counter(k for a in results for k in a['axis']['flags'])
        result=dict(reviews=results,totals=dict(flags),levels=dict(Counter(a['axis']['tier'] for a in results)),
            previous_failure_but_gain=sum(a['false_legacy_rejection'] for a in results),
            matrix=dict(Counter(a['axis']['signal']+'/'+a['axis']['account'] for a in results)),
            public_rows=list(map(public,results)),summary='同一題可有多項觀察。沒有完整交收的帳戶保留空值。退出類別只歸集損益，須另作對照才能判斷改動效果。')
        return campaign.close(run,result,len(ready))
if __name__=='__main__':
    offline()
    print(evaluate()['matrix'])
