"""Inspect the same bounded chat retrieval without a model request."""
import streamlit as st

from .i18n import tr

from .knowledge_chat import build_knowledge_context


def render_retrieval_preview(knowledge, source_ids, *, include_relations=True, as_of=None, retrieval_mode=None):
    with st.expander(tr("離線檢索預覽（不使用 API）", "Offline retrieval preview (no API calls)")):
        question = st.text_input(tr("要檢索的問題", "Question to search for"), key="chat_retrieval_question", max_chars=12000)
        st.caption(tr("先查看原文與適用條件是否相關。此處與對話使用同一個檢索流程，預覽不會生成回答或啟動學習。", "Check how the original excerpts and their conditions relate to your question. This preview uses chat's retrieval process without generating an answer or starting a learning task."))
        if st.button(tr("檢索所選知識", "Search selected knowledge"), key="chat_retrieval_preview", disabled=not bool(source_ids)):
            if not question.strip():
                st.info(tr("請輸入一個問題。", "Enter a question."))
                return
            try:
                evidence = build_knowledge_context(knowledge, source_ids, question,
                    include_relations=include_relations, as_of=as_of, retrieval_mode=retrieval_mode)
            except (ValueError, OSError):
                st.error(tr("來源已更新或目前無法讀取，請重新選擇來源。", "Sources changed or could not be read. Select your sources again."))
                return
            titles = {book["source_id"]: book["title"] for book in evidence["books"]}
            memories = evidence["memories"]
            from .rag_controls import retrieval_receipt
            retrieval_receipt(evidence)
            from .evidence_assessment import assess_evidence
            from .rag_controls import evidence_receipt
            evidence_receipt(assess_evidence(question, evidence))
            st.caption(tr(f"取回 {len(memories)} 條記憶；這是問題相關片段，不代表本次讀取全部資料。", f"Retrieved {len(memories)} memories relevant to your question. This is a selection of excerpts."))
            if not memories:
                st.info(tr("未找到相關記憶。可換一種說法或調整來源；沒有取回內容時不會補造引用。", "No relevant memories found. Try rewording the question or changing the sources."))
            for item in memories:
                st.text(tr(f"[記憶 #{item['memory_id']}] ", f"[Memory #{item['memory_id']}] ") + "、".join(titles[s] for s in item["source_ids"] if s in titles))
                st.text(item["text"])
                for field, label in (("summary", tr("已保存理解", "Saved interpretation")), ("conditions", tr("適用條件", "Applicable conditions")), ("limitations", tr("限制", "Limitations"))):
                    value = item.get("understanding", {}).get(field)
                    if value:
                        st.text(label + tr("：", ": ") + value)
