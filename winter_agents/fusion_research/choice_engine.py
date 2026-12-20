"""Decision entry point. Verify the complete campaign manifest including the registering module."""
from __future__ import annotations
if __name__=='__main__':
    import runtime
    runtime.configure()
from collections import Counter
import json
from ..alpha_lab import protocol,registry
from . import campaign,boundary as b,diagnostic as dg,learning_memory as lm,notebook,inquiry as initial,research_design as rd
from .boundary import require
V1=sorted(set(['campaign',*initial.MODULES]))
MODULES=sorted(set(['choice_engine',*V1]))
def validate(doc,s,past):
    d=dg.verified(doc,initial.KIND)
    modules=d['registration']['modules']
    require((modules==MODULES or (modules==V1 and not past)) and
        d['code']==b.fingerprint(modules) and d['iteration']==len(past) and d['campaign']==initial.identity(s)
        and d['origins']=={k:lm.cite(v) for k,v in s.items()} and d['history']==past and
        protocol.digest(past)==d['registration']['design']['completed'],'決策版本或證據已改動')
    evidence,q,queue=initial.reconstruct(s,past)
    require(q==d['next'] and d['queue_hash']==protocol.digest(queue) and d['memory']==evidence['memory']
        and all(d['snapshot'][k]==evidence[k] for k in ('periods','methods'))
        and b.artifact(d,'proposals.json').read_bytes()==protocol.encode(queue).encode()
        and b.artifact(d,'claims.json').read_bytes()==protocol.encode(d['memory']).encode(),'無法複算選題或記憶')
    return d
def advise():
    s=lm.sources()
    c=initial.identity(s)
    state=initial.restore(c)
    past=initial.prior(c,state)
    n=len(past)
    existing=initial.registered(initial.KIND,c,n)
    if existing:return validate(existing,s,past)
    deps={k:lm.cite(v) for k,v in s.items()}
    design=dict(campaign=c,iteration=n,origins=deps,policy=rd.OPERATING,completed=protocol.digest(past),
        scopes=lm.SCOPE,opening=lm.TRIGGER,proof='fully verified campaign manifest, authorized development data only')
    with campaign.registered(initial.KIND,'更新研究證據後自主選題 '+str(n+1),s['wide']['config'],
          past[-1]['run'] if n else s['small']['id'],design,MODULES,400) as run:
        run.boundary=dict(witness_quotes=0,independent_quotes=0,derived_only=True)
        run.note(.14,'核對原始研究、失敗原因和新證據')
        evidence,next0,queue=initial.reconstruct(s,past)
        todo=[q for q in queue if q['available']]
        claims=evidence.pop('memory')
        require(len({x['key'] for x in claims})==len(claims) and (not next0 or next0['key'] not in {h['plan']['key'] for h in past}),'重複記錄或課題')
        snapshot=dict(**evidence,counts=dict(Counter(z['status'] for z in claims)),total_designs=len(queue),
             eligible_designs=len(todo),shortlist=todo[:5],limit=rd.OPERATING['max_probes'],trading=False,
             gate='歷史開發研究，不具晉級權限')
        run.note(.76,'保存研究記憶、候選次序和預先寫下的反證條件')
        for name,doc in [('proposals',queue),('claims',claims)]:
            (run.at/(name+'.json')).write_bytes(protocol.encode(doc).encode())
        rows=[dict(項目=q['question'],優先次序=j+1,目的=rd.FAMILY[q['design']['family']]) for j,q in enumerate(todo[:5])]
        out=campaign.close(run,dict(campaign=c,iteration=n,origins=deps,history=past,memory=claims,next=next0,
             queue_hash=protocol.digest(queue),snapshot=snapshot,public_rows=rows,
             summary=next0['question'] if next0 else '本輪額度已用完，停止。'),len(queue)+len(past)+1)
    final=validate(registry.read(out['id']),s,past)
    notebook.post_decision(final)
    return final
if __name__=='__main__':
    dg.offline()
    d=advise()
    print(d['campaign'],d['summary'],d['snapshot']['counts'])
