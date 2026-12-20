"""Causal release join for the shared research service. No retroactive fills."""
from __future__ import annotations
from collections import Counter
import numpy as np
import pandas as pd
from .boundary import require

RULES={
 'rates':('next_close_after_later_of_observation_and_source',5),
 'macro':('next_close_after_release_exclude_revisions_and_future_period',110),
 'vol':('not_before_available_and_after_observation',4),
 'earnings':('after_announcement_no_preannouncement_view',30),
 'industry':('dated_report_through_coverage_end',550),
 'shorts':('two_calendar_days_not_a_borrow_quote',5)}
UNVERIFIED=('earnings','analyst','shorts','macro','vol','rates','industry')
CODES='ABCDEFGHIJ'

def date_column(s,utc=False):
    t=pd.to_datetime(s,errors='coerce',utc=utc)
    if utc:t=t.dt.tz_convert('UTC').dt.tz_localize(None)
    return t.to_numpy(dtype='datetime64[D]')
def ready_dates(source,raw):
    day=date_column(raw.day)
    ready=day+np.timedelta64(1,'D')
    if source in ('rates','macro'):
        release=date_column(raw.source_asof_utc,True)
        known=~np.isnat(release)
        ready[known]=np.maximum(ready[known],release[known]+np.timedelta64(1,'D'))
        if source=='macro':
            period=date_column(raw.period)
            invalid=(~known|np.isnat(period)|(period>release)|raw.period_after_asof.fillna(True).to_numpy(bool)
                |raw.subsequent_update.fillna(True).to_numpy(bool))
            ready[invalid]=np.datetime64('NaT','D')
    elif source=='industry':ready=np.maximum(day,date_column(raw.available_on))
    elif source=='vol':ready=np.maximum(ready,date_column(raw.available_on))
    elif source=='shorts':ready+=np.timedelta64(1,'D')
    elif source!='earnings':raise ValueError('Unknown source')
    return ready
def carry(days,release,observed,values,limit,through=None):
    """Latest *released* value, never infer unreleased data, drop conflicting same-day vintages."""
    pos=np.full(len(days),np.nan)
    valid=~np.isnat(release)&~np.isnat(observed)
    if not valid.any():return pos
    index=np.flatnonzero(valid)
    i=index[np.lexsort((observed[index],release[index]))]
    k=np.searchsorted(release[i],days,side='right')-1
    rid=i[k.clip(min=0)]
    mask=(k>=0)&(days>=release[rid])&(days>=observed[rid])&((days-observed[rid])<=np.timedelta64(limit,'D'))
    if through is not None:mask &= ~np.isnat(through[rid])&(days<=through[rid])
    value=np.asarray(values,float)
    # Equal release and observation keys with conflicting values are unknown until superseded.
    tie=(release[i[1:]]==release[i[:-1]]) & (observed[i[1:]]==observed[i[:-1]])
    if tie.any():
        duplicate=np.zeros_like(value,dtype=bool)
        duplicate[i[1:][tie]]=True
        mask &= ~duplicate[rid]
    pos[mask]=value[rid[mask]]
    return pos

def global_series(days,src,raw,key,value,names,stats):
    out={}
    r=ready_dates(src,raw)
    obs=date_column(raw.day)
    for n in names:
        pick=np.flatnonzero(raw[key].eq(n).to_numpy(bool))
        limit=RULES[src][1]
        if src=='macro':limit=14 if n=='jobless_claims' else 48
        out['f_'+src+'_'+n]=carry(days,r[pick],obs[pick],raw[value].to_numpy(float)[pick],limit)
    stats[src]={'rows':len(raw),'quarantined':int(np.isnat(r).sum()),'max_age_days':RULES[src][1]}
    return out

def security_series(days,names,src,raw,fields,stats):
    r=ready_dates(src,raw)
    obs=date_column(raw.day)
    through=date_column(raw.through_day) if src=='industry' else None
    shape=(len(days),len(names))
    result={k:np.full(shape,np.nan) for k in fields}
    loc={k:i for i,k in enumerate(names)}
    used=0
    for s,sel in raw.groupby('symbol',sort=False).indices.items():
        require(s in loc,'未登記的證券')
        used+=len(sel)
        for k,v in fields.items():
            result[k][:,loc[s]]=carry(days,r[sel],obs[sel],v[sel],RULES[src][1],through[sel] if through is not None else None)
    require(used==len(raw),'識別碼缺失')
    stats[src]={'rows':len(raw),'quarantined':int(np.isnat(r).sum()),'max_age_days':RULES[src][1]}
    return {k:v.ravel() for k,v in result.items()}

def derive(ds):
    days=np.unique(ds.frame.day.to_numpy(dtype='datetime64[D]'))
    names=ds.run.names
    require(len(ds.frame)==len(days)*len(names) and
            np.array_equal(np.tile(names,len(days)),ds.frame.symbol.to_numpy()) and
            np.array_equal(np.repeat(days,len(names)),ds.frame.day.to_numpy(dtype='datetime64[D]')),'股票或時間順序不同')
    panels,stats={},{}
    for src,key,y,codes in [
        ('vol','index_code','close',['VIX','VIX3M','VIX9D','VXN','VVIX','SKEW']),
        ('rates','tenor','yield_percent',['month3','year2','year10','year30']),
        ('macro','series','value',['unemployment','nonfarm_payrolls','core_cpi_yoy','cpi_yoy','jobless_claims'])]:
        data=global_series(days,src,ds.raw[src],key,y,codes,stats)
        if src=='rates':
            data['f_rates_slope']=data['f_rates_year10']-data['f_rates_year2']
            data['f_rates_move20']=pd.Series(data['f_rates_year10']).diff(20).to_numpy()
        if src=='vol':
            data['f_vol_term']=data['f_vol_VIX3M']-data['f_vol_VIX']
            data['f_vol_change5']=pd.Series(data['f_vol_VIX']).diff(5).to_numpy()
        panels.update({k:np.repeat(v,len(names)) for k,v in data.items()})
    s=ds.raw['industry']
    sic=s.sic_division.map({c:i for i,c in enumerate(CODES)}).to_numpy(float)
    value=security_series(days,names,'industry',s,{'sic':sic},stats)['sic']
    for i,code in enumerate(CODES):panels['f_industry_'+code]=np.where(np.isfinite(value),value==i,np.nan)
    e=ds.raw['earnings']
    obs=e.eps.to_numpy(float)
    expectation=e.eps_consensus.to_numpy(float)
    # Do not combine vendor surprise percentages and dollar differences.
    eps=(obs-expectation)/np.maximum(.1,np.abs(expectation))
    eps=np.clip(eps,-5.,5.)
    analysts=e.analysts.to_numpy(float)
    panels.update(security_series(days,names,'earnings',e,dict(f_earnings_scaled_difference=eps,
          f_earnings_reported_surprise=e.eps_surprise.to_numpy(float),
          f_analyst_count=np.where(analysts>0,analysts,np.nan)),stats))
    s=ds.raw['shorts']
    ratio=s.short_shares.to_numpy(float)/s.shares.to_numpy(float)
    panels.update(security_series(days,names,'shorts',s,dict(f_shorts_volume_ratio=np.where((ratio>=0)&(ratio<=1),ratio,np.nan)),stats))
    aux=pd.DataFrame(panels)
    require(len(aux)==len(ds.frame) and not np.isinf(aux.to_numpy()).any(),'衍生特徵出現非有限值')
    aux.loc[~ds.frame.eligible,:]=np.nan
    return aux,stats

def policy(field):
    if not isinstance(field,str) or not field.startswith('f_'):return 'blocked'
    if field.split('_',2)[1] in UNVERIFIED:return 'exploratory'
    return 'development' if field.startswith(('f_filing_','f_lab_','f_context_','f_cost_')) else 'registered_only'
def authorize(features,original,extra,*,exploratory):
    require(0<len(features)<=128 and len(set(features))==len(features),'特徵重覆或過多')
    for k in features:
        level=policy(k)
        require(k in original or k in extra,'登記外的特徵')
        require(level!='blocked' and (level!='registered_only' or k in original)
                and (level!='exploratory' or exploratory),'不可用於這類研究的欄位')
