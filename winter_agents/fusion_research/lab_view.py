"""Read from the verified journal. Launch only the displayed, frozen development question on an explicit click."""
from __future__ import annotations
from collections import Counter
import sqlite3,json
from ..alpha_lab import registry
from . import laboratory,diagnostic as dg,execution_lab as ex,learning_memory as lm,method_trial as mt
from .boundary import require
LEVELS={'L0':'實驗無效或沒有可核對觀測','L1':'可研究的現象','L2':'初步相對選股證據',
    'L3':'初見交易可行性','L4':'正式開發要求通過並凍結','L5':'獨立驗證通過','L6':'前瞻證據充分，供人工評估'}
STATE={'pause':'暫停這項改動','open':'留下問題','blocked':'缺少證據','keep':'保留作研究'}
PAGE='自主研究複盤'
OPTIONS=['下一題與歷程','方法有沒有進步','三個研究方向','失敗與保留記憶']
ERRORS=(ValueError,KeyError,sqlite3.Error,OSError,TypeError)
def summary(state):
    z=state['decisions'][-1]['body']['methods']
    chunks=[]
    for key in ('small','wide'):
        v=z[key]['comparison']['contrasts']['fixed']
        chunks.append(f"{lm.SCOPE[key]}的 {v['common']} 個可比區段，C 勝 {v['wins']} 段，平均差 {lm.pp(v['net'])}")
    return '。'.join(chunks)+'。兩組開發期重疊，證據尚不足以宣稱穩定進步。'
def respond(text):
    if not any(w in text for w in ('下一題','下一题','選題','下一步','失敗','失败','原因','進步','进步','記憶','记忆',
                '排名','選股能力','財務品質','成本門檻','重新入場','調倉起點','自我改進','研究方法','自主研究複盤')):return None
    d=laboratory.available()
    if not d:return None
    n=len(d['completed'])
    out=[f"自主複盤已完成 {n} 題，保存 {len(d['claims'])} 條可追查的研究記憶。"]
    out.append(summary(d))
    for q,r in zip(d['decisions'],d['completed']):
        family=q['proposal']['design']['family']
        if family=='review' or r==d['completed'][-1] or any(w in text and w in q['proposal']['question'] for w in ('財務品質','排名','成本','調倉')):
            out.append(STATE[r['body']['state']]+'。'+r['body']['short'])
    if any(w in text for w in ('失敗','失败','原因','選股')):
        cases=[q for q in d['claims'] if q['component']=='舊結論複核' and q['status']=='keep' and q['extra']['legacy']=='no_prediction']
        out.append(f"有 {len(cases)} 題選股優於基準，但帳戶虧損。另有無法核實的交收。兩者需要分開處理。")
    if d['pending']:out.append('已選的研究題目是「'+d['pending']['proposal']['question']+'」')
    elif d['decisions'][-1]['body']['shortlist']:
        out.append('下一輪第一候選為「'+presentation(d['decisions'][-1]['body']['shortlist'][0]['question'])+'」尚未執行。')
    out.append('這些是歷史開發結果，沒有獨立驗證或交易權限。')
    return ' '.join(out),[]
def load():
    import streamlit as st
    try:return laboratory.available()
    except ERRORS:
        st.warning('研究記憶與實驗收據未能核對，暫停展示及啟動。原有研究紀錄仍可查看。')
        return None
def label(r):
    return dg.NAMES.get(r,r)
def combined_name(key):
    sig,rule=key.split('/')
    return label(sig)+' · '+ex.RULES[rule]
def presentation(q):
    return q.replace('XGBoost和',' XGBoost 和').replace('XGBoost逐',' XGBoost 逐').replace('LightGBM逐',' LightGBM 逐').replace('LightGBM的',' LightGBM 的').replace('  ',' ').replace('ridge','Ridge')
def overview(st,d):
    if not d:return
    a,b,c=st.columns(3)
    a.metric('完成自主反證',len(d['completed']))
    b.metric('研究記憶',len(d['claims']))
    c.metric('待查證',sum(x['status']=='open' for x in d['claims']))
    if d['completed']:
        last=d['completed'][-1]['body']
        st.write('最近一次複盤　'+STATE[last['state']]+'。'+last['short'])
def actions(st,d):
    from .ui import table
    busy=laboratory.busy()
    own=busy and busy['kind']=='fusion_probe' and busy['campaign']==d['campaign']
    rec=d['pending']
    if rec:
        q=rec['proposal']
        with st.container(border=True):
            st.caption(('研究中' if own else '下一個已登記課題')+f"　·　{q['domain']} 個證券代碼　·　每次只執行這一題")
            st.markdown('**'+q['question']+'**')
            for line in q['reasons']:st.write('• '+line)
            st.write(q['measures'])
            st.caption('事前判準　'+q['forecast'])
            if own:
                st.progress(max(0.,min(1.,busy['progress'] or 0.)),text=busy['message'])
                if st.button('停止這一題',key='lab_stop',icon=':material/stop:'):
                    laboratory.stop(busy['id'],d['campaign'])
                    st.rerun()
            else:
                from .probe_core import attempts,LIMITS
                n=attempts(d['campaign'],q['key'])
                locked=bool(busy) or n>=LIMITS['max_per_design']
                if busy:st.caption('其他研究工作正在執行。請稍後更新。')
                if n:st.warning(f"這題已登記 {n} 次嘗試，會先找回完成紀錄。未完成的試驗不採計績效。")
                if st.button('執行這一題' if not n else '核對並恢復這題',key='lab_step',icon=':material/play_arrow:',disabled=locked,type='primary'):
                    pid=laboratory.launch(rec['proof'])
                    st.info(f"已啟動本機研究程序 {pid}。完成後會留下下一題，請更新查看。")
            st.caption(f"單題上限 12 分鐘　·　批次上限 {rec['body']['limit']} 題　·　不會自動開啟下一題　·　$0")
        with st.expander('查看下一題的候選和排序'):
            table([{'順序':i+1,'研究問題':u['question'],'優先分':u['priority'],'範圍':u['domain']} for i,u in enumerate(rec['body']['shortlist'])],
                   '優先分反映研究需要，不代表預期回報或成功機率。相同設計不會重新排入。')
    elif len(d['decisions'])==len(d['completed']):
        if st.button('更新已完成的複盤並選下一題',disabled=bool(busy),key='lab_recover'):
            laboratory.launch(d['completed'][-1]['run'],repair=True)
            st.info('核對中。此操作不會訓練新模型。')
    else:
        record=d['decisions'][-1]
        shortlist=record['body']['shortlist']
        if shortlist:
            with st.container(border=True):
                st.caption('下一輪首選　·　本輪結束，未啟動新實驗')
                q=shortlist[0]
                st.markdown('**'+presentation(q['question'])+'**')
                st.write(q['reasons'][0])
                st.write(q['measures'])
                st.caption('反證條件　'+q['forecast'])
                st.download_button('匯出下一輪研究提案',data=json.dumps(
                    dict(source=record['proof'],source_signature=record['signature'],proposal=q,
                         stage='proposal_only',execution_authorized=False,independent=False),ensure_ascii=False,indent=2),
                    file_name='Winter-next-research.json',mime='application/json',key='lab_export')
            with st.expander('查看優先次序和未執行的問題'):
                table([{'次序':i+1,'問題':presentation(x['question']),'優先分':x['priority']} for i,x in enumerate(shortlist)],
                    '優先分用於比較研究需要，沒有收益含義。')
        st.caption('已達預先登記的單輪上限。提案沒有取得新研究預算、樣本或交易權限。')
    if st.button('更新研究進度',key='lab_refresh',icon=':material/refresh:'):st.rerun()
    for i in reversed(range(len(d['completed']))):
        row=d['completed'][i]
        plan=d['decisions'][i]['proposal']
        lesson=row['body']
        with st.expander(str(i+1)+'　'+STATE[lesson['state']]+'　'+presentation(plan['question']),expanded=i==len(d['completed'])-1):
            st.write(lesson['short'])
            st.write(lesson['why'])
            st.caption('原定判準　'+plan['forecast'])
            result=dg.verified(registry.read(row['run']),'fusion_probe')
            require(result['signature']==row['signature'],'複盤來源改動')
            table(result['public_rows'],'同時列出未通過的對照及壓力情境。')
            st.caption('事前選題　'+row['choice']+'　／　實驗　'+row['run'])
def methods(st,d):
    from .ui import table
    st.write(summary(d))
    snapshot=d['decisions'][-1]['body']
    for k in ('small','wide'):
        st.markdown('**'+lm.SCOPE[k]+'　·　'+('約半年一期' if k=='small' else '一年一期')+'**')
        x=snapshot['methods'][k]
        table([{'C 的對照':mt.TITLE[n],'可比':str(v['common'])+'/'+str(v['scheduled']),'勝':v['wins'],'負':v['losses'],
            '費後差':dg.pct(v['net']),'雙倍成本差':dg.pct(v['double']),'回撤差':dg.pct(v['drawdown']),
            '校正後 p':v['adjusted_p']} for n,v in x['comparison']['contrasts'].items()],
            '差額按可比區段計算，正數表示回報或回撤上升。每期從現金重設，沒有拼成年化結果。')
        means=x['effect']['means']
        st.caption(f"同時有四組帳戶的 {x['effect']['matched']} 段。只換模型 {lm.pp(means['model_only'])}。只換規則 {lm.pp(means['policy_only'])}。兩者交互作用 {lm.pp(means['interaction'])}。")
    for q,r in zip(d['decisions'],d['completed']):
        if q['proposal']['design']['family']=='review':
            z=dg.verified(registry.read(r['run']),'fusion_probe')
            st.markdown('**修訂版 C　·　重新分段的對照**')
            table(z['public_rows'],'換了分段方法，沿用已見開發資料。未取代原選題方法。')
            with st.expander('逐期核對更改前後的選擇'):
                table([{'最晚可讀':v['through'],'開始':v['begin'],'原 C':combined_name(v['actions']['C']['pair']),
                    '原結果':dg.pct(v['actions']['C']['net']),'修訂版':combined_name(v['actions']['revised']['pair']),
                    '新結果':dg.pct(v['actions']['revised']['net'])} for v in z['details']['trials']],
                    '每次決策只讀已結束區段，後續帳戶另行結算。')

def directions(st,d):
    from .ui import table
    dec=registry.read(d['decisions'][-1]['proof'])
    rows=[]
    snapshot=dec['snapshot']
    for scope in dg.ORDER:
        for name in dg.METHODS:
            x=snapshot['periods'][scope][name]
            rows.append({'期間':lm.SCOPE[scope],'方向':label(name),'相對價格 bp':dg.bp(x['score']),
                '剔除最佳期 bp':dg.bp(x['minus']),'單項對照 bp':dg.bp(x['alternative']),
                '嚴格累計':dg.pct(x['net']),'雙倍摩擦':dg.pct(x['double']),'原檢查':str(x['legacy_pass'])+'/13','層級':x['tier']})
    table(rows,'原股票池每十日配對，基點差值按可比日期計算。單項對照分別去掉門檻、財務欄位或相對排名。')
    col1,col2=st.columns(2)
    scope=col1.selectbox('研究區間',[*dg.ORDER,'wide'],format_func=lm.SCOPE.get,key='lab_period')
    if scope=='wide':
        options=('relative','price')
    else:options=dg.METHODS
    name=col2.selectbox('固定預測',options,format_func=label,key='lab_method')
    record=lm.reads(dec['origins'][scope])
    if scope=='wide':
        st.caption('擴展池採申報及波動率篩選。這是 2018 至 2025 年的連續帳戶，另有按年重設的研究方法對照。')
        portfolio=record['span']['combined'][name]
    else:
        portfolio=record['books'][name]
        z=record['results'][name]
        st.write('　·　'.join(dg.LABELS.get(k,k) for k in z['axes']['flags']))
        st.caption('原資料、選股分數及清算方式固定。單一規則可能連帶影響後續曝險、費用及成交。')
    table([{'交易規則':ex.RULES[r],'嚴格累計':dg.pct(portfolio[r]['net']),'與原版差':dg.pct(portfolio[r]['change']['net']),
            '最大回撤':dg.pct(portfolio[r]['drawdown']),'費用佔本金':dg.pct(portfolio[r]['fee']),
            '平均倉位':dg.pct(portfolio[r]['exposure']),'首個缺口':portfolio[r]['first_gap'] or '—'} for r in ex.VARIANTS],
           '交收未確認時不列累計回報。上限按最早仍持有的一筆計算，不保證每筆剛好持滿。')
    with st.expander('查看各階段的證據要求'):
        for level,exp in LEVELS.items():st.write(level+'　'+exp)
        st.caption('L0 至 L3 是研究分類。新舊門檻都沒有授權本頁將候選晉級至 L4 或啟動交易。')
def memory(st,d):
    from .ui import table
    statuses=Counter(r['status'] for r in d['claims'])
    a,b,c=st.columns(3)
    for col,k in zip((a,b,c),lm.MAPPING):col.metric(lm.MAPPING[k],statuses[k])
    which=st.selectbox('記憶類別',['all',*lm.MAPPING],format_func=lambda k:lm.MAPPING.get(k,'全部'),key='lab_filter')
    text=st.text_input('搜尋方向、期間或問題',key='lab_query').strip().casefold()
    proposals={r['run']:str(r['iteration']+1)+' · '+d['decisions'][r['iteration']]['proposal']['question'] for r in d['completed']}
    rows=[]
    for r in reversed(d['claims']):
        if which!='all' and which!=r['status']:continue
        title=proposals.get(r['source'],label(r['method']))
        row={'分類':lm.MAPPING[r['status']],'部分':r['component'],'期間':lm.SCOPE.get(r['scope'],r['scope']),
             '研究方向':title,'觀察':r['observation'],'重開條件':r['requirement'],'來源':r['source']}
        if text and text not in ' '.join(row.values()).casefold():continue
        rows.append(row)
    if not rows:st.info('沒有符合這些條件的記憶。')
    else:table(rows,f"共 {len(rows)} 條。支持的是特定情境下的一個部分，並不代表整項策略已通過。",height=485)
    with st.expander('為甚麼沒有直接放棄整個方向？'):
        st.write('預測排序、配對選股、實際交易、風控及成交分開記錄。一次帳戶虧損不會刪掉其他有用的證據。')
        st.write('若交收未知，保留資料缺口。若只有單一時點或單一股票帶動，下一題要檢查剔除後能否持續。')
        st.write('已經做過的相同設計不再排入，同一研究方向仍可用另一項明確假設重開。')
def render(d):
    import streamlit as st
    if not d:
        st.caption('尚未有可核對的自主研究選題。')
        return
    overview(st,d)
    st.caption('A 改模型　·　B 改交易　·　C 根據兩者和失敗紀錄選題　·　限本機歷史開發樣本')
    part=st.radio('自主研究視圖',OPTIONS,horizontal=True,key='lab_section')
    try:
        (actions,methods,directions,memory)[OPTIONS.index(part)](st,d)
    except ERRORS:
        st.error('研究紀錄或工作狀態已改變。請更新以重新核對。')
    st.caption('本頁研究與原 12 題的長期任務分開登記。獨立樣本保持封存，沒有下單權限。')
