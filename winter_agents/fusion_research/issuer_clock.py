"""Issuer-specific event stress clock for development. Filed forms are a proxy, never a broker confirmation."""
from __future__ import annotations
from collections import Counter
import json, numpy as np, pandas as pd
import pyarrow.dataset as ds
from ..alpha_lab import fundamentals
from .boundary import require

# This is a diagnosis appendix. Never used by any eligibility, target or payment function.
EXIT_EVIDENCE=json.loads(r'''[{"symbol":"CSRA~201804","cik":"0001646383","effective":"2018-04-03","cash_component_usd":41.25,"additional_kind":null,"ads_ratio":0,"kind":"cash","url":"https://www.sec.gov/Archives/edgar/data/1646383/000119312518106378/d512524ds8pos.htm","creates_cash":false,"creates_order":false,"broker_verified":false,"available_on":null,"usage":"ex_post_issue_explanation_only"},{"symbol":"TIF","cik":"0000098246","effective":"2021-01-07","cash_component_usd":131.5,"additional_kind":null,"ads_ratio":0,"kind":"cash","url":"https://www.sec.gov/Archives/edgar/data/98246/000119312521004213/d301758d8k.htm","creates_cash":false,"creates_order":false,"broker_verified":false,"available_on":null,"usage":"ex_post_issue_explanation_only"},{"symbol":"ALXN","cik":"0000899866","effective":"2021-07-21","cash_component_usd":60,"additional_kind":"AZN ADS","ads_ratio":2.1243,"kind":"cash_plus_ads","url":"https://www.sec.gov/Archives/edgar/data/899866/000110465921094624/tm2122733d25_8k.htm","creates_cash":false,"creates_order":false,"broker_verified":false,"available_on":null,"usage":"ex_post_issue_explanation_only"},{"symbol":"CTXS","cik":"0000877890","effective":"2022-09-30","cash_component_usd":104,"additional_kind":null,"ads_ratio":0,"kind":"cash","url":"https://www.sec.gov/Archives/edgar/data/877890/000119312522256805/d393433d8k.htm","creates_cash":false,"creates_order":false,"broker_verified":false,"available_on":null,"usage":"ex_post_issue_explanation_only"},{"symbol":"ABMD","cik":"0000815094","effective":"2022-12-22","cash_component_usd":380,"additional_kind":"one contingent value right","ads_ratio":0,"kind":"cash_plus_cvr","url":"https://www.sec.gov/Archives/edgar/data/815094/000119312522311074/d353287d8k.htm","creates_cash":false,"creates_order":false,"broker_verified":false,"available_on":null,"usage":"ex_post_issue_explanation_only"}]''')
FILING_FORMS=('PREM14A','DEFM14A','PRER14A','DEFA14A','S-4','S-4/A','F-4','F-4/A',
              'SC 14D9','SC 14D9/A','SC TO-T','SC TO-T/A','SC 13E3','SC 13E3/A','25','25-NSE')
STRICT_FORMS=frozenset(FILING_FORMS)-{'PRER14A','DEFA14A'}
RULES=dict(source='sec_index',identities='dated Form 4 pairs only, first issuer, maximum 365 days, stop on conflict',
           filings=sorted(STRICT_FORMS),calendar_days=365,activation='no sooner than next UTC date after filing and acceptance, respect available_on',
           unknown='separate arm for identified issuers; never connect missing ticker via future name',
           limitations='Filing type proxy also captures buyers and unsuccessful deals. Not a comprehensive US transaction feed.',
           no_value_credit=True,forward_approved=False)
def release(frame):
    filing=pd.to_datetime(frame.day,errors='coerce').dt.normalize()
    published=pd.to_datetime(frame.accepted_utc,format='mixed',utc=True,errors='coerce').dt.tz_localize(None).dt.normalize()
    known=pd.to_datetime(frame.available_on,errors='coerce').dt.normalize()
    return pd.concat([known,published+pd.Timedelta(days=1),filing+pd.Timedelta(days=1)],axis=1).max(axis=1,skipna=False)
def active(days,dates,age):
    results=np.zeros(len(days),bool)
    if len(dates):
        ordered=pd.DatetimeIndex(dates).dropna().unique().sort_values()
        if len(ordered):
            pos=ordered.searchsorted(days,side='right')-1
            results=(pos>=0)&((days-ordered[pos.clip(min=0)]).days<=age)
    return np.asarray(results,bool)
def signals(run,days):
    source=run.src
    stats=Counter()
    evidence,_=fundamentals._form4(source,days,run.names,False,stats)
    keys=sorted({cik for cik,bound in evidence.values() if bound.any()})
    require(keys,'沒有可按日期歸屬的公司')
    run.note(.08,'核對 Form 4 發行人身份及 SEC 申報實際可用日期')
    f=source.read('sec_index',['cik','accession','form','day','accepted_utc','available_on'],
             days[0].date(),days[-1].date(),ids=keys,key='cik',clock='available_on',
             extra=ds.field('form').isin(sorted(STRICT_FORMS)))
    require(set(f.cik)<=set(keys) and set(f.form)<=STRICT_FORMS,'發行人或申報類型越界')
    f['ready']=release(f)
    valid=f.accession.notna()&f.accession.str.strip().ne('')&f.ready.notna()&f.ready.le(days[-1])
    bad=f.groupby('accession')['cik'].transform('nunique')!=1
    # An accession's later reappearance cannot retrospectively change its first public release.
    ordered=f.loc[valid].sort_values(['ready','accession'],kind='stable').drop_duplicates(['cik','accession','form'])
    events=dict(tuple(ordered.groupby('cik',sort=False)))
    known=np.zeros((len(days),len(run.names)),bool)
    flagged=np.zeros_like(known)
    logs=[]
    for j,s in enumerate(run.names):
        if s not in evidence:continue
        cik,mask=evidence[s]
        known[:,j]=mask
        if cik not in events:continue
        filings=events[cik]
        active_window=active(days,filings.ready,RULES['calendar_days'])
        flagged[:,j]=active_window&mask
        for r in filings.itertuples(index=False):
            t=int(days.searchsorted(r.ready))
            while t<len(days) and not mask[t] and (days[t]-r.ready).days<=RULES['calendar_days']:t+=1
            if t<len(days) and mask[t] and (days[t]-r.ready).days<=RULES['calendar_days']:
                logs.append(dict(symbol=s,cik=cik,form=r.form,accession=r.accession,filed=str(r.day.date()),ready=str(r.ready.date()),first_matched=str(days[t].date())))
    require(not (flagged&~known).any(),'缺少發行人身份')
    audit=dict(forms=dict(Counter(ordered.form)),matches=len(logs),loaded=len(f),time_unknown=int((~valid).sum()),
               joint_filings=int(bad.sum()),verified_issuers=len(keys),mapping=dict(stats),
               symbols_known=int(known.any(axis=0).sum()),symbols_hit=int(flagged.any(axis=0).sum()),limits=RULES)
    return known,flagged,logs,audit
