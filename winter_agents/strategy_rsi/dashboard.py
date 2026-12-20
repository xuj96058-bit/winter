"""Read-only CEO projection. Do not surface unapproved experiments as findings."""
from contextlib import closing
import sqlite3

from . import sources


def snapshot():
    path=sources.root()/"research.sqlite3"
    if not path.is_file():
        return dict(active=0,paused=0,reliable=0,latest=None)
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.5)) as db:
        active,paused,passed=db.execute("""SELECT count(*) FILTER (WHERE state IN ('ready','running')),
            count(*) FILTER (WHERE state='paused'), count(*) FILTER (WHERE state='completed' AND result='passed')
            FROM tasks""").fetchone()
        row=db.execute("""SELECT id,phase,stage,limit_n FROM tasks WHERE state IN ('ready','running','paused')
                       OR (state='completed' AND result='passed')
                       ORDER BY CASE WHEN state IN ('running','ready') THEN 0 WHEN state='paused' THEN 1 ELSE 2 END,
                       updated DESC,rowid DESC LIMIT 1""").fetchone()
        result=dict(active=active,paused=paused,reliable=passed,latest=row)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='cr_fusion_projects'").fetchone():
            mission=db.execute("""SELECT p.state,p.phase,p.note,p.heartbeat,
                (SELECT COUNT(*) FROM cr_fusion_topics t WHERE t.project=p.id AND t.state='completed'),
                (SELECT COUNT(DISTINCT branch) FROM cr_fusion_topics t WHERE t.project=p.id AND t.state='completed')
                FROM cr_fusion_projects p ORDER BY created DESC,rowid DESC LIMIT 1""").fetchone()
            if mission:result["fusion"]=mission
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='cr_fusion_decisions'").fetchone():
            inquiry=db.execute("""SELECT
                (SELECT count(*) FROM cr_fusion_observations o WHERE o.campaign=d.campaign),
                (SELECT count(*) FROM cr_fusion_lessons m WHERE m.campaign=d.campaign)
                FROM cr_fusion_decisions d ORDER BY rowid DESC LIMIT 1""").fetchone()
            if inquiry:result["inquiry"]=inquiry
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='cr_control'").fetchone():
            control=db.execute("SELECT phase,intent,detail FROM cr_control WHERE id=1").fetchone()
            if control and control[1]!="off":
                result["continuous"]=control
        return result


def render():
    import streamlit as st
    from early_winter.workbench.i18n import tr
    from .navigation import stage
    try:
        stats=snapshot()
    except (OSError,sqlite3.Error):
        st.caption(tr("自主研究狀態暫時不可讀。","Research status unavailable."))
        return
    latest=stats["latest"]
    with st.container(border=True,gap="xsmall"):
        with st.container(horizontal=True,vertical_alignment="center",horizontal_alignment="distribute"):
            st.markdown(tr("**自主策略研究**","**Autonomous strategy research**"))
            if st.button(tr("長期研究控制台","Continuous research"),icon=":material/biotech:",key="ceo-continuous"):
                from early_winter.workbench.navigation import navigate_main
                navigate_main("策略開發部")
                st.query_params.pop("research",None)
                st.session_state["department-strategy-section"]="continuous"
                st.rerun()
            if st.button(tr("進入研究室","Open research"),icon=":material/science:",key="ceo-strategy-rsi"):
                stage(rid=latest[0] if latest else None)
                st.rerun()
        st.caption(tr(f"進行中 {stats['active']} · 暫停 {stats['paused']} · 通過研究門檻 {stats['reliable']} · 無下單權限",
                      f"Active {stats['active']} · Paused {stats['paused']} · Passed {stats['reliable']} · No orders"))
        if stats.get("fusion"):
            import time
            phase,status,note,at,done,num=stats["fusion"]
            alert=phase in ("run","pause","stopping") and time.time()-at>130
            msg="心跳中斷" if alert else {"budget":"等候額度","research":"研究中","finished":"已結束","paused":"暫停"}.get(status,"開發研究")
            if stats.get("inquiry"):
                iterations,claims=stats["inquiry"]
                st.text(tr(f"自主研究複盤 · 完成 {iterations} 題 · {claims} 條研究記憶",f"Research review · {iterations} experiments · {claims} observations"))
                st.caption(tr("僅供開發研究，沒有交易權限。","Development research only. No trading permission."))
            st.text(tr(f"原融合研究 · {msg} · 完成 {done} 題 · {num} 種假設",f"Original fusion study · {done} complete · {num} hypotheses"))
            st.caption(note[:160])
            if st.button(tr("美股融合研究","US fusion lab"),key="ceo-fusion"):
                from early_winter.workbench.navigation import navigate_main
                navigate_main("策略開發部")
                st.query_params.pop("research",None)
                st.session_state["department-strategy-section"]="continuous"
                st.session_state["cr_page"]="fusion"
                st.rerun()
        if stats.get("continuous"):
            from ..continuous.ui import PHASE
            phase,intent,detail=stats["continuous"]
            st.text(tr("美股長期研究 · "+PHASE.get(phase,phase),"US continuous research · "+phase))
            if detail:
                st.caption(detail[:160])
        if latest and (stats["active"] or stats["paused"]):
            st.progress(min(1,latest[2]/latest[3]),text=f"{latest[1]} · {latest[2]}/{latest[3]}")
