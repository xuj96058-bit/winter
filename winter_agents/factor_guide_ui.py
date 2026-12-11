"""Render the same factor notes in the catalog and the comparison tools."""
import streamlit as st

from .chat_ui import output_language, tr
from .factor_guide import guides


def show_guide(factor_id, *, expanded=True):
    guide = guides().get(factor_id)
    if guide is None:
        return
    title = tr("因子介紹", "Factor guide (Traditional Chinese)") + " · " + guide.title
    with st.expander(title, expanded=expanded and output_language() == "zh-Hant"):
        st.markdown(guide.measure)
        st.markdown("**分數怎樣讀**　" + guide.reading)
        st.markdown("**解讀時留意**　" + guide.caution)
