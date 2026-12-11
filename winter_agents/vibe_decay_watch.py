"""Persistent, locally evaluated factor-IC watches over immutable Winter research evidence."""
from contextlib import closing,contextmanager
from datetime import datetime,timezone
from hashlib import sha256
import json
import math
import sqlite3

from . import a1,vibe_strategy_hub as hub

DB=a1.PRIVATE/"vibe_decay_watch.sqlite3"
VERSION="winter-vibe-decay-watch-v1"
RAW_FIELDS=("signal_date","start","end","n","ic")


def _json(obj):
    return json.dumps(obj,sort_keys=True,separators=(",",":"),allow_nan=False,ensure_ascii=False)


def _hash(obj):
    return sha256(_json(obj).encode()).hexdigest()


def _now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def _db():
    DB.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(DB,timeout=60)) as db,db:
        db.execute("CREATE TABLE IF NOT EXISTS watch(id TEXT PRIMARY KEY, cfg TEXT, obs TEXT, active INTEGER, auto INTEGER, fingerprint TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS checks(wid TEXT, evidence TEXT, source TEXT, unit INTEGER, body TEXT, PRIMARY KEY(wid,evidence))")
        db.execute("BEGIN IMMEDIATE")
        yield db


def watches():
    if not DB.is_file():return []
    with closing(sqlite3.connect(DB.as_uri()+"?mode=ro",uri=True)) as db:
        return [dict(id=k,active=bool(a),auto=bool(b),**json.loads(c)) for k,c,a,b in db.execute(
            "SELECT id,cfg,active,auto FROM watch ORDER BY rowid DESC")]


def findings(key):
    if not DB.is_file():return []
    with closing(sqlite3.connect(DB.as_uri()+"?mode=ro",uri=True)) as db:
        return [dict(evidence_id=h,source_id=s,period=i,**json.loads(b)) for h,s,i,b in db.execute(
            "SELECT evidence,source,unit,body FROM checks WHERE wid=? ORDER BY rowid DESC",(key,))]


def _signature(r,component):
    if r["id"].startswith("FL-"):
        if component!="blend":raise ValueError("Single-factor research uses the overall rank")
        identity=dict(kind="single",protocol=r["protocol"])
    else:
        spec=r["spec"]
        fields=("mode","frequency","universe","currency","pool_kind","factors","scoring","signal","entry","exit","ties","top_k")
        identity={k:spec.get(k) for k in fields}
        if component!="blend" and component not in {f["id"] for f in spec["factors"]}:raise ValueError("Unknown factor")
    return _hash([VERSION,component,identity])


def _plain(rows):
    return [{k:r[k] for k in RAW_FIELDS} for r in rows]


def _assessment(values,limit,threshold):
    """Compare later IC against the frozen baseline even if an upstream version changes its defaults."""
    last=values[-1]
    ratio=last.get("rolling_ic_mean")/threshold if threshold is not None and threshold>0 and len(values)>=10 and last.get("rolling_ic_mean") is not None else None
    return dict(last_end=last["end"],observations=len(values),latest_five_mean=last.get("rolling_ic_mean"),baseline_mean=threshold,
                ratio=ratio,ratio_limit=limit,status="insufficient" if ratio is None else ("alert" if ratio<limit else "within_limit"),
                vibe_rating=last.get("rating"))


def create(result_id,period,component,limit,auto=False):
    if type(period)!=int or period<0 or not 0<float(limit)<=2 or not math.isfinite(float(limit)):raise ValueError("Invalid watch parameters")
    r=hub.load(result_id); sig=_signature(r,component)
    if period>=len(r["periods"]):raise ValueError("Unknown baseline period")
    key="DW-"+_hash([VERSION,result_id,period,component,float(limit)])
    existing=next((w for w in watches() if w["id"]==key),None)
    if existing:return key
    outcome=hub.decay(result_id,period,component);series=outcome["series"]
    if len(series)<5:raise ValueError("建立基準至少需要五次排名相關觀察 / Five IC observations required for a baseline")
    base=math.fsum(x["ic"] for x in series[:5])/5
    cfg=dict(signature=sig,baseline_id=result_id,baseline_period=period,baseline_label=outcome["study_period"],
             component=component,limit=float(limit),baseline_mean=base,baseline_first=series[0]["signal_date"],
             baseline_fifth=series[4]["end"],created_at=_now())
    evidence=_hash([key,result_id,period,VERSION])
    initial=dict(**_assessment(series,float(limit),base),checked_at=_now(),new_observations=len(series),
                 note="baseline",skipped=outcome.get("skipped",[]))
    with _db() as db:
        db.execute("INSERT OR IGNORE INTO watch VALUES(?,?,?,?,?,?)",
                   (key,_json(cfg),_json(_plain(series)),1,int(auto),""))
        db.execute("INSERT OR IGNORE INTO checks VALUES(?,?,?,?,?)",(key,evidence,result_id,period,_json(initial)))
    return key


def configure(key,active,auto):
    with _db() as db:
        cur=db.execute("UPDATE watch SET active=?,auto=? WHERE id=?",(int(active),int(auto),key))
        if cur.rowcount!=1:raise ValueError("Unknown decay watch")


def scan(key):
    candidates=hub.candidates(True)
    with _db() as db:
        state=db.execute("SELECT cfg,obs,active,fingerprint FROM watch WHERE id=?",(key,)).fetchone()
        if not state:raise ValueError("Unknown decay watch")
        cfg,old,active,seen=state
        fingerprint=_hash([VERSION,sorted(candidates)])
        if not active or fingerprint==seen:return []
        cfg,obs=json.loads(cfg),json.loads(old)
        known={r[0] for r in db.execute("SELECT evidence FROM checks WHERE wid=?",(key,))}
    # Heavy, read-only work takes place outside the DB transaction. Recheck evidence
    # and prior observations inside each write to tolerate overlapping sessions.
    targets=[]
    for cid in candidates:
        if cid[:3]!=cfg["baseline_id"][:3]:continue
        study=hub.load(cid)
        try:identity=_signature(study,cfg["component"])
        except ValueError:continue
        if identity!=cfg["signature"]:continue
        for i,p in enumerate(study["periods"]):
            token=_hash([key,cid,i,VERSION])
            if token not in known and p["end"]>obs[-1]["end"]:
                targets.append((p["end"],p["start"],cid,i,token))
    added=[]
    for end,start,cid,i,token in sorted(targets):
        with _db() as db:
            obs=json.loads(db.execute("SELECT obs FROM watch WHERE id=?",(key,)).fetchone()[0])
        if end<=obs[-1]["end"]:continue
        batch=hub.decay(cid,i,cfg["component"])
        with _db() as db:
            obs,active=db.execute("SELECT obs,active FROM watch WHERE id=?",(key,)).fetchone()
            if not active:return added
            if db.execute("SELECT 1 FROM checks WHERE wid=? AND evidence=?",(key,token)).fetchone():continue
            obs=json.loads(obs)
            new=[x for x in _plain(batch["series"]) if x["signal_date"]>=obs[-1]["end"] and x["start"]>obs[-1]["end"]]
            if not new:continue
            all_rows=obs+new
            evaluated=hub._run("decay",observations=all_rows)["series"]
            triggers=[]
            if cfg["baseline_mean"]>0:
                previous_alert=False
                for j,row in enumerate(evaluated):
                    average=row.get("rolling_ic_mean")
                    alert=(j>=9 and average is not None and average/cfg["baseline_mean"]<cfg["limit"])
                    if j>=len(obs) and alert and not previous_alert:triggers.append(row["end"])
                    previous_alert=alert
            check=dict(**_assessment(evaluated,cfg["limit"],cfg["baseline_mean"]),
                       checked_at=_now(),new_observations=len(new),note="updated",skipped=batch.get("skipped",[]),
                       new_breach_dates=triggers)
            db.execute("INSERT INTO checks VALUES(?,?,?,?,?)",(key,token,cid,i,_json(check)))
            db.execute("UPDATE watch SET obs=? WHERE id=?",(_json(all_rows),key))
            added.append(check)
    with _db() as db:db.execute("UPDATE watch SET fingerprint=? WHERE id=?",(fingerprint,key))
    return added

