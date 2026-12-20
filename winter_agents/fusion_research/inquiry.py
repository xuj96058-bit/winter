"""A sealed research decision. Replays actual past evidence before choosing exactly one question."""
from __future__ import annotations
import json
from collections import Counter
if __name__=='__main__':
    import runtime
    runtime.configure()
from ..alpha_lab import protocol,registry
from . import diagnostic as dg,boundary as b,notebook,learning_memory as lm,research_design as rd,campaign
from .boundary import require
KIND='fusion_choice'
PROBE='fusion_probe'
MODULES=sorted(set(['inquiry','research_design','notebook',*lm.MODULES]))
def identity(s):
    return 'lab-'+protocol.digest([s[k]['signature'] for k in ('diagnosis','small','wide')])[:24]
def registered(kind,c,iteration):
    with registry.db() as db:
        rows=db.execute("""SELECT id FROM jobs WHERE state='completed' and json_extract(seal,'$.kind')=?
            AND json_extract(seal,'$.design.campaign')=? AND json_extract(seal,'$.design.iteration')=?""",
            (kind,c,iteration)).fetchall()
    require(len(rows)<=1,'重複實驗或決策登記')
    if not rows:return None
    d=dg.verified(registry.read(rows[0][0]),kind)
    require(d['campaign']==c and d['iteration']==iteration,'批次狀態不一致')
    return d
def restore(c):
    """Re-index a completed observation if the process stopped between receipt and SQLite commits."""
    for i in range(rd.OPERATING['max_probes']+1):
        d=registered(KIND,c,i)
        if not d:break
        notebook.post_decision(d)
        obs=registered(PROBE,c,i)
        if not obs:break
        notebook.post_outcome(obs)
    return notebook.inspect(c)
def prior(c,local):
    history=[]
    if not local:return history
    require(c==local['campaign'],'研究批次不同')
    for r,rec in zip(local['completed'],local['decisions']):
        d=dg.verified(registry.read(r['run']),PROBE)
        choice=dg.verified(registry.read(rec['proof']),KIND)
        require(d['campaign']==c and d['decision_signature']==rec['signature']==choice['signature'] and
                choice['next']==rec['proposal']==d['plan'] and d['iteration']==len(history) and
                d['signature']==r['signature'] and d['lesson']==r['body'],'歷史記憶與實驗證據無法配對')
        history.append(dict(run=d['id'],signature=d['signature'],plan=d['plan'],lesson=d['lesson']))
    return history
def reconstruct(s,history):
    evidence=lm.diagnosis(s)
    for i,event in enumerate(history):
        r=dg.verified(registry.read(event['run']),PROBE)
        require(r['signature']==event['signature'] and r['iteration']==i and r['plan']==event['plan'] and r['lesson']==event['lesson'],
                '先前實驗的內容改動')
        evidence['memory'].extend(r['findings'])
    proposal,queue=rd.choose(s,evidence,history)
    return evidence,proposal,queue
def validate(d,s,history):
    dg.verified(d,KIND)
    require(d['code']==b.fingerprint(MODULES) and d['campaign']==identity(s) and d['iteration']==len(history)
          and d['origins']=={k:lm.cite(v) for k,v in s.items()} and d['history']==history,'選題依據有變')
    evidence,plan,queue=reconstruct(s,history)
    require(d['next']==plan and d['memory']==evidence['memory'] and d['queue_hash']==protocol.digest(queue) and
            d['snapshot']['methods']==evidence['methods'] and d['snapshot']['periods']==evidence['periods'],'選題或記憶無法重現')
    return d
def advise():
    s=lm.sources()
    c=identity(s)
    state=restore(c)
    past=prior(c,state)
    i=len(past)
    existing=registered(KIND,c,i)
    if existing:return validate(existing,s,past)
    deps={k:lm.cite(v) for k,v in s.items()}
    design=dict(campaign=c,iteration=i,origins=deps,policy=rd.OPERATING,completed=protocol.digest(past),
            scopes=lm.SCOPE,opening=lm.TRIGGER,proof='one prospective decision in a historically seen development set')
    with campaign.registered(KIND,'失敗歸因、研究記憶與自主選題 '+str(i+1),s['wide']['config'],
             past[-1]['run'] if past else s['small']['id'],design,MODULES,400) as run:
        run.boundary=dict(witness_quotes=0,independent_quotes=0,derived_only=True)
        run.note(.18,'重新核對各項假設、反例和選擇當時的資訊')
        evidence,next0,queue=reconstruct(s,past)
        todo=[q for q in queue if q['available']]
        claims=evidence.pop('memory')
        require(len({x['key'] for x in claims})==len(claims),'記憶鍵重覆')
        if next0:require(next0['key'] not in {h['plan']['key'] for h in past},'已做過相同研究')
        snapshot=dict(**evidence,counts=dict(Counter(z['status'] for z in claims)),total_designs=len(queue),
             eligible_designs=len(todo),shortlist=todo[:5],limit=rd.OPERATING['max_probes'],trading=False,
             gate='歷史開發研究，不具晉級權限')
        run.note(.78,'鎖定一個下一題，保留其餘設計和排序理由')
        (run.at/'proposals.json').write_text(protocol.encode(queue),encoding='utf8')
        (run.at/'claims.json').write_text(protocol.encode(claims),encoding='utf8')
        rows=[dict(項目=q['question'],優先次序=n+1,目的=rd.FAMILY[q['design']['family']]) for n,q in enumerate(todo[:5])]
        out=campaign.close(run,dict(campaign=c,iteration=i,origins=deps,history=past,memory=claims,next=next0,
             queue_hash=protocol.digest(queue),snapshot=snapshot,public_rows=rows,
             summary=next0['question'] if next0 else '本機研究額度已用完，停止。'),len(queue)+len(past)+1)
    final=validate(registry.read(out['id']),s,past)
    notebook.post_decision(final)
    return final
if __name__=='__main__':
    dg.offline()
    answer=advise()
    print(answer['campaign'],answer['summary'],answer['snapshot']['counts'])
