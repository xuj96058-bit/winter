"""Two stores: learning sees development only; the independent registrar sees sealed decisions."""
from __future__ import annotations

from collections import Counter
import json

from . import catalog,algebra
from ..continuous import store

STATES={"experiment":"研究候選","rejected":"未通過","validated":"獨立樣本通過，待重測",
        "replicated":"跨期重現，待前瞻","observed":"前瞻觀察通過，限研究重用","quarantined":"衰減或完整性存疑，已隔離"}


def _unpack(body,seal):
    value=json.loads(body)
    if catalog.fingerprint(value)!=seal:
        raise ValueError("模型研究檔案指紋錯誤。")
    return value


def development(db,start):
    """The only method the experiment designer may use. Dated rows contain no OOS fields."""
    rows=db.execute("""SELECT body,seal,lo,hi,identity FROM cr_formula_trials WHERE hi<?
                         ORDER BY rowid DESC LIMIT 256""",(start,))
    counts=Counter()
    factors=[]
    ranked=[]
    actions=Counter()
    avoided=set()
    decisions=set()
    for body,seal,lo,hi,identity in rows:
        r=_unpack(body,seal)
        if (r["hi"],r["lo"],r["identity"])!=(hi,lo,identity):
            raise ValueError("開發記憶的研究期與封存紀錄不符。")
        counts.update(r["issues"])
        action=r.get("advice",{}).get("action","")
        if action:
            actions[action]+=1
        if r["factor"]:
            factors.append(r["factor"])
        if identity in decisions:
            continue
        if action:
            decisions.add(identity)
        if action in ("retire","redesign"):
            avoided.add(identity)
        if (r.get("eligible") and identity not in avoided
                and r["outcome"] not in ("invalid","disproved","duplicate")):
            ranked.append(r)
    ranked.sort(key=lambda x:(x.get("advice",{}).get("action")=="continue",
                              x["outcome"]=="shortlist",x["utility"]),reverse=True)
    replay=[]
    for r in ranked:
        if any(x["identity"]==r["identity"] for x in replay):
            continue
        replay.append({k:r[k] for k in ("identity","formula","inputs","factor","source_ids")})
        if len(replay)==5:
            break
    return dict(issues=dict(counts.most_common(8)),tested_factors=sorted(set(factors)),replay=replay,
                actions=dict(actions),avoid=sorted(avoided))


def _key(model):
    return catalog.fingerprint([model["identity"],model["implementation"]])


def _read(db,key):
    row=db.execute("SELECT body,seal,state FROM cr_model_status WHERE identity=?",(key,)).fetchone()
    if not row:
        return None
    value=_unpack(row[0],row[1])
    if value["state"]!=row[2] or value["key"]!=key:
        raise ValueError("模型狀態核對失敗。")
    return value


def _save(db,r):
    db.execute("INSERT OR REPLACE INTO cr_model_status VALUES(?,?,?,?,?)",
               (r["key"],r["state"],store.now(),store.encode(r),catalog.fingerprint(r)))


def records(db,limit=100):
    return [_read(db,row[0]) for row in db.execute(
        "SELECT identity FROM cr_model_status ORDER BY at DESC,rowid DESC LIMIT ?",(limit,))]


def eligible(db,model):
    status=_read(db,_key(model))
    return not status or status["state"]!="quarantined"


def _record_status(db,doc,trial):
    model=trial["model"]
    key=_key(model)
    r=_read(db,key) or dict(key=key,state="experiment",identity=model["identity"],version=model["version"],
                           formula=model["formula"],inputs=model["inputs"],implementation=model["implementation"],
                           evidence=[],execution_authorized=False,observations=[])
    rid=doc["id"]
    if any(e["run"]==rid for e in r["evidence"]):
        return
    final=doc.get("final") or {}
    winner=final.get("index")==trial["index"]
    status=(doc.get("decision") or {}).get("status","")
    checked=doc.get("robustness",{}).get("passed") and doc.get("development_seal") and doc.get("opened")
    passed=bool(winner and checked and status=="passed" and final.get("passed") and
                final.get("multiplicity",{}).get("passed") and doc.get("execution_authorized") is False)
    lo=doc["periods"]["train"]["start"]
    hi=doc["periods"]["final"]["end"]
    new=not any(e["counts"] and lo<=e["hi"] and hi>=e["lo"] for e in r["evidence"])
    r["evidence"].append(dict(run=rid,version=trial["index"]+1,lo=lo,hi=hi,passed=passed,
                              counts=passed and new,source_ids=trial.get("lineage",{}).get("source_ids",[]),
                              finalist=winner,seal=doc.get("seal","") if winner else ""))
    n=sum(e["counts"] for e in r["evidence"])
    if r["state"]!="quarantined":
        if winner and not passed and n:
            r["state"]="quarantined"
        elif n>=2:
            r["state"]="observed" if any(o["ok"] for o in r["observations"]) else "replicated"
        elif n:
            r["state"]="validated"
        elif status=="rejected":
            r["state"]="rejected"
    _save(db,r)


def record(db,doc):
    if not doc.get("science"):
        return
    span=doc["periods"]["train"]
    versions=[a for a in doc["attempts"] if a.get("formula")]
    for a in versions:
        model=a.get("model",{})
        key=model.get("identity",catalog.fingerprint(["rejected",a["formula"]]))
        factor=next((n for n in model.get("inputs",[]) if n not in catalog.DEFS),"")
        advice=doc.get("model_audit",{}).get("advice",{}).get(f"V{a['index']+1}",{})
        issues=[x["code"] for x in a.get("diagnosis",{}).get("issues",[])]
        issues.extend(k for k in (a.get("model_failure"),advice.get("issue")) if k)
        value=dict(run=doc["id"],version=a["index"]+1,identity=key,origin=a.get("intervention","unknown"),
                   formula=model.get("formula",""),inputs=model.get("inputs",[]),factor=factor,
                   lo=span["start"],hi=span["end"],eligible=bool(model and not a.get("duplicate") and a.get("train")),
                   utility=round(a.get("score",-1e6),8),outcome=a["outcome"],
                   issues=list(dict.fromkeys(issues)),advice=advice,
                   source_ids=a.get("lineage",{}).get("source_ids",[]),
                   parents=a.get("lineage",{}).get("parents",[]))
        db.execute("INSERT OR IGNORE INTO cr_formula_trials VALUES(?,?,?,?,?,?,?,?)",
                   (doc["id"],value["version"],key,value["origin"],span["start"],span["end"],
                    store.encode(value),catalog.fingerprint(value)))
    # One piece of evidence per job per estimator, preferentially the one actually opened.
    for a in sorted(versions,key=lambda v:v["index"]!=(doc.get("final") or {}).get("index")):
        if a.get("model"):
            _record_status(db,doc,a)


def observe(db,doc,body):
    item=doc["attempts"][doc["final"]["index"]]
    if not item.get("model"):
        return
    entry=_read(db,_key(item["model"]))
    if not entry:
        raise ValueError("前瞻找不到原始模型。")
    if any(o["run"]==doc["id"] for o in entry["observations"]):
        return
    m=body["metrics"]
    ok=bool(m["return_pct"]>0 and m["drawdown_pct"]<=doc["plan"]["max_dd"] and m["trades"]>=10
            and not m["missing_held"] and not m["unresolved"])
    entry["observations"].append(dict(run=doc["id"],ok=ok,span=body["span"],return_pct=m["return_pct"],
                                      drawdown_pct=m["drawdown_pct"]))
    if not ok:
        entry["state"]="quarantined"
    elif entry["state"]=="replicated":
        entry["state"]="observed"
    _save(db,entry)
