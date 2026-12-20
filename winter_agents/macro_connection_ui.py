"""Renew the current Winter tab's short-lived macro research connection."""
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

import streamlit as st

from . import vibe_paper_desk as desk
from .chat_ui import BASE, tr


class _RegistrationError(Exception):
    """Only predefined reason codes may cross into UI state."""


def _reply(connection, failure):
    response = connection.getresponse()
    if response.status != 200:
        raise _RegistrationError(failure)
    try:
        data = json.loads(response.read(16384))
    except (ValueError, RecursionError):
        raise _RegistrationError(failure) from None
    if not isinstance(data, dict):
        raise _RegistrationError(failure)
    return data


def _send(session, provider, model, key, investat_token):
    try:
        base = urlsplit(BASE)
        port = base.port
    except ValueError:
        raise _RegistrationError("address") from None
    if (base.scheme != "http" or not port or base.netloc != f"127.0.0.1:{port}"
            or base.path or base.query or base.fragment):
        raise _RegistrationError("address")
    conn = HTTPConnection("127.0.0.1", port, timeout=2)
    failure = "health"
    try:
        conn.request("GET", "/api/health")
        identity = _reply(conn, failure)
        if identity.get("service") != "winter-commander" or identity.get("installation") != str(Path(__file__).resolve().parents[1]):
            raise _RegistrationError("identity")
        workers = identity.get("forward_workers")
        worker = workers.get("macro_research") if isinstance(workers, dict) else None
        if not isinstance(worker, dict) or worker.get("online") is not True:
            raise _RegistrationError("worker")
        headers = {"Content-Type": "application/json"}
        if key:
            headers["X-Winter-Research-Key"] = key
        if investat_token:
            headers["X-Winter-Investat-Token"] = investat_token
        failure = "registration"
        conn.request("POST", "/api/v1/macro/connection", json.dumps(dict(session=session, provider=provider, model=model)), headers)
        if _reply(conn, failure).get("ok") is not True:
            raise _RegistrationError(failure)
    except (OSError, ValueError, HTTPException):
        raise _RegistrationError(failure) from None
    finally:
        conn.close()


@st.fragment(run_every="60s")
def sync_connection():
    from early_winter.workbench.settings import connection_values
    from early_winter.workbench.conversation import connection_fingerprint
    from early_winter.workbench.providers import PROVIDERS
    from .macro_research import SUPPORTED_MODELS, is_investat_credential

    session = st.session_state.get("macro_cloud_session")
    provider, model, key, valid, _ = connection_values()
    investat_token = str(st.session_state.get("ew_news_investat_token") or "").strip()
    if provider != "openai":
        issue = "provider"
    elif not valid or model not in SUPPORTED_MODELS:
        issue = "model"
    elif not key:
        issue = "key"
    elif is_investat_credential(key) or key == investat_token:
        issue = "news_key"
    elif st.session_state.get("macro_paid_allowed") is not True:
        issue = "consent"
    else:
        issue = None
    # A custom model field may contain accidentally pasted credentials.
    selection = PROVIDERS.get(provider)
    selected_label = selection.label if selection else tr("未選擇服務商", "No provider selected")
    selected_model = model if selection and (model in selection.models or model in SUPPORTED_MODELS) else None
    st.session_state["macro_cloud_settings"] = (
        selected_label, selected_model, bool(key), issue)
    cloud_key = key if issue is None else ""
    connected = bool(cloud_key or investat_token) and any(
        row["strategy_kind"] == "macro" and row["state"] == "active" for row in desk.realtime_records())
    if not connected and not session:
        st.session_state.pop("macro_cloud_registration", None)
        return
    if not session:
        session = st.session_state["macro_cloud_session"] = uuid4().hex
    signature = (connection_fingerprint(provider, model, cloud_key),
                 connection_fingerprint("investat", "", investat_token)) if connected else None
    previous, sent_at = st.session_state.get("macro_cloud_sync", (None, None))
    if sent_at is not None and signature == previous and monotonic() - sent_at < 45:
        return
    try:
        _send(session, provider if cloud_key and connected else "", model if cloud_key and connected else "",
              cloud_key if connected else "", investat_token if connected else "")
    except _RegistrationError as error:
        st.session_state["macro_cloud_registration"] = error.args[0]
    else:
        if not connected:
            for field in ("macro_cloud_sync", "macro_cloud_session", "macro_cloud_registration"):
                st.session_state.pop(field, None)
            return
        st.session_state["macro_cloud_registration"] = "acknowledged" if cloud_key else "news_only"
    st.session_state["macro_cloud_sync"] = signature, monotonic()


_CONFIG_ACTIONS = {
    "consent": ("此分頁未授權付費研究。可在模擬交易執行部的「無人值守管理 → 背景研究」管理背景授權。",
                "Paid research in this tab is off. Manage background access in Simulated Execution → Manage automation → Research."),
    "key": ("在此分頁開啟「設定 → 模型與預算」，輸入 OpenAI API Key。",
            "Enter an OpenAI API key in this tab under Settings → Models and budget."),
    "news_key": ("模型金鑰欄位收到 Investat 新聞憑證。請在「設定 → 模型與預算」輸入 OpenAI API Key，Investat 憑證請填在新聞連線設定。",
                 "The model key field contains an Investat news token. Enter an OpenAI API key under Settings → Models and budget, and use News connections for Investat."),
    "provider": ("在「設定 → 模型與預算」選擇 OpenAI 以連接宏觀研究。",
                 "Select OpenAI under Settings → Models and budget to connect macro research."),
    "model": ("在「設定 → 模型與預算」選擇 gpt-6.1-sol 或 gpt-6.2-sol。",
              "Select gpt-6.1-sol or gpt-6.2-sol under Settings → Models and budget."),
}
_LOCAL_ERRORS = {
    "address": ("請以本機 Winter 啟動工作台，檢查 Commander 的 127.0.0.1 連線位址。",
                "Open this workbench from the local Winter launcher and check its 127.0.0.1 Commander address."),
    "health": ("未能讀取本機 Winter 健康狀態。請確認 Commander 正在運行。",
               "The local Winter health check failed. Check that Commander is running."),
    "identity": ("連線位址回覆的服務或安裝目錄與此工作台不符。請從同一套 Winter 開啟工作台。",
                 "The local service or its installation differs from this workbench. Open the workbench from the same Winter installation."),
    "worker": ("本機宏觀研究程序尚未上線。請檢查 Winter 背景服務。",
               "The local macro research worker is offline. Check the Winter background service."),
    "registration": ("本機健康檢查已通過，研究程序尚未確認這次連線更新。工作台會在下一輪重試。",
                     "Local health checks passed. The worker has yet to acknowledge this connection update. The workbench will retry."),
}


def show_connection():
    from . import background_mandate
    grant = background_mandate.status()
    active = grant.get("state") == "authorized"
    if active:
        model = grant["model"]
        st.caption(tr(f"宏觀背景研究 · {model} · 永久授權，關閉分頁後仍有效。",
                      f"Background macro research · {model} · Authorized until revoked, even with this tab closed.")
                   if grant.get("permanent") else tr(f"宏觀背景研究 · {model} · 限時授權有效。",
                                                    f"Background macro research · {model} · Time-limited access active."))
    settings = st.session_state.get("macro_cloud_settings")
    if settings is None:
        st.caption(tr("等待此分頁讀取模型連線設定。", "Waiting for this tab to load its model settings."))
        return
    provider, model, has_key, issue = settings
    model = model or tr("自訂模型（未支援）", "Custom model (unsupported)")
    key_status = tr("已提供金鑰", "Key present") if has_key else tr("缺少金鑰", "Key missing")
    st.caption(tr("此分頁的研究連線", "Research connection in this tab") + f" · {provider} · {model} · {key_status}")
    registration = st.session_state.get("macro_cloud_registration")
    if issue and not (active and issue in ("consent", "key", "provider")):
        st.warning(tr(*_CONFIG_ACTIONS[issue]))
    if registration in _LOCAL_ERRORS:
        st.warning(tr(*_LOCAL_ERRORS[registration]))
    elif registration == "acknowledged":
        st.caption(tr("本機宏觀研究程序已確認收到此分頁的模型連線。請保持分頁開啟以自動續期。",
                      "The local macro worker acknowledged this tab’s model connection. Keep the tab open to renew it."))
    elif not issue:
        st.caption(tr("等待本機宏觀研究程序確認連線。", "Waiting for the local macro worker to acknowledge the connection."))
