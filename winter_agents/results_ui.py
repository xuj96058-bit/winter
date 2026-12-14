"""Topic-based, read-only access to saved Winter results and their versions."""
from difflib import unified_diff
import json
from urllib.parse import quote
import streamlit as st

from . import chat_ui
from .chat_ui import tr
from .department_results import STAGE_DEPARTMENT
from .result_sources_ui import DEPARTMENTS, show_calculation, show_department_sources, show_report_action


def _department(stage):
    return STAGE_DEPARTMENT.get(stage, "assistant")


def _body(artifact):
    return next((v for v in (artifact.get("markdown"), artifact.get("body"), artifact.get("summary"))
                 if isinstance(v, str) and v.strip()), "")


def _stages(job, department=None):
    return {step: obj for step, obj in (job.get("result") or {}).items()
            if isinstance(obj, dict) and step in STAGE_DEPARTMENT
            and (not department or _department(step) == department)}


def _label(job):
    stamp = (job.get("finished_at") or job.get("created_at") or "")[:16].replace("T", " ")
    return f"{job['question']} · {stamp} · {job['id'][-8:]}"


def _continue(cid, job_id):
    from early_winter.workbench.navigation import HOME, navigate_main
    navigate_main(HOME)
    st.query_params["conversation"] = cid
    st.session_state["winter_followup_result"] = (cid, job_id)
    st.session_state.pop("winter_followup_archive", None)


def _continue_archive(record):
    from early_winter.workbench.navigation import HOME, navigate_main
    navigate_main(HOME)
    if record.get("conversation_id"):
        st.query_params["conversation"] = record["conversation_id"]
    else:
        st.query_params.pop("conversation", None)
    st.session_state.pop("winter_followup_result", None)
    st.session_state["winter_followup_archive"] = (record["id"], record["title"])


def _evidence(artifact, key):
    show_department_sources(artifact, key)
    refs = artifact.get("department_references") or []
    evidence = []
    for i, source in enumerate(artifact.get("evidence") or []):
        if not isinstance(source, dict) or not source or source in refs:
            continue
        identifier = source.get("id") or source.get("evidence_id") or source.get("source_id") or source.get("doc_id")
        evidence.append({**source, "id": str(identifier or f"S{i+1}")})
    if evidence:
        with st.expander(tr("原始證據", "Original evidence")):
            for i, group in enumerate(chat_ui._source_documents(evidence)):
                chat_ui._show_document(group, f"{key}-{i}")
                for source in group:
                    version = source.get("version") or source.get("sha256") or source.get("source_sha256") or source.get("document_sha256")
                    if version:
                        st.caption(tr("來源版本", "Source version") + " · " + str(version))
                    if source.get("page"):
                        st.caption(tr("頁碼", "Page") + " · " + str(source["page"]))

def _historical_data(artifact, key):
    import pandas as pd
    for name, label in (("checks", tr("獨立風控複核", "Independent risk checks")),
                        ("windows", tr("不同期間及成本的結果", "Period and cost comparison"))):
        if isinstance(artifact.get(name), list) and artifact[name]:
            st.caption(label)
            st.dataframe(artifact[name], hide_index=True)
    periods = {name: artifact[name] for name in ("holdout", "train", "full")
               if isinstance(artifact.get(name), dict) and artifact[name].get("nav")}
    periods.update({name: run for name, run in (artifact.get("strategies") or {}).items()
                    if isinstance(run, dict) and run.get("nav")} if isinstance(artifact.get("strategies"), dict) else {})
    if not periods:
        return
    labels = {"holdout": tr("樣本外", "Holdout"), "train": tr("訓練期", "Training"), "full": tr("全期", "Full period")}
    choice = st.selectbox(tr("淨值與歷史成交", "Net asset values and historical fills"), list(periods),
                          format_func=lambda name:labels.get(name, name), key=key + "-period")
    run = periods[choice]
    series = pd.DataFrame(run["nav"])
    columns = [field for field in ("strategy", "nav", "benchmark") if field in series]
    if "date" in series and columns:
        st.line_chart(series, x="date", y=columns, y_label=tr("淨資產", "Net asset value"),
                      alt=tr("此版本所選期間的歷史淨值", "Historical net asset values for the selected version and period"))
    fills = run.get("fills") or []
    if fills:
        with st.expander(tr(f"歷史成交（{len(fills)} 筆）", f"Historical fills ({len(fills)})")):
            st.dataframe(fills, hide_index=True)


def _stage_result(stage, artifact, key, heading=None):
    dept = DEPARTMENTS[_department(stage)]
    st.subheader(heading or tr(*dept), anchor=False)
    version = artifact.get("revision_id") or artifact.get("id") or artifact.get("version")
    if version:
        st.caption(tr("成果版本", "Result version") + " · " + str(version))
    prose = _body(artifact)
    if prose:
        st.markdown(prose)
    show_report_action(artifact, key)
    show_calculation(artifact)
    _historical_data(artifact, key)
    _evidence(artifact, key)
    displayed = {"evidence", "department_references", "body", "markdown", "summary"}
    if artifact.get("type") == "department_analysis":
        displayed.update(("detail", "inputs"))
    fields = {k:v for k,v in artifact.items() if k not in displayed}
    if fields:
        with st.expander(tr("規則、數據與紀錄", "Rules, data and records"), expanded=not prose):
            st.json(fields, expanded=False)


def _comparison(previous, current, department):
    def lines(job):
        rows = [job["question"], str(job.get("as_of") or "")]
        for step, artifact in _stages(job, department).items():
            rows.extend((step, *_body(artifact).splitlines()))
            for field, value in artifact.items():
                if field not in {"markdown","body","summary","department_references","evidence"}:
                    rows.append(field + " = " + json.dumps(value, ensure_ascii=False, sort_keys=True))
            for source in artifact.get("department_references", []):
                rows.append("  ".join(str(source.get(k) or "") for k in ("department","id","version","usage")))
            for source in artifact.get("evidence") or []:
                if isinstance(source, dict):
                    rows.append("  ".join(str(source.get(k) or "") for k in
                                         ("id", "title", "url", "date", "version", "document_sha256", "sha256")))
        return rows
    _show_diff(lines(previous), lines(current), previous["id"], current["id"])


def _show_diff(before, after, previous, current):
    changes = "\n".join(unified_diff(before, after, previous, current, lineterm=""))
    if changes:
        st.code(changes[:100000], language="diff", wrap_lines=True)
        if len(changes) > 100000:
            st.download_button(tr("下載完整差異", "Download the full comparison"), changes, file_name="comparison.diff",
                               mime="text/plain", on_click="ignore")
    else:
        st.caption(tr("兩次保存的結論與資料相同。", "The saved findings and data match."))


def show_tasks():
    topics = chat_ui._conversation_labels(chat_ui._api("/api/v1/conversations"))
    search = st.text_input(tr("搜尋研究題目", "Search research topics"), type="search", placeholder=tr("題目關鍵字", "Topic keywords"), key="winter_topic_search").strip().casefold()
    visible = {cid:title for cid,title in topics.items() if not search or search in title.casefold()}
    if not visible:
        st.info(tr("沒有符合的研究題目。", "No matching research topics."))
        return
    cid = st.selectbox(tr("研究題目", "Research topic"), list(visible), format_func=visible.get,
                       key="winter_result_topic")
    jobs = chat_ui._api(f"/api/v1/conversations/{cid}/jobs")
    departments = {name for job in jobs for name in map(_department, _stages(job))}
    options = {None:tr("全部部門", "All departments"),
               **{name:tr(*labels) for name,labels in DEPARTMENTS.items() if name in departments}}
    department = st.selectbox(tr("成果部門", "Department"), list(options), format_func=options.get, key="winter_result_dept")
    records = {j["id"]:j for j in jobs if _stages(j, department)}
    if not records:
        st.info(tr("此題目尚無可查看的部門成果。", "This topic has no saved department results yet."))
        return
    job_id = st.selectbox(tr("任務與版本", "Task and version"), list(records),
                          format_func=lambda k:_label(records[k]), key="winter_result_job")
    job = records[job_id]
    st.caption(" · ".join(filter(None, (chat_ui._label(chat_ui.STATE, job["status"]), job.get("as_of")))))
    if job["status"] == "completed":
        st.button(tr("從這個版本繼續問助手", "Ask a follow-up from this version"), key="winter_result_continue",
                  icon=":material/chat:", on_click=_continue, args=(cid, job_id))
    if budget := job.get("research_budget"):
        with st.expander(tr("任務研究預算", "Task research budget")):
            st.write(tr("任務上限", "Task limit") + f" · US${budget['limit_usd']:g}")
            st.write(tr("餘額", "Remaining") + f" · US${budget['remaining_usd']:g}")
            if budget.get("stages"):
                st.dataframe(budget["stages"], hide_index=True)
    for step, artifact in _stages(job, department).items():
        _stage_result(step, artifact, f"topic-{job_id}-{step}")
    alternatives = [k for k in records if k != job_id]
    if alternatives:
        with st.expander(tr("比較同一題目的版本", "Compare versions of this topic"), on_change="rerun") as panel:
            if panel.open:
                previous = st.selectbox(tr("比較版本", "Comparison version"), alternatives,
                                        format_func=lambda k:_label(records[k]), key="winter_comparison_version")
                _comparison(records[previous], job, department)


def _archive_viewers():
    from early_winter.workbench.navigation import DEPARTMENT_LABELS, navigation_label
    # Existing specialized viewers retain their exact-version, date and data connections.
    groups = {
        "news": ("實時新聞", "研究閱讀", "每日簡報"),
        "research": ("報告展示", "每週市場研報", "跨新聞研究", "新聞查詢", "研究假設", "公告事件研究",
                     "跨文件複核", "宏觀與資金流", "研報數字複核", "圖表庫", "板塊機會", "投資分析"),
        "strategy": ("策略版本", "中文策略草稿", "Vibe 因子研究", "長期因子比較", "擴充因子資料",
                     "因子失效監測", "Qlib 分段與成本比較", "NDx 本機研究", "樣本外驗證", "策略比較",
                     "總覽與圖表", "實驗整理", "回撤反查", "期權情境", "策略待辦", "模擬策略提案"),
        "risk": ("研究報告與組合風險", "組合風險與債券", "直接與間接持股", "長期風控複核", "策略審批"),
        "execution": ("本機模擬帳本", "行情與執行", "策略執行", "交易日誌與影子策略", "出入金績效", "歷史示範"),
    }
    department = st.selectbox(tr("成果所屬部門", "Archive department"), list(groups),
                              format_func=lambda d:tr(*DEPARTMENTS[d]), key="winter_archive_dept")
    page = st.selectbox(tr("成果類別", "Archive collection"), groups[department],
                        format_func=lambda p:navigation_label(DEPARTMENT_LABELS.get(p,p)), key="winter_archive_page")
    st.button(tr("開啟成果與紀錄", "Open results and records"), on_click=st.session_state.update,
              kwargs={"workspace":page}, key="winter_archive_open")
    if department == "research":
        st.link_button(tr("已匯出的研報與原文", "Exported reports and originals"), chat_ui.BASE + "/archive")


def show_archives(fixed_department=None):
    base = "/api/v1/research/archives"
    rows = chat_ui._api(base)
    query = st.text_input(tr("搜尋封存題目", "Search the archive"), key="winter_archive_search", placeholder=tr("封存題目關鍵字", "Archive keywords"), type="search").strip().casefold()
    if fixed_department:
        department = DEPARTMENTS[fixed_department][0]
    else:
        departments = sorted({r["department"] for r in rows})
        department = st.selectbox(tr("篩選部門", "Filter by department"), ["", *departments],
                                  format_func=lambda d:d or tr("全部部門", "All departments"), key="winter_archive_filter")
    matches = {r["id"]:r for r in rows if (not department or r["department"] == department)
               and query in " ".join(str(r.get(k) or "") for k in ("title","id","kind","department","as_of")).casefold()}
    if matches:
        selected = st.selectbox(tr("已保存成果", "Saved result"), list(matches),
                                format_func=lambda k:" · ".join(str(matches[k].get(f) or "") for f in ("title","kind","as_of")),
                                key="winter_archived_result")
        record = chat_ui._api(base + "/" + quote(selected, safe=""))
        if record and record.get("id") == selected:
            st.subheader(record["title"], anchor=False)
            st.caption(" · ".join(str(record[k]) for k in ("department","kind","as_of","revision") if record.get(k)))
            if record.get("summary"):
                st.write(record["summary"])
            _evidence(record, "archive-" + selected)
            if record.get("detail"):
                with st.expander(tr("完整成果", "Full result")):
                    if isinstance(record["detail"], str):
                        st.text(record["detail"])
                    elif isinstance(record["detail"], dict) and isinstance(record["detail"].get("markdown"), str):
                        st.markdown(record["detail"]["markdown"])
                        metadata = {k:v for k,v in record["detail"].items() if k != "markdown"}
                        if metadata:
                            st.json(metadata, expanded=False)
                    else:
                        st.json(record["detail"], expanded=False)
            st.button(tr("從這份封存成果繼續問助手", "Ask a follow-up from this archive record"),
                      key="winter_archive_continue", on_click=_continue_archive, args=(record,))
            candidates = {r["id"]:r for r in rows if r["id"] != selected and r["kind"] == record["kind"]
                          and r["department"] == record["department"]}
            if candidates:
                with st.expander(tr("比較同類封存成果", "Compare archived results of this kind"), on_change="rerun") as panel:
                    if panel.open:
                        previous = st.selectbox(tr("對照成果", "Compare with"), list(candidates),
                            format_func=lambda k:" · ".join(str(candidates[k].get(f) or "") for f in
                                                            ("title", "as_of", "revision")), key="winter_archive_compare")
                        other = chat_ui._api(base + "/" + quote(previous, safe=""))
                        if other and other.get("id") == previous:
                            def archive_lines(row):
                                return json.dumps({k:row.get(k) for k in ("title","as_of","revision","summary","detail","evidence")},
                                                  ensure_ascii=False, sort_keys=True, indent=2).splitlines()
                            _show_diff(archive_lines(other), archive_lines(record), previous, selected)
                        else:
                            st.info(tr("這個版本目前無法讀取。", "This saved version is unavailable."))
        else:
            st.info(tr("這個版本目前無法讀取。", "This saved version is unavailable."))
    else:
        st.info(tr("沒有符合的封存成果。", "No matching archived results."))
    if not fixed_department:
        with st.expander(tr("開啟專用圖表與歷史工具", "Specialized charts and historical tools"), on_change="rerun") as old:
            if old.open:
                _archive_viewers()


def show_department_results(department):
    prefix = "dept-results-" + department
    modes = {"questions": tr("助手問答", "Assistant questions"), "archives": tr("部門封存", "Department archive")}
    mode = st.segmented_control(tr("成果來源", "Result source"), list(modes), format_func=modes.get,
                                default="questions", required=True, key=prefix + "-mode")
    if mode == "archives":
        show_archives(fixed_department=department)
        return
    rows = chat_ui._api("/api/v1/research/assistant-results?department=" + department)
    query = st.text_input(tr("搜尋問題或對話名稱", "Search questions or conversation titles"),
                          type="search", placeholder=tr("輸入問題或對話關鍵字", "Question or conversation keywords"), key=prefix + "-search").strip().casefold()
    matches = {r["id"]: r for r in rows if query in (r["question"] + " " + r["topic"]).casefold()}
    if not matches:
        st.info(tr("沒有符合的助手問答。", "No matching assistant questions.") if query else
                tr("助手目前未有這個部門的問答紀錄。你可以切換到「部門封存」查看獨立保存的研究。",
                   "There are no assistant answers for this department yet. Open the department archive for separately saved studies."))
        return
    selected = st.selectbox(tr(f"選擇問題（{len(matches)} 筆）", f"Select a question ({len(matches)})"), list(matches),
                            format_func=lambda k: _label(matches[k]), key=prefix + "-job")
    job = chat_ui._api("/api/v1/jobs/" + selected)
    if not job or job.get("id") != selected:
        st.info(tr("這個問答版本目前無法讀取。", "This version of the answer is unavailable."))
        return
    st.caption(tr("原對話", "Original conversation") + " · " + matches[selected]["topic"] + " · " +
               chat_ui._label(chat_ui.STATE, job["status"]))
    for step in matches[selected]["stages"]:
        artifact = (job.get("result") or {}).get(step)
        if isinstance(artifact, str):
            st.markdown(artifact)
        elif isinstance(artifact, dict):
            heading = {"a1": tr("研究結論", "Research findings"), "a3": tr("策略研究結果", "Strategy findings"),
                       "strategy_draft": tr("策略草稿", "Strategy draft"), "chat": tr("助手答覆", "Assistant answer")}
            _stage_result(step, artifact, f"{prefix}-{selected}-{step}", heading=heading.get(step))
    if job["status"] == "completed":
        st.button(tr("從這個答案繼續問助手", "Ask a follow-up from this answer"), icon=":material/chat:",
                  key=prefix + "-continue", on_click=_continue, args=(job["conversation_id"], selected))


def show_results():
    modes = {"topics":tr("研究題目", "Research topics"), "archive":tr("部門封存成果", "Department archives"),
             "exam":tr("研究評估", "Research evaluation")}
    mode = st.segmented_control(tr("成果來源", "Results"), list(modes), format_func=modes.get,
                                default="topics", required=True, key="winter_results_mode", label_visibility="collapsed")
    if mode == "topics":
        show_tasks()
    elif mode == "exam":
        from .research_exam_ui import show_exam
        show_exam()
    else:
        show_archives()
