"""Choose a falsifiable follow-up from development evidence only. Orders and published validation are unavailable."""
from __future__ import annotations
from pathlib import Path
from collections import Counter
from ..alpha_lab import protocol
from ..strategy_rsi import methods
from . import mission,models,balanced
from .boundary import KEYS,EXPECTED,PLAN,latest,require,sha

# Frozen families. The selector chooses model, information, comparator, transformation and evaluation window.
QUESTIONS={
 'simplify':('價格與風險只用線性模型，能否減少完整模型的跨期反轉？','ridge',['risk'],'original','plain','X'),
 'quality':('減少特徵，只保留財務成長與流動性，能否勝過價格模型？','lightgbm',['financial','cost'],'cost','plain','price'),
 'cost':('把預計進出摩擦加入選股要求後，雙倍成本下是否仍有增益？','xgboost',['simple','cost'],'cost','hurdle','liquidity'),
 'sector':('把行業與市場 Beta 的共同分數扣除後，個股排序還有價值嗎？','ridge',['financial','risk'],'original','residual','financial'),
 'rate':('延遲發布的利率曲線在另一種模型下，是否仍改進選股？','ridge',['rates'],'original','plain','rates'),
 'reversal':('以價格和成交量反向訊號挑戰追價假設，能否改善逆風期？','elastic',['simple','cost'],'original','contrarian','ten'),
 'risk':('風險與成交成本共同決定訊號門檻，能否降低集中與回撤？','lightgbm',['cost','risk'],'cost','uncertainty','fee_target'),
 'factor':('用正則化的因子組取代提升樹，能否保持行業調整後的排序？','ridge',['factor'],'original','plain','factors'),
 'stability':('要求兩個獨立算法方向相符，能否減少不穩定交易？','lightgbm',['simple','financial'],'original','consensus','D'),
 'insider':('只加入按申報日可用的機構及內部人資料，能否跨期增加淨值？','ridge',['institutional'],'original','plain','institutional')}
ROUTES={'data_gap':['simplify','cost'],'no_prediction':['reversal','quality','sector'],
    'cost':['cost','risk'],'concentration':['sector','risk'],'conditional':['simplify','stability'],
    'fragile':['simplify','factor'],'insufficient':['quality','cost'],'credible_dev':['factor','risk'],
    'duplicate':['sector','insider'],'implementation':['simplify']}
GOALS={'利率':'rate','收益率':'rate','財報':'quality','基本面':'quality','機構':'insider','因子':'factor',
       '成本':'cost','換手':'cost','行業':'sector','反轉':'reversal','風險':'risk','簡單':'simplify','一致':'stability'}
WINDOW={'primary':'2022–25','daily':'2020–21','legacy':'2017–18'}
LIMITS=dict(min_pairs=20,min_controlled_dates=15,max_drawdown=.12,max_positive_share=.5,
    require_strict=True,stress='double and reduced liquidity',confidence='lower moving block bound above zero',
    no_trading=True,no_promotion=True,trial_count=1)
def version():
    root=Path(__file__).parent
    return protocol.digest(dict(fusion=EXPECTED,plan=PLAN,models=[models.verified(k)['signature'] for k in KEYS],
            matched=[balanced.verified(k)['signature'] for k in KEYS],intraday=latest('fusion_intraday','primary')['signature'],
            rules=QUESTIONS,limits=LIMITS,source=sha(Path(__file__))))
def initial():
    items={}
    for k in KEYS:
        ref=balanced.verified(k)
        doc=models.verified(k)
        require(ref['source_models']==doc['id'],'結果版本不同')
        items[k]=dict(model=doc['id'],balanced=ref['id'],days=ref['common'],
            metrics={j:dict(delta=v['average_delta'],lower=(v['interval'] or [None])[0],
                              concentration=v['largest_share'],fee=v['stress_delta'],
                              adjusted=doc['matched'].get(j,{}).get('neutral',{}).get('increment'))
                     for j,v in ref['pairs'].items()})
    m=latest('fusion_intraday','primary')
    unique=[r for r in m['studies'] if r['outcomes'] and r['trades_match'] and r['curve_match'] and r['behavior_match']]
    focus=['data_gap'] if any(v['outcomes']['unchanged']['missing'] for v in unique) else []
    if any(v['outcomes']['unchanged']['net']>0>=v['outcomes']['double']['net'] for v in unique):focus.append('cost')
    if min(items[k]['metrics']['X']['delta'] for k in KEYS)<0<max(items[k]['metrics']['X']['delta'] for k in KEYS):
        focus.insert(0,'conditional')
    return dict(windows=items,minute_study=m['id'],focus=focus,questions_hash=protocol.digest(QUESTIONS))
def needs():
    return [('settlement','Market Hub',0,'收購後實際可用或可賣日期、現金付款及零碎股收據。交易所上市日不足以解封。'),
            ('adjusted','Market Hub',0,'只查尚未核實的收市、復權與 WBA 權益。缺失不當作零。'),
            ('intraday','Strategy RSI',0,'核對持倉期間的缺分鐘及延遲成交，原開發報告保留。'),
            ('earnings','基本面研究',1,'保留原始分析師預期及首次發布版本；目前只能研究公布後反應。'),
            ('macro','Macro',1,'收集首次發布版本與時刻，封存修訂和報價中斷。'),
            ('coverage','市場資料',1,'補齊實際可用的期權、沽空時間序列及歷史行業覆蓋，沒有借券不做空。'),
            ('news','新聞研究',1,'需要可還原首次可見時間、證券關聯及歷史內容版本的新聞；不以當前摘要回填。')]
def decide(doc,history,source,*,memory=True,excluded=()):
    called={(a['branch'],a['window']) for a in history}|set(excluded)
    complete=[a for a in history if a['state']=='completed' and a.get('lesson')]
    rows=complete if memory else []
    last=rows[-1] if rows else {}
    code=last.get('lesson',{}).get('classification')
    cues=[code] if code else source['focus']
    preferred=methods.priority({'rules':ROUTES},cues)
    asked=[v for k,v in GOALS.items() if k in doc['goal']]
    tested=Counter(a['branch'] for a in rows)
    used=Counter(a['window'] for a in rows)
    dropped={name for name,count in tested.items() if count>=2 and
             all(t['lesson']['classification'] not in ('credible_dev','insufficient') for t in rows if t['branch']==name)}
    options=[]
    for name,choice in QUESTIONS.items():
        if name in dropped:continue
        question,impl,blocks,y,transform,basis=choice
        for key in KEYS:
            if (name,key) in called:continue
            core=source['windows'][key]
            if core['days']<LIMITS['min_pairs']:continue
            metric=core['metrics'][basis]
            # Goal, adverse evidence, transferable signal, breadth, and coverage, all on development only.
            score=10*int(name in asked)+8*int(name in preferred)+3*int(name not in tested)
            score+=min(3.,max(0.,1000.*abs(metric['delta'] or 0.)))-used[key]*1.75
            score+=min(2.,core['days']/42.)
            score+=int(name in ('quality','rate') and all(r['metrics'][basis if name=='rate' else 'financial']['delta']>0 for r in source['windows'].values()))*4
            if name==last.get('branch') and last.get('lesson',{}).get('classification')=='credible_dev':score+=7
            if name=='simplify' and 'conditional' in cues:score+=5
            if name=='rate':score-=1
            options.append((round(score,5),name,key,basis))
    if not options:return None
    score,name,key,basis=max(options)
    question,impl,blocks,y,transform,_=QUESTIONS[name]
    baseline=source['windows'][key]
    effect=baseline['metrics'][basis]['delta']*10000
    motive={'conditional':'舊分數在不同時段表現反轉','cost':'交易成本吃掉了部分優勢','data_gap':'有資料或交收缺失',
        'no_prediction':'缺少穩定預測力','concentration':'優勢集中','insufficient':'證據量不足','credible_dev':'需要換時段反證',
        'fragile':'剔除或重抽樣後證據不足','duplicate':'結果與舊方法相同','implementation':'上一項未完成'}.get(cues[0] if cues else '','檢驗方法是否可轉移')
    return dict(version=1,project=doc['id'],release=doc['release'],branch=name,window=key,
        parent=last.get('registered') or baseline['model'],question=WINDOW[key]+' · '+question,
        why=f'{motive}。對照 {basis} 在 {baseline["days"]} 期相對價格平均 {effect:+.2f} bp。此次只改已登記的模型及規則。',
        rating=score,alternatives=len(options),model=impl,blocks=blocks,label=y,transform=transform,
        reference=basis,baseline='price',cause=cues[0] if cues else 'none',memory=memory,
        sources=[baseline['model'],baseline['balanced'],source['minute_study']],limits=LIMITS,
        fail='同風險差異非正、嚴格交收不完整、成本壓力、剔除測試或不確定性未過即不放行。',
        exploratory=name=='rate',closed_branches=sorted(dropped))
def lesson(result):
    require(result.get('kind')=='fusion_followup' and result['research_only'] is True and
          not result['gate']['passed'] and not result['execution_authorized'] and not result['allow_witness'],'來源不可交給規劃器')
    v=result['outcome']
    # No ledger, title, free text, release keys, validation decision or witness statistics can enter the author.
    return dict(classification=v['classification'],actions=ROUTES.get(v['classification'],[]),
          parity=v['parity'],metric='development',counts=v['counts'],
          reliable=v['credible_development'],qualified=False,method=result['method'])
