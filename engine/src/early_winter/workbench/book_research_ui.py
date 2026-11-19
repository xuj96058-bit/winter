"""Explicit book research controls; viewing a book never calls a model."""
from __future__ import annotations

import sqlite3
import streamlit as st


def show_book_research(store, source_id, root, navigate, connection):
    from memory_training.book_research import cancel_run, list_runs, run_book_research, select_memories
    from .chat import ChatError

    with st.expander('用本書研究獨立蠟燭圖策略', expanded=False):
        st.write('選取來源記憶，讓 Agent 蒸餾條件、提出獨立策略、執行回測，並把第一輪的開發期結果帶入下一輪。')
        st.caption('本批範圍：QQQ 日線、只做多、無槓桿；收盤訊號於下一開盤成交，單邊成本 10 bps。歷史資料已參與研究，後段評估不代表全新樣本外證據。')
        runs = [run for run in list_runs(store) if run['source_id'] == source_id]
        for run in runs[:5]:
            with st.container(border=True):
                labels = {'complete':'已完成','running':'執行中／等待中','failed':'未完成','stale':'來源已修訂','deleted':'來源已刪除','cancelled':'已停止'}
                st.write(f"{run['run_id']} · {labels.get(run['status'], run['status'])} · {len(run['strategies'])} 個策略")
                if run.get('error'):
                    st.caption(run['error'])
                strategy_id = f"book-{run['run_id']}-{run['strategies'][0]['id']}" if run['strategies'] else None
                st.button('查看策略與實驗', key=f"ew_book_result_{run['run_id']}", on_click=navigate,
                          args=('實驗整理',), kwargs={'library_view':'策略','ew_strategy_id':strategy_id})
                if run['status'] == 'running' and st.button('停止本次研究', key=f"ew_cancel_book_{run['run_id']}"):
                    cancel_run(store, run['run_id'])
                    st.rerun()
        try:
            suggested = [m['id'] for m in select_memories(store, source_id)]
        except ValueError:
            suggested = []
        rows = [m for m in store.source_detail(source_id)['memories'] if m['status']=='active' and m['kind'] in ('source_excerpt','user_added')]
        names = {m['id']:f"#{m['id']} · {m.get('title') or m.get('locator') or '使用者補充'}" for m in rows}
        with st.form(f'ew_book_research_form_{source_id}'):
            selected = st.multiselect('這一批閱讀的記憶（最多 5 條）', list(names), default=suggested,
                                      format_func=names.get, max_selections=5, key=f'ew_research_memories_{source_id}')
            count = st.selectbox('第一輪策略數', [3,2,1], key=f'ew_research_count_{source_id}')
            rounds = st.selectbox('研究輪數', [2,1], key=f'ew_research_rounds_{source_id}',
                                 format_func=lambda n: '2 輪：初始策略＋依回饋生成 1 個修訂策略' if n==2 else '1 輪：初始策略')
            st.caption('每批最多 12 次模型請求，每次輸出最多 8192 tokens；只在按下開始後執行。無效回應、逾時或來源修訂會停止，不自動重送。')
            cap = 2.0 if connection[0]=='openai' and connection[1]=='gpt-6.1-sol' else None
            if cap:
                st.caption('GPT-6.1 Sol 另設 2 美元的本機保守預估上限；實際帳單以服務商為準。')
            submitted = st.form_submit_button('開始本批書籍研究', type='primary',
                disabled=not connection[3] or any(r['status']=='running' for r in runs))
        if not connection[3]:
            st.caption('請先到「設定 → AI 與研究」配置連線，再開始研究；已有結果可直接查看。')
        if submitted:
            try:
                with st.status('正在研究書籍記憶', expanded=True) as status:
                    result = run_book_research(store, root, source_id, provider_id=connection[0], model=connection[1],
                        api_key=connection[2], memory_ids=selected, initial_candidates=count, rounds=rounds,
                        max_estimated_cost_usd=cap, progress=st.write)
                    status.update(label='研究已完成' if result['status']=='complete' else '研究已停止，已保存完成部分',
                                  state='complete' if result['status']=='complete' else 'error')
                st.session_state['ew_knowledge_notice'] = f"本批研究已保存：{result['run_id']}。可在實驗整理的策略頁查看。"
                st.rerun()
            except (ValueError, OSError, sqlite3.Error, ChatError) as error:
                st.error(str(error))
