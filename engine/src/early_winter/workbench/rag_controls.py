"""Shared retrieval choices and readable receipts for the research workspace."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3

import streamlit as st

from .i18n import tr


def retrieval_choice(key, *, label=None):
    if label is None:
        label = tr("知識搜尋方式", "Knowledge search method")
    labels = {"auto": tr("使用已設定方式", "Use configured method"), "hybrid": tr("語意＋關鍵詞", "Semantic and keyword search"), "bm25": tr("關鍵詞（比較基準）", "Keyword search (benchmark)")}
    choice = st.segmented_control(label, list(labels), format_func=labels.get,
                                  default="auto", key=key)
    if choice in (None, "auto"):
        choice = st.session_state.get("ew_retrieval_default", "auto")
    return None if choice == "auto" else choice


def retrieval_receipt(context):
    diagnostics = context.get("retrieval_diagnostics", context.get("diagnostics", {}))
    effective = diagnostics.get("effective_mode", diagnostics.get("mode", ""))
    algorithm = str(diagnostics.get("algorithm", ""))
    if effective == "hybrid" or "hybrid" in algorithm:
        st.caption(tr("本次搜尋：語意向量與關鍵詞混合檢索。相關性仍需連同原文核對。", "This search combined semantic vectors and keywords. Check relevance against the original text."))
    elif effective == "bm25" or "bm25" in algorithm:
        st.caption(tr("本次搜尋：關鍵詞與中英文概念檢索。", "This search used keywords and concepts in Chinese and English."))
    reason = diagnostics.get("fallback_reason")
    if reason:
        st.info(tr("本次語意搜尋未能使用，已改用關鍵詞搜尋；原文與來源限制仍然有效。", "Semantic search was unavailable, so keyword search was used. The original source restrictions still apply."))
    return diagnostics


def evidence_receipt(assessment, validation=None):
    """Explain checks without presenting heuristic matches as proven answers."""
    if not isinstance(assessment, dict):
        return
    labels = {"supported": tr("找到相關證據，仍需核對結論。", "Relevant evidence found. Check the conclusion against the sources."), "partial": tr("目前資料只能支持部分問題。", "The available material supports only part of the question."),
              "insufficient": tr("目前交付的資料不足以直接回答。", "The retrieved material is insufficient for a direct answer."), "uncertain": tr("已取回候選資料，是否足以回答仍需核對。", "Potential sources were retrieved. Check whether they answer the question.")}
    label = labels.get(assessment.get("status"))
    if label:
        st.caption(tr("證據檢查：", "Evidence check: ") + label)
    gaps = assessment.get("gaps", [])
    if gaps or validation:
        with st.expander(tr("證據與回答檢查", "Evidence and answer checks")):
            for gap in gaps[:5]:
                if isinstance(gap, dict) and isinstance(gap.get("message"), str):
                    st.text(gap["message"][:500])
            if isinstance(validation, dict) and validation.get("issues"):
                codes = {item.get("code") for item in validation["issues"] if isinstance(item, dict)}
                if codes <= {"missing_citations", "required_exact_quote_missing"}:
                    st.warning(tr("這則回答沒有提供足以核對的引用或所要求的逐字原文；請查看缺口說明。單純說明證據不足，不一定需要引用。", "The answer lacks verifiable citations or the requested exact quotation. Review the evidence gaps. A statement of insufficient evidence may not need a citation."))
                else:
                    st.warning(tr("這則回答的引用或逐字引文有項目未通過核對，請先查看原文；不要把標示的引文直接當作作者原話。", "Some citations or quotations failed verification. Check the source before attributing quoted words to the author."))
            elif isinstance(validation, dict) and validation.get("citation_memory_ids"):
                st.caption(tr("引用形式已核對；這不表示結論已獲原文語義支持。", "Citation formatting passed. Check the source to see whether it supports the conclusion."))
            st.caption(tr("本機檢查用於找出缺口，沒有把相似度當作答案正確率。", "Local checks identify gaps. Similarity scores do not measure answer accuracy."))


def research_receipt(payload, *, knowledge_db_path=None):
    receipt = payload.get("knowledge_retrieval") or {}
    if not receipt:
        return
    if knowledge_db_path is not None:
        from early_winter.research_knowledge import validate_research_receipt
        try:
            valid = validate_research_receipt(receipt, knowledge_db_path=knowledge_db_path)
        except (OSError, ValueError, sqlite3.Error):
            valid = False
        if not valid:
            st.warning(tr("這個版本的知識來源已變更、移除或目前無法驗證。以下僅保留歷史引用編號；重新分析前須重新檢索。", "These sources have changed, were removed or cannot be verified. Only historical reference IDs are shown. Retrieve current evidence before repeating the analysis."))
        else:
            st.caption(tr("本次知識引用的來源與版本已核對，仍然有效。", "The sources and versions cited here have been verified and remain current."))
    retrieval_receipt(receipt)
    references = receipt.get("refs", [])
    if references:
        labels = {"methods": tr("方法", "Method"), "cases": tr("案例", "Case"), "counterexamples": tr("反證", "Counterevidence"), "evidence": tr("原文", "Original text")}
        with st.expander(tr("本次知識依據", "Knowledge sources used")):
            for reference in references:
                st.text(tr(f"記憶 #{reference.get('memory_id')} · ", f"Memory #{reference.get('memory_id')} · ") +
                        labels.get(reference.get("role"), str(reference.get("role", tr("相關資料", "Related material")))))
            st.caption(tr("保存的是來源與版本引用；既往案例不會變成本次事件的事實。", "These references identify the source and version. Past cases do not establish facts about the current event."))


def research_knowledge_choices(db_path):
    """Read source labels without opening a writable knowledge-store session."""
    path = Path(db_path).resolve()
    if not path.is_file():
        st.caption(tr("匯入知識資料後，可在此選擇研究方法、案例與反證來源。", "Import material to select sources for research methods, cases and counterevidence."))
        return {}
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT id,title FROM knowledge_sources WHERE status='ready' ORDER BY created_at,id").fetchall()
    except sqlite3.Error:
        st.info(tr("目前無法讀取知識來源；仍可使用已保存的新聞證據。", "Knowledge sources are unavailable. Saved news evidence remains accessible."))
        return {}
    if not rows:
        return {}
    sources = dict(rows)
    with st.expander(tr("研究使用的知識", "Knowledge for this research"), expanded=False):
        enabled = st.checkbox(tr("參考方法、案例與反證", "Include methods, cases and counterevidence"), value=True, key="cr_use_knowledge")
        preferred = [sid for sid, title in rows if any(word in title.lower() for word in
                     ("william", "牆街", "墙街", "分析師", "分析师"))][:8]
        if "cr_knowledge_sources" in st.session_state:
            st.session_state["cr_knowledge_sources"] = [sid for sid in st.session_state["cr_knowledge_sources"] if sid in sources][:8]
        selected = st.multiselect(tr("知識來源", "Knowledge sources"), list(sources), default=preferred or list(sources)[:8],
                    format_func=sources.get, max_selections=8, key="cr_knowledge_sources", disabled=not enabled)
        mode = retrieval_choice("cr_retrieval_mode")
        st.caption(tr("知識用於選擇方法、比較案例及尋找反證；本次事件的事實與數字仍須有獨立來源。歷史研究只使用截止前可見的有效版本。", "Use knowledge sources to choose methods, compare cases and identify counterevidence. Current facts and figures need independent sources. Historical analysis uses versions available before its cutoff."))
    options = {"retrieval_mode": mode}
    if enabled and selected:
        options.update(knowledge_db_path=path, knowledge_source_ids=selected)
    return options
