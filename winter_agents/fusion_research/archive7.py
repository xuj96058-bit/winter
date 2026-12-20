"""Read only the previously sealed development report. Recreate signals in the existing validated strategy VM."""
from __future__ import annotations
import io,json,sys,hashlib,gzip
from pathlib import Path
from datetime import datetime,timedelta
import pandas as pd
import numpy as np
import pyarrow.parquet as pq
from ..strategy_rsi import signals,judge,portfolio,journal,sources
from ..quant_science import lab,daily,catalog
from ..alpha_lab import protocol,identity,registry
from ..continuous import samples
from .boundary import require,registered,sha
from . import intraday,bridge

KIND='fusion_archive7'
PIN='9dad98b6335fe22c76b6d21af7a38355e5ea04145bbc314e8c4e495876f55f36'
RID='sr-d99276e302e942ecbb3760dfddb6260a'
SPAN={'start':'2022-03-07','end':'2023-07-21','days':346}
TICKERS=['INTC','MSFT','TSLA','XOM']
MODULES=intraday.MODULES+['archive7']
CASES=['unchanged','double','old_regime','repaired_regime','repaired_double','same_support','same_double','no_tsla']
DESIGN=dict(source=PIN,run=RID,span=SPAN,symbols=TICKERS,variants=CASES,phase='development_only',
    coverage='V5 finite score as of preceding session close, never require a positive signal for common support',
    ablation='suppress new buys only, keep normal exits, timing, competition and costs',
    concentration='suppress all new TSLA buys, no substitute, same strategy universe',
    timing='signal intake on five minute historical proxy only, original daily scores shifted by one trading session',
    limits='post-hoc diagnostics selected after V5 concentration, no promotion or independent inference')

def source_doc(path):
    require(path.is_file() and sha(path)==PIN,'原報告指紋不符')
    obj=json.loads(path.read_bytes())
    d=obj['doc']
    require(d['id']==RID and not d.get('opened') and not d.get('validations') and
        d['execution_authorized'] is False and d['plan']['symbols']==TICKERS and d['periods']['train']==SPAN and
        d['plan']['source']=='academic' and d['plan']['cloud'] is False and not d['plan']['network'] and
        len(d['attempts'])==8 and d['files']['method-science.json']==intraday.digest(d['science']),'不是已登記的開發樣本')
    for i,x in enumerate(d['attempts'],1):
        require(x['index']+1==i and d['files']['program-v'+str(i)+'.py']==x['sha256']==journal.digest(x['source'].encode('utf8')),
                '開發程式指紋不同')
    return {k:d[k] for k in ('id','science','attempts','files','plan','sources','engine_hash','assignment','periods')}
def debit(run):
    a,b=SPAN['start'],SPAN['end']
    aliases=identity.aliases(run.root,a,b)
    def keys(items):return {k for s in items for k in identity.keys(s,aliases)}
    chosen=keys(TICKERS)
    with registry.db() as db:
        witness={row[0] for row in db.execute("""select value from protocols p,json_each(json_extract(p.body,'$.witness'))
             where json_extract(p.body,'$.config.start')<=? and json_extract(p.body,'$.config.end')>=?""",(b,a))}
    require(chosen and not keys(witness)&chosen,'歷史保留身份衝突')
    with journal.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        samples.sync(db)
        seen=samples.rows(db)
        require(not any(r['role'] not in protocol.ALLOW and r['lo']<=b and r['hi']>=a and chosen&keys([r['symbol']])
                     for r in seen),'跨部門保留樣本衝突')
        for s in TICKERS:
            require(any(r['symbol']==s and r['lo']<=a and r['hi']>=b and r['role']=='train' for r in seen),'非開發期間')
            require(not samples.check(db,run.rid,s,SPAN,'train'),'原部門樣本受保護')
        for k in sorted(chosen):samples._append(db,run.rid,k,a,b,'train')
    run.boundary.update(training_span=SPAN,training_symbols=4,independent_quotes=0)
def bars(item):
    symbol=item['symbol']
    require(symbol in TICKERS,'非原股票')
    ref=sources.catalog()
    path=sources.cache_path(symbol)
    require(path.resolve()==path and [path.stat().st_size,item['sha256']]==ref['files'][symbol] and
            sha(path)==item['sha256'] and ref['revision']==item['revision'],'五分鐘檔案有變')
    a,b=datetime.fromisoformat(SPAN['start']),datetime.fromisoformat(SPAN['end'])+timedelta(days=1)
    block=pq.read_table(path,columns=['datetime','Open','High','Low','Close','Volume','source'],
                    filters=[('datetime','>=',a),('datetime','<',b)],use_threads=False)
    limited=io.BytesIO()
    pq.write_table(block,limited,compression='NONE')
    data=sources._minute_bars(limited.getvalue(),symbol)
    require(str(data.index[0].date())>=SPAN['start'] and str(data.index[-1].date())<=SPAN['end'],'開發時間越界')
    return data
def version(values,case,support,masks):
    result={}
    for s,v in values.items():
        out=v.copy()
        if case.startswith('same_'):out[~support[s],0]=0.
        if case=='no_tsla' and s=='TSLA':out[:,0]=0.
        if case in ('repaired_regime','repaired_double','old_regime'):
            field='original_regime' if case=='old_regime' else 'regime'
            out[~masks[s][field],0]=0.
        result[s]=out
    return result
def evaluate(file):
    doc=source_doc(file)
    design=dict(DESIGN,engine=judge.engine_hash(),science=catalog.source_hash())
    with registered('primary',KIND,design,MODULES,128) as run:
        debit(run)
        run.note(.04,'限於開發期四隻股票和 346 個交易日，排除所有後續時段')
        data={s['symbol']:bars(s) for s in doc['sources']}
        require(set(data)==set(TICKERS),'成員不符')
        data={s:data[s] for s in TICKERS}
        frames={s:signals.prepare(f.copy(),doc['plan']) for s,f in data.items()}
        market=bridge.fetch(run.key,run.names)['market']
        masks={s:intraday.filters(market,f) for s,f in frames.items()}
        run.note(.12,'重建原有校準結果、逐欄核對數學模型')
        work=lab.Lab(doc,data,control=run.tick)
        panel=work._daily('train')
        bank,locked=daily.compute(panel,SPAN['end'],doc['science']['locked'],tick=work.tick)
        needed=sorted({k for a in doc['attempts'] for k in a.get('model',{}).get('inputs',[])})
        require(set(needed)<=set(bank) and all(lab._digest(bank[k])==doc['science']['digests'][k] for k in needed)
            and catalog.fingerprint(locked)==catalog.fingerprint(doc['science']['locked']),'原公式因子無法重現')
        work.banks['train']=bank
        dominant=work.project(doc['attempts'][4],frames,'train')
        support={s:np.isfinite(f.qs_score.to_numpy(float)) for s,f in dominant.items()}
        daily_scores=pd.concat([f.qs_score.groupby(daily.dates(f.index)).first().rename(s) for s,f in dominant.items()],axis=1)
        require(len(daily_scores)==SPAN['days'],'交易日日曆有變')
        rows=[]
        with (run.at/'replayed-training.jsonl.gz').open('xb') as output,gzip.GzipFile(fileobj=output,mode='wb',mtime=0) as receipt:
            for i,trial in enumerate(doc['attempts'],1):
                run.note(.2+i*.085,'原開發版本 V'+str(i)+'，重建訊號及進出場')
                prepared=dominant if i==5 else work.project(trial,frames,'train')
                outputs=signals.execute(trial['source'],prepared)
                original=portfolio.run(frames,outputs,doc['plan'])
                raw=intraday.digest(original)
                item=dict(version=i,title=trial['title'],formula=trial.get('formula',''),
                    behavior=signals.behavior(outputs)==trial['behavior'],metrics=original['metrics']==trial['train'],
                    original=doc['files']['train-v'+str(i)+'.json'],computed=raw,variants={})
                item['exact']=bool(item['behavior'] and item['metrics'] and item['original']==raw)
                receipt.write((protocol.encode(dict(version=i,source=trial['source'],training=original))+'\n').encode())
                for case in CASES:
                    out=original if case=='unchanged' else portfolio.run(frames,version(outputs,case,support,masks),doc['plan'],
                        stress=2. if case.endswith('double') else 1.)
                    item['variants'][case]=intraday.summary(out,doc['plan'])
                    run.tick()
                rows.append(item)
        coverage=dict(sessions=len(daily_scores),scored=int(daily_scores.notna().any(axis=1).sum()),
          positive=int((daily_scores>0).any(axis=1).sum()),by_symbol={s:int(daily_scores[s].notna().sum()) for s in TICKERS},
          thirds=[int(daily_scores.iloc[g].notna().any(axis=1).sum()) for g in np.array_split(np.arange(len(daily_scores)),3)])
        daily_scores.to_csv(run.at/'support.csv')
        require(judge.engine_hash()==design['engine'] and catalog.source_hash()==design['science'],'實作已改變')
        return run.complete(dict(inputs=needed,studies=rows,verified=sum(r['exact'] for r in rows),coverage=coverage,
                    archived=RID,source_digest=PIN,external_research=True,formal_long_term=False,independent_validation=False,
                    attempts=8,same_engine=doc['engine_hash']==design['engine']),len(rows)*len(CASES))
if __name__=='__main__':
    import runtime
    runtime.configure()
    result=evaluate(Path(sys.argv[1]).resolve())
    print(result['verified'],result['coverage'],flush=True)
