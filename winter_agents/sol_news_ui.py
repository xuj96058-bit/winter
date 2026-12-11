"""Launch the historical news comparison from the active Winter workbench session."""
import streamlit as st
from .chat_ui import tr


def render():
    from early_winter.workbench.settings import connection_values
    from . import sol_news_job
    provider, model, _, valid, _ = connection_values()
    key = st.session_state.get("ai_api_key", "")
    with st.container(border=True):
        st.subheader(tr("2025 上半年新聞策略對照", "2025 H1 news strategy comparison"), anchor=False)
        st.caption(tr("GPT-6.2 Sol 與已保存的 Qwen 回測各用 10 萬美元，沿用同一批新聞、行情及風控，以歷史價格成交。本次 GPT API 費用按量計算，沒有任務費用上限。",
                      "GPT-6.2 Sol and the saved Qwen run each start with USD 100,000 using identical historical news, prices and risk settings. This replay bills GPT API usage without a task spending cap."))
        job = sol_news_job.job_status()
        if job.get("status") == "completed":
            account = job["account"]
            st.success(tr(f"回放完成，期末淨值 US${account['ending_equity']:,.2f}，共 {account['fills']} 筆成交。",
                          f"Replay complete. Ending equity US${account['ending_equity']:,.2f} with {account['fills']} fills."))
            return
        if job.get("status") == "failed":
            st.error(tr("上次回放停在已保存的進度。", "The previous replay stopped at its saved checkpoint.") + " " + job.get("error",""))
        if job.get("status") == "running":
            st.caption(tr("正在回放。已有成交和已完成的模型回覆會保存。", "Replaying. Completed decisions and fills are retained."))
        # The research dropdown can reset independently of a persisted password widget.
        # This run has an explicit OpenAI-only destination and fixed model.
        openai_selected = valid and provider == "openai" and model == sol_news_job.MODEL
        project_key = isinstance(key, str) and key.startswith(("sk-proj-", "sk-svcacct-"))
        ready = bool(key) and (openai_selected or project_key)
        if not ready:
            st.caption(tr("在上方選擇 OpenAI 與 gpt-6.2-sol，並在目前工作階段套用 Key。", "Select OpenAI and gpt-6.2-sol above and apply a key to this session."))
        if st.button(tr("執行 GPT 新聞歷史回測", "Run GPT historical news replay"),
                     key="winter_run_sol_h1", disabled=not ready):
            try:
                sol_news_job.launch(key)
                st.success(tr("已提交本地回放。", "Local replay submitted."))
            except (OSError, ValueError):
                st.error(tr("無法從目前工作階段啟動回放。", "Could not start the replay from the current session."))
