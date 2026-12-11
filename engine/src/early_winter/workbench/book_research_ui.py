"""Explicit book research controls; viewing a book never calls a model."""
from __future__ import annotations

from early_winter.workbench.i18n import tr

import sqlite3
import streamlit as st


def show_book_research(store, source_id, root, navigate, connection):
    from memory_training.book_research import cancel_run, list_runs, run_book_research, select_memories
    from .chat import ChatError

    with st.expander(tr('用本書研究獨立蠟燭圖策略', 'Research standalone candlestick strategies using this book'), expanded=False):
        st.write(tr('選取來源記憶，讓 Agent 蒸餾條件、提出獨立策略、執行回測，並把第一輪的開發期結果帶入下一輪。', 'Select source memories. The agent derives conditions, proposes standalone strategies, backtests them and uses first-round development results in the next round.'))
        st.caption(tr('本批範圍：QQQ 日線、只做多、無槓桿；收盤訊號於下一開盤成交，單邊成本 10 bps。歷史資料已參與研究，後段評估不代表全新樣本外證據。', 'This batch uses long-only, unlevered QQQ daily bars. Closing signals execute at the next open with a 10 bps one-way cost. Historical data informed development, so the later period is not a fresh out-of-sample test.'))
        runs = [run for run in list_runs(store) if run['source_id'] == source_id]
        for run in runs[:5]:
            with st.container(border=True):
                labels = {'complete':'已完成','running':'執行中／等待中','failed':'未完成','stale':'來源已修訂','deleted':'來源已刪除','cancelled':'已停止'}
                st.write(tr('{0} · {1} · {2} 個策略', '{0} · {1} · {2} strategies').format(run['run_id'], labels.get(run['status'], run['status']), len(run['strategies'])))
                if run.get('error'):
                    st.caption(run['error'])
                strategy_id = f"book-{run['run_id']}-{run['strategies'][0]['id']}" if run['strategies'] else None
                st.button(tr('查看策略與實驗', 'View strategies and experiments'), key=f"ew_book_result_{run['run_id']}", on_click=navigate,
                          args=('實驗整理',), kwargs={'library_view':'策略','ew_strategy_id':strategy_id})
                if run['status'] == 'running' and st.button(tr('停止本次研究', 'Stop this research run'), key=f"ew_cancel_book_{run['run_id']}"):
                    cancel_run(store, run['run_id'])
                    st.rerun()
        try:
            suggested = [m['id'] for m in select_memories(store, source_id)]
        except ValueError:
            suggested = []
        rows = [m for m in store.source_detail(source_id)['memories'] if m['status']=='active' and m['kind'] in ('source_excerpt','user_added')]
        names = {m['id']:f"#{m['id']} · {m.get('title') or m.get('locator') or '使用者補充'}" for m in rows}
        with st.form(f'ew_book_research_form_{source_id}'):
            selected = st.multiselect(tr('這一批閱讀的記憶（最多 5 條）', 'Memories to read (up to 5)'), list(names), default=suggested,
                                      format_func=names.get, max_selections=5, key=f'ew_research_memories_{source_id}')
            count = st.selectbox(tr('第一輪策略數', 'Number of first-round strategies'), [3,2,1], key=f'ew_research_count_{source_id}')
            rounds = st.selectbox(tr('研究輪數', 'Research rounds'), [2,1], key=f'ew_research_rounds_{source_id}',
                                 format_func=lambda n: tr('2 輪：初始策略＋依回饋生成 1 個修訂策略', '2 rounds: initial strategies plus one revision based on feedback') if n==2 else tr('1 輪：初始策略', '1 round: initial strategies'))
            st.caption(tr('每批最多 12 次模型請求，每次輸出最多 8192 tokens；只在按下開始後執行。無效回應、逾時或來源修訂會停止，不自動重送。', 'Up to 12 model requests per batch and 8,192 output tokens per request. Requests start when you select Start. Invalid responses, timeouts or changes to a source stop the batch without automatic retries.'))
            cap = 2.0 if connection[0]=='openai' and connection[1]=='gpt-6.1-sol' else None
            if cap:
                st.caption(tr('GPT-6.1 Sol 另設 2 美元的本機保守預估上限；實際帳單以服務商為準。', 'GPT-6.1 Sol has a conservative local estimate limit of US$2. The provider determines the actual charge.'))
            submitted = st.form_submit_button(tr('開始本批書籍研究', 'Start book research'), type='primary',
                disabled=not connection[3] or any(r['status']=='running' for r in runs))
        if not connection[3]:
            st.caption(tr('請先到「設定 → AI 與研究」配置連線，再開始研究；已有結果可直接查看。', 'Configure a connection in Settings → AI and research to start. Existing results are available to read.'))
        if submitted:
            try:
                with st.status(tr('正在研究書籍記憶', 'Researching book memories'), expanded=True) as status:
                    result = run_book_research(store, root, source_id, provider_id=connection[0], model=connection[1],
                        api_key=connection[2], memory_ids=selected, initial_candidates=count, rounds=rounds,
                        max_estimated_cost_usd=cap, progress=st.write)
                    status.update(label='研究已完成' if result['status']=='complete' else '研究已停止，已保存完成部分',
                                  state='complete' if result['status']=='complete' else 'error')
                st.session_state['ew_knowledge_notice'] = f"本批研究已保存：{result['run_id']}。可在實驗整理的策略頁查看。"
                st.rerun()
            except (ValueError, OSError, sqlite3.Error, ChatError) as error:
                st.error(str(error))
