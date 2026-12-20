"""Read only sealed paired paths. No simulated fills, weights search, repair, or holdout access."""
from __future__ import annotations
import gzip,json,math,statistics as st
from datetime import date
if __name__=="__main__":
    import runtime
    runtime.configure()
from . import campaign
from .boundary import artifact,require

KIND='fusion_dependence'
DESIGN=dict(parent='fusion_issuer',screen='combined',anchors=[10,11],legs=['relative','price'],
     costs=['base','double','thin'],weight=.5,rebalance=False,denominator='all scheduled offsets',
     admission=False,complete_dates_only=True,feedback_to_selector=False,capital='two equal separate wallets',
     purpose='descriptive concentration and dependence only; not a new strategy')

def returns(series,capital):
    require(type(capital) in (int,float) and math.isfinite(capital) and capital>0,'初值無效')
    prev,day,ret=capital,'',[]
    for row in series:
        t,r,nav,gross,number=row
        require(t>day and date.fromisoformat(t).isoformat()==t and 0<=gross<=1.00000001 and 0<=number<=10
          and all(type(v) in (int,float) and math.isfinite(v) for v in [r,nav,gross,number])
          and nav>0 and abs(nav/prev-1-r)<1e-9,'日期、風險或淨值不符')
        ret.append(r)
        prev=nav
        day=t
    return ret
def drawdown(nav):
    peak=1.
    worst=0.
    for v in nav:
        peak=max(peak,v)
        worst=max(worst,1-v/peak)
    return worst
def paired(x,y,expected):
    require(x['method']=='relative' and y['method']=='price' and
            all(x[f]==y[f] for f in ('policy','case','cycle','offset')),'配對條件不同')
    if any(not a['book']['matched'] or not a['book']['valid'] or a['book']['net'] is None or a.get('issue')
           or a['book']['unresolved'] or a['book']['pending_rights'] or a['book']['execution_authorized'] for a in (x,y)):
        return None
    require([z[0] for z in x['series']]==[z[0] for z in y['series']]==expected and len(expected)>1,'帳戶日期不齊')
    capital=x['book']['capital']
    require(capital==y['book']['capital'],'起始資金不一致')
    a,b=returns(x['series'],capital),returns(y['series'],capital)
    for series,stats in [(a,x['book']),(b,y['book'])]:
        require(abs(math.prod(1+r for r in series)-1-stats['net'])<1e-8,'回報不一致')
    mix=[(u[2]+v[2])/(2*capital) for u,v in zip(x['series'],y['series'])]
    corr=st.correlation(a,b) if st.pstdev(a)>0 and st.pstdev(b)>0 else None
    return dict(offset=x['offset'],days=len(a),correlation=corr,relative=x['book']['net'],price=y['book']['net'],
       initial_half=mix[-1]-1,mix_drawdown=drawdown(mix),first=expected[0],last=expected[-1],
       common_active=sum(x[3]>0 and y[3]>0 for x,y in zip(x['series'],y['series'])),
       relative_exposure=st.fmean(v[3] for v in x['series']),price_exposure=st.fmean(v[3] for v in y['series']))
def evaluate():
    upstream=campaign.checked('fusion_issuer')
    design=dict(DESIGN,signature=upstream['signature'],receipt=upstream['artifacts']['books.jsonl.gz']['sha256'])
    with campaign.registered(KIND,'現金帳戶的相關性與固定等額配置',upstream['config'],upstream['id'],
                             design,['risk_review'],63) as run:
        run.boundary=dict(witness_quotes=0,independent_quotes=0,derived_only=True,upstream=upstream['id'],new_market_rows=0)
        index={}
        with gzip.open(artifact(upstream,'books.jsonl.gz'),'rt',encoding='utf8') as fp:
            for line in fp:
                v=json.loads(line)
                if v['policy']!='combined' or v['method'] not in DESIGN['legs']:continue
                key=(v['cycle'],v['case'],v['offset'],v['method'])
                require(key not in index,'帳戶重複')
                index[key]=v
        require(len(index)==126,'必須核對全部起點')
        days=[z[0] for z in max(index.values(),key=lambda v:len(v['series']))['series']]
        require(len(days)==2011 and days[0]=='2018-01-02' and days[-1]=='2025-12-31','期間不符')
        stats,items={},[]
        for cycle in DESIGN['anchors']:
            for case in DESIGN['costs']:
                pairs=[]
                for i in range(cycle):
                    value=paired(index[cycle,case,i,'relative'],index[cycle,case,i,'price'],days)
                    if value:pairs.append(value)
                require(len(pairs)==upstream['results']['combined']['accounts'][str(cycle)+'_'+case]['relative']['paired'],'完整帳戶數不符')
                def avg(key):
                    vals=[p[key] for p in pairs if p[key] is not None]
                    return st.fmean(vals) if vals else None
                stats[str(cycle)+'_'+case]=pairs
                items.append(dict(cycle=cycle,condition=case,scheduled=cycle,matched=len(pairs),incomplete=cycle-len(pairs),
                    avg_correlation=avg('correlation'),relative=avg('relative'),price=avg('price'),initial_half=avg('initial_half'),
                    mean_drawdown=avg('mix_drawdown'),relative_exposure=avg('relative_exposure'),price_exposure=avg('price_exposure')))
        run.note(.97,'已核對每日淨值，未作最佳化或資金調動')
        return campaign.close(run,dict(scenarios=items,details=stats,eligible=False,
            summary='同期、等起始本金、相同費用情境。只列完整配對的描述統計，兩邊的風險及實際倉位仍有差異。'),63)
if __name__=='__main__':
    print(evaluate()['scenarios'][:2])
