"""Read only summaries in the existing Winter UI. No database queries outside the local API."""
import streamlit as st

WINDOW={'primary':'2022–25','daily':'2020–21','legacy':'2017–18','campaign':'跨期研究'}
PATH={'A':'原分數與風控','B':'只修風控','C':'只重訓','D':'修風控並重訓','H':'D 加 20% 預留'}
NAMES={'fusion_inputs':'輸入重現','fusion_replay':'成交重播','fusion_models':'配對研究','fusion_learning':'方法對照',
       'fusion_followup':'下一項假設','fusion_reconciliation':'可核實決策','fusion_intraday':'五分鐘研究'}

def pct(x):
    return '未核實' if x is None else f'{x:.2%}'
def table(records,description,**kwargs):
    if records:
        st.caption(description)
        st.dataframe(records,hide_index=True,width='stretch',**kwargs)
def view(doc):
    kind=doc['kind']
    from .console import CAPTIONS
    st.subheader(f"融合研究 · {WINDOW.get(doc.get('window'),'開發期')} · {CAPTIONS.get(kind,NAMES.get(kind,'開發實驗'))}")
    st.caption('已使用的開發期｜保留股票仍隔離｜沒有交易或付費授權')
    if not (doc.get('research_only') and doc.get('execution_authorized') is False and
            doc.get('gate',{}).get('passed') is False and doc.get('boundary',{}).get('witness_quotes')==0):
        st.error('研究邊界未能核對，已隱藏報告。')
        return
    if kind=='fusion_inputs':
        a,b,c=st.columns(3)
        a.metric('原模型分數','已重現' if doc['design_verified'] else '未核實')
        b.metric('特徵行數',f"{doc['row_count']:,}")
        c.metric('評估交易日',f"{doc['window_days']:,}")
        st.write('已核對 606 項目錄的處理紀錄。每個模型只使用當時獲准、具備訓練覆蓋的欄位。')
    elif kind=='fusion_replay':
        info=doc['history']
        q=doc['attribution']
        a,b,c=st.columns(3)
        a.metric('市況未知日',info['new_unknown'],info['new_unknown']-info['old_unknown'],delta_color='inverse')
        b.metric('逐筆重現帳簿',doc['prior_verified'])
        c.metric('重新容許持倉的調倉日',q['reopened'])
        books=doc['books']
        cases=list(dict.fromkeys(x.split('/')[0] for x in books))
        case=st.selectbox('交收與成本情境',cases,key='fc-case-'+doc['id'])
        rows={}
        for key,stats in books.items():
            s,model,rule,variant=key.split('/')
            if s==case:
                row=rows.setdefault((model,rule),{'模型':model,'規則':rule})
                row[PATH[variant]]=pct(stats['net'])
                if variant=='D':row.update({'D 最大回撤':pct(stats['drawdown']),'D 平均倉位':pct(stats['mean_gross'])})
        table(list(rows.values()),'原現金帳戶引擎的累計費後回報。未能核實的帳戶不列收益。')
        st.write('X 市況規則的原空倉日按前一次收市決策歸類')
        table([{'原因':x,'日數':v} for x,v in q['prior_flat_by_previous_decision'].items()],'收市沒有持倉與當日收市才產生的指令分開計算。')
        from .boundary import latest
        try:
            audit=latest('fusion_reconciliation',doc['window'])
            if audit['replay']!=doc['id']:raise ValueError('earlier replay')
            table([{'組別':PATH[k],'有效日':v['valid_days'],'重開可核對':v['eligible_decisions'],
                '有倉位計劃':v['planned_days'],'次日買到':v['next_day_filled'],'空倉轉持股':v['returned_to_hold'],
                '持股轉空倉':v['became_cash'],'首個核對缺口':v['first_gap'] or '—'} for k,v in audit['daily'][case].items()],
                '只計入有效帳戶日。重開可核對、有倉位計劃及次日買到僅指市況重開的定期調倉。')
        except (ValueError,KeyError,FileNotFoundError):
            st.caption('等候有效日覆核。凍結中的持倉不能計入倉位轉換。')
    elif doc.get('public_rows'):
        table(doc['public_rows'],doc.get('summary','開發樣本覆核'))
    else:
        from .briefing import detail
        rows=detail(doc)
        table(rows,doc.get('summary','已使用的開發資料。均值只涵蓋可核實帳戶，缺口不計作零。'))
        if kind=='fusion_forensic':
            st.caption('封存程式用於重現舊帳。現行引擎限制同時點重用出售款項。原訂單行號可能依賴隔離樣本，不能據此解封。')
    with st.expander('重現資料與限制'):
        st.text('研究編號  '+doc['id'])
        st.text('原研究  '+doc['source'])
        st.text('融合資料 SHA-256  '+doc['fusion'])
        st.text('實作 SHA-256  '+doc['code'])
        st.text('事前登記  '+doc['protocol_hash'])
        st.caption('公司權益只影響市況估計，沒有加入可成交價格或重複派息。績效未經獨立測試。')
