"""Winter's local entry point for the independent Vibe-Trading workbench."""
import re
from urllib.parse import urlsplit

import streamlit as st

from .chat_ui import tr


def _is_local():
    hosts = {"127.0.0.1", "localhost", "::1"}
    return (st.get_option("server.address") in hosts
            and st.context.ip_address in (None, "127.0.0.1", "::1")
            and urlsplit(st.context.url or "").hostname in hosts)


def _local_url(url):
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/?", url or "")
    return url.rstrip("/") if match and int(match[1]) <= 65535 else None


def _serve(service):
    from . import vibe_bridge

    st.subheader(tr("原生 Alpha Zoo 因子目錄", "Native Alpha Zoo catalog"), anchor=False)
    st.caption(tr("在新分頁搜尋因子、查看公式和原始碼。此唯讀模式使用本機套件，沒有模型、外部行情或券商連線。ETF 排名與回測請使用 Winter 研究工具。",
                  "Search factors and inspect formulas and source in a new tab. This read-only view uses the installed package. Model calls, market feeds and brokers are disabled. Use Winter research tools for ETF rankings and backtests."))
    if not service.get("web_installed"):
        st.info(tr("原生網頁檔案不完整。Winter 因子工具仍可獨立使用。可在 Winter 根目錄執行安裝檢查。",
                   "The native frontend is incomplete. Winter factor tools remain independent. Check the installation from the Winter folder."))
        st.code("py -3.12 engine/scripts/setup_vibe.py --check", language="powershell")
        return
    if not service["running"]:
        if st.button(tr("啟動唯讀因子目錄", "Start read-only catalog"), key="vibe_start",
                     icon=":material/play_arrow:", type="primary"):
            try:
                with st.spinner(tr("正在啟動 Vibe-Trading…", "Starting Vibe-Trading…")):
                    vibe_bridge.start()
            except Exception:
                st.error(tr("啟動失敗。請檢查安裝是否完整及本機連接埠是否可用，再更新狀態。",
                            "Could not start. Check the installation and local port, then refresh the status."))
                return
            st.rerun()
        return
    url = _local_url(service["url"])
    if not url:
        st.error(tr("無法確認本機工作台網址。請更新狀態。", "Could not verify the local address. Refresh the status."))
        return
    with st.container(horizontal=True):
        st.link_button(tr("開啟 Alpha Zoo", "Open Alpha Zoo"), url + "/alpha-zoo", type="primary", icon=":material/open_in_new:")
        with st.popover(tr("停止服務", "Stop service"), icon=":material/stop:"):
            st.write(tr("原生因子目錄的所有分頁都會中斷連線。Winter 內的回測不受影響。",
                        "All native catalog tabs will disconnect. Backtests in Winter are unaffected."))
            if st.button(tr("確認停止", "Confirm stop"), key="vibe_stop"):
                try:
                    vibe_bridge.stop()
                except Exception:
                    st.error(tr("停止失敗。請更新狀態。", "Could not stop. Refresh the status."))
                    return
                st.rerun()


def show_native_catalog():
    if not _is_local():
        st.info(tr("請在安裝 Winter 的電腦上開啟本機工作台。", "Open the local workbench on the computer running Winter."))
        return
    from . import vibe_bridge

    try:
        service = vibe_bridge.status()
    except Exception:
        st.error(tr("無法讀取本機安裝狀態。請檢查安裝檔案後重試。",
                    "Could not check the local installation. Check the installed files and retry."))
        return
    with st.container(horizontal=True, vertical_alignment="center"):
        if service["version"]:
            st.badge(f"v{service['version']}", color="gray")
        if service["running"]:
            st.badge(tr("唯讀目錄運行中", "Read-only catalog running"), color="green", icon=":material/check_circle:")
        elif service["installed"]:
            st.badge(tr("已安裝 · 唯讀目錄未啟動", "Installed · Catalog stopped"), color="gray")
        st.button(tr("更新狀態", "Refresh status"), icon=":material/refresh:", key="vibe_refresh", type="tertiary")
    if not service["installed"]:
        st.info(tr("Vibe-Trading 尚未安裝完整。請準備 Python 3.12、Node.js 22.22 或以上、npm 和 Git。在 Winter 根目錄執行以下指令，完成後更新狀態。",
                   "Vibe-Trading is not fully installed. You need Python 3.12, Node.js 22.22 or later, npm and Git. Run this command in the Winter folder, then refresh the status."))
        if service.get("reason"):
            st.text(service["reason"])
        st.code("py -3.12 engine/scripts/setup_vibe.py", language="powershell")
        return
    _serve(service)
