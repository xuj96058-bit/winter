"""Post-selection stress study. No optimisation, witness quote, live orders or independent status."""
from __future__ import annotations
from collections import Counter
from types import SimpleNamespace
import math,gzip,json,hashlib,itertools
import numpy as np
import pandas as pd
from ..alpha_lab import alpha_models as ml, protocol, service
from ..alpha_lab.hub_io import Snapshot
from ..continuous import samples
from ..strategy_rsi import journal
from ..phase11 import clearing,clearing_history,tape
from . import broad_pool as pool, campaign, breadth as wide, comparison as paired, balanced
from .boundary import artifact, require
from .breadth_reader import LO, HI
KIND='fusion_challenge'
ARMS=['price','relative','lottery','momentum','defensive','linear']
FIT=['price','relative','linear']
MODULES=wide.MODULES+['challenge']
LEDGER_VARIANTS=['base','double','thin']
CYCLES=[10,11]
RULES=dict(methods=ARMS,all_offsets=True,clocks=CYCLES,account='Phase11 adjusted cash-only existing ten slots, no proceeds or slot reuse',
          rotation='10 day rotating mandate, or 10 full days then liquidation before a new decision every 11 sessions',
          signals='unchanged after prior annual purge; no opportunity filter on future price; known announcements not selected',
          legs='common maximum sizing by all six sets, continuous membership for isolated label, record first failure in whole book',
          uncertainty='annual mean paired differences with exhaustive two-sided year sign flips and conservative multiplicity across 9 original variants',
          household='A common complete basket comparison and pair-only estimate, unverified dates separate',
          selected='relative vs price after seeing first anchor. Exploratory. Offsets overlap; never count as independent.',
          final='no new ideas from incomplete results; no unobserved liquidation credit; no selection',stresses=LEDGER_VARIANTS)
def reserve_archived(run,old,pre):
    cad,adm,links,snapshot=pre
    plan=old['registration']['design']
    require(snapshot==plan['market_hub'] and run.signed['design']['upstream']==old['signature'],'數據版本變更')
    for field in ('symbols','debits','selection'):
        require(cad[field]==plan['admissions'][field],'開發股票範圍變動')
    sealed=pool.quarantine()
    with journal.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        samples.sync(db)
        check=pool.select(adm,links,samples.rows(db),sealed)
        require(check==cad,'新樣本登記與股票池衝突')
        def keys(rid):
            return sorted(x[0] for x in db.execute("""select symbol from a3_external where run=? and lo=? and hi=?
                and role='alpha_dev'""",(rid,LO,HI)))
        require(keys(old['id'])==cad['debits'],'原開發登記不符')
        for symbol in cad['debits']:samples._append(db,run.rid,symbol,LO,HI,'alpha_dev')
        require(keys(run.rid)==cad['debits'],'未完整登記')
    run.src=Snapshot(service.market_root(),run.tick)
    require(run.src.version==snapshot,'資料版本不符')
    run.cal=protocol.dates(service.market_root(),run.signed['config'])
    run.names=cad['symbols']
    run.boundary={**old['boundary'],'same_cohort':old['id'],'new_exposure':False}

def no_external_features():
    return dict(industry=pd.DataFrame(columns=['symbol','day','available_on','through_day','sic_division']),
        vol=pd.DataFrame(columns=['day','available_on','index_code','close']),
        rates=pd.DataFrame(columns=['day','tenor','source_asof_utc','yield_percent']))

def reestimate(run,ds,y,old):
    nday,n=y.shape
    main=pd.DataFrame({k:ds.x[k].ravel() for k in wide.COLUMNS},copy=False)
    dates=pd.DatetimeIndex(run.cal)
    session=np.repeat(np.arange(nday),n)
    cut=np.asarray(dates.year>=2018)
    raw=y.ravel()
    rank=pd.DataFrame(y).rank(axis=1,pct=True).sub(.5).to_numpy().ravel()
    cal=SimpleNamespace(session=session,symbol=np.tile(np.arange(n),nday))
    native=ml.backends(['xgboost'])
    predictions={m:np.full(len(main),np.nan) for m in FIT}
    folds=json.loads(artifact(old,'broad-folds.json').read_bytes())
    require([f['year'] for f in folds]==list(range(2018,2026)),'跨年分隔不同')
    for j,f in enumerate(folds):
        yr=f['year']
        run.note(.09+j*.061,'核對 '+str(yr)+' 年模型、訓練標籤及擴展調倉日期')
        train,test=wide.subset(session,ds.eligible.ravel(),raw,yr,dates.year.to_numpy(),cut)
        require(len(train)==f['train'] and run.cal[session[train].max()+11]==f['last_train_exit'],'樣本分隔有變')
        for m in FIT:
            kind,goal,keys=wide.METHODS[m]
            cal.y=raw if goal=='net' else rank
            seed=(wide.SEED+yr)%(2**31)
            x=ml.design(main,cal,train,keys,seed)
            ref=f['models'][m]
            require(x.report()['design_sha256']==ref['design_sha256'],'模型樣本版本有變')
            model=ml.fit(kind,x,cal.y[x.ids],native,seed)
            require(model.details['model_sha256']==ref['model'],'模型重訓不一致')
            ids,testx=x.apply(main,test)
            require(np.array_equal(ids,test),'預測缺失')
            predictions[m][ids]=model.score(testx)
            run.tick()
    return dict(momentum=ds.x['m60'],defensive=-ds.vol,**{m:r.reshape(y.shape) for m,r in predictions.items()})
def build(run,ds,y,liq,op,preds,old):
    start=int(np.flatnonzero(wide.anchors_for(run.cal))[0])
    historic={r['day']:r for r in (json.loads(q) for q in gzip.decompress(artifact(old,'broad-pairs.jsonl.gz').read_bytes()).splitlines()) if r['arms']}
    names=np.asarray(run.names)
    schedule={}
    compared=0
    for i in range(start,len(run.cal)-11):
        if i%50==0:run.tick()
        day=run.cal[i]
        mask=ds.eligible[i]
        require(mask.sum()>=20 and all(np.isfinite(preds[m][i,mask]).all() for m in preds),'可用截面有變')
        chosen={m:balanced.choose(names,10,mask,None if m=='lottery' else preds[m][i],day) for m in ARMS}
        v,b=ds.vol[i],ds.beta[i]
        w=min(min(paired.match_budget(j,j,v,b),wide.risk.VOL_LIMIT/wide.risk.SLOTS/v[j].max()) for j in chosen.values())
        require(w>0 and w<=.08+1.e-12,'風險上限錯誤')
        plan={m:dict.fromkeys(names[idx].tolist(),w) for m,idx in chosen.items()}
        if day in historic:
            ref=historic[day]
            require(protocol.digest(names[mask].tolist())==ref['names_sha256'] and
                    all(list(plan[m])==ref['arms'][m]['names'] for m in ARMS),'原定調倉日名單變動')
            compared+=1
        values={}
        state=dict(index=i,open=op,label=y[i],liq=liq)
        for m,idx in chosen.items():
            pnl=paired.pnl(state,idx,w)
            values[m]=None if pnl is None else [float((pnl[0]-pnl[1]).sum()),float((pnl[0]-2*pnl[1]).sum())]
        schedule[i]=dict(day=day,offset=(i-start)%10,plan=plan,payoffs=values)
    require(compared==len(historic)==old['results']['status']['complete']+old['results']['status']['unresolved'],'原定日期有變')
    return schedule,compared
def permutation(x):
    if len(x)<2 or len(x)>12:return None
    signs=np.asarray(list(itertools.product([-1,1],repeat=len(x))))
    delta=np.asarray(x)
    raw=float(np.mean(np.abs(signs@delta)>=abs(delta.sum())-1.e-15))
    return dict(raw=raw,adjusted=min(1.,raw*len(wide.ARMS)),years=len(x),states=len(signs))
def sensitivity(schedule,m='relative',base='price'):
    pairs=[]
    for i,row in schedule.items():
        va,vb=row['payoffs'][m],row['payoffs'][base]
        if va is not None and vb is not None:
            pairs.append(dict(offset=row['offset'],year=row['day'][:4],signal=row['day'],delta=va[0]-vb[0],double=va[1]-vb[1],
                          all_comparable=all(v is not None for v in row['payoffs'].values())))
    def group(label,keys):return {k:paired.mean(r['delta'] for r in pairs if str(r[label])==k) for k in keys}
    yrs=group('year',list(map(str,range(2018,2026))))
    offsets=group('offset',list(map(str,range(10))))
    gap=len(schedule)-len(pairs)
    return dict(anchors=len(schedule),mature=len(pairs),unknown=gap,mean=paired.mean(r['delta'] for r in pairs),
        double=paired.mean(r['double'] for r in pairs),common=paired.mean(r['delta'] for r in pairs if r['all_comparable']),
        offsets=offsets,years=yrs,positive_offsets=sum(v is not None and v>0 for v in offsets.values()),
        positive_years=sum(v is not None and v>0 for v in yrs.values()),
        break_even_missing=-sum(r['delta'] for r in pairs)/gap if gap else None,
        sign_flips=permutation([x for x in yrs.values() if x is not None]))

class Tape:
    def __init__(self,run,panel,liq,start):
        self.run=run
        self.table={s:i for i,s in enumerate(run.names)}
        self.cal=run.cal
        self.liq=liq
        shape=liq.adv.shape
        self.op=panel.open.to_numpy(float).reshape(shape)
        self.close=panel.close.to_numpy(float).reshape(shape)
        with np.errstate(invalid='ignore',divide='ignore'):
            self.factor=panel._quote.to_numpy(float).reshape(shape)/self.close
        self.events=clearing_history.calendar(run.names,self.cal[start:],conditional=False)
    def quotes(self,i,names):
        out={}
        for s in names:
            j=self.table.get(s)
            if j is not None:
                out[s]=tape.quote(self.op[i,j],self.close[i,j],self.factor[i,j],self.liq.history(i,j),self.cal[i-1])
        return out

def mandate(index,start,n,cycle,offset,plan,arm):
    if index==n-2:return {},'final_exit'
    step=index-start-offset
    if step<0 or index>=n-1:return None,'wait'
    if cycle==11 and step%cycle==10:return {},'sell_after_ten'
    if step%cycle==0:
        if index in plan:return plan[index]['plan'][arm],'target'
        return {},'exit_before_end'
    return None,'wait'

def account(run,feed,schedule,arm,cycle,offset,scenario):
    acc=clearing.Account(scenario=scenario)
    start=min(schedule)
    history=[]
    invalid=None
    n=len(run.cal)
    for i in range(start,n):
        if i%100==0:run.tick()
        day=run.cal[i]
        quotes=feed.quotes(i,set(acc._lots).union(acc._buys))
        view=acc.advance(day,quotes,feed.events.get(day,()))
        if not view['valid']:
            invalid=dict(day=day,issues=view['issues'])
            break
        require(view['cash']>=-1e-7 and len(view['positions'])<=10 and view['exposure']<=view['nav']+1.e-7,'帳戶風險失控')
        history.append([day,view['net'],view['nav'],view['exposure']/view['nav'],len(view['positions'])])
        target,reason=mandate(i,start,n,cycle,offset,schedule,arm)
        if target is not None:acc.submit(day,target,reason)
    book=acc.report()
    stats=book['summary']
    require(not stats['execution_authorized'] and stats['matched']==(stats['net'] is not None) and
        (not stats['matched'] or len(history)==n-start),'未能結算或期間不符')
    if stats['matched']:
        require(abs(math.prod(1+r[1] for r in history)-1-stats['net'])<1.e-9,'帳戶回報無法複算')
    return dict(method=arm,cycle=cycle,offset=offset,case=scenario,book=stats,issue=invalid,
        turnovers=sum(r['filled']!=0 for r in book['orders']),planned=sum(bool(r['weights']) for r in book['targets']),
        days_verified=len(history),live_days=sum(bool(r[4]) for r in history),exposure=paired.mean(r[3] for r in history),
        order_count=len(book['orders']),order_hash=protocol.digest(book['orders']),entitlements=protocol.digest(book['events']),
        series=history)
def aggregate(books):
    totals={}
    for cycle,scenario in itertools.product(CYCLES,LEDGER_VARIANTS):
        lane=[r for r in books if r['cycle']==cycle and r['case']==scenario]
        perf={(r['offset'],r['method']):r['book']['net'] for r in lane}
        require(len(perf)==cycle*len(ARMS),'帳戶不足')
        out={}
        for arm in ARMS:
            subset=[r for r in lane if r['method']==arm]
            all0=[r for r in subset if r['book']['matched']]
            with_ref=[r for r in all0 if perf[r['offset'],'price'] is not None]
            paired_delta=[r['book']['net']-perf[r['offset'],'price'] for r in with_ref]
            out[arm]=dict(accounts=cycle,complete=len(all0),paired=len(paired_delta),positive=sum(x>0 for x in paired_delta),
                  mean_conditional=paired.mean(r['book']['net'] for r in all0),diff_conditional=paired.mean(paired_delta),
                  mean_exposure=paired.mean(r['exposure'] for r in all0),
                  mean_all=paired.mean(r['book']['net'] for r in all0) if len(all0)==cycle else None,
                  failed=cycle-len(all0),worst_drawdown=max((r['book']['drawdown'] for r in all0),default=None),
                  rejected_slots=sum(r['book']['rejected'].get('no_slot',0) for r in subset))
        totals[f'{cycle}_{scenario}']=out
    return totals
def study():
    old=campaign.checked(wide.KIND)
    pre=pool.preflight()
    rules=dict(RULES,upstream=old['signature'],initial=old['id'])
    with campaign.registered(KIND,'相對排序的調倉、成本和結算反證',old['config'],old['id'],rules,MODULES,900) as run:
        reserve_archived(run,old,pre)
        panel,member,stats=wide.panel_for(run)
        require(stats['memberships']==old['inputs']['memberships'] and stats['missing_marks']==old['inputs']['missing_marks'],'日線及成員數量不一致')
        days=pd.DatetimeIndex(run.cal)
        liq=wide.Liquidity(panel,days)
        ds=wide.features(panel,member,days,run.names,liq,no_external_features())
        y,op=wide.targets_for(panel,ds.eligible,member,liq)
        preds=reestimate(run,ds,y,old)
        run.note(.58,'核對原 200 個成熟調倉點，檢查所有起點')
        schedule,compared=build(run,ds,y,liq,op,preds,old)
        isolated={arm:sensitivity(schedule,base=arm) for arm in ARMS if arm!='relative'}
        (run.at/'offsets.jsonl.gz').write_bytes(gzip.compress(('\n'.join(map(protocol.encode,schedule.values()))+'\n').encode(),mtime=0))
        feed=Tape(run,panel,liq,min(schedule))
        books=[]
        with (run.at/'books.jsonl.gz').open('xb') as fp,gzip.GzipFile(fileobj=fp,mode='wb',compresslevel=4,mtime=0) as stream:
            for cycle,case in itertools.product(CYCLES,LEDGER_VARIANTS):
                run.note(.61+.35*len(books)/(sum(CYCLES)*len(ARMS)*len(LEDGER_VARIANTS)),
                           str(cycle)+' 日調倉，'+case+'，逐日重建現金及持倉')
                for offset,arm in itertools.product(range(cycle),ARMS):
                    result=account(run,feed,schedule,arm,cycle,offset,case)
                    stream.write((protocol.encode(result)+'\n').encode('utf8'))
                    result.pop('series')
                    books.append(result)
        run.note(.98,'嚴格結算口徑，剔出既有權益或持倉無法核對的完整帳戶')
        summary=aggregate(books)
        finished=sum(r['book']['matched'] for r in books)
        return campaign.close(run,dict(original_selections=compared,matched_predictions=compared*len(ARMS),methods=ARMS,
            validated_models=8*len(FIT),cash_paths=len(books),complete=finished,unknown=len(books)-finished,
            isolated=isolated,accounts=summary,first=run.cal[min(schedule)],last=run.cal[-1],event_count=sum(len(b) for b in feed.events.values()),
            admission='post_selection_development',trading_days=len(run.cal)-min(schedule),automatic_promotion=False,
            caveats=['No reuse of opening sale proceeds or places','Prices after index exits only for existing inventory',
                 'Reconstructed quotes and incomplete corporate rights','No offset optimisation','Unknown outcomes not cash returns']),
            len(books)+8*len(FIT)+len(ARMS)*20)
if __name__=='__main__':
    import runtime
    runtime.configure()
    d=study()
    print(d['cash_paths'],d['complete'],d['isolated']['price']['mean'],flush=True)
