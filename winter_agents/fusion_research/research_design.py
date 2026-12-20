"""Build a typed, finite experiment from diagnosed information gaps. Never execute generated Python."""
from __future__ import annotations
from itertools import combinations
import math
from ..alpha_lab import protocol
from . import diagnostic as dg,method_trial as mt,execution_lab as ex,retest,learning_memory as lm
from .boundary import require
FAMILY={'schedule':'大股票池的交易起點與摩擦','target':'更換訓練問題','blend':'訊號互補','learner':'更換估計方法','review':'修正選題方法'}
MODELS=('ridge','elastic','lightgbm','xgboost')
GOAL={'net':'扣成本後收益','rank':'截面相對排名','probability':'扣成本後盈利機率','downside':'下行損失','risk_adjusted':'波動調整淨收益','hold':'繼續持有價值'}
BASE={'cost':('xgboost',('simple','cost'),'net','hurdle'),'quality':('lightgbm',('financial','cost'),'net','plain'),
      'relative':('xgboost',(),'rank','plain')}
OPERATING=dict(max_probes=6,first_batch=4,per_run=1,usd=0,cloud=False,independent=False,trading=False,
     intervals=[1,5,10,20,60],variants=FAMILY,learners=MODELS,targets=GOAL,model_change='one axis per probe',
     scope='registered US development observations only; 154 names for predictions and 537 for liquidity/scheduling',
     claim='hypothesis generation with a fixed interpretable priority, not a probabilistic forecast of profit',
     avoid='repeat of a question, incomplete-account credits and promotion from an exploratory result are disallowed',
     gate='same comparison available in all segments, positive net & stress opportunity on all, passes original diagnostics and the parent ablation. Extra historical conditions never waive the original gate.',
     next='one untested proposal only. Reassess after seeing all outcomes. Pause superseded recipes unless independent new design data or payoff arrives.',
     annual_offsets='all ten starting offsets, three costs, original and challenger decisions. Incomplete pairs counted separately.',
     sectors='historically known financial features only; no new network or real orders')
def add(out,family,design,priority,question,reasons,decision,expected):
    spec=dict(family=family,**design)
    out.append(dict(key=protocol.digest(spec),design=spec,priority=round(float(priority),6),question=question,
           reasons=reasons,measures=decision,forecast=expected,domain='537' if family=='schedule' else '154',permitted=False))
def stats(s,name):
    data=[s[k]['results'][name] for k in dg.ORDER]
    cash=[s[k]['books'][name]['base'] for k in dg.ORDER]
    positive=sum(dg.plus(r['pairs']['average_delta']) for r in data)
    stable=sum(dg.plus(r['link']['deleted_best']) for r in data)
    idiosyncratic=sum(dg.plus(r['ablation']['average_delta']) for r in data)
    divergence=sum(dg.plus(r['pairs']['average_delta'])!=dg.plus(a['net']) for r,a in zip(data,cash) if a['complete'])
    reliable=sum(r['criteria']['confidence'] for r in data)
    ic=sum(dg.plus(r['pairs']['ic']['increment']) for r in data)
    flags=[f for r in data for f in r['axes']['flags']]
    gaps=sum(not a['complete'] for a in cash)
    return dict(direction=positive,stable=stable,alternative=idiosyncratic,opposite=divergence,
        confidence=reliable,ic=ic,errors=flags,missing=gaps,importance=positive+stable+idiosyncratic+divergence+reliable+ic-gaps)
def stock_candidates(s,signal,effects,out):
    for name,z in signal.items():
        learner,blocks,goal,transform=BASE[name]
        details=[f"三段中有 {z['direction']} 段選股增益為正，{z['alternative']} 段勝過移除單項的對照。",
            f"相對秩相關在 {z['ic']} 段增加，{z['opposite']} 段的選股和完整帳戶方向不同。"]
        model=dg.NAMES[name]
        risk=sum(f in ('underwater','risk','missed_peak') for f in z['errors'])
        loss=z['errors'].count('losing')
        for method in MODELS:
            if learner==method:continue
            d=dict(parent=name,learner=method,blocks=list(blocks),target=goal,horizon=10,transform=transform,rule='base')
            evidence=(3-z['confidence'])+z['errors'].count('single_stock')
            simple=int(method in ('ridge','elastic'))
            priority=4+z['importance']+evidence+simple*(1+int('unstable' in z['errors']))+int(method=='ridge')*.25
            add(out,'learner',d,priority,f"保留{model}的輸入與目標，改用 {method} 能否減少時期依賴？",
               details+[f"僅 {z['confidence']} 段的原選股區間下限高於零。"],'比較原方法和替換模型在共同日期的預測、剔除、嚴格及壓力帳。','新估計應在下一段改善原模型，而非只改變單一最佳期。')
        candidates=[(goal,h) for h in OPERATING['intervals'] if h!=10]
        if name!='cost':candidates.extend((label,10) for label in GOAL if label!=goal)
        for target,horizon in candidates:
            d=dict(parent=name,learner=learner,blocks=list(blocks),target=target,horizon=horizon,
                      transform=transform,rule='base')
            if horizon!=10:
                related='age'+str(horizon)
                contrasts=[s[k]['books'][name].get(related,{}).get('change',{}).get('net') for k in dg.ORDER]
                count=sum(dg.plus(v) for v in contrasts)
                relevance=1+count*1.5+int(horizon in (5,20))+z['opposite']
                why=f"相同持倉期限上限曾在 {count} 段提高期末淨值。只改預測期限，成交規則保持不變。" if horizon in (5,20) else '保留原交易規則，先判斷短期或長期標籤是否可學。'
            else:
                relevance={'downside':risk*.55+loss,'risk_adjusted':risk*.5+loss,'rank':z['direction']+z['ic'],
                    'hold':z['opposite']+2,'probability':z['opposite']+z['errors'].count('statistical'),'net':z['opposite']+1}[target]
                why=f"有 {loss} 段完整帳戶虧損。測試能否把選股變成較合適的買入或保留順序。"
            priority=7+z['importance']+relevance+int((effects['model'] or 0)<0)
            add(out,'target',d,priority,f"把{model}的訓練目標改為 {horizon} 日{GOAL[target]}，能否改善原模型的實際配置？",
                details+[why],'訓練樣本按到期日剔除。保持共同十日選股及原交易帳作外部比較，另測目標本身的樣本外秩相關。',
                '新的預測目標應勝過同輸入原目標，且不以放寬風險限制換取改善。')
    for a,b in combinations(dg.METHODS,2):
        left,right=signal[a],signal[b]
        offsets=disagreement=0
        for k in dg.ORDER:
            aa=s[k]['results'][a]
            bb=s[k]['results'][b]
            offsets+=int(dg.plus(aa['pairs']['average_delta'])!=dg.plus(bb['pairs']['average_delta']))
            disagreement+=int(aa['link'].get('best_date')!=bb['link'].get('best_date'))
        priority=6+(left['importance']+right['importance'])/2+offsets+disagreement+int((effects['model'] or 0)<0)
        add(out,'blend',dict(parent=a,second=b,weights=[.5,.5],target='mean_rank',horizon=10,rule='base'),priority,
              f"{dg.NAMES[a]}和{dg.NAMES[b]}逐日等權合併排名，能否超過各自單用？",
              [f"有 {offsets} 段相對增益一正一負，{disagreement} 段的最佳配對日期不同。",'不同的最佳日期只提出互補假說，另以兩個單模型分別反證。'],
              '共同候選、相同權重與倉位規則，逐一移除兩個分量，另核對排名相關及費後現金。',
              '每段要同時勝過兩個單模型，否則不增加組合複雜度。')
def broad_candidates(s,effect,out):
    evidence=s['wide']
    rank=evidence['span']['combined']['relative']
    base=rank['base']
    annual=effect['rows']
    screen=evidence['screened']
    if not dg.plus(screen['mean']):return
    for rule in mt.POLICIES:
        if rule=='base':continue
        challenger=rank[rule]
        if not (challenger['complete'] and base['complete']):continue
        change=challenger['change']
        weak=sum(row['rule']==rule and row['to_same_model'] is not None and row['to_same_model']<0 for row in annual)
        priority=10+screen['positive_years']+3*int(dg.plus(change['net']))+2*int(change['fee']<0)+int(change['drawdown']<=0)-weak
        priority+=min(2.,max(-2.,100*change['net']))
        add(out,'schedule',dict(parent='relative',rule=rule,universe='combined',offsets=list(range(10)),horizon=10),priority,
           f"擴展排名固定後，「{ex.RULES[rule]}」能否在不同調倉起點及雙倍成本下保持改善？",
           [f"大股票池的篩選後配對平均 {dg.bp(screen['mean'])} 基點，{screen['positive_years']} 年為正。",
            f"第一個起點的八年帳戶相差 {lm.pp(change['net'])}，費用相差 {lm.pp(change['fee'])}。原有起點已見，必須另查其餘起點。",
            f"逐年回播在 {weak} 次採用這項規則後落後相同模型。"],
            '固定同一預測，十個開端均重建完整現金帳、雙倍成本和低流動性。價格及原排名雙重對照。起點彼此重疊。',
            '平均完整配對差及雙倍成本差都為正，改善多於半數，回撤不惡化，所有交收須可核實。')
def research_choice(evidence,history,out):
    methods=evidence['methods']
    weak=[]
    for key,z in methods.items():
        f=z['comparison']['contrasts']['fixed']
        if not f['support']:weak.append(f"{lm.SCOPE[key]} 有 {f['common']} 段可比，C 相對固定組合 {lm.pp(f['net'])}。")
    if not weak:return
    diagnosis=[z['effect']['means'] for z in methods.values()]
    weaker=min(('model','policy'),key=lambda k:dg.mean(x[k] for x in diagnosis) or 0.)
    add(out,'review',dict(parent='C',rule='paired_guard',weak_axis=weaker,history='all_prior_closed',
                 holdout='none',anchor='prior_controls',proof='precommitted shared menu'),14+2*len(weak)+min(len(history),3)*1.5,
         '保留有支持的部件，改動交易規則或模型前要求配對反證，能否減少選錯方向？',
         weak+['優先檢查'+('模型' if weaker=='model' else '交易規則')+'的選擇，逐期與第一次的 C 作同預算對照。'],
         '先凍結新方法。使用不同區段長度及起點，再設相同條件的舊 C、A、B、價格、追高和盲選。',
         '只有後段的淨回報、回撤和成本韌性都有支持才考慮升級。新的切段沿用開發資料。')
def proposals(s,evidence,history):
    signal={m:stats(s,m) for m in dg.METHODS}
    seen={r['plan']['key'] for r in history}
    attempts={r['plan']['design']['family'] for r in history}
    results=[]
    effects=evidence['methods']
    stock_candidates(s,signal,effects['small']['effect']['means'],results)
    broad_candidates(s,effects['wide']['effect'],results)
    research_choice(evidence,history,results)
    unique={}
    for idea in results:
        group=idea['design']['family']
        require(idea['key'] not in unique,'研究設計重複')
        unique[idea['key']]=idea
        penalty=12*int(group in attempts)
        adjustment=0
        reasons=[]
        for past in history:
            feedback=past['lesson']
            if group in feedback['prioritize']:
                adjustment+=2
                reasons.append('新證據 '+feedback['short'])
            if idea['design']['parent']==past['plan']['design']['parent'] and feedback['state']=='pause':
                penalty+=2
        if group=='review' and len(history)<2:penalty+=4
        idea['priority']=round(idea['priority']+adjustment-penalty,6)
        idea['reasons']+=reasons
        idea['available']=idea['key'] not in seen and not any(
            q['lesson']['state']=='blocked' and q['plan']['design']==idea['design'] for q in history)
    return sorted(unique.values(),key=lambda x:(not x['available'],-x['priority'],x['key']))
def choose(s,evidence,history):
    queue=proposals(s,evidence,history)
    candidate=next((x for x in queue if x['available']),None)
    if not candidate or len(history)>=OPERATING['max_probes']:return None,queue
    return candidate,queue
