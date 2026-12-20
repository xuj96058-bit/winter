"""A3-only, revocable Windows-user consent and calendar caps, subordinate to Winter's ledger."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hmac
import json
import re
import sqlite3
from uuid import uuid4

from .. import background_mandate, lab_cloud, research_budget as ledger
from ..lab_data_sources import _write
from ..strategy_rsi import cloud, mandate
from . import store

SCOPE="a3-continuous-us-research-only-v1"
PREFIX="crsi_"


class Wait(lab_cloud.CloudError):
    def __init__(self,note,*,kind="budget",wake=0):
        super().__init__(note)
        self.kind,self.wake=kind,wake


def _file(identifier):
    if not re.fullmatch("[a-f0-9]{32}",identifier):
        raise ValueError("無 A3 長期授權。")
    return store.folder()/("a3-"+identifier+".dpapi")


def grant(cfg, key, *, confirmed=False):
    if confirmed is not True or not isinstance(key,str) or not re.fullmatch(r"[!-~]{12,4096}",key):
        raise ValueError("A3 須使用獨立確認的 OpenAI 連線。")
    cfg=store.validate({**cfg,"cloud":True})
    if key in store.encode(cfg):
        raise ValueError("請勿將金鑰放入研究內容。")
    gid=uuid4().hex
    token=dict(scope=SCOPE,model=cfg["model"],key=key,user=background_mandate._identity(),
               id=gid,daily=cfg["daily"],monthly=cfg["monthly"],at=store.now())
    # CryptProtectData without machine scope. Never read a macro or a session credential.
    secret=background_mandate._crypt(store.encode(token).encode(),True)
    with store.connect(True) as db:
        s=store.control(db)
        if s["intent"]!="off" or s["current"]:
            raise ValueError("請先停止長期研究，再變更長期付費授權。")
        _write(_file(gid),secret)
        db.execute("UPDATE cr_control SET config=?,grant_id=?,revision=revision+1,updated=? WHERE id=1",
                   (store.encode(cfg),gid,store.now()))
        store.log(db,"consent",f"已獨立授權美股 A3，香港日限 US$ {cfg['daily']:g}、月限 US$ {cfg['monthly']:g}，可隨時撤銷。")
    if s["grant_id"]:
        _file(s["grant_id"]).unlink(missing_ok=True)


def revoke():
    with store.connect(True) as db:
        s=store.control(db)
        cfg={**s["config"],"cloud":False}
        rid=s["current"]
        if rid:
            db.execute("UPDATE tasks SET request='cancel' WHERE id=?",(rid,))
        db.execute("""UPDATE cr_control SET config=?,grant_id='',intent=?,phase=?,revision=revision+1,wake=0,
                   updated=?,detail='已撤銷 A3 付費權限，不再提交新請求。' WHERE id=1""",
                   (store.encode(cfg),"stop" if rid else "off","stopping" if rid else "idle",store.now()))
        store.log(db,"revoke","已撤銷 A3 授權，已發送的請求仍須結算。",rid)
    if s["grant_id"]:
        _file(s["grant_id"]).unlink(missing_ok=True)


def credential(state):
    cfg=state["config"]
    try:
        gid=state["grant_id"]
        if not cfg["cloud"] or not gid:
            raise ValueError
        raw=_file(gid).read_bytes()
        if not 0<len(raw)<16384:
            raise ValueError
        doc=json.loads(background_mandate._crypt(raw,False))
        if (doc["scope"]!=SCOPE or doc["user"]!=background_mandate._identity() or doc["id"]!=gid
                or doc["model"]!=cfg["model"] or not cfg["daily"]<=doc["daily"] or not cfg["monthly"]<=doc["monthly"]
                or not re.fullmatch(r"[!-~]{12,4096}",doc["key"])):
            raise ValueError
        return doc["key"]
    except Exception:
        raise Wait("A3 長期授權未就緒或已撤銷，沒有發送請求。",kind="consent") from None


def assert_job(rid, plan, key=None):
    with store.connect() as db:
        s=store.control(db)
        row=db.execute("""SELECT j.grant_id,t.request,j.seal,j.assignment FROM cr_jobs j
                         JOIN tasks t ON j.run=t.id WHERE j.run=? AND j.finished IS NULL""",(rid,)).fetchone()
    if (not row or s["current"]!=rid or s["intent"]!="run" or row[1] or not s["grant_id"]
            or row[0]!=s["grant_id"] or not s["config"]["cloud"]):
        raise Wait("長期研究已被暫停、停止或撤銷，未提交新要求。",kind="consent")
    obj=json.loads(row[3])
    if (mandate.fingerprint(obj)!=row[2] or plan["model"]!=s["config"]["model"]
            or obj["plan_hash"]!=mandate.fingerprint(plan) or not plan["cloud"]):
        raise Wait("研究使命、模型或授權範圍已變動。",kind="consent")
    if key is not None and not hmac.compare_digest(credential(s),key):
        raise Wait("該連線不屬於本次 A3 長期授權。",kind="consent")
    return s


def _amounts(db,day,at=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_budget_ledger'").fetchone():
        return (0.,0.,0.,0.,0.)
    query="""WITH charges AS (
        SELECT hk_date,charged_usd,reserved_usd,conservative_estimate,
            CASE WHEN state='reserved_unsubmitted' AND lease_until<=? THEN 'released'
                 WHEN state='in_flight' AND lease_until<=? THEN 'expired_uncertain' ELSE state END AS state
        FROM daily_budget_ledger WHERE substr(stage,1,5)='crsi_' AND substr(hk_date,1,7)=?
        ), costs AS (
        SELECT hk_date,CASE WHEN state IN ('reserved_unsubmitted','in_flight') THEN reserved_usd ELSE 0 END AS pending,
        CASE WHEN state IN ('settled','expired_uncertain') THEN COALESCE(charged_usd,reserved_usd) ELSE 0 END AS spent,
        conservative_estimate OR state='expired_uncertain' AS estimated FROM charges)
        SELECT IFNULL(SUM(CASE WHEN hk_date=? THEN spent ELSE 0 END),0),
               IFNULL(SUM(CASE WHEN hk_date=? THEN pending ELSE 0 END),0), IFNULL(SUM(spent),0),
               IFNULL(SUM(pending),0),IFNULL(SUM(CASE WHEN estimated THEN spent ELSE 0 END),0) FROM costs"""
    stamp=(at or datetime.now(timezone.utc)).isoformat()
    return tuple(round(float(x),6) for x in db.execute(query,(stamp,stamp,day[:7],day,day)).fetchone())


def summary(at=None):
    ts=datetime.fromtimestamp(store.now() if at is None else at,timezone.utc)
    day=ledger.hk_today(ts)
    path=ledger._file(None)
    shared=ledger.daily_budget_summary(now=ts)
    vals=(0.,)*5
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=8)) as db:
            vals=_amounts(db,day,ts)
    daily,reserved,month,pending,uncertain=vals
    cfg=store.status()["config"]
    left=max(0.,min(cfg["daily"]-daily-reserved,cfg["monthly"]-month-pending,shared["available_usd"]))
    return dict(day=day,daily=daily,reserved=reserved,month=month,pending=pending,uncertain=uncertain,
                shared=shared,available=round(left,6),task=ledger.task_limit(),daily_cap=cfg["daily"],monthly_cap=cfg["monthly"])


def authorize_reservation(db,job,day,amount,*,now=None,daily_limit=ledger.DAILY_LIMIT_USD):
    # Invoked by research_budget.reserve_paid_call while holding the shared ledger's write lock.
    rec=db.execute("SELECT options FROM jobs WHERE id=? AND status='rsi_processing'",(job,)).fetchone()
    opts=json.loads(rec[0]) if rec else {}
    if (not opts.get("continuous") or opts.get("allow_paid") is not True
            or opts.get("strategy_rsi_cloud") is not True or job!="job-"+opts["run"][3:]):
        raise lab_cloud.CloudError("未識別的 A3 長期研究任務。")
    with store.connect() as state_db:
        cfg=store.control(state_db)
        row=state_db.execute("""SELECT grant_id,seal,assignment FROM cr_jobs WHERE run=? AND finished IS NULL""",
                             (opts["run"],)).fetchone()
    if (not row or not cfg["grant_id"] or cfg["grant_id"]!=row[0] or cfg["intent"]!="run"
        or cfg["current"]!=opts["run"] or not cfg["config"]["cloud"] or opts["continuous"]!=row[1]
        or opts["plan_hash"]!=json.loads(row[2])["plan_hash"]):
        raise Wait("A3 授權與帳本範圍不符。",kind="consent")
    enforce(db,day,amount,cfg["config"],at=now)
    room=ledger.daily_budget_status(db,daily_limit_usd=min(daily_limit,ledger.DAILY_LIMIT_USD),now=now)
    if room["available_usd"]+1e-9<amount:
        retry=min(store.next_day(),store.now()+300) if room["reserved_usd"] else store.next_day()
        raise Wait("Winter 共用餘額已被其他研究使用，沒有送出請求，稍後自動繼續。",wake=retry)


def enforce(db,day,amount,cfg,at=None):
    spent,reserved,month,pending,_=_amounts(db,day,at)
    if round(month+pending+amount,6)>cfg["monthly"]:
        raise Wait("本月 A3 餘額不足以預留這一步，下月再繼續。",wake=store.next_day(month=True))
    if round(spent+reserved+amount,6)>cfg["daily"]:
        raise Wait("今日 A3 餘額不足以預留這一步，明天再繼續。",wake=store.next_day())


def _recheck(fees,minimum):
    monthly=fees["monthly_cap"]-fees["month"]-fees["pending"]<minimum
    deadline=store.next_day(month=monthly)
    if (fees["pending"] if monthly else fees["reserved"]+fees["shared"]["reserved_usd"]):
        deadline=min(deadline,store.now()+300)
    return deadline


def preflight(cfg):
    if not cfg["cloud"]:
        return 0.
    credential(store.status())
    fees=summary()
    if fees["task"]<=0:
        raise Wait("Winter 單題上限是零。",kind="consent")
    cap=min(fees["task"],cfg["daily"],cfg["monthly"])
    if fees["available"]<min(cap,.15):
        raise Wait("餘額不足以開始新題，會自動再檢查。",wake=_recheck(fees,min(cap,.15)))
    return cap


class Writer(cloud.Writer):
    _prefix=PREFIX

    def __init__(self,job,key,path,doc):
        self._plan=doc["plan"]
        self._continuous=doc["continuous"]
        super().__init__(job,key,path,doc)

    def _same_scope(self,options):
        return options.get("continuous")==self._continuous and super()._same_scope(options)

    def _before_flight(self):
        assert_job(self.identity,self._plan,self._key)

    def _reserve(self,name,ceiling):
        self._before_flight()
        fees=summary()
        if ceiling>min(fees["daily_cap"],fees["monthly_cap"],fees["task"]):
            raise Wait("單次預留高於設定上限，請降低模型用量或修改授權。",kind="consent")
        if fees["available"]+1e-9<ceiling:
            raise Wait("不足以預留下一個模型步驟，已保存進度。",wake=_recheck(fees,ceiling))
        # No retry on an ambiguous send. A refused reservation (before dispatch)
        # may release its unsubmitted stage; confirmed rejections get a new stage ID.
        try:
            return super()._reserve(name,ceiling)
        except Wait:
            with closing(sqlite3.connect(self._path,timeout=8)) as db,db:
                db.execute("""DELETE FROM research_stage_budget WHERE job_id=? AND stage=? AND COALESCE(charged,0)=0
                             AND NOT EXISTS (SELECT 1 FROM daily_budget_ledger WHERE job_id=? AND stage=?
                                             AND state<>'released')""",
                           (self._job,name,self._job,name))
            raise

    def ask(self,stage,*args,**kw):
        # The only retryable response is an explicit transient 429 with a released reservation.
        current=stage
        with closing(sqlite3.connect(self._path,timeout=8)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS cr_retry(job TEXT,stage TEXT,n INTEGER,after_ts INTEGER,
                          PRIMARY KEY(job,stage))""")
            retry=db.execute("SELECT n,after_ts FROM cr_retry WHERE job=? AND stage=?",(self._job,stage)).fetchone()
        n=retry[0] if retry else 0
        if n:
            if store.now()<retry[1]:
                raise Wait("等待服務商限流解除。",kind="network",wake=retry[1])
            current+=f"_retry{n}"
        try:
            return super().ask(current,*args,**kw)
        except lab_cloud.CloudError as exc:
            if n>=2 or not getattr(exc,"temporary_limit",False):
                raise
            wake=store.now()+(90 if n==0 else 600)
            with closing(sqlite3.connect(self._path,timeout=8)) as db,db:
                db.execute("INSERT OR REPLACE INTO cr_retry VALUES(?,?,?,?)",(self._job,stage,n+1,wake))
            raise Wait("服務商暫時限流，原額度已釋放，稍後有限次重試。",kind="network",wake=wake) from None
