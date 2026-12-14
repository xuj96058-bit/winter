"""Display language for the personal Winter workbench."""
import streamlit as st


def output_language() -> str:
    """Capture the selected language on the UI thread when submitting work."""
    return "en" if st.session_state.get("lang") == "English" else "zh-Hant"


def tr(zh: str, en: str) -> str:
    return en if output_language() == "en" else zh


def language_selector():
    with st.container(key="ew-language", width="content"):
        st.selectbox(
            "語言 / Language", ("繁體中文", "English"), key="lang",
            bind="query-params", label_visibility="collapsed", filter_mode=None, width=118,
        )
