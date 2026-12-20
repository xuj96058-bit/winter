"""Offline close policies over the original Phase 11 clearing engine. No global policy mutation."""
from __future__ import annotations
from collections import Counter
import gzip,math
from ..phase11 import portfolio as port,portfolio_risk as risk,portfolio_policy as policy,clearing
from ..alpha_lab import protocol
from . import diagnostic as diag
from .boundary import require

RULES={
 'base':'原市況交易規則',
 'age5':'最早一筆持有滿 5 日後該股下期開盤退出',
 'age10':'最早一筆持有滿 10 日後該股下期開盤退出',
 'age20':'最早一筆持有滿 20 日後該股下期開盤退出',
 'equal':'同組股票按最低可用單股風險權重等額配置',
 'stress_hold':'下跌壓力期只准保留原倉，總倉位最高 25%',
 'dd4':'首個回撤制動點由 5% 提前至 4%',
 'reentry':'市況停買結束後第一次許可加倉時只買入一半增量',
 'turnover':'保留符合正分及風險條件的持股，停用自選換股',
 'double':'成交摩擦加倍，仍採嚴格交收',
 'thin':'降低流動性，仍採嚴格交收'}
POLICY=dict(variants=RULES,one_factor=True,reference='Phase11 X/regime, underlying estimates held fixed across variants',
    sell='no same-open release of proceeds or slots',clock='post-close decision, next regular opening; estimates from current or past',
    validity='first unpriced right or missing cash close invalidates whole path; no shortening of an incomplete account',
    exposure='exposure can differ. Account differences are not isolated stock-selection alpha',
    capital=100000,stress_calendar='strict',mode='long only',defaults=port.rules())
VARIANTS=tuple(RULES)
BASE_ARMS=('base','double','thin')
def check_rule(rule):
    require(rule in VARIANTS,'未登記的交易實驗')
def bracket(variant,state,account,old,memory,prior):
    """Hold corporate processing, absolute loss protection and unknown-state exclusion constant."""
    check_rule(variant)
    data=account
    if variant=='dd4' and .04<=account['drawdown']<policy.DD1:
        data=dict(account,drawdown=policy.DD1)
    stress=variant=='stress_hold' and state['regime']=='down_stress'
    cap,allow,status=policy.brake('risk' if stress else 'regime',state['regime'],data,old,memory,prior)
    if stress and cap>0:
        allow=False
        cap=min(.25,cap)
        status='stress_no_add'
    if state['regime']=='unknown':require(not allow and cap==0,'未知市況不能加倉')
    return cap,allow,status

def choose(variant,state,forecast,sectors,view,i,reference):
    old,memory,prior=policy.account_state('regime',state,view,i)
    stocks=state['stocks']
    gross_cap,allow,status=bracket(variant,state,view,old,memory,prior)
    scheduled=i%policy.INTERVAL==0
    refill=bool(not scheduled and prior.get('refill'))
    review=scheduled or refill
    reject=Counter()
    changed_rule=False
    wait=bool(prior.get('guard_reentry'))
    if status=='regime_stop':wait=True
    if gross_cap<=0:
        plan,reason={},status
        reject[reason]+=1
    elif review:
        ranked=policy.rank('regime',forecast,stocks,reject)
        if not allow:ranked=[s for s in ranked if s in old]
        ages={s:0 for s in old} if variant=='turnover' else view['ages']
        held,swaps=policy.select('regime',ranked,old,ages,refill,prior,sectors,reference)
        caps=policy.bounds('regime',held,stocks,old,allow,set(ranked))
        if variant=='equal' and caps and allow and not refill:
            ceiling=min(caps.values())
            caps={s:ceiling for s in caps}
        plan=policy.limit(caps,gross_cap,stocks,True)
        reason='refill' if refill else 'rebalance'
        if not plan:reason='no_eligible_position'
    else:
        caps=policy.bounds('regime',old,stocks,old,False,set())
        plan=policy.limit(caps,gross_cap,stocks,True)
        reason='hold'
    if variant.startswith('age'):
        limit=int(variant[3:])
        expired=[s for s in old if view['ages'][s]>=limit and s in plan]
        if expired:
            plan={s:w for s,w in plan.items() if s not in expired}
            changed_rule=True
    target=policy.fund(plan,old,view['cash']/view['nav'],memory,reject,catchup=refill,paired=False)
    if variant=='reentry':
        if wait and allow and any(w>old.get(s,0.)+risk.EPS for s,w in target.items()):
            target={s:w-.5*max(0.,w-old.get(s,0.)) for s,w in target.items()}
            changed_rule=True
            wait=False
        memory['guard_reentry']=wait
    if memory['refill']:reason='reserve_then_refill'
    audit=risk.inspect(state,target,sectors,reference)
    changes=port._actions(old,target)
    changed=any(label!='hold' for label in changes.values())
    if changed and status in ('drawdown_5','drawdown_8') and reason in ('rebalance','refill','hold'):
        reason=status
    elif reason=='hold' and changed:
        reason='mandatory_reduction'
    if changed_rule and changed:reason=variant
    increases={s:w-old.get(s,0.) for s,w in target.items() if w-old.get(s,0.)>risk.EPS}
    require(all(s in forecast and forecast[s]>0 and math.isfinite(forecast[s]) for s in increases),'不可對未獲正分股票加倉')
    require(len(old.keys()|target.keys())<=risk.SLOTS and audit['risk_limits']
        and audit['largest']<=risk.MAX_NAME+risk.EPS and audit['gross']<=gross_cap+risk.EPS
        and math.fsum(increases.values())<=view['cash']/view['nav']+risk.EPS
        and (not increases or allow),'已觸及交易、名額、現金或風險上限')
    if not changed and not review and gross_cap>0:target=None
    return target,reason,memory,status,audit['gross'],review

class Source:
    def __init__(self,ds):
        self.ds=ds
        self.days=ds.days
        self.states=ds.after
        self.sectors=ds.sectors
        self.events=ds.calendars['strict']
        self.refs={}
    def quotes(self,t,symbols):return self.ds.prices[self.days[t]]
    def reference(self,day):
        if day not in self.refs:
            self.refs[day]=risk.benchmark(self.states[day],self.sectors[day])
        return self.refs[day]

def path(feed,signals,variant,*,start=0,stop=None,pressure=None,tick=lambda:None,trace=False):
    """A separate account in every window. Incomplete paths carry neither a final return nor a drawdown."""
    check_rule(variant)
    if stop is None:stop=len(feed.days)
    require(0<=start<stop<=len(feed.days) and stop-start>=3,'研究時段太短')
    scenario=pressure or (variant if variant in ('double','thin') else 'base')
    require(scenario in ('base','double','thin') and (variant not in ('double','thin') or scenario==variant),'交易摩擦不符')
    acc=clearing.Account(scenario=scenario)
    seen=[]
    last=None
    reason_counts=Counter()
    brake_counts=Counter()
    held=violations=targeted=orders=0
    exposure=beta_exposure=0.
    missing_risk=0
    for step,t in enumerate(range(start,stop)):
        if step%80==0:tick()
        day=feed.days[t]
        view=acc.advance(day,feed.quotes(t,set(acc._lots).union(acc._buys)),feed.events.get(day,()))
        if not view['valid']:break
        require(view['cash']>=-1e-6 and len(view['positions'])<=risk.SLOTS and view['exposure']<=view['nav']+1.e-6,'現金或倉位不符')
        state=feed.states[day]
        sectors=feed.sectors[day]
        reference=feed.reference(day)
        if view['positions']:
            mark=risk.inspect(state,view['weights'],sectors,reference)
            held+=1
            exposure+=mark['gross']
            violations+=int(not mark['risk_limits'])
            if mark['beta'] is not None:beta_exposure+=mark['beta']
            else:missing_risk+=1
        target,reason,status=None,'hold','end'
        if t<stop-2 and view['nav']>0:
            if last is not None:view['brake']=last
            target,reason,last,status,gross,review=choose(variant,state,signals[day],sectors,view,step,reference)
            targeted+=int(gross>0)
            brake_counts[status]+=1
        elif t==stop-2:target,reason={},'final_exit'
        if target is not None:
            acc.submit(day,target,reason)
            reason_counts[reason]+=1
            orders+=1
        if trace:seen.append([day,view['nav'],view['net'],view['exposure']/view['nav'],view['cost'],status,reason])
    book=acc.report()
    z=book['summary']
    full=bool(z['matched'] and len(book['daily'])==stop-start and held>0)
    require(not z['execution_authorized'] and not z['opening_cash_reuse'] and not z['opening_slot_reuse']
            and z['max_audit_error']<=1.e-4,'現金帳戶核對失敗')
    if full:
        require(z['valid'] and not z['unresolved'] and not z['pending_buys'] and z['first_gap'] is None
              and abs(math.prod(1+v['net'] for v in book['daily'])-1-z['net'])<1.e-8
              and abs(sum(v['profit'] for v in book['closed'])/z['capital']-z['net'])<1.e-7,'日回報與平倉現金不一致')
    count=stop-start
    out=dict(rule=variant,pressure=scenario,first=feed.days[start],last=feed.days[stop-1],days=count,
        marked=sum(x['valid'] for x in book['daily']),first_gap=z['first_gap'],issues=z['issues'],unresolved=z['unresolved_symbols'],
        complete=full,net=z['net'] if full else None,gross=z['gross'] if full else None,
        drawdown=z['drawdown'] if full else None,fee=z['cost'] if full else None,
        exposure=exposure/count if full else None,beta=beta_exposure/count if full and not missing_risk else None,
        turnover=z['turnover']*252/count if full else None,fills=z['fills'],trades=z['trades'],
        held_days=held,drift_days=violations,missing_risk_days=missing_risk,active_targets=targeted,
        reasons=dict(reason_counts),brakes=dict(brake_counts),submitted=orders,max_error=z['max_audit_error'],
        ledger=protocol.digest(book['orders']),decisions=protocol.digest(book['targets']),series=seen if trace else None,
        exits=diag.attribution(book['closed'])['exits'] if full and trace else None)
    return out

def diff(row,base):
    comparable=(row['complete'] and base['complete'] and row['first']==base['first'] and row['last']==base['last'])
    return {k:row[k]-base[k] if comparable and row[k] is not None and base[k] is not None else None
            for k in ('net','drawdown','fee','exposure','turnover')}

def compact(row):
    return {k:v for k,v in row.items() if k not in ('series','exits','brakes','reasons')}
def write(file,doc):
    file.write((protocol.encode(doc)+'\n').encode())
def stream(run,name):
    return gzip.GzipFile(filename=str(run.at/name),mode='xb',compresslevel=3,mtime=0)
def days_by_year(days):
    out={}
    for i,day in enumerate(days):
        label=day[:4]
        if label not in out:out[label]=[i,i+1]
        out[label][1]=i+1
    return out
