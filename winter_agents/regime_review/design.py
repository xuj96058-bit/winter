"""An additional diagnostic over the first sealed result per window. No fitting or order placement."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path

import runtime
from ..alpha_lab import registry,protocol
from ..phase11 import contract,experiments,portfolio_regimes
from . import intervals

KIND="regime_review"
VERSION="winter-11.1-review"
PLAN="b93bf8c82d9a24b43960d677a51b16be0fbb2e15b5b64354af99a4b93f487b24"
PARENT="9c6fe027311fcd3979ff10037c6104d4134564293113a87af6520e96a85f4ac8"
TRIALS=411
LIMITS={**contract.LIMITS,"allow_strategy_change":False,"new_accounts":False,"diagnostic_only":True}

def engine():
    directory=Path(__file__).resolve().parent
    items={f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(directory.glob('*.py'))}
    return protocol.digest({"parent":contract.engine_hash(),"review":items})

def path():
    p=runtime.storage_root().resolve()/"data"/"strategy_rsi"/"regime_review"/"plan.json"
    if p.resolve()!=p:
        raise ValueError("補充研究路徑不合規。")
    return p

def spec():
    p=path()
    if not p.is_file() or p.stat().st_size>50000:
        raise ValueError("補充研究方案缺失或不合規。")
    body=p.read_bytes()
    protocol0=json.loads(body)
    if (hashlib.sha256(body).hexdigest()!=PLAN or protocol0["version"]!=VERSION or protocol0["kind"]!=KIND
            or protocol0["parent_plan"]!=PARENT or protocol0["parent_engine"]!=contract.engine_hash()
            or sum(protocol0["trial_detail"].values())!=TRIALS or protocol0["windows"]!=list(contract.WINDOWS)
            or protocol0["conditions"]!=list(experiments.CASES) or protocol0["regimes"]!=list(intervals.NAMES)
            or protocol0["pairs"]!=[list(x) for x in portfolio_regimes.PAIRS+experiments.EXTRA_PAIRS]
            or any(protocol0[k] is not v for k,v in contract.LIMITS.items())):
        raise ValueError("補充研究資料、比較或版本與登記不一致。")
    return protocol0

def original(key):
    if key not in contract.WINDOWS:
        raise ValueError("窗口未登記。")
    with registry.db() as con:
        row=con.execute("""SELECT id FROM jobs WHERE state='completed' AND json_extract(seal,'$.kind')=?
            AND json_extract(seal,'$.window')=? AND json_extract(seal,'$.plan_sha256')=? ORDER BY created,id LIMIT 1""",
            (contract.KIND,key,PARENT)).fetchone()
    if not row:
        raise ValueError("此時期尚未有完整的原研究。")
    doc=registry.read(row[0])
    verify(doc,key)
    return doc

def verify(doc,key):
    if (doc.get("kind")!=contract.KIND or doc.get("state")!="completed" or doc.get("window")!=key
        or doc["version"]!=contract.VERSION or doc["protocol_hash"]!=protocol.digest(doc["registration"])
        or doc["engine"]!=contract.engine_hash() or doc["plan_sha256"]!=PARENT
        or doc["registration"]["plan_sha256"]!=PARENT or doc["scores"]["witnesses_read"]!=0
        or doc["gate"]["passed"] is not False or doc["gate"]["selection_permitted"] is not False
        or doc["boundary"]["witness_quotes"]!=0 or any(doc.get(k) is not v for k,v in contract.LIMITS.items())):
        raise ValueError("只覆核封存且沒有交易權限的開發樣本。")

def inputs(key):
    request=spec()
    prior=original(key)
    source,plan,digest=contract.check(key,PARENT)
    if (source["id"]!=prior["source"] or source["signature"]!=prior["source_hash"] or source["days"]!=prior["days"]
        or source["config"]!=prior["config"] or plan!=prior["registration"]["plan"]):
        raise ValueError("原始選股與公司行動樣本不符。")
    return request,prior,source,plan["windows"][key]

def sealed(key,doc):
    return dict(kind=KIND,version=VERSION,window=key,source=doc["id"],source_hash=doc["signature"],
                review_plan=PLAN,engine=engine(),**LIMITS)
