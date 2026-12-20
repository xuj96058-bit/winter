"""Independent research UI. No trading worker, supervisor, news poller or gateway is launched."""
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
import runtime
runtime.configure(preserve_test_env=os.environ.get("WINTER_ISOLATED_TEST")=="1")

import streamlit as st
from winter_agents.strategy_rsi import ui, navigation

st.set_page_config(page_title="Winter · 自主策略研究",page_icon=":material/science:",layout="wide")
if st.query_params.get("research")=="rsi":
    navigation.restore()
ui.show(standalone=True)
st.caption("本頁只載入歷史研究。也可在完整 Winter 的「策略開發部 → 自主研究」開啟相同紀錄。")
