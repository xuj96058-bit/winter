"""Join the Winter A snapshot to one pre-admitted development calendar only."""
from pathlib import Path
import math,os,subprocess,tempfile
import numpy as np
import pandas as pd
import runtime
from ..alpha_lab.protocol import encode,digest
from ..phase11 import portfolio_risk as risk, features, experiments, portfolio, predict, tape
from .boundary import EXPECTED,PLAN,db_file,require,artifact
from . import material

ACCESS={
    'original_market':'reproduction_only',
    'market_and_beta':'dated_rights_development_only',
    'industry_sic':'lagged_report_development_only',
    'volatility':'next_session_development_only',
    'treasury':'after_release_development_only',
    'macro':'exploratory_unverified_vintages',
    'earnings':'exploratory_no_preannouncement_claim',
    'shorts':'exploratory_next_session_partially_covered',
    'dividends':'audit_only_no_double_credit',
    'borrow':'blocked_no_locate','splits':'blocked_no_unverified_factors',
    'unevidenced_tickers':'blocked','witness':'blocked'}
def fetch(key,names):
    db_file()
    require(os.environ.get('WINTER_ISOLATED_TEST')!='1','禁止測試環境接觸實機')
    exe=runtime.ROOT/'engine/.venv-market/Scripts/python.exe'
    script=Path(__file__).with_name('reader.py')
    env={k:v for k,v in os.environ.items() if k.upper() in {'WINDIR','SYSTEMROOT','TEMP','TMP','PATH','SYSTEMDRIVE'}}
    env.update(OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1',PYTHONUTF8='1')
    with tempfile.TemporaryDirectory(prefix='winter-fusion-') as tmp:
        args=dict(key=key,names=names,plan=PLAN,db=EXPECTED)
        p=subprocess.run([str(exe),'-I','-B','-X','utf8',str(script)],input=encode(args).encode('utf8'),
                env=env,cwd=tmp,capture_output=True,timeout=120,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if p.returncode:
            raise ValueError('無法讀取已核對的融合窗口 '+p.stderr.decode('utf8','replace')[-300:])
        return {k:pd.read_parquet(Path(tmp)/(k+'.parquet')) for k in
                ('market','risk','rights','vol','macro','rates','shorts','earnings','industry')}

def compare(a,b,label):
    require(np.allclose(np.asarray(a,float),np.asarray(b,float),equal_nan=True,rtol=1.e-9,atol=1.e-11),'市況重建不符 '+label)
def number(x):
    return float(x) if np.isfinite(x) else None
def corrected(panel,data,states):
    """Recompute from a verified market tape, including warm-up. No rights become quotes."""
    days,names,price0,member=risk._panel(panel)
    price=price0.copy()
    m=data['market']
    require(m.day.astype(str).tolist()==days.tolist(),'交易日順序錯誤')
    require(list(m.original_regime)==[states[d]['regime'] for d in days],'原分類不吻合')
    compare(m.original_market_return,[states[d]['market_return'] for d in days],'原回報')
    ix,js={d:i for i,d in enumerate(days)},{s:j for j,s in enumerate(names)}
    delta={}
    for e in data['rights'].itertuples():
        require(not e.creates_order and not e.creates_cash and e.symbol in js,'違反權益隔離')
        if not e.applied:
            require(pd.isna(e.component_return),'未定值的權益不可填補')
            continue
        i,j=ix[str(e.day)],js[e.symbol]
        require(i>0 and str(e.prior_day)==days[i-1] and np.isnan(price[i,j]) and member[i-1,j]
            and price[i-1,j]>0 and math.isfinite(e.component_return) and e.component_return>-1,'權益報價衝突')
        if e.kind=='observed_close':
            require(e.review_30m=='ok' and abs(e.crosscheck_close-e.observed_close)<.00501,'補價核對失敗')
            price[i,j]=price[i-1,j]*(1.+e.component_return)
        else:
            require(str(e.legal_effective)<=str(e.day) and (str(e.known_on)<str(e.day)
                   or str(e.known_on)==str(e.day) and '00:00:00'<=str(e.published_et)<'16:00:00'),'公告時間逾期')
            require((i,j) not in delta,'重複權益')
            delta[(i,j)]=e.component_return
    active=member & np.isfinite(price) & (price>0)
    prior=np.zeros_like(active)
    prior[1:]=active[:-1]
    with np.errstate(all='ignore'):
        ret=np.full_like(price,np.nan)
        ret[1:]=price[1:]/price[:-1]-1.
    ret[(ret<=-1)|~np.isfinite(ret)]=np.nan
    component=ret.copy()
    for (i,j),value in delta.items():component[i,j]=value
    count=prior.sum(axis=1)
    missing=(prior & ~np.isfinite(component)).sum(axis=1)
    good=(count>=risk.MIN_POOL)&(missing==0)
    market=np.full(len(days),np.nan)
    market[good]=np.where(prior,component,0.).sum(axis=1)[good]/count[good]
    compare(market,m.market_return,'公司行動')
    compare(count,m.market_count,'成員數')
    compare(missing,m.market_missing,'缺口數')
    seq=pd.Series(market)
    daily=pd.DataFrame(ret)
    with np.errstate(invalid='ignore'):
        trend=np.expm1(np.log1p(seq).rolling(risk.FAST).sum()).to_numpy()
    vol=seq.rolling(risk.FAST).std()*math.sqrt(risk.ANNUAL)
    threshold=vol.shift(1).rolling(risk.SLOW).quantile(risk.QUANTILE).to_numpy()
    var=seq.rolling(risk.SLOW).var(ddof=0)
    cross=daily.mul(seq,axis=0).rolling(risk.SLOW).mean()
    cov=cross-daily.rolling(risk.SLOW).mean().mul(seq.rolling(risk.SLOW).mean(),axis=0)
    beta=cov.div(var.where(var>risk.EPS**2),axis=0).to_numpy()
    sigma=daily.rolling(risk.FAST).std().to_numpy()*math.sqrt(risk.ANNUAL)
    beta=np.where(active,beta,np.nan)
    sigma=np.where(active&(sigma>risk.EPS),sigma,np.nan)
    for col,arr in [('trend20',trend),('market_vol20',vol),('stress_threshold',threshold),('beta_count',np.isfinite(beta).sum(axis=1))]:
        compare(m[col],arr,col)
    z=data['risk']
    order=pd.MultiIndex.from_arrays([z.day.astype(str),z.symbol])
    i,j=np.nonzero(member&m.scored.to_numpy()[:,None])
    expected=pd.MultiIndex.from_arrays([days[i],names[j]])
    require(len(order)==len(expected) and order.is_unique and expected.isin(order).all(),'風險證券不符')
    match=order.get_indexer(expected)
    compare(z.beta.to_numpy()[match],beta[i,j],'個股 Beta')
    compare(z.vol20.to_numpy()[match],sigma[i,j],'個股波動率')
    result={}
    for i,d in enumerate(days):
        regime='unknown'
        if np.isfinite(trend[i]) and vol.iloc[i]>risk.EPS and threshold[i]>risk.EPS:
            regime=('up' if trend[i]>=0 else 'down')+('_stress' if vol.iloc[i]>threshold[i] else '_calm')
        require(regime==m.regime.iloc[i],'分類不一致')
        stocks={names[j]:dict(vol=number(sigma[i,j]),beta=number(beta[i,j])) for j in np.flatnonzero(active[i])}
        result[d]=dict(day=d,regime=regime,scope='full',market_return=number(market[i]),trend20=number(trend[i]),
            market_vol20=number(vol.iloc[i]),stress_threshold=number(threshold[i]),market_count=int(count[i]),
            market_missing=int(missing[i]),unpriced=int((member[i]&~active[i]).sum()),stocks=stocks)
    return result
def new_context(panel,states,extra):
    days=pd.DatetimeIndex(panel.day.unique())
    names=panel.symbol.unique()
    ok=panel.member.eq(True)&panel.close.gt(0)&panel.volume.gt(0)
    mask=pd.DataFrame(ok.to_numpy().reshape(len(days),len(names)),index=days,columns=names)
    updated=extra.copy()
    for k,v in features._context(states,mask).items():
        require(k in extra,'新增非預定特徵')
        updated[k]=np.where(ok.to_numpy() & np.isfinite(v),v,np.nan)
    return updated

class Dataset:
    def __init__(self,run,previous):
        self.run=run
        self.cfg=run.doc['config']
        self.days=run.doc['days']
        run.note(.05,'還原原樣本及執行用行情')
        self.panel,self.frame,self.base,self.basic,self.audit=material.inputs(run)
        self.extra,sector,self.scores=material.load(run,previous)
        self.sectors=experiments.sectors_by_day(self.panel[['day','symbol']].assign(sector=np.where(sector=='',None,sector)),self.days)
        p=self.panel[['day','symbol','close','member']]
        run.note(.12,'獨立核對市況與個股風險，僅允許開發成員')
        self.raw=fetch(run.key,run.names)
        self.before=portfolio.prepare(p)
        self.after=corrected(p,self.raw,self.before)
        self.corrected=new_context(self.panel,self.after,self.extra)
        run.note(.17,'復核原交易日曆、交收與入場限制')
        self.prices,self.permitted,self.calendars,audit=tape.build(run.src,self.panel,self.days,run.win['settlement_only'],run.tick)
        for field in ('opening_hash','strict_hash','conditional_hash'):
            require(audit[field]==run.old['execution'][field],'開盤或清算來源改變')
        self.tape_hash=digest({k:audit[k] for k in ('opening_hash','strict_hash','conditional_hash')})
        self.frozen=self.asof(self.scores)
    def asof(self,scores):
        return predict.asof(self.frame,scores,self.run.names,self.days,self.permitted)
    def run_book(self,arm,scores,states,case):
        calendar,pressure=experiments.CASES[case]
        return experiments.run(arm,pressure,(self.days,states,self.sectors,scores,self.prices,self.calendars[calendar]),self.run.tick)
