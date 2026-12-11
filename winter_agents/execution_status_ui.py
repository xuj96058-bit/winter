"""Live execution state for the local paper-agent selector and account detail."""
import json
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

import streamlit as st

from .chat_ui import BASE, tr


def worker_status():
    try:
        with build_opener(ProxyHandler({})).open(BASE + "/api/health", timeout=1) as response:
            health = json.load(response)
    except (OSError, ValueError):
        return None
    if (health.get("service") == "winter-commander"
            and Path(health.get("installation") or ".").resolve() == Path(__file__).resolve().parents[1]):
        return health.get("forward_workers", {})
    return {}


def run_status(row, workers, history):
    state = row["state"]
    if row.get("end_after_fill"):
        return tr("已關閉 · 等待委託結算", "Off · awaiting settlement"), "orange"
    if row.get("safety_lock") or row.get("supervision_block_reason"):
        return tr("已暫停 · 待核查", "Paused · review required"), "orange"
    if state == "paused":
        return tr("已暫停", "Paused"), "red"
    if state == "stopped":
        return tr("已終止", "Stopped"), "red"
    if state == "completed":
        return tr("已完成", "Completed"), "gray"
    if state in ("proposed", "blocked") and row.get("risk_supervision", True):
        return tr("未啟動 · 待風控審批", "Off · risk approval required"), "orange"
    if state != "active":
        return tr("未啟動", "Not started"), "red"
    worker = (workers or {}).get(row.get("strategy_kind", "vibe_factor"), {})
    if workers is None or worker.get("online") is False:
        return tr("已啟用 · 背景未連線", "Enabled · worker offline"), "orange"
    if not worker.get("online") or not worker.get("checked_at"):
        return tr("已啟用 · 背景狀態待確認", "Enabled · worker status unknown"), "orange"
    if worker.get("delayed"):
        return tr("背景更新延遲", "Background update delayed"), "orange"
    if worker.get("account_id") == row["id"]:
        return tr("正在更新行情", "Updating market data"), "green"
    if history.get("error") or worker.get("error"):
        return tr("更新失敗 · 等待重試", "Update failed · awaiting retry"), "orange"
    return tr("等待下次檢查", "Waiting for next check"), "green"


def show_status(status):
    label, color = status
    st.badge(tr("執行狀態", "Execution status") + " · " + label, color=color)


SWITCH_STYLE = """<style>
.st-key-sim_execution_switch label:has(input[role="switch"]) > span + div {
    background-color: #b42332;
    transform: scaleX(-1);
}
.st-key-sim_execution_switch label:has(input:checked) > span + div {
    background-color: #117344;
}
.st-key-sim_execution_switch label:has(input[role="switch"]) > span + div > div {
    background-color: white;
}
.st-key-sim_execution_switch label:has(input:focus-visible) > span + div {
    outline: 2px solid currentColor;
    outline-offset: 3px;
}
@media (max-width: 500px) {
    .st-key-sim_execution_selector .st-key-sim_agent {
        flex: 1 0 100%;
        width: 100%;
    }
}
</style>"""
