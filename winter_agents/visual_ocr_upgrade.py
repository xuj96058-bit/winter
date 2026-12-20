"""Support open Streamlit windows in the desktop release without restarting workers."""
from importlib import reload
import sys
from threading import RLock

_lock = RLock()


def ensure_visual_ui():
    from .visual_research_upgrade import ensure_visual_ui as base_ui
    with _lock:
        base_ui()
        live = sys.modules.get("winter_agents.visual_upgrade")
        if getattr(live, "_active", None):
            return
        for name, marker in (("early_winter.slide_reader", "IMAGE_TEXT_LAYERS"),
                             ("early_winter.visual_ocr", "DENSE_OCR"),
                             ("winter_agents.visual_cloud", "VisualReplyError"),
                             ("winter_agents.visual_chat", "CPU_OCR"),
                             ("winter_agents.visual_batches", "CPU_OCR"),
                             ("winter_agents.visual_transcript", "CPU_OCR"),
                             ("winter_agents.visual_research", "visual_transcript"),
                             ("winter_agents.visual_local_batches", "CPU_OCR"),
                             ("winter_agents.visual_ui", "CPU_OCR"),
                             ("winter_agents.chat_ui", "VISUAL_CPU_OCR")):
            module = sys.modules.get(name)
            if module is not None and not hasattr(module, marker):
                reload(module)


def return_to_attachments():
    import streamlit as st
    from early_winter.workbench.i18n import tr
    from early_winter.workbench.navigation import HOME, navigate_main
    ensure_visual_ui()
    st.button(tr("回助手核對這段對話的圖片文字", "Review this conversation's image text in Assistant"),
              key="winter_conversation_ocr", icon=":material/text_snippet:", type="tertiary",
              on_click=navigate_main, args=(HOME,))
