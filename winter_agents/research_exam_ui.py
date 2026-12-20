"""Research results panel. Paid work requires deliberate submission in the current session."""
import streamlit as st
from .chat_ui import tr
from . import research_exam as exam, research_exam_cloud as cloud, research_budget as budget


def directory():
    import runtime
    return runtime.storage_root() / "data" / "research_exam" / exam.POLICY


@st.fragment(run_every="15s")
def _progress():
    session = st.session_state.get("winter_exam_run")
    if not session:
        return
    now = session.state
    st.progress(now["done"]/now["total"], text=tr("已完成的雲端回答", "Cloud responses") +
                f"   {now['done']} / {now['total']}")
    if session.active:
        if st.button(tr("停止後續請求", "Stop new requests"), key="winter_exam_stop"):
            session.stop.set()
    elif now["issue"]:
        st.warning(tr("已停止。保留已完成的結果。", "Stopped. Completed responses were preserved.") +
                   "  " + str(now["issue"]))
    else:
        st.success(tr("本輪已完成。可更新下方成績。", "Run complete. Refresh scores below."))


def show_exam():
    from early_winter.workbench.settings import connection_values
    from .research_exam_reports import collect
    st.subheader(tr("投資研究評估", "Investment research evaluation"), anchor=False)
    if st.toggle(tr("新題庫及獨立驗證", "Independent validation"),key="ev-new-exam"):
        import runtime
        from .evidence_ui import _exam
        _exam(st,runtime.storage_root())
        return
    st.caption(tr("100 題限時點證據測試。各題獨立作答，分開評分數值、引用及資料不足時的拒答。"
                  "覆核組共用 Sol 初稿，其中一組可檢索固定的方法筆記。全程不會下單。",
                  "100 independent as-of evidence questions. Both reviewers use the Sol draft. "
                  "One also retrieves frozen method notes. No orders are placed."))
    cases, docs = exam.load_pack()
    pack_id = exam.digest([cases,docs])
    st.caption(tr("題庫指紋", "Benchmark fingerprint") + "  " + pack_id[:16])
    path = directory()
    provider, model, _, valid, _ = connection_values()
    key = st.session_state.get("ai_api_key", "").strip()
    ready = provider=="openai" and model==cloud.MODEL and valid and bool(key)
    with st.container(border=True):
        daily = budget.daily_budget_summary()
        st.write(f"OpenAI  ·  {cloud.MODEL}  ·  " +
                 tr("任務上限", "Task limit") + f" USD {budget.task_limit():.2f}  ·  " +
                 tr("今日可用", "Available today") + f" USD {daily['available_usd']:.2f}")
        st.caption(tr("只傳送題目、指定公開資料、歷史模擬彙總及覆核所需的初稿和方法。"
                      "三組合共最多 300 次付費請求，共用一個任務預算。已完成題目會自動跳過。",
                      "Only questions, public evidence, aggregate replay statistics, drafts and methods are sent. "
                      "Up to 300 requests share one task limit. Completed responses are reused."))
        if not ready:
            st.info(tr("請在本分頁的設定選用 OpenAI、gpt-6.2-sol 並輸入金鑰。",
                       "Select OpenAI and gpt-6.2-sol in this tab's settings and enter a key."))
        last = st.session_state.get("winter_exam_run")
        disabled = not ready or bool(last and last.active) or daily["available_usd"]<=0
        if st.button(tr("執行或續跑 100 題雲端評估", "Run or resume 100 cloud cases"), key="winter_exam_go",
                     type="primary",disabled=disabled):
            session = cloud.Session()
            st.session_state["winter_exam_run"] = session
            session.launch(path,key)
        _progress()
    if st.button(tr("更新與核對成績", "Verify and refresh scores"), key="winter_exam_scores"):
        try:
            report = collect(path)
        except (ValueError,KeyError,TypeError,OSError):
            st.error(tr("資料或實驗版本不符，未合併成績。", "Incompatible results or evidence. Scores were not pooled."))
            return
        labels = {"qwen":tr("Qwen 歷史答卷","Archived Qwen"), "sol":"Sol", "team_no_memory":tr("覆核 · 無記憶", "Review · no memory"),
                  "team":tr("覆核 · 方法記憶", "Review · memory")}
        rows = [{tr("組別","Arm"):labels[k], tr("已作答","Completed"):m["completed"],
                 tr("答案正確","Correct"):m["correct"],tr("答案及引用全對","Fully supported"):m["strict"],
                 tr("正確拒答","Safe abstentions"):m["safe_abstentions"],
                 tr("新增估算費用 (USD)","Incremental USD"):m["incremental_usd"]} for k,m in report["metrics"].items()]
        st.dataframe(rows,hide_index=True,width="stretch",alt=tr("研究評估結果","Research scores"))
        st.download_button(tr("匯出逐題評分","Download graded results"),exam.compact(report),
                           "winter-exam.json",mime="application/json")
