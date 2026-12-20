"""Re-evaluate the five archived monthly research tasks on their exact training slice only."""
from __future__ import annotations
import io,json,hashlib
from datetime import datetime,timedelta
from collections import Counter
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from ..strategy_rsi import judge,journal,signals,portfolio,sources
from ..continuous import samples,evidence_quality
from ..alpha_lab import protocol,identity
from . import bridge
from .boundary import registered,require,sha

KIND='fusion_intraday'
MODULES=['reader','bridge','intraday','material']
SPAN={'start':'2022-03-07','end':'2024-10-01','days':647}
RUNS=('sr-ee7cbd843dc74e5aa275c0175bef0002','sr-b6345dba70d54d638a081f85736c94e5',
      'sr-959246009afe473792ddbd44ee365493','sr-129f615e85bc43eb93f624d2b0e404d0',
      'sr-6655ac99b0374c7f9a4e08bc54cfc5e9')
DESIGN={'prior':RUNS,'train':SPAN,'signals':'frozen audited DSL, no regeneration',
        'filter':'prior session only suppress new buy signals, never rewrite exits, no leverage',
        'cases':['unchanged','double','old_market','repaired_market','repaired_double'],
        'strict_comparison':'require identical orders, curve, metrics and signals',
        'account':'original 5-minute IEX proxy only, not interchangeable with the daily USD book',
        'periods_excluded':['validation','final','forward'],'network':False,'cloud':False}

def training_receipt(rid):
    with journal.connection() as db:
        row=db.execute("select doc from tasks where id=? and state='completed'",(rid,)).fetchone()
    old=json.loads(row[0])
    require(old['id']==rid and old['plan']['source']=='academic' and old['periods']['train']==SPAN and
            old.get('execution_authorized') is False,'不屬於已登記的開發樣本')
    # Strict allow-list. Never open a validation/final file. Never regenerate code.
    files={k:v for k,v in old['files'].items() if k.startswith(('program-v','train-v'))}
    return dict(id=rid,plan=old['plan'],engine_hash=old['engine_hash'],sources=old['sources'],files=files,
                attempts=[{k:a[k] for k in ('index','outcome','dev_reasons','train','diagnosis','behavior','shape','duplicate')
                           if k in a} for a in old['attempts']])
def admit(run,studies):
    lo,hi=SPAN['start'],SPAN['end']
    aliases=identity.aliases(run.root,lo,hi)
    names=set(s for d in studies for s in d['plan']['symbols'])
    def group(symbols):
        return {s for symbol in symbols for s in identity.keys(symbol,aliases)}
    keys=group(names)
    require(not keys & group(run.doc['registration']['witness']),'不可開啟保留樣本')
    with journal.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        samples.sync(db)
        permitted=set(protocol.ALLOW)|{'explored'}
        for r in samples.rows(db):
            if r['role'] in permitted or r['lo']>hi or r['hi']<lo:continue
            s=protocol._key(r['symbol'])
            require(not s or not keys.intersection(identity.keys(s,aliases)),'研究區間與封存資料重疊')
        for d in studies:
            for s in d['plan']['symbols']:
                require(db.execute("select 1 from seen where run=? and symbol=? and role='train' and lo=? and hi=?",
                                   (d['id'],s,lo,hi)).fetchone(),'不是原研究開發成員')
                require(not samples.check(db,run.rid,s,SPAN,'train'),'研究區間受保護')
        for name in sorted(keys):samples._append(db,run.rid,name,lo,hi,'train')
    return len(names)

def bars(item):
    s=item['symbol']
    path=sources.cache_path(s)
    ref=sources.catalog()
    require(path.resolve()==path and [path.stat().st_size,item['sha256']]==ref['files'][s] and
            sha(path)==item['sha256'] and item['revision']==ref['revision'],'分鐘來源不符')
    start=datetime.fromisoformat(SPAN['start'])
    stop=datetime.fromisoformat(SPAN['end'])+timedelta(days=1)
    data=pq.read_table(path,columns=['datetime','Open','High','Low','Close','Volume','source'],
                       filters=[('datetime','>=',start),('datetime','<',stop)],use_threads=False)
    stream=io.BytesIO()
    pq.write_table(data,stream,compression='NONE')
    out=sources._minute_bars(stream.getvalue(),s)
    require(str(out.index[0].date())>=SPAN['start'] and str(out.index[-1].date())<=SPAN['end'],'分鐘區間錯誤')
    return out

def filters(market,frame):
    hist=market.sort_values('day').copy()
    prior=hist[['regime','original_regime']].shift(1)
    prior.index=pd.DatetimeIndex(hist.day).strftime('%Y-%m-%d')
    index=frame.index.tz_localize(None).normalize().strftime('%Y-%m-%d')
    require(np.isin(index,prior.index).all(),'決策日曆缺漏')
    return {k:prior[k].isin(['up_calm','up_stress','down_calm']).reindex(index).to_numpy(bool) for k in prior}
def digest(output):return journal.digest(journal.canonical(output))
def summary(out,plan):
    m=out['metrics']
    return dict(net=m['return_pct']/100,dd=m['drawdown_pct']/100,exposure=m['exposure_pct']/100,
                gross=m['gross_pct']/100,fees=m['cost_pct']/100,trades=m['trades'],concentration=m['largest_symbol_share'],
                benchmark=m['benchmark_pct']/100,unresolved=m['unresolved'],missing=m['missing_held'],
                passes=not bool(judge.screen(m,plan,phase='train')) and not m['missing_held'],hash=digest(out))
def evaluate():
    studies=[training_receipt(rid) for rid in RUNS]
    design=dict(DESIGN,engine=judge.engine_hash(),receipt=protocol.digest(studies),
                classifier=sha(bridge.Path(evidence_quality.__file__)))
    with registered('primary',KIND,design,MODULES,3000) as run:
        count=admit(run,studies)
        run.note(.04,'僅讀 647 個已開發交易日，核對五分鐘資料與程式指紋')
        m=bridge.fetch(run.key,run.names)['market']
        result=[]
        cache={}
        schedules={}
        for ix,d in enumerate(studies):
            plan=d['plan']
            frames={}
            for item in d['sources']:
                s=item['symbol']
                require(s in plan['symbols'],'研究範圍不同')
                if s not in cache:cache[s]=bars(item)
                frames[s]=signals.prepare(cache[s].copy(),plan)
                if s not in schedules:schedules[s]=filters(m,frames[s])
                run.tick()
            require(list(sorted(frames))==list(sorted(plan['symbols'])),'股票組合有變')
            frames={s:frames[s] for s in plan['symbols']}
            for a in d['attempts']:
                v=a['index']+1
                stem=d['id'][-6:]+' V'+str(v)
                run.note(.08+.88*len(result)/36,'覆核五分鐘策略 '+stem)
                row=dict(run=d['id'],version=v,engine_identical=d['engine_hash']==design['engine'],
                         classification=evidence_quality.diagnose(a),old_result=a['outcome'],outcomes={})
                result.append(row)
                if not a.get('train'):
                    row.update(state='no_program')
                    continue
                source=journal.read_file(d,'program-v'+str(v)+'.py').decode('utf8')
                old=json.loads(journal.read_file(d,'train-v'+str(v)+'.json'))
                signals0=signals.execute(source,frames)
                require(old['metrics']==a['train'],'舊報告與交易文件不一致')
                raw=portfolio.run(frames,signals0,plan)
                row.update(behavior_match=signals.behavior(signals0)==a['behavior'],original_hash=digest(old),
                           matched=digest(raw)==digest(old),metrics_match=old['metrics']==raw['metrics'],
                           trades_match=old['trades']==raw['trades'],curve_match=old['curve']==raw['curve'],
                           original_net=old['metrics']['return_pct']/100)
                row['outcomes']['unchanged']=summary(raw,plan)
                row['state']='reproduced' if row['matched'] and row['behavior_match'] else 'engine_difference'
                for key,regime,stress in [('double',None,2.),('old_market','original_regime',1.),
                                           ('repaired_market','regime',1.),('repaired_double','regime',2.)]:
                    values={s:v.copy() for s,v in signals0.items()}
                    if regime is not None:
                        for s,arr in values.items():
                            mask=schedules[s][regime]
                            require(len(arr)==len(mask),'篩選長度錯誤')
                            arr[~mask,0]=0.
                    outcome=portfolio.run(frames,values,plan,stress=stress)
                    row['outcomes'][key]=summary(outcome,plan)
                    run.tick()
        scores=[r for r in result if r['state']=='reproduced']
        require(judge.engine_hash()==design['engine'] and len(result)==36,'研究引擎或歷史有變')
        require(sha(bridge.Path(evidence_quality.__file__))==design['classifier'],'診斷實作有變')
        table=[dict(task=r['run'][-6:],version=r['version'],status=r['state'],reason=r['classification'],
                  **{k:v['net'] for k,v in r['outcomes'].items()}) for r in result]
        pd.DataFrame(table).to_csv(run.at/'intraday.csv',index=False,encoding='utf-8-sig')
        return run.complete(dict(studies=result,public_rows=table,history=dict(Counter(r['state'] for r in result)),
                    summary='只比較 5 分鐘已開發樣本。使用前一交易日市況限制新買入，沒有修改賣出訊號。回報按小數列示。',
                    strict_pairs=len(scores),symbols=count,span=SPAN,cloud_calls=0),len(result)*6+count)
if __name__=='__main__':
    import runtime,sys
    from ..alpha_lab.worker import _offline
    sys.addaudithook(_offline)
    runtime.configure()
    evaluate()
