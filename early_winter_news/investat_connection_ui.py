"""Manage session-only and Windows-saved Investat connections."""
import os

import streamlit as st

from . import investat_credentials
from .investat import InvestatError, get_token
from engine.src.early_winter.workbench.i18n import tr


def _reset_filters():
    st.session_state.pop("investat_filter_labels", None)


def _clear_input(key):
    st.session_state[key] = ""
    _reset_filters()


def _save(key):
    try:
        investat_credentials.save_token(st.session_state.get(key, ""))
    except ValueError:
        st.session_state[key + "_notice"] = tr("請輸入有效的 Investat MCP token。", "Enter a valid Investat MCP token.")
    except OSError:
        st.session_state[key + "_notice"] = tr("無法儲存，請確認可使用 Windows 認證管理員。", "Could not save the token. Check access to Windows Credential Manager.")
    else:
        _clear_input(key)


def _forget(key):
    try:
        investat_credentials.forget_token()
    except OSError:
        st.session_state[key + "_notice"] = tr("移除失敗，請確認可使用 Windows 認證管理員。", "Could not remove the token. Check access to Windows Credential Manager.")
    else:
        _reset_filters()


def render_investat_connection(key, *, show_clear=False):
    """Return the effective backend credential without binding a saved value to a widget."""
    entered = st.text_input(
        "Investat MCP token", type="password", key=key, persist_state="session", autocomplete="off",
        on_change=_reset_filters,
        help=tr("輸入後按 Enter 即可在本次工作階段使用。儲存後，同一 Windows 使用者下的 Winter 可在重啟或關閉網頁後繼續使用。",
                "Press Enter to use the token for this session. Save it to let Winter use it under this Windows account after a restart or when the tab is closed."),
    )
    saved = investat_credentials.saved_token()
    with st.container(horizontal=True):
        save_label = (tr("更換已儲存的 Investat token", "Replace saved Investat token") if saved
                      else tr("儲存至 Windows 認證管理員", "Save to Windows Credential Manager"))
        st.button(save_label, key=key + "_save", on_click=_save, args=(key,), disabled=not entered.strip())
        if saved:
            st.button(tr("移除已儲存的 Investat token", "Remove saved Investat token"),
                      key=key + "_forget", on_click=_forget, args=(key,))
        if show_clear:
            st.button(tr("清除輸入的 Investat token", "Clear session Investat token"),
                      key=key + "_clear", on_click=_clear_input, args=(key,), disabled=not entered)
    if notice := st.session_state.pop(key + "_notice", None):
        st.warning(notice)
    if entered.strip():
        value = entered
        source = tr("使用本次工作階段輸入的 Investat token。", "Using the Investat token entered for this session.")
    elif saved:
        value = saved
        source = tr("使用 Windows 認證管理員中已儲存的 Investat token。", "Using the Investat token saved in Windows Credential Manager.")
    else:
        value = os.getenv("INVESTAT_MCP_TOKEN", "")
        source = tr("使用環境設定中的 Investat token。", "Using the Investat token from the environment.")
    if not value:
        st.caption(tr("尚未設定 Investat MCP token。", "No Investat MCP token is configured."))
        return ""
    try:
        token = get_token(value)
    except InvestatError:
        st.warning(tr("Investat token 格式無效，請更新連線設定。", "Invalid Investat token format. Update the connection settings."))
        return ""
    st.caption(source)
    return token
