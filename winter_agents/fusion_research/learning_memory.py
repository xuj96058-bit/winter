"""Claim-level research memory. Keep useful signal components even when funding or a test fails."""
from __future__ import annotations
from collections import Counter
import json,math,statistics
from ..alpha_lab import protocol,registry
from . import diagnostic as dg,execution_lab as ex,retest,boundary as b,method_trial as mt,campaign,wide_retest,crosswalk
from .boundary import require
MODULES=sorted(set(['learning_memory',*crosswalk.MODULES]))
SCOPE={'legacy':'2017–2018','daily':'2020–2021','primary':'2022–2025','wide':'537 個代碼','small':'154 個代碼'}
TRIGGER={'signal':'同樣股票及風險預算下，後續完整區間的相對優勢仍為正，並通過剔除檢查。',
 'model':'改動一個輸入或訓練目標，與未改動版本在相同日期配對。不可重跑同一分數當新證據。',
 'execution':'固定逐日分數，下一段同時改善費後現金、壓力情境及回撤。不得用已出現的最佳參數取代對照。',
 'identity':'先取得有時間戳、實際可交易日及權益交收憑據，再重建全段帳本。不得補零或選擇刪股。',
 'window':'有新的已授權非重疊期，或可檢驗的不同機制時再開。舊結果只供發現問題。',
 'method':'先登記同等決策次數及對照，在後續區段同時改善回報、回撤和壓力表現。',
 'liquidity':'原始及雙倍交易摩擦皆可核實，剔除單一最佳時點後仍有增益。',
 'support':'僅保留作研究對照。新資料或新機制須重新登記，不能繼承驗證資格。'}
MAPPING={'keep':'有條件支持','reject':'未獲支持','open':'尚待查證'}
def put(items,status,source,method,scope,component,observation,when,*,level='L1',details=None,extra=None):
    require(status in MAPPING and when in TRIGGER and level in ('L0','L1','L2','L3'),'記憶分類或權限有誤')
    record=dict(status=status,source=source['id'],proof=source['signature'],component=component,method=method,scope=scope,
         observation=observation,requirement=TRIGGER[when],trigger=when,tier=level,details=details or {},extra=extra or {},
         independent=False,eligible=False)
    record['key']=protocol.digest(record)
    items.append(record)
def delta(a,b):
    return a-b if a is not None and b is not None else None
def reads(ref,kind=None):
    doc=dg.verified(registry.read(ref['id']),kind)
    require(doc['signature']==ref['signature'] and doc['kind']==ref['kind'],'研究來源識別不符')
    return doc
def cite(doc):
    return {k:doc[k] for k in ('kind','id','signature','window')}
def sources():
    base=dg.verified(campaign.checked(dg.KIND))
    small={k:retest.checked(k) for k in dg.ORDER}
    wide=dg.verified(campaign.checked(wide_retest.KIND))
    cross=dg.verified(campaign.checked(crosswalk.KIND))
    require(all(x['source_diagnosis']==base['id'] for x in small.values())
        and cross['studies']=={k:r['id'] for k,r in small.items()} and cross['method_version']==wide['method_version']==protocol.digest(mt.SPEC)
        and cross['registration']['design']['method_check']==wide['signature'],'對照版本不一致')
    return dict(diagnosis=base,small=cross,wide=wide,**small)
def historical(items,source):
    for entry in source['reviews']:
        axis=entry['axis']
        q=entry['paired']
        name='原題 '+str(entry['ordinal'])
        method,scope=entry['method'],entry['window']
        origin=dict(ordinal=entry['ordinal'],run=entry['run'],legacy=entry['old'],flags=axis['flags'],original=entry['criteria'])
        if entry['false_legacy_rejection']:
            observation=f"{name} 的帳戶虧損，但選股多出 {dg.bp(q['average_delta'])} 基點。保留選股假設，撤回一概否定預測的推論。"
            status,trigger='keep','signal'
        elif not entry['cash']['net'] and axis['account']=='unknown':
            observation=name+' 的嚴格帳戶不完整，暫不評價盈利。'
            status,trigger='open','identity'
        elif axis['signal']=='nonpositive':
            observation=name+' 未見額外選股增益。即使整體盈利，也要單獨檢查共同市場因素。'
            status,trigger='reject','model'
        else:
            observation=name+' 的選股及費後回報同為正，仍須反證時點依賴。'
            status,trigger='keep','window'
        put(items,status,source,method,scope,'舊結論複核',observation,trigger,level=axis['tier'],extra=origin)
def inspect_candidate(items,source,method,scope,result,account,control,alt,*,label=None):
    q,link,axis=result['pairs'],result['link'],result['axes']
    grade=axis['tier']
    paired=q['average_delta']
    base=account['base']
    cost=account['double']
    low=account['thin']
    net=base['net']
    method_name=label or dg.NAMES.get(method,method)
    ctx=dict(hypothesis=method_name,training=result.get('score_hash'),flags=axis['flags'],criteria=result['criteria'],
             scenario='strict',valid_days=base['marked'],policy=base['rule'])
    def remember(category,part,sentence,trigger,**details):
        put(items,category,source,method,scope,part,sentence,trigger,level=grade,details=details,extra=ctx)
    ic=q['ic']['increment']
    predicted=q['ic']['model']
    remember('keep' if dg.plus(ic) and dg.plus(predicted) else 'reject' if ic is not None else 'open','預測排序',
       f"與事後收益的平均秩相關為 {number(predicted)}，相對價格模型改變 {number(ic)}。按 {q['ic']['days']} 個有值時點計算。",'model',ic=q['ic'],adjusted=q['neutral'])
    remember('keep' if dg.plus(paired) else 'reject' if paired is not None else 'open','相對選股',
       f"可比 {q['pairs']}/{q['calendar']} 期，每期相對價格 {dg.bp(paired)} 基點。刪去最佳一期餘下 {dg.bp(link.get('deleted_best'))} 基點。",'signal',
       average=paired,missing=q['calendar']-q['pairs'],interval=q['interval'],deleted=link.get('deleted_best'),single=q['min_deleted'])
    lift=result['ablation']['average_delta']
    remember('keep' if dg.plus(lift) else 'reject' if lift is not None else 'open','關鍵改動',
       f"相對單項對照 {dg.bp(lift)} 基點，帳戶差 {pp(delta(net,alt['base']['net']))}。",'model',
       interval=result['ablation']['interval'],extra=lift,control=alt['base']['net'])
    remember('open' if link.get('no_target') or link.get('missing_decisions') else 'keep','擇時',
       f"{link.get('targeted',0)} 個配對日有目標倉位，{link.get('no_target',0)} 個沒有，{link.get('missing_decisions',0)} 個無法核對。持倉目標與成交分開看。",'execution',link=link)
    if net is None:
        remember('open','資料及交收',f"帳戶未核實，首個缺口 {base['first_gap'] or '待查'}。禁止用截斷績效代替全段。",'identity',
                  gap=base['first_gap'],issues=base['issues'],unresolved=base['unresolved'])
    else:
        remember('keep' if net>0 else 'reject','現金及組合',
             f"費前 {dg.pct(base['gross'])}，費後 {dg.pct(net)}，同規則相對價格帳戶 {pp(delta(net,control['base']['net']))}。",'execution',
             net=net,exposure=base['exposure'],drawdown=base['drawdown'],control=control['base']['net'])
    stress=all(dg.plus(x) for x in (net,cost['net'],low['net']))
    remember('keep' if stress else 'open' if None in (net,cost['net'],low['net']) else 'reject','成本與流動性',
        f"費用佔本金 {dg.pct(base['fee'])}，雙倍成本 {dg.pct(cost['net'])}，低流動性 {dg.pct(low['net'])}。",'liquidity',
        fee=base['fee'],turnover=base['turnover'],double=cost['net'],thin=low['net'])
    stable=result['criteria']['cross_years'] and result['criteria']['confidence'] and result['criteria']['concentration']
    remember('keep' if stable else 'open','穩定性',f"正增益年份 {q['positive_years']}，移除一隻股票的最差差距 {dg.bp(q['min_deleted'])} 基點。",'window',
       interval=q['interval'],annual=q['annual'],regime=q['regime'],leaders=q.get('main_stock'))
    if 'stress_hold' in account:
        s=account['stress_hold']
        lift=delta(s['net'],net)
        remember('open' if lift is None else 'keep' if lift>0 and s['drawdown']<=base['drawdown'] else 'reject',
            '風險控制',f"下跌壓力期有限保留倉位，相對原版改變 {pp(lift)}，最大回撤改變 {pp(delta(s['drawdown'],base['drawdown']))}。",'execution',
            attribution=result.get('attribution',{}).get('exits'),strict_delta=lift,base_drawdown=base['drawdown'],test_drawdown=s['drawdown'])
def pp(x):
    return '待核實' if x is None else f'{100*x:+.2f} 個百分點'
def number(x):
    return '待核實' if x is None else f'{x:+.4f}'
def isolate(blocks,trials):
    """Exact 2x2 comparison with signal, rule and their interaction isolated, no reuse of a future result."""
    byday={r['begin']:r for r in blocks}
    out=[]
    for row in trials:
        model,policy=row['actions']['C']['pair'].split('/')
        cash=byday[row['begin']]['cash']
        k0,a,b0,both=[cash[q]['net'] for q in ['price/base',model+'/base','price/'+policy,model+'/'+policy]]
        require(row['actions']['C']['net']==both and row['actions']['fixed']['net']==k0,'決策無法對照')
        common=None not in (k0,a,b0,both)
        interaction=both-a-b0+k0 if common else None
        x=a-k0+.5*interaction if common else None
        y=b0-k0+.5*interaction if common else None
        if common:require(abs(x+y-(both-k0))<1e-10,'因素無法還原選擇差')
        out.append(dict(day=row['begin'],method=model,rule=policy,model_only=delta(a,k0),policy_only=delta(b0,k0),
                     observed=delta(both,k0),interaction=interaction,model=x,policy=y,common=common,
                     to_same_model=delta(both,a),to_same_policy=delta(both,b0)))
    comparable=[x for x in out if x['common']]
    return dict(rows=out,matched=len(comparable),total=len(out),rules=dict(Counter(z['rule'] for z in out)),
        means={k:dg.mean(x[k] for x in comparable) for k in ('model_only','policy_only','observed','interaction','model','policy','to_same_model','to_same_policy')})
def evaluate_method(items,r,key):
    blocks=json.loads(b.artifact(r,'blocks.json').read_bytes())
    # Serialized mappings are sorted. Command order is fixed by the protocol, not by dictionary order on disk.
    menu=crosswalk.GROUP if key=='small' else wide_retest.METHODS
    for block in blocks:
        require(set(block['cash'])==set(mt.menu(menu)),'交易規則或決定次序缺失')
        block['cash']={k:block['cash'][k] for k in mt.menu(menu)}
        block['signals']={k:block['signals'][k] for k in menu}
    for i,row in enumerate(r['trials'],1):
        plan=mt.choose(blocks[:i],menu,blocks[i]['begin'])
        receipt=dict(plan=plan,signature=protocol.digest(plan))
        require(mt.observe(receipt,blocks[i],blocks[:i])==row and
             receipt==json.loads(b.artifact(r,'before-'+row['begin']+'.json').read_bytes()),'事前判斷未能離線重現')
    perf=mt.contrasts(r['trials'])
    require(perf==r['method_score'],'自評記錄有差異')
    shift=isolate(blocks,r['trials'])
    for k,d in perf['contrasts'].items():
        put(items,'keep' if d['support'] else 'open',r,'C',key,'研究方法對照',
            f"對照「{mt.TITLE[k]}」有 {d['common']}/{d['scheduled']} 段可比，C 勝 {d['wins']} 段，平均差 {pp(d['net'])}，雙倍成本差 {pp(d['double'])}。",
            'method',details=dict(control=k,**d))
    put(items,'open',r,'C',key,'選擇歸因',
        f"完整四組比較 {shift['matched']}/{shift['total']} 段。交互作用各分一半時，模型貢獻 {pp(shift['means']['model'])}，交易規則貢獻 {pp(shift['means']['policy'])}。",
        'method',details=shift['means'])
    return dict(effect=shift,comparison=perf)
def diagnosis(s):
    items=[]
    historical(items,s['diagnosis'])
    core={}
    for k in dg.ORDER:
        r=s[k]
        core[k]={}
        for name,u in r['results'].items():
            books=r['books']
            inspect_candidate(items,r,name,k,u,books[name],books['price'],books[retest.ALT[name]])
            core[k][name]=dict(tier=u['axes']['tier'],flags=u['axes']['flags'],score=u['pairs']['average_delta'],
                alternative=u['ablation']['average_delta'],minus=u['link']['deleted_best'],lower=u['pairs']['interval'][0] if u['pairs']['interval'] else None,
                net=books[name]['base']['net'],double=books[name]['double']['net'],legacy_pass=sum(u['criteria'].values()))
        x=s['small']['tests'][k]
        original=x['original']
        null=x['permuted']
        put(items,'open',s['small'],'market',k,'共同市場條件',
          f"原市況帳戶正數 {original['positive']}/{original['complete']}，每日打亂分數後正數 {null['positive']}/{null['usable']}。盲排只能檢查共同條件，不確定因果。",'execution',
          details=dict(null=null,original={n:z for n,z in original.items() if n!='entries'}))
    broad=s['wide']
    stat=broad['screened']
    book=broad['span']['combined']['relative']
    price=broad['span']['combined']['price']
    put(items,'keep' if dg.plus(stat['mean']) else 'reject',broad,'relative','wide','大股票池排名',
        f"申報及波動率篩選後，有 {stat['mature']}/{stat['anchors']} 個起點可比，平均 {dg.bp(stat['mean'])} 基點，跨 {stat['positive_years']} 個正增益年份。起點彼此重疊。",'signal',level='L2',details=stat)
    put(items,'open',broad,'relative','wide','大股票池連續帳戶',
        f"嚴格帳戶 {dg.pct(book['base']['net'])}，雙倍成本 {dg.pct(book['double']['net'])}。同規則價格帳戶 {dg.pct(price['base']['net'])}。另驗調倉起點。",'execution',
        level='L2',details=dict(main=book['base'],alternative=price['base']))
    methods={k:evaluate_method(items,s[k],k) for k in ('small','wide')}
    require(len({m['key'] for m in items})==len(items),'重複研究記憶')
    return dict(memory=items,periods=core,methods=methods)
