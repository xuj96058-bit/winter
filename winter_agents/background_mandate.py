"""Time-limited or until-revoked consent for the macro paper worker only.

The only persistent credential is a user-scoped Windows DPAPI envelope. Never
include the private envelope in backups, logs, health responses or UI state.
"""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import tempfile
from pathlib import Path

from runtime import storage_root, try_file_lock
from . import research_budget

SCOPE = "winter-macro-forward-paper-v1"
PERMANENT_SCOPE = "winter-macro-forward-paper-until-revoked-v1"
UNTIL_REVOKED = "until_revoked"


def _file():
    base = storage_root().resolve()
    path = base / "engine" / ".local" / "macro-consent.dat"
    if path.resolve() != path:
        raise ValueError("invalid_consent_path")
    return path


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _crypt(raw, protect):
    if os.name != "nt":
        raise ValueError("windows_user_protection_required")
    buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    source, target = _Blob(len(buf), buf), _Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    call = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    call.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                     ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    call.restype = wintypes.BOOL
    if not call(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ValueError("unavailable_user_protection")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        ctypes.memset(target.data, 0, target.size)
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        free(target.data)


def _now():
    return datetime.now(timezone.utc)


def _identity():
    return hashlib.sha256(str(storage_root().resolve()).encode()).hexdigest()


def _valid(model, key):
    from .macro_research import SUPPORTED_MODELS, is_investat_credential
    return (model in SUPPORTED_MODELS and isinstance(key, str) and 12 <= len(key) <= 4096
            and not is_investat_credential(key) and all(33 <= ord(c) <= 126 for c in key))


@contextmanager
def _editing():
    # Serialize renewal, conversion and revocation across desktop processes.
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(".lock")
    if lock.resolve() != lock:
        raise ValueError("invalid_consent_path")
    with try_file_lock(lock) as acquired:
        if not acquired:
            raise ValueError("consent_update_in_progress")
        yield path


def grant(model, key, hours, *, confirmed=False, provider="openai", news_key=None):
    permanent = type(hours) is str and hours == UNTIL_REVOKED
    if (confirmed is not True or provider != "openai" or not _valid(model, key) or key == news_key
            or not (permanent or type(hours) is int and 1 <= hours <= 720)):
        raise ValueError("explicit_valid_macro_consent_required")
    with _editing() as path:
        cap = research_budget.task_limit()
        if not 0 < cap <= research_budget.DAILY_LIMIT_USD <= 5.0:
            raise ValueError("check_shared_task_budget")
        now = _now()
        return _store(path, dict(scope=PERMANENT_SCOPE if permanent else SCOPE,
                   installation=_identity(), issued=now.isoformat(),
                   until=None if permanent else (now + timedelta(hours=hours)).isoformat(),
                   model=model, key=key, task_cap=cap, daily_cap=research_budget.DAILY_LIMIT_USD))


def extend_until_revoked(*, confirmed=False, expected=None):
    """Re-seal only the reviewed, active grant. Never return or log its credential."""
    if confirmed is not True or not isinstance(expected, dict):
        raise ValueError("explicit_valid_macro_consent_required")
    with _editing() as path:
        view, connection = _read()
        if view != expected or view["state"] != "authorized" or not connection:
            raise ValueError("consent_changed_or_inactive")
        if view["permanent"]:
            return view
        model, key = connection
        return _store(path, dict(scope=PERMANENT_SCOPE, installation=_identity(),
            issued=_now().isoformat(), until=None, model=model, key=key,
            task_cap=view["task_cap"], daily_cap=view["daily_cap"]))


def _store(path, doc):
    sealed = _crypt(json.dumps(doc, allow_nan=False).encode(), True)
    if json.loads(_crypt(sealed, False)) != doc:
        raise ValueError("invalid_consent")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(sealed)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    return status()


def revoke():
    with _editing() as path:
        path.unlink(missing_ok=True)


def _read():
    path = _file()
    if not path.is_file():
        return {"state": "off"}, None
    if path.stat().st_size > 65536:
        raise ValueError("invalid_consent")
    row = json.loads(_crypt(path.read_bytes(), False))
    start = datetime.fromisoformat(row["issued"])
    permanent = row["scope"] == PERMANENT_SCOPE
    if (row["installation"] != _identity() or not _valid(row["model"], row["key"])
            or start.tzinfo is None or type(row["daily_cap"]) not in (float, int)
            or type(row["task_cap"]) not in (float, int)
            or not 0 < row["task_cap"] <= row["daily_cap"] <= 5.0):
        raise ValueError("invalid_consent")
    if permanent and row["until"] is None:
        end = None
    elif row["scope"] == SCOPE:
        end = datetime.fromisoformat(row["until"])
        if end.tzinfo is None or not timedelta(0) < end-start <= timedelta(days=30):
            raise ValueError("invalid_consent")
    else:
        raise ValueError("invalid_consent")
    view = dict(state="authorized", model=row["model"], until=row["until"], permanent=permanent,
                task_cap=row["task_cap"], daily_cap=row["daily_cap"])
    now = _now()
    if now < start or end is not None and now >= end:
        return dict(view, state="expired"), None
    if (not 0 < research_budget.task_limit() <= row["task_cap"]
            or not 0 < research_budget.DAILY_LIMIT_USD <= row["daily_cap"]):
        return dict(view, state="budget_changed"), None
    return view, (row["model"], row["key"])


def _checked():
    try:
        return _read()
    except Exception:
        return {"state": "unavailable"}, None


def status():
    return _checked()[0]


def connection():
    return _checked()[1]
