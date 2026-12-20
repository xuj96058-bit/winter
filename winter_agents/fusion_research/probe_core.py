"""One paid-free research question. Check the upstream design twice, before and after registration."""
from __future__ import annotations
import time,shutil
import runtime
from ..alpha_lab import registry,protocol
from . import (boundary as b,diagnostic as dg,notebook,choice_engine as engine,inquiry,research_design as rd,
               learning_memory as lm,campaign)
from .boundary import require
MODULES=sorted(set(['probe_core',*engine.MODULES]))
LIMITS=dict(usd=0,network=False,order=False,independent=False,seconds=720,minimum_free_gb=5,
     max_per_design=2,per_batch=rd.OPERATING['max_probes'],long_authorization=False)
def guard(job):
    before=job.tick
    start=time.monotonic()
    def tick():
        if time.monotonic()-start>LIMITS['seconds']:raise registry.Stopped()
        if time.monotonic()-job.last>2.:
            require(shutil.disk_usage(runtime.storage_root()).free>LIMITS['minimum_free_gb']*1024**3,'可用空間不足，停止本機研究')
        before()
    job.tick=tick
def attempts(c,key):
    with registry.db() as db:
        n=db.execute("""SELECT count(*) FROM jobs WHERE json_extract(seal,'$.kind')=?
            AND json_extract(seal,'$.design.campaign')=? AND json_extract(seal,'$.design.design_key')=?""",
            (inquiry.PROBE,c,key)).fetchone()[0]
    return n
def seal(choice,expected):
    c=choice['campaign']
    state=notebook.inspect(c)
    require(state and state['pending'] and state['pending']['proof']==expected==choice['id'] and
        state['pending']['signature']==choice['signature'] and len(state['completed'])==choice['iteration']<LIMITS['per_batch'],'題目或預算已有變化')
    prior=inquiry.prior(c,state)
    s=lm.sources()
    engine.validate(choice,s,prior)
    require(choice['next'] and choice['next']['key']==state['pending']['design_key'] and
         choice['next']['available'] and not choice['next']['permitted'],'未獲已登記的下一題')
    return s
def perform(expected,allowed,modules,spec,work,cap):
    choice=dg.verified(registry.read(expected),inquiry.KIND)
    s=seal(choice,expected)
    plan=choice['next']
    require(plan['design']['family'] in allowed,'研究實作與課題不符')
    c=choice['campaign']
    n=choice['iteration']
    require(attempts(c,plan['key'])<LIMITS['max_per_design'] and not inquiry.registered(inquiry.PROBE,c,n),'已完成或超出同一題重試上限')
    design=dict(campaign=c,iteration=n,design_key=plan['key'],choice=expected,choice_signature=choice['signature'],proposal=plan,
            limits=LIMITS,spec=spec,origins=choice['origins'],promotion=False,net_access=False)
    with campaign.registered(inquiry.PROBE,'自主反證 '+str(n+1)+' · '+rd.FAMILY[plan['design']['family']],
        s['wide']['config'],expected,design,modules,cap) as run:
        guard(run)
        require(0<attempts(c,plan['key'])<=LIMITS['max_per_design'] and
             not inquiry.registered(inquiry.PROBE,c,n),'本題已由其他程序完成')
        run.note(.045,'核對選題、版本和零外部費用上限')
        seal(choice,expected)
        proof=dict(id=run.rid,signature=run.protocol_hash)
        payload,lesson,claims,tables,used=work(run,plan,s,proof,choice)
        require(lesson['state'] in ('keep','pause','blocked','open') and set(lesson['prioritize'])<=set(rd.FAMILY)
            and claims and all(x['source']==run.rid and x['proof']==run.protocol_hash and not x['eligible'] for x in claims),
            '研究結論未能記錄或越權')
        run.note(.99,'保存可保留的部分及反例，無晉級或交易授權')
        out=campaign.close(run,dict(campaign=c,iteration=n,decision=expected,decision_signature=choice['signature'],
            plan=plan,lesson=lesson,findings=claims,details=payload,summary=lesson['short'],public_rows=tables,
            claim_proof='protocol_hash',feedback_only=True),int(used))
    doc=dg.verified(registry.read(out['id']),inquiry.PROBE)
    notebook.post_outcome(doc)
    print(lesson['state'],lesson['short'],flush=True)
    return doc
