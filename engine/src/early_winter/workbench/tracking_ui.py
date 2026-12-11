"""Read-only investment tracking receipts in the originating conversation."""

from early_winter.workbench.i18n import tr
import os
from pathlib import Path
from datetime import datetime,timezone,timedelta


def _display_time(value):
    if not value:
        return tr('未設定', 'Unset')
    try:
        moment=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        if moment.tzinfo is not None:
            return moment.astimezone(timezone(timedelta(hours=8))).strftime(tr('%Y-%m-%d %H:%M 香港時間', '%Y-%m-%d %H:%M Hong Kong time'))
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
        with st.expander(tr('本對話的投資條件與重評', 'Investment conditions and reassessments for this chat'),expanded=False):
            labels={'met':tr('已滿足', 'Met'),'unmet':tr('未滿足', 'Unmet'),'unknown':tr('待資料', 'Awaiting data'),'expired':tr('已到期', 'Expired')}
            actions={'wait':tr('等待', 'Wait'),'enter':tr('建倉', 'Enter'),'enter_probe':tr('小額試單', 'Probe'),'add':tr('加碼', 'Add'),'trim':tr('減碼', 'Reduce'),'reduce':tr('減碼', 'Reduce'),'exit':tr('退出', 'Exit'),'avoid':tr('避開', 'Avoid'),'hold':tr('持有', 'Hold')}
            for case in cases:
                st.write(tr('{0} · {1} · 第 {2} 版', '{0} · {1} · Version {2}').format(case.get('proxy', ''), actions.get(case.get('action'), case.get('action', '')), case['version']))
                st.write(case.get('action_reason',''))
                if case.get('scope_notice'):
                    st.caption(case['scope_notice'])
                st.caption(tr('下次覆核：', 'Next review: ')+_display_time(case.get('review_at')))
                history=condition_history(ledger,case['case_id'])
                checks=[r for r in history if r['version']==case['version']]
                results=checks[-1]['condition_results'] if checks else case.get('condition_results',[])
                states={r['condition_id']:r for r in results}
                rows=[]
                for condition in case.get('conditions',[]):
                    result=states.get(condition['id'],{})
                    rows.append({tr('條件', 'Condition'):condition['description'], tr('狀態', 'Status'):labels.get(result.get('status'),tr('待檢查', 'Pending')),
                        tr('最新數值', 'Latest value'):str((result.get('observation') or {}).get('value','—'))})
                if rows:
                    st.table(rows,alt=tr('本次投資建議的條件及最新觀測狀態', 'Investment conditions and latest observations'))
                for gap in case.get('unmonitorable_conditions',[]):
                    if isinstance(gap,dict):
                        st.caption(tr('需新證據重評：', 'New evidence needed for reassessment: ')+gap.get('description',''))
                        if gap.get('missing_data'):
                            st.caption(tr('所需證據：', 'Required evidence: ')+gap['missing_data'])
                    else:
                        st.caption(tr('需新證據重評：', 'New evidence needed for reassessment: ')+str(gap))
                versions=ledger.history(case['case_id'])
                if len(versions)>1:
                    st.table([{tr('版本', 'Version'):v['version'],tr('時間', 'Time'):_display_time(v['as_of']),tr('建議', 'Recommendation'):actions.get(v.get('action'),v.get('action')),
                        tr('理由', 'Rationale'):v.get('action_reason','')} for v in versions],alt=tr('條件觸發前後投資建議的修訂紀錄', 'Recommendation revisions before and after conditions triggered'))
            st.caption(tr('追蹤只更新研究判斷。實際檢查由研究服務執行；此畫面不會自行呼叫模型或下單。', 'Tracking updates the research assessment. The research service checks conditions. Viewing this page does not call a model or place an order.'))
