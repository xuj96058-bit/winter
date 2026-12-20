"""Storage for bounded local engineering ledgers, with a separate schema and directory."""
from __future__ import annotations
import hashlib
import gzip
import json
import tempfile
import os

from ..alpha_lab import registry,protocol
from ..phase11 import experiments as ex
from . import design

MAX=96*1024*1024

def path(rid,scenario,arm):
    if scenario not in ex.CASES or arm not in ex.ARMS:
        raise ValueError("不屬於登記的帳簿。")
    root=design.folder()/"records"/registry.check_id(rid)
    p=root/(scenario+"_"+arm.replace("/","_")+".json.gz")
    if p.resolve()!=p:
        raise ValueError("帳簿路徑有誤。")
    return p

def write(rid,case,arm,sign,book):
    dest=path(rid,case,arm)
    raw=protocol.encode(dict(id=rid,case=case,arm=arm,sign=sign,book=book)).encode()
    if dest.exists() or not 0<len(raw)<=MAX:
        raise ValueError("已有此帳簿或容量不足。")
    dest.parent.mkdir(exist_ok=True,parents=True)
    data=gzip.compress(raw,compresslevel=3,mtime=0)
    with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if dest.exists():
        raise ValueError("不能覆蓋現存帳簿。")
    os.rename(f.name,dest)
    if hashlib.sha256(dest.read_bytes()).digest()!=hashlib.sha256(data).digest():
        raise ValueError("帳簿寫入不完整。")
    return dict(raw_size=len(raw),size=len(data),raw_sha256=hashlib.sha256(raw).hexdigest(),
                sha256=hashlib.sha256(data).hexdigest())

def read(doc,case,arm):
    kind=doc.get("kind")
    if (kind not in design.BOTH or doc["state"]!="completed" or doc["version"]!=design.VERSIONS[kind]
        or doc["protocol_hash"]!=protocol.digest(doc["registration"]) or doc["plan_hash"]!=design.PLANS[kind]
        or any(doc.get(k) is not v for k,v in design.LIMITS.items())):
        raise ValueError("補充帳簿未完成核實。")
    p=path(doc["id"],case,arm)
    ref=doc["attachments"][case][arm]
    if (not 0<ref["size"]<=MAX or not 0<ref["raw_size"]<=MAX or not p.is_file()
        or p.stat().st_size!=ref["size"]):
        raise ValueError("帳簿遺失或大小不符。")
    with p.open("rb") as f:
        if hashlib.file_digest(f,"sha256").hexdigest()!=ref["sha256"]:
            raise ValueError("帳簿指紋不符。")
        f.seek(0)
        with gzip.GzipFile(fileobj=f) as z:
            body=z.read(ref["raw_size"]+1)
    if len(body)!=ref["raw_size"] or hashlib.sha256(body).hexdigest()!=ref["raw_sha256"]:
        raise ValueError("帳簿內容未通過核對。")
    data=json.loads(body)
    if ((data["id"],data["case"],data["arm"],data["sign"])!=(doc["id"],case,arm,doc["protocol_hash"])
        or data["book"]["summary"]["execution_authorized"] is not False):
        raise ValueError("帳簿來源不符。")
    return data["book"]
