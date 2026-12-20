"""Recreate the immutable 606-catalog input design. Cache derived inputs only."""
import numpy as np
import pandas as pd
from ..alpha_lab.phase10 import source
from ..alpha_lab import protocol
from ..phase11 import contract, features, filings, portfolio, predict
from .boundary import registered,require,artifact,latest,sha,fingerprint

KIND='fusion_inputs'
MODULES=['material']
DESIGN=dict(purpose='rebuild_original_development_features',models=list(predict.TITLES),
            day_labels='unchanged',verify_original_predictions=True,strict_reproduction=True)
def inputs(run):
    win=run.win
    reg=dict(protected_from=win['protected_from'],selection=win['names_hash'])
    values=source.inputs(run.root,run.doc['config'],run.cal,reg,run.names,run.src.version,run.tick)
    panel,frame,base,basic,audit=values
    require(len(panel)==len(run.cal)*len(run.names) and set(panel.symbol.unique())==set(run.names)
            and base==win['original_features'] and audit['label_audit']['verified'],'原始樣本有變')
    return values
def build(key):
    with registered(key,KIND,DESIGN,MODULES,16000) as run:
        run.note(.05,'核對行情及成熟標籤')
        panel,frame,base,basic,source_audit=inputs(run)
        run.note(.12,'重建當日可取得的申報和行業')
        facts,financial=filings.build(run.root,run.names,run.cal,pack=contract.pack(),tick=run.tick)
        states=portfolio.prepare(panel[['day','symbol','close','member']])
        def notify(message):
            progress=.19
            if message.startswith('美股因子快照'):
                vals=message.split()
                progress=.25+.53*int(vals[1])/int(vals[3].split('。')[0])
            run.note(progress,message)
        extra,records,feature_audit,opening=features.build(run.src,panel,facts,states,run.doc['config'],
            contract.pack(),tick=run.tick,notify=notify)
        actual=feature_audit['sha256']
        require(actual==run.old['features']['sha256'] and len(records)==606,'原始特徵與舊版不同')
        run.note(.81,'核對原模型逐列預測指紋')
        scores,detail,meta=predict.forecast(run.doc,frame,base,basic,extra,run.tick,lambda s:run.note(.83,s))
        require(meta['hashes']==run.old['scores']['hashes'] and meta['witnesses_read']==0,'原預測無法重現')
        run.note(.92,'保存有版本校驗的衍生特徵及行業')
        # No deserialized estimators, no target, no duplicating raw price tables.
        np.savez_compressed(run.at/'features.npz',columns=np.asarray(extra.columns.tolist(),dtype='U'),
             matrix=extra.to_numpy(dtype='<f8'),sector=facts.sector.fillna('').to_numpy(dtype='U1'))
        np.savez_compressed(run.at/'scores.npz',columns=np.asarray(scores.columns.tolist(),dtype='U'),
             matrix=scores.to_numpy(dtype='<f8'))
        trials=feature_audit['native']['scheduled_trials']+meta['trials']+606+1
        return run.complete(dict(feature_sha256=actual,source_signatures=source_audit['label_audit'],
             scores=meta,design_verified=True,feature_count=len(extra.columns),records=len(records),
             window_days=len(run.doc['days']),row_count=len(frame),base=base,basic=basic,
             inputs=feature_audit['tables']),int(trials))
def verified(key):
    r=latest(KIND,key)
    require(r['code']==fingerprint(MODULES) and r['design_verified'] and r['records']==606,'衍生特徵版本改動')
    return r
def load(run,previous):
    from ..alpha_lab import learning
    require(previous['source']==run.old['id'] and previous['window']==run.key,'錯誤資料集')
    with np.load(artifact(previous,'features.npz'),allow_pickle=False) as data:
        extra=pd.DataFrame(data['matrix'],columns=data['columns'].tolist())
        sector=data['sector']
    with np.load(artifact(previous,'scores.npz'),allow_pickle=False) as data:
        scores=pd.DataFrame(data['matrix'],columns=data['columns'].tolist())
        scores['fold']=scores.fold.astype(int)
    require(learning._fingerprints(scores)==run.old['scores']['hashes'],'預測分數指紋不符')
    return extra,sector,scores
if __name__=='__main__':
    import sys,runtime
    from ..alpha_lab.worker import _offline
    sys.addaudithook(_offline)
    runtime.configure()
    for key in sys.argv[1:]:build(key)
