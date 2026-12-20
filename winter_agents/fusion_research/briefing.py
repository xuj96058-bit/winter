"""Read-only synthesis shared by the research desktop and portable reports."""
from collections import Counter
from datetime import datetime
from . import boundary as b, console, mission
from ..continuous import store

PERIODS={'legacy':'2017–18','daily':'2020–21','primary':'2022–25'}
TITLE={'risk':'風險','cost':'成本','rate':'利率','reversal':'反轉','simplify':'簡化','quality':'品質',
       'sector':'行業','trend':'趨勢','slow':'低換手','growth':'成長'}
def verified(doc):
    b.require(doc.get('research_only') is True and doc.get('execution_authorized') is False
        and doc.get('gate',{}).get('passed') is False and doc.get('gate',{}).get('selection_permitted') is False
        and doc.get('fusion')==b.EXPECTED and doc['boundary'].get('witness_quotes')==0
        and doc['boundary'].get('independent_quotes',0)==0 and doc.get('independent_test') is False,
        '研究證據的權限或來源不符')
    return doc

def detail(d):
    k=d['kind']
    if k=='fusion_dependence':
        return [{'調倉日數':s['cycle'],'情境':s['condition'],'相同起點':s['scheduled'],'完整配對':s['matched'],
           '平均相關性':round(s['avg_correlation'],4) if s['avg_correlation'] is not None else None,
           '起初各半累計':console.pct(s['initial_half']),'平均最大回撤':console.pct(s['mean_drawdown']),
           '排名策略平均倉位':console.pct(s['relative_exposure']),'價格策略平均倉位':console.pct(s['price_exposure'])}
           for s in d['scenarios']]
    if k=='fusion_forensic':
        return [{'原引擎':s['engine'],'回合':s['round'],'方法':name,'數字吻合':r['numerical'],
            '交易與曲線指紋吻合':r['byte_identical'],'現行規則帳目完整':r['ledger_complete'],
            '現行規則有效累計':console.pct(r['current_net'])}
            for s in d['records'] for name,r in s['reconciliation'].items()]
    if k=='fusion_heritage':
        return [{'舊作業':s['original'][-8:],'回合':s['round'],'核對組數':len(s['checks']),
                 '現行帳目無變動':sum(bool(z['unchanged_cash']) for z in s['checks'].values())} for s in d['studies']]
    if k=='fusion_archive7':
        return [{'版本':i,'方法':s['title'],'原程式已重現':s['exact'],
                 '原淨回報':console.pct(s['variants']['unchanged']['net']),
                 '雙倍成本':console.pct(s['variants']['double']['net'])} for i,s in enumerate(d['studies'],1)]
    if k=='fusion_challenge':
        return [{'對照':x,'有結果':s['mature'],'未能配對':s['unknown'],'相對差額 bp':console.bp(s['mean']),
                 '正差年份':s['positive_years'],'正差起點':s['positive_offsets']} for x,s in d['isolated'].items()]
    if k=='fusion_breadth':
        return [{'組別':x,'九組共同樣本':s['valid'],'相對價格 bp':console.bp(s['increment']),
                '雙倍摩擦 bp':console.bp(s['double_delta']),'原生配對期數':s['pair_n']} for x,s in d['results']['comparisons'].items()]
    if k=='fusion_issuer':
        return [{'篩選':x,'週期與成本':case,'方法':arm,'完整':s['complete'],'合計':s['accounts'],
                 '完整帳戶均值':console.pct(s['mean_verified']),'配對數':s['paired'],
                 '完整配對差異':console.pct(s['complete_pair_delta'])}
                 for x,v in d['results'].items() for case,aa in v['accounts'].items() for arm,s in aa.items()]
    if k=='fusion_reconciliation':
        return [{'規則':x,'情境':s,'可核對日':r['valid_days'],'首個缺口':r['first_gap'] or '—',
                '空倉轉持股':r['returned_to_hold'],'下一日買入':r['next_day_filled']} for s,u in d['daily'].items() for x,r in u.items()]
    return d.get('public_rows') or []

def status(d):
    m=console.statistics(d)
    reports=[]
    for t in d['topics']:
        if t['state']!='completed':continue
        v=verified(b.registry.read(t['registered']))
        b.require(v['signature']==t['development']['signed'] and v['commit']==t['signature']
                  and v['project']==d['project']['id'] and v['topic']==t['id'],'研究與登記不一致')
        reports.append(dict(index=t['ordinal'],question=t['question'], seconds=t['elapsed'],run=t['registered'],
           branch=TITLE.get(t['branch'],t['branch']),outcome=console.CATEGORY.get(t['lesson']['classification'],'未核對'),
           delta=t['development']['delta'],strict=t['development']['strict_net'],stress=t['development']['double_net'],
           action=t['note'],reason=t['plan']['why']))
    return dict(stats=m,checks=d['checks'],stale=d['stale'],status=console.state(d),topics=reports,
                goal=d['project']['goal'],interventions=d['project']['operator_count'],budget=d['usage'])

def snapshot():
    from .. import macro_coverage
    d=mission.status()
    out=status(d) if d else {}
    def take(k,key='primary'):
        return verified(b.latest('fusion_'+k,key))
    periods=[]
    for k in PERIODS:
        rep, rec, forensic=take('replay',k),take('reconciliation',k),take('forensic',k)
        b.require(rec['replay']==rep['id'],'策略與歸因版本不一致')
        rows=[a for s in forensic['records'] for a in s['reconciliation'].values()]
        g=rec['daily']['strict']['D']
        periods.append(dict(label=PERIODS[k],history=rep['history'],n=rep['prior_verified'],
            raw=rep['books']['strict/X/regime/A']['net'],fixed=rep['books']['strict/X/regime/D']['net'],
            conditional=rep['books']['conditional/X/regime/D']['net'],double=rep['books']['double/X/regime/D']['net'],
            gap=g['first_gap'],verified=g['valid_days'],reopened=g['eligible_decisions'],
            books=forensic['methods'],numerical=forensic['numerical'],exact=forensic['exact'],rejected=forensic['rejected'],
            changed=sum(abs(z['current_value_difference'] or 0)>1e-8 for z in rows),
            unverified_changes=sum(abs(z['current_value_difference'] or 0)>1e-8 and not z['ledger_complete'] for z in rows)))
    flat=rep['attribution']['prior_flat_by_previous_decision']
    reasons={'unknown_market':'市況資料不足','between_anchors':'等候下一調倉日','down_stress':'下跌壓力',
             'no_positive_signal':'沒有正訊號','initial_cash':'期初現金','end_liquidation':'期末清倉'}
    learning=take('learning')['result']
    intraday=take('intraday')
    phase7=take('archive7')
    broad=take('breadth','campaign')
    q=take('challenge','campaign')
    issuer=take('issuer','campaign')
    c=issuer['results']['combined']['accounts']
    out.update(periods=periods,flat={reasons.get(k,k):v for k,v in sorted(flat.items(),key=lambda i:-i[1])},
          asof=datetime.now(store.HK).isoformat(timespec='seconds'),fusion=b.EXPECTED,
          learning=learning,phase7=detail(phase7),intraday=intraday['history'],
          trade_match=sum(z.get('trades_match') is True and z.get('curve_match') is True for z in intraday['studies']),
          beta=rep['history'],conditional=rec['daily']['conditional']['D'],strict=rec['daily']['strict']['D'],
          symbols=broad['inputs']['symbols'],members=broad['inputs']['memberships'],fits=broad['n_fits'],
          rel=broad['results']['comparisons']['relative'],anchors=broad['results']['anchors'],
          matched=q['isolated']['price'],issuer={s:arms['relative'] for s,arms in c.items()},
          raw_complete=sum(z['relative']['complete'] for z in q['accounts'].values()),
          filings=issuer['source_coverage']['matches'],macro=macro_coverage.audit(),model_table=detail(broad))
    from . import gates
    out['verification']=gates.dashboard(d) if d else {}
    out['risk']=detail(take('dependence','campaign'))
    return out
