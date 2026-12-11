"""Persist the Investat token for this Winter installation and Windows user."""
import ctypes
from ctypes import wintypes
from functools import lru_cache
import hashlib
import os
from pathlib import Path


def _target_name():
    root = Path(__file__).resolve().parents[1]
    if tuple(part.lower() for part in root.parts[-3:]) == ("engine", "modules", "news"):
        root = root.parents[2]
    installation = hashlib.sha256(os.path.normcase(str(root)).encode("utf-8")).hexdigest()
    return "Winter/Investat/" + installation


_TARGET = _target_name()
_GENERIC = 1
_LOCAL_MACHINE = 2  # Current user, across logon sessions on this computer.
_NOT_FOUND = 1168
_MAX_BLOB_BYTES = 2560


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


@lru_cache(maxsize=1)
def _api():
    if os.name != "nt":
        raise OSError("Windows Credential Manager is unavailable")
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    credential_ptr = ctypes.POINTER(_Credential)
    api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              ctypes.POINTER(credential_ptr)]
    api.CredReadW.restype = wintypes.BOOL
    api.CredWriteW.argtypes = [credential_ptr, wintypes.DWORD]
    api.CredWriteW.restype = wintypes.BOOL
    api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    api.CredDeleteW.restype = wintypes.BOOL
    api.CredFree.argtypes = [ctypes.c_void_p]
    api.CredFree.restype = None
    return api


def saved_token() -> str:
    """Read the current value on each call; allow legacy defaults when unavailable."""
    try:
        api = _api()
    except OSError:
        return ""
    credential = ctypes.POINTER(_Credential)()
    if not api.CredReadW(_TARGET, _GENERIC, 0, ctypes.byref(credential)):
        return ""
    try:
        entry = credential.contents
        if not entry.CredentialBlob or not 0 < entry.CredentialBlobSize <= _MAX_BLOB_BYTES:
            return ""
        raw = ctypes.string_at(entry.CredentialBlob, entry.CredentialBlobSize)
        token = raw.decode("utf-16-le")
        if any(character in token for character in "\r\n\0"):
            return ""
        return token.strip()
    except UnicodeDecodeError:
        return ""
    finally:
        api.CredFree(credential)


def save_token(token: str) -> None:
    """Create or replace the installation's generic credential, or raise on failure."""
    if not isinstance(token, str) or not token.strip() or any(c in token for c in "\r\n\0"):
        raise ValueError("Invalid Investat token")
    try:
        raw = bytearray(token.strip(), "utf-16-le")
    except UnicodeEncodeError:
        raise ValueError("Invalid Investat token") from None
    try:
        if len(raw) > _MAX_BLOB_BYTES:
            raise ValueError("Investat token exceeds the Windows credential size limit")
        buffer = (ctypes.c_ubyte * len(raw)).from_buffer(raw)
        entry = _Credential(Type=_GENERIC, TargetName=_TARGET, Persist=_LOCAL_MACHINE,
                            UserName="Investat", CredentialBlobSize=len(raw), CredentialBlob=buffer)
        if not _api().CredWriteW(ctypes.byref(entry), 0):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        raw[:] = b"\0" * len(raw)


def forget_token() -> None:
    """Delete the installation's credential. An already absent credential is fine."""
    if not _api().CredDeleteW(_TARGET, _GENERIC, 0):
        error = ctypes.get_last_error()
        if error != _NOT_FOUND:
            raise ctypes.WinError(error)
