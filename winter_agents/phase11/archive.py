"""Bounded, hash-checked attachments kept outside the small UI snapshots."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from ..alpha_lab import protocol, registry
from . import contract

MAX = 96 * 1024 * 1024


def _path(rid, key):
    registry.check_id(rid)
    if type(key) is not str or not re.fullmatch(r"[A-Za-z0-9_]{1,55}", key):
        raise ValueError("附件名稱無效。")
    p = contract.folder()/"records"/rid/(key+".json.gz")
    if p.resolve() != p:
        raise ValueError("附件路徑無效。")
    return p


def put(rid, key, signature, data):
    p = _path(rid, key)
    raw = protocol.encode(dict(id=rid, key=key, protocol_hash=signature, payload=data)).encode()
    if not 0 < len(raw) <= MAX or p.exists():
        raise ValueError("附件過大或同名記錄已存在。")
    compressed = gzip.compress(raw, compresslevel=3, mtime=0)
    p.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=p.parent, delete=False) as stream:
        stream.write(compressed)
        stream.flush()
        os.fsync(stream.fileno())
        tmp = Path(stream.name)
    if p.exists():
        raise ValueError("不得覆蓋原始記錄。")
    tmp.rename(p)
    if hashlib.sha256(p.read_bytes()).digest() != hashlib.sha256(compressed).digest():
        raise ValueError("稽核附件未完整寫入。")
    return dict(bytes=len(compressed), raw_bytes=len(raw), sha256=hashlib.sha256(compressed).hexdigest(),
                content_sha256=hashlib.sha256(raw).hexdigest())


def read(doc, key):
    if (doc.get("state") != "completed" or doc.get("kind") != contract.KIND or doc.get("execution_authorized") is not False
            or doc.get("research_only") is not True or doc.get("version") != contract.VERSION
            or doc["protocol_hash"] != protocol.digest(doc["registration"])):
        raise ValueError("僅限已結案且可核對的本機研究。")
    ref = doc["attachments"][key]
    p = _path(doc["id"], key)
    if (not 0 < ref["raw_bytes"] <= MAX or not 0 < ref["bytes"] <= MAX or not p.is_file()
            or p.stat().st_size != ref["bytes"]):
        raise ValueError("稽核資料缺漏。")
    with p.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != ref["sha256"]:
            raise ValueError("稽核資料被改動。")
        f.seek(0)
        with gzip.GzipFile(fileobj=f) as gz:
            raw = gz.read(ref["raw_bytes"]+1)
    if len(raw) != ref["raw_bytes"] or hashlib.sha256(raw).hexdigest() != ref["content_sha256"]:
        raise ValueError("稽核資料解壓後無法核實。")
    found = json.loads(raw)
    if found["id"] != doc["id"] or found["key"] != key or found["protocol_hash"] != doc["protocol_hash"]:
        raise ValueError("稽核附件與登記方案不一致。")
    return found["payload"]
