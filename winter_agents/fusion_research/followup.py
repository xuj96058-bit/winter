"""An offline worker may fit one pre-registered development hypothesis from the continuous planner."""
from __future__ import annotations
import time,sys
if __name__=='__main__':
    import runtime
    runtime.configure()
from pathlib import Path
import numpy as np
import pandas as pd
from ..alpha_lab import registry,protocol
from ..continuous import store,evidence_quality
from ..position_review import replay as reserved
from ..phase11 import experiments
from . import agenda,mission,modeling,models,balanced,bridge,material,comparison,replay,targets
from .boundary import require,registered,sha,fingerprint

KIND='fusion_followup'
MODULES=['agenda','mission','followup',*balanced.MODULES]
def code():
    source=Path(__file__).resolve().parent.parent
    extra={name:sha(source/name) for name in ('continuous/planner.py','continuous/review.py','continuous/evidence_quality.py',
                          'continuous/service.py','strategy_rsi/methods.py','position_review/rules.py','position_review/replay.py')}
    return protocol.digest(dict(experiment=fingerprint(MODULES),owner=extra))
def authorized(t):
    with mission.connect() as db:
        p=mission.get(db,t['project'])
        current=mission.topic(db,t['id'])
        if (not p or p['current']!=t['id'] or p['state'] not in ('run','pause') or store.now()>=p['deadline']
            or not current or current['attempts']!=t['attempts'] or current['state']!='running' or current['signature']!=t['signature']):
            raise registry.Stopped()
    return p
def guard(run,t):
    original=run.tick
    last=[0.]
    def check():
        if time.monotonic()-last[0]>.9:
            while authorized(t)['state']=='pause':
                original()
                time.sleep(1.)
            last[0]=time.monotonic()
        original()
    run.tick=check

def derisk(ds,vec):
    values=np.asarray(vec).reshape(-1,len(ds.run.names)).copy()
    offset=len(values)-len(ds.days)
    for i,day in enumerate(ds.days):
        stocks=ds.after[day]['stocks']
        sectors=ds.sectors[day]
        beta=np.array([(stocks.get(s) or {}).get('beta') for s in ds.run.names],float)
        sic=np.array([sectors.get(s,'') for s in ds.run.names])
        z=values[offset+i]
        use=np.isfinite(z)&np.isfinite(beta)&(sic!='')
        z[~use]=np.nan
        if use.sum()<8:
            z[:]=np.nan
            continue
        group,id0=np.unique(sic[use],return_inverse=True)
        x=np.column_stack((np.eye(len(group))[id0],beta[use]))
        coefs,_,n,_=np.linalg.lstsq(x,z[use],rcond=None)
        if use.sum()-n>=4:z[use]-=x@coefs
        else:z[:]=np.nan
    return values.ravel()

def transform(ds,z,kind,combined,forecasts):
    raw=np.asarray(z,float)
    cost=combined.f_cost_entry.to_numpy(float)
    noise=combined.f_cost_risk20.to_numpy(float)
    if kind=='plain':out=raw
    elif kind=='hurdle':out=raw-2*cost
    elif kind=='uncertainty':out=raw-2*cost-.1*noise
    elif kind=='residual':out=derisk(ds,raw)
    elif kind=='consensus':
        v=forecasts['price'].to_numpy(float)
        out=np.minimum(raw,v)
    elif kind=='contrarian':
        vol=np.maximum(.001,ds.frame.f_vol20.to_numpy(float))
        ret=ds.frame.f_ret.to_numpy(float)
        out=raw-.002*np.clip(ret/vol,-3.,3.)
    else:raise ValueError('未登記的轉換')
    require(not (np.isfinite(out)&~np.isfinite(raw)).any() and not np.isinf(out).any(),'候選越界')
    return out

def classify(q,cash,vs,replica,exploratory):
    g=agenda.LIMITS
    strict=cash['strict']
    usable=strict['performance_usable'] and strict['net'] is not None
    checks={'parity':q['pairs']>=g['min_pairs'],'neutral':q['neutral']['days']>=g['min_controlled_dates'] and
          (q['neutral']['increment'] or 0)>0,'increment':(q['average_delta'] or 0)>0,'strict':bool(usable),
          'profit':usable and strict['net']>0,'gross_dd':usable and strict['drawdown']<=g['max_drawdown'],
          'stress':(q['stress_delta'] or 0)>0 and all((cash[k].get('net') or 0)>0 for k in ('double','thin','conditional')),
          'concentration':(q['min_deleted'] or 0)>0 and q['largest_share'] is not None and q['largest_share']<=g['max_positive_share'],
          'confidence':bool(q['interval'] and q['interval'][0]>0),'cross_years':q['positive_years']>=2,
          'alternative':(vs['average_delta'] or 0)>0,'original':not replica,'admissible':not exploratory}
    if replica:reason='duplicate'
    elif not checks['parity']:reason='insufficient'
    elif not usable:reason='data_gap' if strict['first_gap'] else 'insufficient'
    elif not checks['increment'] and (q['raw_delta'] or 0)>0:reason='cost'
    elif not checks['increment'] or not checks['profit']:reason='no_prediction'
    elif not checks['stress']:reason='cost'
    elif not checks['concentration']:reason='concentration'
    elif not checks['cross_years'] or not checks['neutral']:reason='conditional'
    elif not checks['admissible']:reason='insufficient'
    elif not all(checks.values()):reason='fragile'
    else:reason='credible_dev'
    return dict(classification=reason,criteria=checks,credible_development=all(checks.values()),
        counts=dict(pairs=q['pairs'],residual=q['neutral']['days'],years=q['positive_years']),
        parity=checks['parity'],route=evidence_quality.ROUTES[reason][0],qualified=False)

def validate(t):
    p=authorized(t)
    chosen=t['plan']
    branch=chosen['branch']
    spec=agenda.QUESTIONS[branch]
    require(chosen['window']==t['window'] and chosen['release']==p['release']==agenda.version() and
        list(spec[1:])==[chosen['model'],chosen['blocks'],chosen['label'],chosen['transform'],chosen['reference']]
        and chosen['limits']==agenda.LIMITS,'已鎖定計劃有變')
    with mission.connect() as db:
        attempt=db.execute('select code from cr_fusion_attempts where topic=? and attempt=?',
                           (t['id'],t['attempts'])).fetchone()
        require(attempt and attempt[0]==code(),'登記後實作有變，暫停')
    return chosen
def run_trial(t):
    plan=validate(t)
    key=plan['window']
    m=models.verified(key)
    inp=material.verified(key)
    require(m['id']==plan['sources'][0] and balanced.verified(key)['id']==plan['sources'][1],'研究上游不符')
    design=dict(plan=plan,commit=t['signature'],topic=t['id'],attempt=t['attempts'],owner=code(),tape=m['tape'],
                comparison=comparison.DESIGN,source=m['signature'],cost=targets.DESIGN,experiment='one conditional question')
    with registered(key,KIND,design,MODULES,6500) as run:
        mission.bind(t,run.rid)
        guard(run,t)
        ds=bridge.Dataset(run,inp)
        require(ds.tape_hash==m['tape'],'行情或風控版本有變')
        run.note(.22,'由自主選題調用 Alpha Lab，鎖定同一批股票和當日已知欄位')
        combined,groups,inventory=modeling.setup(ds)
        labs,audit=targets.calculate(ds)
        require(audit==m['target_audit'],'標籤覆核錯誤')
        forecasts=models.vectors(m)
        run.note(.33,'重新擬合 '+plan['model']+'，用開發日曆清除未到期標籤')
        spec=(plan['model'],tuple(plan['blocks']),plan['label'])
        values,meta=modeling.model(ds,combined,groups,labs,spec)
        vec=transform(ds,values,plan['transform'],combined,forecasts)
        run.note(.46,'檢驗原假設、替代解釋及名義倉位配對')
        digest=modeling.fingerprint_array(vec)
        replica=[k for k,v in m['hashes'].items() if v==digest]
        cal=comparison.Calendar(ds,labs)
        events,q=cal.compare(plan['branch'],forecasts['price'],vec)
        _,vs=cal.compare(plan['branch'],forecasts[plan['reference']],vec)
        pd.DataFrame([{k:v for k,v in row.items() if k!='contribution'} for row in events]).to_csv(
            run.at/'opportunities.csv',index=False,encoding='utf-8-sig')
        np.savez_compressed(run.at/'forecast.npz',score=vec)
        mapped={'X':models.signal(ds,vec)}
        cash={}
        for i,case in enumerate(experiments.CASES):
            run.note(.55+.085*i,'原現金帳戶核對 · '+case)
            book,stats=ds.run_book('X/regime',mapped,ds.after,case)
            cash[case]=models.book_info(run,book,stats,'cash_'+case,case in ('strict','conditional'))
            del book
        run.note(.91,'檢查最大個股、成本與期間依賴，保存失敗原因')
        outcome=classify(q,cash,vs,replica,meta['exploratory'])
        rows=[dict(項目='相對價格的每期費後差異 bp',結果=str(models.metric_text(q['average_delta'],1.e4))),
              dict(項目='剔除一隻股票後最差差異 bp',結果=str(models.metric_text(q['min_deleted'],1.e4))),
              dict(項目='嚴格費後累計 %',結果=str(models.metric_text(cash['strict']['net'],100))),
              dict(項目='雙倍摩擦累計 %',結果=str(models.metric_text(cash['double']['net'],100)))]
        require(code()==design['owner'],'工作期間實作有變')
        authorized(t)
        return run.complete(dict(topic=t['id'],project=t['project'],commit=t['signature'],attempt=t['attempts'],
            dataset=m['id'],method=plan['branch'],summary=plan['question']+' '+evidence_quality.ROUTES[outcome['classification']][1],
            public_rows=rows,training=meta,scores_hash=digest,replica=replica,pairs=q,reference=vs,
            cash=cash,source_access=inventory,outcome=outcome,tape=ds.tape_hash),
            int(2*len(events)+ds.cfg['folds']*(meta['requested']+1)+len(cash)+2))
def main():
    import runtime
    from ..alpha_lab.worker import _offline
    sys.addaudithook(_offline)
    runtime.configure()
    if len(sys.argv)!=2:raise ValueError('缺少登記')
    with mission.connect() as db:t=mission.topic(db,sys.argv[1])
    run_trial(t)
if __name__=='__main__':main()
