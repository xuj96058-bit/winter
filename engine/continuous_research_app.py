"""Only the research control panel is loaded in this process."""
import os
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
import runtime
runtime.configure(preserve_test_env=os.environ.get("WINTER_ISOLATED_TEST")=="1")
import streamlit as st
from winter_agents.continuous.ui import show

st.set_page_config(page_title="Winter · 美股長期研究",page_icon=":material/biotech:",layout="wide")
show(standalone=True)
