"""Separate, fixed review requests for risk headroom and dated cash entitlements."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import runtime
from ..alpha_lab import protocol,registry
from ..phase11 import contract,experiments
from ..regime_review import design as predecessor

RISK="position_review"
RIGHT="rights_review"
BOTH=(RISK,RIGHT)
VERSIONS={RISK:"winter-11.2-review",RIGHT:"winter-11.3-review"}
TITLES={RISK:"預留倉位覆核",RIGHT:"收購時點覆核"}
PLANS={RISK:"1ad6b8cb44e3e123f726a1941b6471d51f16c3baed621e46ecb6e15e299ce521",
       RIGHT:"541e6f313f92a59c280f3a08d301c0fe2a8deed1ec031c3aeea88b8df28ce917"}
TRIALS={RISK:61,RIGHT:171}
ARMS=("X/risk","X/regime","X/subset")
LIMITS={**contract.LIMITS,"diagnostic_only":True,"fit_authorized":False,"change_parent":False}

def folder():
    root=runtime.storage_root().resolve()/"data"/"strategy_rsi"/"position_review"
    if root.resolve()!=root:
        raise ValueError("補充研究資料夾位置有誤。")
    return root

def engine():
    root=Path(__file__).resolve().parent
    items={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.glob('*.py'))}
    return protocol.digest(dict(prior=predecessor.engine(),review=items))

def spec(kind):
    if kind not in BOTH:
        raise ValueError("補充項目不存在。")
    p=folder()/(kind+".json")
    if not p.is_file() or p.resolve()!=p or p.stat().st_size>50000:
        raise ValueError("補充方案未安裝或大小異常。")
    raw=p.read_bytes()
    body=json.loads(raw)
    if (hashlib.sha256(raw).hexdigest()!=PLANS[kind] or body["kind"]!=kind or body["version"]!=VERSIONS[kind]
        or body["parent_plan"]!=predecessor.PARENT or body["parent_engine"]!=contract.engine_hash()
        or sum(body["trials"].values())!=TRIALS[kind] or set(body["scenarios"])!=set(experiments.CASES)
        or body["arms"]!=list(ARMS if kind==RISK else experiments.ARMS)
        or any(body[k] is not v for k,v in contract.LIMITS.items())):
        raise ValueError("補充方案、程式或限制與登記不吻合。")
    return body

def inputs(kind,key):
    plan=spec(kind)
    if (key not in contract.WINDOWS or kind==RIGHT and key!="legacy"
        or kind==RISK and (plan["windows"]!=list(contract.WINDOWS) or plan["fraction"]!=.8)):
        raise ValueError("未登記的補充研究時段。")
    _,parent,source,win=predecessor.inputs(key)
    if kind==RIGHT and (parent["id"]!=plan["source"] or parent["signature"]!=plan["source_hash"]):
        raise ValueError("不可使用非原始的收購證據。")
    return plan,parent,source,win

def sealed(kind,key,parent):
    return dict(kind=kind,window=key,version=VERSIONS[kind],source=parent["id"],source_hash=parent["signature"],
                plan_hash=PLANS[kind],engine=engine(),**LIMITS)

def verify(doc):
    k=doc.get("kind")
    if (k not in BOTH or doc.get("state")!="completed" or doc.get("version")!=VERSIONS[k]
        or not isinstance(doc.get("registration"),dict) or "plan" not in doc["registration"]
        or not isinstance(doc.get("gate"),dict) or doc.get("window") not in contract.WINDOWS
        or not isinstance(doc.get("source"),str) or k==RIGHT and doc["window"]!="legacy"
        or doc["protocol_hash"]!=protocol.digest(doc["registration"]) or doc["registration"]["plan"]!=spec(k)
        or doc["gate"]["passed"] is not False or doc["gate"]["selection_permitted"] is not False
        or doc["gate"]["independent_test"] is not False or doc["gate"]["new_trials"]!=TRIALS[k]):
        raise ValueError("補充紀錄未核實或不完整。")
    parent=registry.read(doc["source"])
    predecessor.verify(parent,doc["window"])
    expected=sealed(k,doc["window"],parent)
    if (any(doc.get(field)!=v or doc["registration"].get(field)!=v for field,v in expected.items())
            or any(doc.get(k) is not v for k,v in LIMITS.items())
            or doc["registration"]["id"]!=doc["id"] or doc["registration"]["trial_reservation"]!=TRIALS[k]
            or doc["gate"]["p_value"] is not None or doc["gate"]["prior"]+TRIALS[k]!=doc["gate"]["trials"]
            or any(set(doc[section])!=set(experiments.CASES) or
                   any(set(x)!=set(doc["registration"]["plan"]["arms"]) for x in doc[section].values())
                   for section in ("accounts","audit","attachments"))
            or parent["days"]!=doc["days"] or parent["boundary"]!=doc["boundary"]):
        raise ValueError("研究邊界或上版本核對有誤。")
    return parent
