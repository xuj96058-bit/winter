"""Native pages for the existing US research workspace and Commander projections."""
from __future__ import annotations
from collections import Counter
from datetime import datetime
import json,os,sqlite3,subprocess,time
from pathlib import Path
from ..continuous import store
from . import mission

LABEL={'run':'運行中','pause':'暫停','stopped':'已停止','stopping':'停止中','revoked':'已撤銷','finished':'已結束',
       'completed':'完成','queued':'已登記','running':'計算中','cancelled':'取消','cancelling':'取消中','retry':'等候重試','failed':'未完成'}
CATEGORY={'credible_dev':'待反證','implementation':'實作異常','no_prediction':'未見增益','concentration':'集中',
          'fragile':'不穩定','conditional':'跨期反轉','cost':'成本','insufficient':'證據不足','data_gap':'資料缺口',
          'duplicate':'行為重覆','independent_failure':'封存'}
CAPTIONS={'fusion_inputs':'原模型重現','fusion_replay':'模型及風控四組對照','fusion_reconciliation':'空倉及成交歸因',
          'fusion_models':'特徵與交易目標','fusion_balanced':'共同倉位與風險預算','fusion_intraday':'五分鐘策略',
          'fusion_learning':'研究方法對照','fusion_event_policy':'公司行動壓力測試','fusion_breadth':'歷史成員擴展',
          'fusion_forensic':'封存版本重現','fusion_heritage':'舊策略按現行規則重播','fusion_archive7':'第七階段八個版本',
          'fusion_challenge':'更換調倉起點','fusion_issuer':'公司申報與成本壓力','fusion_dependence':'相關性與固定資金配置'}
CAPTIONS.update(fusion_diagnosis='原題失敗歸因',fusion_retest='三個方向與交易規則',
    fusion_wide_retest='大股票池逐年對照',fusion_crosswalk='原股票池分段和盲排對照',
    fusion_probe='自主反證及複盤',fusion_choice='證據、研究記憶及選題')
def stamp(t):
    return datetime.fromtimestamp(t,store.HK).strftime('%m-%d %H:%M:%S') if t else '—'
def bp(v):return '—' if v is None else f'{v*10000:+.2f}'
def pct(v):return '—' if v is None else f'{v:.2%}'
def state(doc):
    p=doc['project']
    if doc['stale'] and store.now()>=p['deadline']:return '已到期，工作者未連線'
    if doc['stale']:return '心跳中斷'
    if p['state']=='run':
        return {'budget':'等候額度','data':'等候資料','await_new_data':'等候新問題','research':'研究中','planning':'規劃中',
                 'resources':'等候資源','retry':'重試中','review':'複盤中'}.get(p['phase'],'運行中')
    return LABEL.get(p['state'],'未核實')
def statistics(doc):
    topics=doc['topics']
    valid=[t for t in topics if t['state']=='completed' and t['lesson']]
    tested=len(valid)
    distinct=len({t['branch'] for t in valid})
    issues=[r['lesson']['classification'] for r in valid]
    # A repeat means the same problem in the same branch on a later task, not merely a shared market result.
    repeats=len(issues)-len({(r['branch'],r['lesson']['classification']) for r in valid})
    elapsed=sum(t['elapsed'] for t in topics)
    rejected=sum(i in ('no_prediction','concentration','cost','conditional','fragile') for i in issues)
    return dict(completed=tested,topics=len(topics),distinct=distinct,novel=distinct/tested if tested else None,
          repeats=repeats,repeat_rate=repeats/tested if tested else None,
          seconds=elapsed,seconds_per=elapsed/tested if tested else None,seconds_reject=elapsed/rejected if rejected else None,
          rejected=rejected,dev=issues.count('credible_dev'),gaps=issues.count('data_gap'),
          counters=dict(Counter(issues)),failures=sum(t['state']=='failed' for t in topics),
          no_evaluation=sum(t['state'] in ('failed','cancelled') for t in topics))
def question(text):
    from . import lab_view
    try:
        fresh=lab_view.respond(text)
        if fresh:return fresh
    except lab_view.ERRORS:
        return '新的研究複盤暫時未能核對，請重新載入本機研究紀錄。',[]
    d=mission.status()
    if not d:return '尚未登記融合開發研究。',[]
    p=d['project']
    s=statistics(d)
    answer=(f"美股融合研究{state(d)}，已完成 {s['completed']} 題，涵蓋 {s['distinct']} 種假設。"
        f"其中 {s['gaps']} 題受資料限制，{s['dev']} 題通過開發篩選。本輪外部費用為零，沒有獨立驗證或下單權限。")
    if d['topics']:
        latest=d['topics'][-1]
        answer+=' 最近一題是「'+latest['question']+'」 '+latest['note']
    if any(x in text for x in ('進步','进步','記憶','记忆','選股能力','選股','重跑','重驗','回測')):
        from . import briefing,boundary
        try:
            mem=briefing.verified(boundary.latest('fusion_learning','primary'))['result']
            a,b,c=mem['A'],mem['B'],mem['comparison']
            group=briefing.verified(boundary.latest('fusion_breadth','campaign'))['results']['comparisons']['relative']
            rep=briefing.verified(boundary.latest('fusion_replay','primary'))
            old=rep['history']['old_unknown']
            new=rep['history']['new_unknown']
            bounds=group['interval']
            answer+=(f" 主期間的市況未知日由 {old} 變為 {new}。相對排名模型在 {group['valid']} 個共同時點相對價格模型的平均差額為 "
                 f"{bp(group['increment'])} 個基點，估計區間 {bp(bounds[0])} 至 {bp(bounds[1])}。固定組與記憶組重複失敗各 {a['repeated']} 和 {b['repeated']} 次，"
                 f"選題改變的 {c['changed']} 題有 {c['wins']} 題由記憶組勝出。歷史重播不代表已通過獨立驗證。")
        except (ValueError,KeyError,OSError,sqlite3.Error):
            answer+=' 尚缺可核對的跨期方法證據。'
    if any(t in text for t in ('缺','資料','数据')):answer+=' '+' '.join(r['reason'] for r in d['requests'] if not r['priority'])[:280]
    return answer,[]
def launch(rid):
    if os.environ.get('WINTER_ISOLATED_TEST')=='1':raise ValueError('測試環境不得啟動本機服務')
    import runtime
    from . import station
    from .boundary import folder
    where=folder()
    where.mkdir(exist_ok=True,parents=True)
    p=mission.status(rid)
    if not p or p['project']['state'] not in ('run','pause') or store.now()>=p['project']['deadline']:
        raise ValueError('無可執行的授權')
    with (where/'session.log').open('ab') as out:
        proc=subprocess.Popen(station.child_args('station','continue','--project',rid),stdin=subprocess.DEVNULL,
            stdout=out,stderr=subprocess.STDOUT,cwd=runtime.ROOT,env=station.clean_env(),
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    return proc.pid
def overview():
    import streamlit as st
    from ..continuous.ui import go
    doc=mission.status()
    if not doc:return
    p=doc['project']
    s=statistics(doc)
    with st.container(border=True,gap='small'):
        with st.container(horizontal=True,vertical_alignment='center',horizontal_alignment='distribute'):
            st.subheader('美股融合研究',anchor=False,width='content')
            st.button('查看實驗與控制',key='fc_overview',on_click=go,args=('fusion',),icon=':material/science:')
        from . import lab_view
        fresh=lab_view.load()
        if fresh:
            st.write(f"已完成 {len(fresh['completed'])} 個新實驗，保留 {len(fresh['claims'])} 條可追溯研究記憶。")
            if fresh['pending']:st.caption('自主選題　'+fresh['pending']['proposal']['question'])
        st.text('原任務未連線，已保留完成的實驗。' if doc['stale'] else p['note'])
        st.caption(f"{state(doc)}　·　已完成 {s['completed']} 題　·　{ s['distinct'] } 種假設　·　最近心跳 {stamp(p['heartbeat'])}　·　外部費用 $0")
        with st.expander('查看研究質素、額外增益及長期驗收'):
            evidence(doc,compact=True)
        st.caption('下方為原長期研究服務及獨立驗證。兩者共用計算鎖與樣本用途記錄，開發實驗另列。')
def controls(d):
    import streamlit as st
    p=d['project']
    live=p['state'] in ('run','pause')
    if d['stale'] and p['deadline']<=store.now():
        st.warning('本輪已到期。保留完成紀錄，結束本輪後可設定新目標。')
        if st.button('結束已到期的任務',key='fc_close_expired'):
            mission.command(p['id'],'stop',expected=p['revision'])
            st.rerun()
        return
    if d['stale']:st.warning('工作者已離線。恢復時會先核對已登記的收據，不會重複已完成的課題。')
    if live:
        with st.container(horizontal=True,gap='small'):
            for label,op in ([('繼續','resume')] if p['state']=='pause' else [('暫停','pause')])+[
                    ('取消本題','cancel'),('停止','stop'),('撤銷本輪授權','revoke')]:
                if st.button(label,key='fc_'+op,disabled=not p['current'] and op=='cancel'):
                    mission.command(p['id'],op,expected=p['revision'])
                    if d['stale'] and op=='resume':launch(p['id'])
                    st.rerun()
            if d['stale'] and p['state']=='run' and p['deadline']>store.now():
                if st.button('恢復背景工作',key='fc_recover'):
                    launch(p['id'])
                    st.rerun()
            if st.button('更新狀態',key='fc_update'):st.rerun()
def start_form():
    import streamlit as st
    if os.environ.get('WINTER_ISOLATED_TEST')=='1':
        st.caption('測試環境只顯示介面。')
        return
    with st.expander('設定下一輪本機研究'):
        with st.form('fc_form'):
            goal=st.text_area('研究目標',value=mission.DEFAULT,max_chars=300)
            days=st.selectbox('最長運行日數',[1,7,30,90,180])
            cap=st.number_input('本輪最多實驗次數',min_value=1,max_value=18,value=12,step=1)
            st.caption('每天最多 12 次，每月 36 次，每個課題連重試最多 2 次，付費上限 $0。同一個資料版本不重做已完成的同一假設。')
            if st.form_submit_button('開始本機開發研究'):
                from .station import open_project
                rid=open_project(goal,store.now()+int(days)*86400,{'total':int(cap)})
                launch(rid)
                st.rerun()
def trace(d):
    import streamlit as st
    from .ui import table,view
    from ..alpha_lab import registry
    from . import lab_view
    fresh=lab_view.load()
    updated={r['extra']['run']:r for r in fresh['claims'] if r['component']=='舊結論複核'} if fresh else {}
    rows=[]
    for t in reversed(d['topics']):
        info=t['development'] or {}
        r=t['lesson'] or {}
        rows.append({'次序':t['ordinal'],'狀態':LABEL.get(t['state'],'—'),'研究問題':t['question'],
              '複盤結論':updated[t['registered']]['observation'] if t.get('registered') in updated else CATEGORY.get(r.get('classification'),'—'),'平均差異 bp':bp(info.get('delta')),
            '嚴格累計':pct(info.get('strict_net')),'雙倍摩擦':pct(info.get('double_net')),'嘗試':t['attempts']})
    table(rows,'平均差異為每期相對價格對照的配對選股結果。嚴格累計使用完整現金帳戶，缺失的回報顯示為 —。')
    if not rows:return
    topics={t['id']:t for t in reversed(d['topics'])}
    rid=st.selectbox('查看選題理由及反證',list(topics),format_func=lambda x:topics[x]['question'],key='fc_details')
    t=topics[rid]
    plan=t['plan']
    st.text(plan['why'])
    st.caption(f"選用 {plan['model']}　·　{', '.join(plan['blocks'])}　·　對照 {plan['reference']}　·　{plan['fail']}")
    if t.get('registered') in updated:
        st.write(updated[t['registered']]['observation'])
        st.caption('舊有分類　'+t['note'])
    else:st.text(t['note'])
    if t['state']=='completed':
        result=registry.read(t['registered'])
        if result['signature']!=t['development']['signed'] or result.get('commit')!=t['signature']:
            st.warning('實驗收據與選題紀錄不同，暫停顯示。')
            return
        view(result)
def historical():
    import streamlit as st
    from .ui import view,WINDOW
    from ..alpha_lab import registry
    with registry.db() as db:
        items=db.execute("""select id,json_extract(seal,'$.kind'),json_extract(seal,'$.window') from jobs
            where state='completed' and json_extract(seal,'$.kind') like 'fusion_%' order by created desc""").fetchall()
    labels={rid:CAPTIONS[kind]+' · '+WINDOW.get(key,key)+' · '+rid[-6:] for rid,kind,key in items if kind in CAPTIONS}
    if not labels:
        st.caption('尚無已封存的融合績效。')
        return
    rid=st.selectbox('已核對的研究報告',list(labels),format_func=labels.get,key='fc_historical')
    view(registry.read(rid))
def show():
    import streamlit as st
    from .ui import table
    d=mission.status()
    st.subheader('美股融合研究',anchor=False)
    st.caption('本機開發樣本　／　無付費服務　／　無券商訂單　／　獨立樣本封存')
    from . import lab_view
    fresh=lab_view.load()
    original=['選題與複盤','歷史實驗','運行與資料','方法與驗證']
    sections=([lab_view.PAGE] if fresh else [])+original
    area=st.segmented_control('研究紀錄',sections,default=sections[0],required=True,key='fc_section')
    if area==lab_view.PAGE:
        lab_view.render(fresh)
        return
    if not d:
        st.caption('尚未登記本機研究。')
        start_form()
        historical()
        return
    p=d['project'];s=statistics(d);u=d['usage']
    live=p['state'] in ('run','pause','stopping')
    st.text(p['goal'])
    st.caption(f"狀態 {state(d)}　·　香港時間 {stamp(p['heartbeat'])}　·　截止 {stamp(p['deadline'])}　·　主動操作 {p['operator_count']} 次")
    with st.container(border=True):
        st.text('已保留完成的實驗，暫無背景計算。' if d['stale'] else p['note'])
        controls(d)
        st.progress(min(1.,u['total']/u['max_total']),text=f"本輪已用 {u['total']}/{u['max_total']} 次　·　今日 {u['today']}/{u['max_day']}　·　本月 {u['month']}/{u['max_month']}　·　外部費用 $0")
    a,b,c,e=st.columns(4)
    a.metric('完成課題',s['completed'])
    b.metric('不同假設比率',pct(s['novel']))
    c.metric('同方向問題重覆率',pct(s['repeat_rate']))
    e.metric('開發篩選通過',s['dev'])
    st.caption('同一假設換時期計為覆核。重覆率統計同類假設再次出現相同問題的次數。開發篩選結果不能代替獨立驗證。')
    if area==original[0]:trace(d)
    elif area==original[1]:historical()
    elif area==original[2]:
        checks=d['checks']
        st.text(f"存取檢查 {checks['ok']} / {checks['total']}　·　應用錯誤 {s['failures']}　·　未完成 {s['no_evaluation']}")
        st.caption(f"從 {stamp(checks['from'])} 至 {stamp(checks['until'])}。關閉網頁可繼續運行。重開機後可恢復尚未到期的工作。")
        table([{'負責部門':r['team'],'優先':f"P{r['priority']}",'需求':r['reason'],'處理':r['status']} for r in d['requests']],
              '跨部門資料需求。尚未獲得的欄位不會以零值填補。')
        table([{'時間':stamp(r['at']),'活動':r['note']} for r in d['events']],'最近二十項事件')
    else:
        secs=s['seconds_per'];cost=s['seconds_reject']
        st.text('每完成一題的運算秒數　'+(f'{secs:.1f}' if secs is not None else '—'))
        st.text('每否決一項假設的運算秒數　'+(f'{cost:.1f}' if cost is not None else '—'))
        st.caption('以上按全部研究秒數除以相應課題數。外部付費為零，運算時間仍有成本。')
        evidence(d)
    if not live:start_form()
def evidence(d,compact=False):
    import streamlit as st
    from . import briefing, gates, boundary as b
    from .ui import table
    s=statistics(d)
    metric=gates.dashboard(d)
    status=metric['probes']
    minutes=status['longest']//60
    try:
        learn=briefing.verified(b.latest('fusion_learning','primary'))['result']
        broad=briefing.verified(b.latest('fusion_breadth','campaign'))['results']['comparisons']['relative']
        lc=learn['comparison']
        learning=f"{lc['wins']} / {lc['changed']} 題"
        model=bp(broad['increment'])+' bp'
    except (ValueError,KeyError,OSError,sqlite3.Error):
        learn=broad=None
        learning=model='未核實'
    def sec(v):return '—' if v is None else f'{v:.1f} 秒'
    rows=[('方向新穎率',pct(s['novel']),'不同假設方向數除以完成題數'),
          ('失敗重複率',pct(s['repeat_rate']),'同一方向重遇同一問題'),
          ('否決一題的耗時',sec(s['seconds_reject']),'只算課題運算時間，包含其餘課題的成本'),
          ('每項有效實驗成本',sec(s['seconds_per']),'每題均攤運算時間，外部費用 $0'),
          ('方法改變後勝出',learning,'有無記憶的歷史配對，尚未證實改進'),
          ('模型額外增益',model,'十日相對排名對照價格模型，共同樣本'),
          ('獨立驗證通過率','未開啟','此輪只可使用已開發數據'),
          ('前瞻表現','未開始',f"獨立通過後至少等待 {metric['forward_days']} 個新交易日"),
          ('連續存取紀錄',f"{minutes} 分鐘",'每分鐘檢查資料庫可用性，與運算時間分開'),
          ('人手操作',str(d['project']['operator_count'])+' 次','本輪控制台的暫停、恢復、停止等指令')]
    table([{'指標':k,'本輪':x,'解讀':z} for k,x,z in rows],'自主研究驗收紀錄')
    if compact:return
    timing=status['elapsed_only']
    table([{'連續運行':t,'時數已達':timing[str(k)],'另需驗收':why}
           for k,t,why in [(1,'24 小時','穩定性與預算'),(7,'7 天','故障恢復與重複課題'),(30,'30 天','調整方向與記憶'),
                            (90,'90 天','研究方法進步'),(180,'180 天','新增市場資料')]],
           '只統計有連續紀錄的時間。達到時數後仍須核對課題、費用和結果。')
    if learn:
        table([{'組別':title,'試驗次數':v['trials'],'重複失敗':v['repeated'],'通過重播篩選':v['passed'],
               '後段平均差額 bp':bp(v['mean_test_delta'])} for k,title in [('A','固定規則'),('B','研究記憶')] for v in [learn[k]]],
              '過去的開發任務重播，沒有自動升級方法。')
    try:
        risk=briefing.verified(b.latest('fusion_dependence','campaign'))
        table(briefing.detail(risk),risk['summary'])
    except (ValueError,KeyError,OSError,sqlite3.Error):
        st.caption('暫無可核對的完整帳戶配對。')
    st.caption('此頁的開發紀錄不能授權交易。未達門檻的策略只供研究。')
