"""Expanded, time-varying cohort. Scores out of time but within development. No full account claim."""
from __future__ import annotations
from types import SimpleNamespace
from collections import Counter,defaultdict
import gzip, json, math, hashlib, os
import numpy as np
import pandas as pd
from ..alpha_lab import hub, protocol, alpha_models as ml
from ..alpha_lab.phase10.ten_exec_cost import Liquidity,CAPITAL,spec
from ..phase11 import portfolio_risk as risk
from . import broad_pool as pool, campaign, availability as av, targets, comparison as paired, balanced
from .breadth_reader import LO, HI
from .boundary import require,latest

KIND='fusion_breadth'
MODULES=['breadth_reader','broad_pool','breadth','targets','availability','comparison','balanced']
SEED=protocol.SEED
COLUMNS=['m5','m20','m60','sigma','range20','adv','gap']
RISK=['beta','trend20','dispersion','vix','rate10','term','cost']
METHODS=dict(linear=('ridge','net',COLUMNS),price=('xgboost','net',COLUMNS),
             tree=('lightgbm','net',COLUMNS),relative=('xgboost','rank',COLUMNS),
             context=('xgboost','net',COLUMNS+RISK))
ARMS=['lottery','momentum','reversal','defensive',*METHODS]
TITLES={'lottery':'固定種子隨機','momentum':'60 日動量','reversal':'5 日反轉','defensive':'低波動',
        'linear':'嶺迴歸','price':'價格七項 XGBoost','tree':'價格七項 LightGBM',
        'relative':'費後相對排名 XGBoost','context':'加入風險、VIX 及利率'}
DESIGN=dict(arms=ARMS,methods=METHODS,baseline='price',score='2018-01-02 onward every 10 XNYS sessions',
    entry=1,exit=11,capital=CAPITAL,candidate_stocks='only dated membership, not on price completeness or survival',
    fresh_buffer='prior to price access exclude 1 in 5 unused keys by fixed digest modulo, and all historic ticker witnesses',
    risk='60 closes beta against previous-day member basket where >=95 percent have prices; vol from 20 closes annualized',
    sizing='10 equal positions, one common weight for all arms, cap risk and concentration as in paired study',
    target='all mature 10 day isolated legs requiring continuous membership and executable open; sale after 10 closes',
    rank='centred cross-sectional percentile of net label on dated eligible rows with complete outcomes',
    validation='expanding data, one purged fit per year 2018 to 2025, no validation or held-out data',
    labels_missing='no credit, keep missing dates and record coverage, no substitutes; incomplete account not compounded',
    stress='double cost at fixed desired units, capacity fixed; conservative unknown-basket sensitivity separately',
    clock='market features by close; lagged VIX and rates exploratory; SIC strictly after known report only for attribution',
    rule='stateful deployment remains locked. Development only. No live, independent or projected trading.',
    inference='descriptive block intervals, paired controls on dates common to all, model comparisons not independent',
    paired=paired.DESIGN,fees=spec(),seed=SEED)
def features(panel,member,days,names,liq,extra):
    shape=member.shape
    def grid(name):return pd.DataFrame(panel[name].to_numpy(dtype=float).reshape(shape))
    def signal(field):
        return np.concatenate((field[1:],np.full((1,shape[1]),np.nan)))
    close=grid('close')
    op=grid('open')
    prev=close.shift(1)
    ret=close/prev-1.
    entitled=np.zeros(shape,bool)
    entitled[1:]=member[:-1]
    masks=entitled&np.isfinite(ret.to_numpy())
    n=entitled.sum(axis=1)
    market=np.divide(np.where(masks,ret,0.).sum(axis=1),np.maximum(masks.sum(axis=1),1))
    market[(masks.sum(axis=1)<.95*n)|(n<50)]=np.nan
    bmk=pd.Series(market)
    roll=bmk.rolling(60)
    beta=ret.rolling(60).cov(bmk).div(roll.var(),axis=0).replace([np.inf,-np.inf],np.nan).to_numpy(float)
    trend=bmk.rolling(20).sum().to_numpy()
    dispersion=ret.where(masks).std(axis=1,ddof=1).to_numpy()
    risk20=signal(liq.sigma)
    spread=signal(liq.spread)
    adv=signal(liq.adv)
    with np.errstate(all='ignore'):
        cost=targets.fee(close.to_numpy(),targets.SIZE/close.to_numpy(),adv,risk20,spread,liq.rates)/targets.SIZE
    raw={'m'+str(t):(close/close.shift(t)-1).to_numpy() for t in (5,20,60)}
    raw.update(sigma=risk20,range20=spread,adv=np.log1p(adv),gap=((op/prev-1).rolling(5).mean().to_numpy()),beta=beta,
                cost=cost)
    recorded={}
    dates=days.to_numpy(dtype='datetime64[D]')
    vol=av.global_series(dates,'vol',extra['vol'],'index_code','close',['VIX'],recorded)
    rates=av.global_series(dates,'rates',extra['rates'],'tenor','yield_percent',['year2','year10'],recorded)
    for k,v in dict(vix=vol['f_vol_VIX'],rate10=rates['f_rates_year10'],
        term=rates['f_rates_year10']-rates['f_rates_year2'],trend20=trend,dispersion=dispersion).items():
        raw[k]=np.broadcast_to(v[:,None],shape)
    ir=extra['industry'].copy()
    later=pd.to_datetime(ir.day)+pd.Timedelta(days=1)
    ir['available_on']=pd.concat([pd.to_datetime(ir.available_on),later],axis=1).max(axis=1)
    sic=ir.sic_division.map({c:i for i,c in enumerate(av.CODES)}).to_numpy(float)
    s=av.security_series(dates,names,'industry',ir,{'sic':sic},recorded)['sic'].reshape(shape)
    sectors=np.full(shape,'',dtype='U1')
    for j,letter in enumerate(av.CODES):sectors[s==j]=letter
    ok=member&np.isfinite(beta)&(risk20>1e-9)&np.isfinite(cost)&(adv*liq.rates['participation']>=targets.SIZE)
    for k in COLUMNS:ok &= np.isfinite(raw[k])
    recorded.update(coverage95_market_days=int(np.isfinite(market).sum()),beta_observed=int((member&np.isfinite(beta)).sum()),
        risk_ready=int(ok.sum()),asof_sic_ready=int((ok&(sectors!='')).sum()),
        valid_by_field={k:int((ok&np.isfinite(raw[k])).sum()) for k in raw})
    return SimpleNamespace(x=raw,market=market,eligible=ok,vol=risk20*np.sqrt(252.),beta=beta,sector=sectors,audit=recorded)

def panel_for(run):
    cal=pd.DatetimeIndex(run.cal)
    names=run.names
    shape=(len(cal),len(names))
    member=np.zeros(shape,bool)
    columns=pd.Index(names)
    for f in hub._members(run.src,cal[0].date(),cal[-1].date(),names):
        i,j=cal.get_indexer(f.day),columns.get_indexer(f.symbol)
        require((i>=0).all() and (j>=0).all() and not member[i,j].any() and not f.duplicated().any(),'成員日重複')
        member[i,j]=True
    require(member.any(axis=0).all(),'股票沒有歷史成員紀錄')
    grids={k:np.full(shape,np.nan) for k in [*hub.BAR,'_quote']}
    for i in range(0,len(names),32):
        part=names[i:i+32]
        block=run.src.read('us_history',['symbol','day','available_on','aopen','ahigh','alow','aclose','close','volume','valid'],
                           cal[0].date(),cal[-1].date(),ids=part)
        require(set(block.symbol)<=set(part) and not block.duplicated(['day','symbol']).any(),'證券識別或日期無效')
        block=block.rename(columns={'close':'_quote',**{'a'+k:k for k in hub.BAR[:4]}})
        block=block.loc[hub._valid(block)&block.valid.eq(True)&(block.available_on<=block.day)&(block._quote>0)]
        days,j=cal.get_indexer(block.day),columns.get_indexer(block.symbol)
        require((days>=0).all() and (j>=0).all(),'交易日日曆衝突')
        for k,grid in grids.items():grid[days,j]=block[k].to_numpy(dtype=float)
        run.tick()
    panel=pd.DataFrame({k:v.ravel() for k,v in grids.items()},copy=False)
    bad=int((member&~np.isfinite(grids['close'])).sum())
    return panel,member,dict(memberships=int(member.sum()),missing_marks=bad,sessions=len(cal),symbols=len(names),
                              input_files=run.src.used,first=str(cal[0].date()),last=str(cal[-1].date()))

def targets_for(panel,eligible,member,liq):
    shape=member.shape
    out=np.full(shape,np.nan)
    op=panel.open.to_numpy(float).reshape(shape)
    marks=panel.close.to_numpy(float).reshape(shape)
    i,j=np.nonzero(eligible[:-11])
    a,b=i+1,i+11
    def fr(t):return tuple(z[t,j] for z in (liq.adv,liq.sigma,liq.spread))
    val,_,_,_,ok=targets.legs(op[a,j],op[b,j],fr(a),fr(b),liq.rates)
    prefix=np.vstack([np.zeros(shape[1],int),(~member|~np.isfinite(marks)).cumsum(axis=0)])
    ok &= prefix[b+1,j]==prefix[a,j]
    out[i[ok],j[ok]]=val[ok]
    return out,op

def subset(session,eligible,labels,year,years,anchors):
    edge=int(np.flatnonzero(years==year)[0])
    train=np.flatnonzero((session+11<edge)&eligible&np.isfinite(labels))
    testing=np.flatnonzero((years[session]==year)&eligible&anchors[session])
    require(len(train)>60 and len(testing)>0 and session[train].max()+11<edge and session[testing].min()>=edge,'年度邊界錯誤')
    return train,testing
def forecasts(run,ds,y,anchors):
    d,n=y.shape
    frame=pd.DataFrame({k:v.ravel() for k,v in ds.x.items()},copy=False)
    days=pd.DatetimeIndex(run.cal)
    session=np.repeat(np.arange(d),n)
    flat=ds.eligible.ravel()
    ny=y.ravel()
    rank=pd.DataFrame(y).rank(axis=1,pct=True).sub(.5).to_numpy().ravel()
    data=SimpleNamespace(session=session,symbol=np.tile(np.arange(n),d))
    native=ml.backends(['xgboost','lightgbm'])
    predicted={m:np.full(len(frame),np.nan) for m in METHODS}
    info=[]
    for year in range(2018,2026):
        run.note(.23+(year-2018)*.074,str(year)+' 年逐年重訓，僅納入前一年以前已結算的標籤')
        train,test=subset(session,flat,ny,year,days.year.to_numpy(),anchors)
        report=dict(year=year,train=len(train),test=len(test),first_signal=run.cal[session[test].min()],
            last_train_exit=run.cal[session[train].max()+11],models={})
        for name,(kind,target,features0) in METHODS.items():
            data.y=ny if target=='net' else rank
            seed=(SEED+year)%(2**31)
            model_data=ml.design(frame,data,train,features0,seed)
            require(np.isin(model_data.ids,train).all(),'非訓練資料')
            estimator=ml.fit(kind,model_data,data.y[model_data.ids],native,seed)
            ids,x=model_data.apply(frame,test)
            require(np.array_equal(ids,test),'候選變動')
            predicted[name][ids]=estimator.score(x)
            report['models'][name]=dict(model=estimator.details['model_sha256'],**model_data.report())
            run.tick()
        info.append(report)
    return dict(momentum=ds.x['m60'],reversal=-ds.x['m5'],defensive=-ds.vol,
                **{k:v.reshape(y.shape) for k,v in predicted.items()}),info

def anchors_for(cal):
    a=np.zeros(len(cal),bool)
    i=int(np.flatnonzero(pd.DatetimeIndex(cal).year>=2018)[0])
    a[i::10]=True
    return a

def audit_rows(run,ds,forecasts,y,op,liq,anchors):
    rows=[]
    names=np.asarray(run.names)
    for i in np.flatnonzero(anchors):
        i=int(i)
        day=run.cal[i]
        view=ds.eligible[i].copy()
        for v in forecasts.values():require(np.isfinite(v[i,view]).all(),'缺失預測')
        enough=i+11<len(y)
        item=dict(day=day,count=int(view.sum()),measured=int(np.isfinite(y[i,view]).sum()),arms={},
             status='immature' if not enough else 'thin',
             regime='unknown' if not np.isfinite(ds.x['trend20'][i,0]) else ('up' if ds.x['trend20'][i,0]>=0 else 'down'))
        rows.append(item)
        if not enough or view.sum()<20:continue
        rank={m:None if m=='lottery' else forecasts[m][i] for m in ARMS}
        k=10
        b,v=ds.beta[i],ds.vol[i]
        selected={m:balanced.choose(names,k,view,r,day) for m,r in rank.items()}
        weight=min(min(paired.match_budget(j,j,v,b),risk.VOL_LIMIT/risk.SLOTS/v[j].max()) for j in selected.values())
        require(0<weight and weight*k<=.8+1.e-9,'風險超標')
        item.update(weight=weight,entry=run.cal[i+1],exit=run.cal[i+11],names_sha256=protocol.digest(names[view].tolist()),
                 predictions=hashlib.sha256(np.ascontiguousarray([vals[view] for vals in rank.values() if vals is not None],dtype='<f8').tobytes()).hexdigest())
        state=dict(index=i,open=op,label=y[i],liq=liq)
        valid=True
        for m,idx in selected.items():
            scores=rank[m]
            ic,adj,n=paired.ranks(scores[view],y[i,view],b[view],ds.sector[i,view]) if scores is not None else (None,None,0)
            arm=dict(names=names[idx].tolist(),gross=None,net=None,double=None,fees=None,ic=ic,neutral=adj,neutral_n=n,
              incomplete=names[idx[~np.isfinite(y[i,idx])]].tolist(),beta=float(weight*b[idx].sum()),vol=float(weight*v[idx].sum()))
            item['arms'][m]=arm
            require(abs(arm['beta'])<=risk.BETA_LIMIT+1.e-9 and arm['vol']<=risk.VOL_LIMIT+1.e-9,'實際風險超標')
            result=paired.pnl(state,idx,weight)
            if result is None:
                valid=False
                continue
            gross,charges=result
            net=gross-charges
            arm.update(gross=float(gross.sum()),net=float(net.sum()),double=float((gross-2*charges).sum()),
                   fees=float(charges.sum()),by_stock=dict(zip(names[idx].tolist(),net.tolist())))
        item['status']='complete' if valid else 'unresolved'
        run.tick()
    return rows
def describe(rows):
    allrows=[r for r in rows if r['arms']]
    common=[r for r in allrows if r['status']=='complete']
    require(len(common)>=30,'可配對日期不足')
    groups={}
    for m in ARMS:
        def delta(row,field='net',base='price'):return row['arms'][m][field]-row['arms'][base][field]
        dif=[delta(r) for r in common]
        paired_set=[r for r in allrows if r['arms'][m]['net'] is not None and r['arms']['price']['net'] is not None]
        years={str(y):paired.mean(delta(r) for r in common if r['day'][:4]==str(y)) for y in range(2018,2026)}
        regime={k:paired.mean(delta(r) for r in common if r['regime']==k) for k in ['up','down','unknown']}
        parts=Counter()
        for r in common:
            for s,x in r['arms'][m]['by_stock'].items():parts[s]+=x
            for s,x in r['arms']['price']['by_stock'].items():parts[s]-=x
        require(abs(sum(parts.values())-sum(dif))<1e-8,'個股歸因有誤')
        avg=float(np.mean(dif))
        # Theoretical tipping point for unseen pair outcomes, not an imputation or return floor.
        absent=len(allrows)-len(paired_set)
        groups[m]=dict(valid=len(common),all_plans=len(allrows),pair_n=len(paired_set),pair_delta=paired.mean(delta(r) for r in paired_set),
            missing=len(allrows)-sum(r['arms'][m]['net'] is not None for r in allrows),
            ic=paired.mean(r['arms'][m]['ic'] for r in allrows),neutral=paired.mean(r['arms'][m]['neutral'] for r in allrows),
            neutral_dates=sum(r['arms'][m]['neutral'] is not None for r in allrows),
            net=paired.mean(r['arms'][m]['net'] for r in common),gross=paired.mean(r['arms'][m]['gross'] for r in common),
            cost=paired.mean(r['arms'][m]['fees'] for r in common),interval=paired.interval(dif),
            increment=avg,double_delta=paired.mean(delta(r,'double') for r in common),against_simple=paired.mean(delta(r,base='momentum') for r in common),
            against_random=paired.mean(delta(r,base='lottery') for r in common),years=years,regime=regime,
            missing_pair_break_even=(-sum(delta(r) for r in paired_set)/absent if absent else None),
            positive_years=sum(x is not None and x>0 for x in years.values()),
            winners=sum(x>0 for x in dif),securities=len({s for r in common for s in r['arms'][m]['names']}),
            drop_best_contribution=avg-max(parts.values())/len(common),largest_contributor=parts.most_common(1)[0][0],
            neutral_coverage=sum(r['arms'][m]['neutral_n'] for r in allrows))
    return dict(anchors=len(rows),status=dict(Counter(r['status'] for r in rows)),start=allrows[0]['day'],last_exit=allrows[-1]['exit'],
                candidate_observations=sum(r['count'] for r in allrows),mature_outcomes=sum(r['measured'] for r in allrows),
                mean_exposure=paired.mean(r['weight']*10 for r in common),comparisons=groups)
def run_study():
    pre=pool.preflight()
    cad,names,links,version=pre
    source=latest('fusion_balanced','primary')
    cfg=dict(start=LO,end=HI,limit=len(cad['symbols']),train_days=252,horizon=10,top_k=10,mode='daily',
             hypothesis='discovery',policy='standard',model='xgboost',rounds=1,extras=[],use_agenda=False,fresh_only=False)
    design=dict(DESIGN,admissions=cad,market_hub=version,prior=source['signature'])
    with campaign.registered(KIND,'九年歷史成員與逐年重訓',cfg,source['id'],design,MODULES,256) as run:
        extra=pool.reserve(run,pre)
        run.note(.09,'讀取當日成員及已登記股票，保留缺價及歷史退出')
        panel,member,info=panel_for(run)
        days=pd.DatetimeIndex(run.cal)
        info.update(extra_unadjusted_excluded=len(extra['extra']),admissions=cad['counts'])
        run.note(.14,'重算市況、流動性、成本及當時已公布的行業')
        liq=Liquidity(panel,days)
        ds=features(panel,member,days,run.names,liq,extra)
        y,op=targets_for(panel,ds.eligible,member,liq)
        anchors=anchors_for(run.cal)
        score,folds=forecasts(run,ds,y,anchors)
        run.note(.84,'同一候選、倉位與風險限制，逐日核對價格和容量')
        rows=audit_rows(run,ds,score,y,op,liq,anchors)
        metrics=describe(rows)
        (run.at/'broad-folds.json').write_text(protocol.encode(folds),encoding='utf8')
        (run.at/'broad-pairs.jsonl.gz').write_bytes(gzip.compress(('\n'.join(map(protocol.encode,rows))+'\n').encode(),mtime=0))
        run.note(.98,'檢查缺價、成本翻倍、市況、個股貢獻及遺漏敏感度')
        require(run.src.version==pool.Snapshot(pool.service.market_root()).version,'原始版本有變')
        return campaign.close(run,dict(inputs=info,coverage=ds.audit,results=metrics,folds=len(folds),models=len(METHODS),
            n_fits=len(folds)*len(METHODS),validation='retrospective_development',account=False,held_out_opened=False,
            limitations=['reconstructed membership and prices','conditional on complete selected baskets','no compounding',
                         'context clocks exploratory only','multiple comparisons not confirmatory']),len(folds)*len(METHODS)+len(ARMS)*4)
if __name__=='__main__':
    import runtime
    runtime.configure()
    result=run_study()
    print(result['results']['status'],result['inputs']['symbols'],flush=True)
