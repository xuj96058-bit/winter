"""Permitted historical method redesign. The challenger is never made the incumbent by this probe."""
from __future__ import annotations
import sys,os
if __name__=='__main__':
    import runtime
    runtime.configure()
import numpy as np
from ..alpha_lab import protocol
from . import (probe_core as core,crosswalk,execution_lab as ex,method_trial as mt,
      learning_memory as lm,diagnostic as dg,guarded,walk,retest,models)
from .boundary import require
MODULES=sorted(set(['review_probe','guarded',*core.MODULES]))
SPEC=dict(blocks=[4,4,9],new_rule=guarded.POLICY,controls=mt.SPEC,group=crosswalk.GROUP,
         account=ex.POLICY,segments=dg.ORDER,setup='first segment calibration. 16 consecutive attempts. No new sample.',
         reuse='policy inspired by all previous development outcomes. Within each replay strictly past decisions, no external validation',
         acceptance='All six matched contrasts, majority, cost, drawdown, trimmed mean and family adjusted sign-flip p<=.05. No live release.')
def work(run,plan,s,proof,choice):
    history=[]
    trials=[]
    standard=[]
    bounds={}
    claims=[]
    count=0
    weak=plan['design']['weak_axis']
    with ex.stream(run,'accounts.jsonl.gz') as file:
        for j,k in enumerate(dg.ORDER):
            record=s[k]
            ds,model=crosswalk.load_window(run,k,record,.055+.3*j,.33+.3*j)
            feed=ex.Source(ds)
            estimates=retest.vectors(record)
            forecasts={a:models.signal(ds,estimates[a]) for a in crosswalk.GROUP}
            paired=crosswalk.schedule(record)
            blocks=np.array_split(np.arange(len(ds.days)),SPEC['blocks'][j])
            for i,block in enumerate(blocks):
                lo,hi=int(block[0]),int(block[-1])+1
                day=ds.days[lo]
                run.note(.12+.3*j+.2*i/len(blocks),day+' · 先保存七組選擇，然後重建帳戶' if history else '重新分段，首段只供校準')
                if history:
                    pick=guarded.choose(history,crosswalk.GROUP,day,weak)
                    path=run.at/('guard-'+day+'.json')
                    with path.open('xb') as fp:
                        fp.write(protocol.encode(pick).encode())
                        fp.flush()
                        os.fsync(fp.fileno())
                count+=walk.evaluate_block(run,feed,forecasts,paired,lo,hi,file,history,standard,k+'-'+str(i))
                if len(history)>1:
                    require(pick['before']['selected']=={a:r['pair'] for a,r in standard[-1]['actions'].items()} and
                        pick['source']==protocol.digest(history[:-1]),'兩組研究資訊不一致')
                    trials.append(guarded.outcome(pick,history[-1]))
            bounds[k]=crosswalk.seal_window(ds)
            del ds,feed,estimates,forecasts
    require(len(history)==17 and len(trials)==16,'研究窗口數量不符')
    for i,t in enumerate(trials,1):
        q=guarded.choose(history[:i],crosswalk.GROUP,t['begin'],weak)
        require(t==guarded.outcome(q,history[i]) and
            (run.at/('guard-'+t['begin']+'.json')).read_bytes()==protocol.encode(q).encode(),'修正方案未能重現')
    (run.at/'blocks.json').write_bytes(protocol.encode(history).encode())
    checks=guarded.grade(trials)
    rows=[]
    for name,x in checks.items():
        title=mt.TITLE[name]
        msg=f"相對{title}，{x['complete']}/{x['total']} 段可比，平均差 {lm.pp(x['net'])}，雙倍摩擦差 {lm.pp(x['double'])}，最大回撤改變 {lm.pp(x['drawdown'])}。"
        rows.append(dict(基準=title,結果=msg,選擇不同=x['changed'],勝出=x['wins']))
        lm.put(claims,'keep' if x['support'] else 'open' if x['complete']!=x['total'] else 'reject',
               proof,'C2','small','修訂方法與'+title,msg,'method',details=x)
    supported=all(v['support'] for v in checks.values())
    c=checks['C']
    lesson=dict(state='keep' if supported else 'open' if dg.plus(c['net']) else 'pause',strong=supported,
        short=f"修訂後選題相對原 C 在 {c['wins']}/{c['complete']} 個可比區段勝出，平均差 {lm.pp(c['net'])}，雙倍成本 {lm.pp(c['double'])}。",
        why='新版只作研究候選，維持原審核及交易權限。',prioritize=['blend' if weak=='policy' else 'learner'])
    run.boundary=dict(witness_quotes=0,independent_quotes=0,windows=bounds,new_exposure=False)
    return dict(accounts=count,comparisons=checks,opening=weak,trials=trials,verified=16,incumbent_changed=False),lesson,claims,rows,count+len(trials)*7
def execute(expected):
    return core.perform(expected,('review',),MODULES,SPEC,work,3000)
if __name__=='__main__':
    dg.offline()
    execute(sys.argv[1])
