"""An equal-decision-budget prequential replay. Not an independent sample."""
from __future__ import annotations
import os
from ..alpha_lab import protocol
from . import execution_lab as ex,method_trial as mt,diagnostic as diag
from .boundary import require

def commit(run,history,models,day):
    if not history:return None
    plan=mt.choose(history,models,day)
    report=dict(plan=plan,signature=protocol.digest(plan))
    # Close and flush the read-only choice document before running any account of this block.
    dest=run.at/('before-'+day+'.json')
    with dest.open('xb') as f:
        f.write(protocol.encode(report).encode('utf-8'))
        f.flush()
        os.fsync(f.fileno())
    return report

def evaluate_block(run,feed,signals,anchors,start,end,fp,history,trials,label):
    begin=feed.days[start]
    last=feed.days[end-1]
    group=tuple(signals)
    choice=commit(run,history,group,begin)
    block=dict(begin=begin,end=last,signals={},cash={},label=label)
    index={day:i for i,day in enumerate(feed.days)}
    for name,map0 in signals.items():
        # An isolated research position at t uses the opening of t+11. It must be closed before the next block.
        gaps=[v for day,v in anchors[name].items() if begin<=day<=last and index[day]+11<end]
        block['signals'][name]=mt.summarize_signal(gaps)
        for policy in mt.POLICIES:
            pair=mt.key(name,policy)
            cases={}
            for cost in ('base','double'):
                x=ex.path(feed,map0,policy,start=start,stop=end,pressure=cost,tick=run.tick,trace=True)
                ex.write(fp,dict(scope=label,method=name,**x))
                cases[cost]=x
            block['cash'][pair]=mt.readout(cases['base'],cases['double'])
    if choice:trials.append(mt.observe(choice,block,history))
    history.append(block)
    return 2*len(block['cash'])
def finish(run,history,trials):
    require(len(trials)==len(history)-1 and len(trials)>0,'配對區段數目不符')
    # Rebuild the information set and every precommit, including incomplete and negative choices.
    for i,trial in enumerate(trials,1):
        block=history[i]
        models=tuple(block['signals'])
        plan=mt.choose(history[:i],models,block['begin'])
        row=dict(plan=plan,signature=protocol.digest(plan))
        require((run.at/('before-'+trial['begin']+'.json')).read_bytes()==protocol.encode(row).encode('utf-8')
                and mt.observe(row,block,history[:i])==trial,'無法重現當時選擇')
    (run.at/'blocks.json').write_text(protocol.encode(history),encoding='utf8')
    return dict(trials=trials,method_score=mt.contrasts(trials),prefix_replayed=len(trials),
                method_version=protocol.digest(mt.SPEC),panel=sorted(history[0]['signals']),
                chronology='same prior table, exactly one committed action per year or block, portfolios reset to cash')
