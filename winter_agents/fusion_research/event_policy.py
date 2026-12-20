"""Retrospective M&A sensitivity. Never turn an exchange notice into a broker delivery record."""
from __future__ import annotations
import pandas as pd
from ..alpha_lab import protocol
from ..phase11 import experiments as ex,clearing_history
from . import models,modeling,material,replay,bridge,reconcile,decisions
from .boundary import registered,require,latest
KIND='fusion_event_policy'
MODULES=['event_policy','reconcile','intraday',*models.MODULES]
NOTICES=[
  {
    "symbol": "SE~201702",
    "notice": "2016-09-06",
    "title": "Spectra Energy / Enbridge",
    "url": "https://www.sec.gov/Archives/edgar/data/1373835/000119312516701430/d247969dex991.htm"
  },
  {
    "symbol": "WFM~201708",
    "notice": "2017-06-16",
    "title": "Whole Foods / Amazon",
    "url": "https://press.aboutamazon.com/2017/6/amazon-to-acquire-whole-foods-market"
  },
  {
    "symbol": "DOW~201708",
    "notice": "2015-12-11",
    "title": "Dow / DuPont",
    "url": "https://www.sec.gov/Archives/edgar/data/30554/000110465915084413/a15-24895_1ex99d1.htm"
  },
  {
    "symbol": "SPLS~201709",
    "notice": "2017-06-28",
    "title": "Staples / Sycamore",
    "url": "https://www.sec.gov/Archives/edgar/data/791519/000110465917042149/a17-15868_2ex99d1.htm"
  },
  {
    "symbol": "PBCT",
    "notice": "2021-02-22",
    "title": "People’s United / M&T",
    "url": "https://ir.mtb.com/news-releases/news-release-details/mt-bank-corporation-announces-agreement-acquire-peoples-united"
  },
  {
    "symbol": "DISCK",
    "notice": "2021-05-17",
    "title": "Discovery / WarnerMedia",
    "url": "https://ir.wbd.com/news-and-events/financial-news/financial-news-details/2021/ATTs-WarnerMedia-And-Discovery-Inc.-Creating-Standalone-Company-By-Combining-Operations-To-Form-New-Global-Leader-In-Entertainment/default.aspx"
  },
  {
    "symbol": "CERN",
    "notice": "2021-12-20",
    "title": "Cerner / Oracle",
    "url": "https://www.oracle.com/news/announcement/oracle-buys-cerner-2021-12-20/"
  },
  {
    "symbol": "CTXS",
    "notice": "2022-01-31",
    "title": "Citrix / Vista & Evergreen",
    "url": "https://www.sec.gov/Archives/edgar/data/877890/000119312522023507/d273843dex992.htm"
  },
  {
    "symbol": "DRE",
    "notice": "2022-06-13",
    "title": "Duke Realty / Prologis",
    "url": "https://ir.prologis.com/news-events/press-releases/detail/5/prologis-to-combine-with-duke-realty-in-26-billion-all-stock-transaction"
  },
  {
    "symbol": "ATVI",
    "notice": "2022-01-18",
    "title": "Activision Blizzard / Microsoft",
    "url": "https://news.microsoft.com/source/2022/01/18/microsoft-to-acquire-activision-blizzard-to-bring-the-joy-and-community-of-gaming-to-everyone-across-every-device/"
  },
  {
    "symbol": "SPLK",
    "notice": "2023-09-21",
    "title": "Splunk / Cisco",
    "url": "https://www.sec.gov/Archives/edgar/data/858877/000110465923102595/tm2326347d2_ex99-1.htm"
  },
  {
    "symbol": "DFS",
    "notice": "2024-02-19",
    "title": "Discover / Capital One",
    "url": "https://investor.capitalone.com/news-releases/news-release-details/capital-one-acquire-discover/"
  },
  {
    "symbol": "WBA",
    "notice": "2025-03-06",
    "title": "Walgreens Boots Alliance / Sycamore",
    "url": "https://www.sec.gov/Archives/edgar/data/1618921/000119312525048544/d907486dex991.htm"
  },
  {
    "symbol": "K",
    "notice": "2024-08-14",
    "title": "Kellanova / Mars",
    "url": "https://www.mars.com/en-se/news-and-stories/press-releases-statements/mars-acquisition-august-2024"
  }
]
DATES={n['symbol']:n['notice'] for n in NOTICES}
DESIGN=dict(sources=NOTICES,lag='strictly later trading close; earliest possible fill is the next session open',
    treatment='exclude from new buy and retention rankings from the first eligible review after a public acquisition agreement',
    population='only the 14 target, merger and reorganisation names in the historical action file during the admitted windows',
    omissions='not a complete offer feed, may lack failed offers and rescissions, post hoc sensitivity only',
    known_before_2017='dated notices only, no additional pre-2017 bars',
    cases=['strict','conditional','double','thin'],core=list(ex.ARMS),compare='same trained scores, repaired market',
    no_lookahead_fill=True,broker_delivery_inferred=False,live=False,selection_permitted=False)
def veto(day,s):
    return s in DATES and day>DATES[s]
def avoid(scores):
    return {m:{day:{s:x for s,x in f.items() if not veto(day,s)} for day,f in grid.items()}
            for m,grid in scores.items()}
def evaluate(key):
    source=material.verified(key)
    trained=modeling.reference(key)
    study=models.verified(key)
    with registered(key,KIND,dict(DESIGN,source=trained['signature'],study=study['signature']),MODULES,5500) as run:
        ds=bridge.Dataset(run,source)
        require(ds.tape_hash==study['tape'],'交易日曆有變')
        events={x['symbol'] for x in clearing_history.catalog() if x['symbol'] in run.names and x['kind']!='rename'
                and ds.days[0]<=x['effective']<=ds.days[-1]}
        names=set(DATES)&set(run.names)
        # A deal which was already outstanding on entry may apply. It need not eventually close inside the window.
        require(events<=names and len(DATES)==len(NOTICES)==14,'公告清單有漏')
        forecast=ds.asof(modeling.retrained(ds,trained))
        filtered=avoid(forecast)
        vals=models.vectors(study)
        overlay=avoid({name:models.signal(ds,vals[name]) for name in ('price','liquidity','fee_target','adaptive','keep') if name in vals})
        sources=[dict(n,first_eligible_signal=next((d for d in ds.days if veto(d,n['symbol'])),None)) for n in NOTICES if n['symbol'] in names]
        blocked=sum(len(forecast['X'][d])-len(filtered['X'][d]) for d in ds.days)
        record={}
        summary=[]
        raw_ledger={}
        for j,case in enumerate(ex.CASES):
            run.note(.22+.17*j,'只排除已有公告的交易對象，不改已發生的成交及清算條件 · '+case)
            for arm in (*ex.ARMS,'price/regime','liquidity/regime','fee_target/regime','action/regime'):
                model,mode=arm.split('/')
                if model=='action' and not {'adaptive','keep','fee_target'}<=set(overlay):continue
                if model=='action':
                    book,info,counts=decisions.exercise(ds,case,overlay)
                else:
                    use=filtered if model in forecast else overlay
                    book,info=ds.run_book(arm,use,ds.after,case)
                alias=case+'/'+arm
                if model in forecast:before=trained['books'][alias+'/D']
                else:before=study['cash'][model][case+'/'+mode]
                if not blocked:
                    require(info['decision_sha256']==before['decision_sha256'] and replay.same_or_missing(info['net'],before['net']),
                            '無事件對照不能改變')
                require(not any(float(o['filled'])>0 and veto(o['signal_day'],o['symbol']) for o in book['orders']),'公告篩選後仍有新購')
                keep=arm in ('X/regime','price/regime','action/regime') and case in ('strict','conditional')
                sample=models.book_info(run,book,info,alias,keep)
                sample['before']=before['net']
                sample['before_gap']=before['first_gap']
                record[alias]=sample
                if arm=='X/regime' and case=='strict':
                    raw_ledger=book
                if case=='strict':
                    summary.append({'模型與規則':arm,'原缺口':before['first_gap'] or '—','情境缺口':sample['first_gap'] or '—',
                        '原累計 %':models.metric_text(before['net'],100),'公告篩選累計 %':models.metric_text(info['net'],100),
                        '篩選後最大回撤 %':models.metric_text(info['drawdown'],100)})
        # Attribute the hypothetical X/regime path only on mutually verified dates.
        from ..phase11 import archive
        original=replay.footprint(archive.read(run.old,'strict_X_regime'))
        affected=replay.footprint(raw_ledger)
        for d in affected:affected[d]['repaired']=ds.after[d]['regime']
        rows,audit=reconcile.compare(original,affected)
        pd.DataFrame(rows).to_csv(run.at/'event_policy_days.csv',encoding='utf-8-sig',index=False)
        pd.DataFrame(sources,columns=['symbol','notice','first_eligible_signal','title','url']).to_csv(run.at/'announcements.csv',encoding='utf-8-sig',index=False)
        return run.complete(dict(source_report=trained['id'],notices=sources,accounts=record,blocked_X=blocked,attribution=audit,
            full_event_catalog=False,public_rows=summary,
            summary='事後敏感度。收購公告後的下一個交易日起，原定覆核才移除排名。未涵蓋所有失敗收購或撤回，不可用來選策略或取代嚴格帳戶。'),
            len(record)*2+len(sources)+len(rows))
if __name__=='__main__':
    import sys,runtime
    from ..alpha_lab.worker import _offline
    sys.addaudithook(_offline)
    runtime.configure()
    for k in sys.argv[1:]:evaluate(k)
