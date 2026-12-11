"""Display the evidence receipts recorded with a particular department result."""
import json
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import streamlit as st

from .chat_ui import tr


DEPARTMENTS = {
    "news": ("新聞收集部", "News collection"), "research": ("投資分析部", "Investment analysis"),
    "strategy": ("策略開發部", "Strategy development"), "risk": ("風控部", "Risk control"),
    "execution": ("模擬交易執行部", "Paper trading execution"), "assistant": ("助手", "Assistant"),
}

def show_report_action(artifact, key):
    if artifact.get("type") != "report_command" or not artifact.get("archive_id"):
        return
    from . import assistant_report_edits as reports
    from .results_ui import _continue_archive
    root = Path(__file__).resolve().parents[1]
    record = reports.visible_revision(root, artifact)
    if not record:
        st.caption(tr("這個版本目前無法讀取。", "This saved version is unavailable."))
        return
    with st.expander(record["title"] + f" · v{record['detail']['version']}"):
        st.markdown(record["detail"]["markdown"])
        st.caption(tr("研報版本", "Report revision") + " · " + record["revision"])
    if artifact["action"] == "chart":
        for i, chart in enumerate(reports.chart_links(record), 1):
            st.download_button(tr(f"下載圖表 {i} 的資料及來源", f"Download chart {i} and sources"),
                               partial(reports.download, root, artifact, chart),
                               file_name=chart[0]+".json", mime="application/json", key=f"chart-export-{key}-{i}",
                               on_click="ignore")
    else:
        fmt = artifact.get("export_format", "md")
        st.download_button(tr("下載這個版本", "Download this version") + f" · {fmt.upper()}",
                           partial(reports.download, root, artifact), file_name=f"report-v{record['detail']['version']}.{fmt}",
                           mime=reports._FORMATS[fmt], key="report-export-" + key, on_click="ignore")
    st.button(tr("從這個研報版本繼續", "Continue from this report revision"),
              on_click=_continue_archive, args=({**record, "conversation_id":artifact["conversation_id"]},),
              key="continue-edited-report-" + key)


def show_calculation(artifact):
    if artifact.get("type") != "department_analysis":
        return
    if artifact.get("inputs"):
        with st.expander(tr("實際計算條件", "Calculation inputs")):
            st.json(artifact["inputs"])
    data = artifact.get("detail")
    if not isinstance(data, dict) or not data:
        return
    with st.expander(tr("完整計算結果", "Full calculation results")):
        metrics = []
        for section, value in data.items():
            if isinstance(value, list) and value and all(isinstance(row, dict) for row in value):
                st.caption(section)
                # Arrow columns must have a consistent type even where a provider varies its value schema.
                st.dataframe([{name: (cell if isinstance(cell, str) else json.dumps(cell, ensure_ascii=False))
                               for name, cell in row.items()} for row in value], hide_index=True)
            elif isinstance(value, dict) and value and all(not isinstance(v, (dict, list)) for v in value.values()):
                metrics.extend((section + " · " + name, metric) for name, metric in value.items())
            elif isinstance(value, (list, dict)):
                st.caption(section)
                st.json(value)
            else:
                metrics.append((section, value))
        if metrics:
            st.dataframe([{tr("指標", "Metric"): name, tr("數值", "Value"): str(value)} for name, value in metrics],
                         hide_index=True)


def show_department_sources(artifact, key):
    refs = [ref for ref in artifact.get("department_references", [])
            if isinstance(ref, dict) and ref.get("id") and ref.get("usage") in ("cited", "context")]
    if not refs:
        return
    with st.expander(tr(f"部門引用與查閱來源（{len(refs)}）", f"Department citations and context ({len(refs)})")):
        for index, ref in enumerate(refs):
            department = DEPARTMENTS.get(ref.get("department"), ("部門", "Department"))
            usage = tr("結果引用", "Cited in result") if ref["usage"] == "cited" else tr("查閱背景", "Consulted for context")
            st.caption(tr(*department) + " · " + usage)
            st.text(ref.get("title") or ref["id"])
            location = [ref.get("locator"), tr("第 ", "Page ") + str(ref["page"]) + tr(" 頁", "") if ref.get("page") else ""]
            if ref.get("version"):
                location.append(tr("版本 ", "Version ") + str(ref["version"]))
            if ref.get("date"):
                location.append(str(ref["date"]))
            st.text(" · ".join(str(item) for item in location if item) or ref["id"])
            if ref.get("excerpt"):
                st.text(ref["excerpt"])
            url = ref.get("url")
            if url:
                try:
                    parsed = urlsplit(url)
                    valid = parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password
                except ValueError:
                    valid = False
                if valid:
                    st.link_button(tr("開啟來源原文", "Open source"), url, key=f"source-ref-{key}-{index}")
