"""Bridge for future, separately authorized continuous questions. Keep the original gate unchanged."""
from __future__ import annotations
from . import boundary as b,diagnostic as dg,agenda
from ..alpha_lab import protocol
from .boundary import require

def project_lesson(old,axis):
    # Keep the original class and signed pass/fail. Only planning receives a cue.
    cue=old['classification']
    flags=axis['flags']
    if 'settlement' in flags:cue='data_gap'
    elif old['classification']=='no_prediction' and 'gain' in flags:
        cue='insufficient'
    elif 'fee_flip' in flags:cue='cost'
    elif 'inferior' in flags and 'positive' in flags:cue='no_prediction'
    return dict(old,planning_cue=cue,axes={k:axis[k] for k in ('tier','flags','kept','failed','unresolved','signal','account')})
def annotate(t,result,old,note):
    if not result.get('registration') or not result.get('pairs'):return old,note
    dg.verified(result,'fusion_followup')
    if result['pairs']['pairs']>0:
        detail=dg.assess(t,result)
        axis=detail['axis']
    else:
        axis=dg.axes(result['pairs'],result['cash']['strict'],{}, {},result['outcome']['criteria'])
    outcome=project_lesson(old,axis)
    q=result['pairs']['average_delta']
    net=result['cash']['strict']['net']
    text=f"{axis['tier']} · 配對選股 {dg.bp(q)} 基點，嚴格帳戶 {dg.pct(net)}。"
    if 'settlement' in axis['flags']:text+='先查交易及權益交收。'
    elif 'rank_to_cash' in axis['unresolved']:text+='保留相對選股假說，另查持倉和退出。'
    elif 'market_vs_selection' in axis['unresolved']:text+='帳戶盈利需要與同期市場及原價格對照分開檢查。'
    else:text+=note
    return outcome,text
def contextualize(history,confirmed):
    projected=[]
    for record in history:
        tag=record.get('lesson')
        if not tag:
            projected.append(record)
            continue
        cue=tag.get('planning_cue')
        if not cue and record.get('registered') in confirmed:
            reply=confirmed[record['registered']]
            if tag['classification']=='no_prediction' and 'gain' in reply:cue='insufficient'
        if cue:
            require(cue in agenda.ROUTES,'未識別的研究診斷')
            record=dict(record,lesson=dict(tag,classification=cue,actions=list(agenda.ROUTES[cue])))
        projected.append(record)
    return projected
def propose(planner,p,history,source,excluded):
    from . import laboratory
    journal=laboratory.available()
    if not journal:
        return planner.fusion_proposal(p,contextualize(history,{}),source,excluded=excluded)
    original=journal['decisions'][0]
    base=dg.verified(b.registry.read(original['proof']),'fusion_choice')
    prior=journal['decisions'][-1]
    done=set(excluded)
    confirmed={r['extra']['run']:r['extra']['flags'] for r in journal['claims'] if r['component']=='舊結論複核'}
    for key in dg.ORDER:
        ref=base['origins'][key]
        test=dg.verified(b.registry.read(ref['id']),'fusion_retest')
        require(ref['signature']==test['signature'],'覆核來源已變')
        if test['dataset']==source['windows'][key]['model']:
            for name in ('quality','cost'):
                if name in test['results']:done.add((name,key))
    view=contextualize(history,confirmed)
    candidate=planner.fusion_proposal(p,view,source,excluded=sorted(done))
    if not candidate:return None
    require((candidate['branch'],candidate['window']) not in done,'已完成同一研究')
    evidence=dict(choice=prior['proof'],signature=prior['signature'],changed=sum(
        x.get('lesson',{}).get('classification')!=y.get('lesson',{}).get('classification')
        for x,y in zip(history,view) if x.get('lesson')),known=sorted(done),release=b.fingerprint(['station','standing','diagnostic']))
    return dict(candidate,review_context=evidence,why=candidate['why']+' 已核對先前的研究記憶，略過相同模型及窗口的重複擬合。')
