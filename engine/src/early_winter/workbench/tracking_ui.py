"""Read-only investment tracking receipts in the originating conversation."""
import os
from pathlib import Path
from datetime import datetime,timezone,timedelta


def _display_time(value):
    if not value:
        return '未設定'
    try:
        moment=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        if moment.tzinfo is not None:
            return moment.astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M 香港時間')
    except ValueError:
        pass
    return str(value)


def tracking_database():
    root=Path(__file__).resolve().parents[3]
    return Path(os.environ.get('EARLY_WINTER_SECTOR_DB',str(root/'memory_training/private/sector_opportunities.sqlite3')))


def render_chat_tracking(chat_id):
    import streamlit as st
    from ..sector_opportunities import OpportunityStore
    from ..sector_conditions import condition_history
    path=tracking_database()
    if not path.is_file():
        return
    with OpportunityStore(path) as ledger:
        cases=[c for c in ledger.latest() if c.get('origin',{}).get('chat_id')==chat_id]
        if not cases:
            return
        with st.expander('本對話的投資條件與重評',expanded=False):
            labels={'met':'已滿足','unmet':'未滿足','unknown':'待資料','expired':'已到期'}
            actions={'wait':'等待','enter':'建倉','enter_probe':'小額試單','add':'加碼','trim':'減碼','reduce':'減碼','exit':'退出','avoid':'避開','hold':'持有'}
            for case in cases:
                st.write(f"{case.get('proxy','')} · {actions.get(case.get('action'),case.get('action',''))} · 第 {case['version']} 版")
                st.write(case.get('action_reason',''))
                if case.get('scope_notice'):
                    st.caption(case['scope_notice'])
                st.caption('下次覆核：'+_display_time(case.get('review_at')))
                history=condition_history(ledger,case['case_id'])
                checks=[r for r in history if r['version']==case['version']]
                results=checks[-1]['condition_results'] if checks else case.get('condition_results',[])
                states={r['condition_id']:r for r in results}
                rows=[]
                for condition in case.get('conditions',[]):
                    result=states.get(condition['id'],{})
                    rows.append({'條件':condition['description'], '狀態':labels.get(result.get('status'),'待檢查'),
                        '最新數值':str((result.get('observation') or {}).get('value','—'))})
                if rows:
                    st.table(rows,alt='本次投資建議的條件及最新觀測狀態')
                for gap in case.get('unmonitorable_conditions',[]):
                    if isinstance(gap,dict):
                        st.caption('需新證據重評：'+gap.get('description',''))
                        if gap.get('missing_data'):
                            st.caption('所需證據：'+gap['missing_data'])
                    else:
                        st.caption('需新證據重評：'+str(gap))
                versions=ledger.history(case['case_id'])
                if len(versions)>1:
                    st.table([{'版本':v['version'],'時間':_display_time(v['as_of']),'建議':actions.get(v.get('action'),v.get('action')),
                        '理由':v.get('action_reason','')} for v in versions],alt='條件觸發前後投資建議的修訂紀錄')
            st.caption('追蹤只更新研究判斷。實際檢查由研究服務執行；此畫面不會自行呼叫模型或下單。')
