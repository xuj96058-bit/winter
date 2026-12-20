"""Versioned, integrity-checked local receipts. No external paths or executable payloads."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import tempfile

from .. import protocol, registry
from .design import METHODS, ACTIONS, KIND

FILES=("ranking", *ACTIONS)
MAX_BYTES=240*1024*1024


def _path(rid, model, group):
    registry.check_id(rid)
    if model not in METHODS or group not in FILES:
        raise ValueError("未登記的稽核分組。")
    root=registry.folder().resolve()
    path=root/"selection"/rid/(model+"-"+group+".json.gz")
    if path.absolute()!=path.resolve():
        raise ValueError("稽核檔案位置錯誤。")
    return path


def save(rid, model, group, signature, obj):
    target=_path(rid,model,group)
    full=dict(id=rid,model=model,group=group,protocol_hash=signature,payload=obj)
    raw=protocol.encode(full).encode("utf-8")
    if len(raw)>MAX_BYTES:
        raise ValueError("稽核明細超出安全容量，請拆分時段。")
    data=gzip.compress(raw,compresslevel=3,mtime=0)
    if target.exists():
        raise ValueError("本次已有相同的稽核紀錄，不能覆蓋。")
    target.parent.mkdir(parents=True,exist_ok=True)
    # A single worker owns the run lock. A stopped or crashed run is never readable as completed.
    with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as stream:
        stream.write(data)
        tmp=Path(stream.name)
    if target.exists():
        raise ValueError("稽核紀錄已存在。")
    tmp.rename(target)
    return dict(bytes=len(data),size=len(raw),sha256=hashlib.sha256(data).hexdigest(),
                content_sha256=hashlib.sha256(raw).hexdigest())


def load(rid, model, group):
    path=_path(rid,model,group)
    doc=registry.read(rid)
    if (doc.get("kind")!=KIND or doc.get("state")!="completed" or doc.get("validated_by")
            or doc.get("execution_authorized") is not False):
        raise ValueError("此報告不支援選股稽核。")
    rec=doc["results"][model]["artifacts"][group]
    if (not path.is_file() or path.stat().st_size!=rec["bytes"]
            or not 1<=rec["size"]<=MAX_BYTES or rec["bytes"]>MAX_BYTES):
        raise ValueError("稽核紀錄缺失或大小不一致。")
    with path.open("rb") as f:
        if hashlib.file_digest(f,"sha256").hexdigest()!=rec["sha256"]:
            raise ValueError("稽核明細指紋不符。")
        f.seek(0)
        with gzip.GzipFile(fileobj=f) as gz:
            raw=gz.read(rec["size"]+1)
    if len(raw)!=rec["size"] or hashlib.sha256(raw).hexdigest()!=rec["content_sha256"]:
        raise ValueError("稽核內容完整性核對失敗。")
    data=json.loads(raw)
    if (data["id"],data["model"],data["group"],data["protocol_hash"])!=(rid,model,group,doc["protocol_hash"]):
        raise ValueError("稽核內容和研究設定不一致。")
    return data["payload"]
