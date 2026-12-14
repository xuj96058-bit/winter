"""Bounded research maintenance. No order APIs, paid models or arbitrary jobs."""
from contextlib import closing, contextmanager
from datetime import datetime, UTC
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from zipfile import ZipFile, ZIP_DEFLATED

WINDOWS={"health":1800, "panel":21600, "inbox":300, "quotes":3600, "backup":86400, "investat":21600}
WINDOWS.update(public_news=10800,targets=900,filings=3600,finra=3600,nasdaq=3600,ib=21600,fc=2700,eps=5400)
LOCAL=("health","panel","inbox","backup")
POLL_SECONDS=45
FILES={"data":"data/evidence_data/ledger.sqlite3",
       "forward":"data/evidence_forward/ledger.sqlite3",
       "analyst":"engine/memory_training/private/fundamental_forecasts.sqlite3",
       "validation":"data/evidence_eval/runs.sqlite3",
       "filing_queue":"data/evidence_filings/checkpoints.sqlite3",
       "loan_archive":"data/evidence_loan_archive/observations.sqlite3",
       "market":"data/evidence_market/public.sqlite3"}


def home(root):
    p=Path(root)/"data/evidence_ops"
    if not p.resolve().is_relative_to(Path(root).resolve()):raise ValueError("unsafe path")
    return p


@contextmanager
def _db(root):
    path=home(root)
    path.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path/"queue.sqlite3",timeout=10)) as db, db:
        db.row_factory=sqlite3.Row
        db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs(
          name TEXT PRIMARY KEY, enabled INTEGER DEFAULT 0, due REAL DEFAULT 0, lease REAL DEFAULT 0,
          owner TEXT, failures INTEGER DEFAULT 0, last_ok REAL, last_attempt REAL, result TEXT);
        CREATE TABLE IF NOT EXISTS audit(
          name TEXT, time REAL, state TEXT, details TEXT);
        CREATE TABLE IF NOT EXISTS heartbeat(id INTEGER PRIMARY KEY, time REAL);
        """)
        db.execute("BEGIN IMMEDIATE")
        db.executemany("INSERT OR IGNORE INTO jobs(name) VALUES (?)",[(k,) for k in WINDOWS])
        yield db


def settings(root,enabled):
    if not set(enabled)<=WINDOWS.keys():raise ValueError("unknown job")
    with _db(root) as db:
        for name in WINDOWS:
            db.execute("UPDATE jobs SET enabled=? WHERE name=?",(int(name in enabled),name))
        db.execute("INSERT INTO audit VALUES (?,?,?,?)",("config",time.time(),"saved",json.dumps(sorted(enabled))))


def enable(root,names):
    """Enable only jobs requested by a new registration. Preserve all other choices."""
    names=set(names)
    if not names or not names<=WINDOWS.keys():raise ValueError("unknown job")
    with _db(root) as db:
        db.executemany("UPDATE jobs SET enabled=1 WHERE name=?",[(k,) for k in names])
        db.execute("INSERT INTO audit VALUES (?,?,?,?)",("config",time.time(),"enabled",json.dumps(sorted(names))))


def snapshot(root):
    if not (home(root)/"queue.sqlite3").is_file():
        return {"jobs":[dict(name=k,enabled=False) for k in WINDOWS],"heartbeat":None,"events":[]}
    with closing(sqlite3.connect((home(root)/"queue.sqlite3").resolve().as_uri()+"?mode=ro",uri=True)) as db:
        db.row_factory=sqlite3.Row
        jobs={r["name"]:dict(r) for r in db.execute("SELECT name,enabled,failures,due,lease,last_ok,last_attempt,result FROM jobs")}
        return dict(jobs=[jobs.get(k,dict(name=k,enabled=False)) for k in WINDOWS],
                    heartbeat=db.execute("SELECT max(time) FROM heartbeat").fetchone()[0],
                    events=[dict(r) for r in db.execute("SELECT * FROM audit ORDER BY rowid DESC LIMIT 25")])


def claim(root,name,now):
    if name not in WINDOWS:raise ValueError("unknown job")
    with _db(root) as db:
        item=db.execute("SELECT * FROM jobs WHERE name=?",(name,)).fetchone()
        if not item["enabled"] or now<max(item["due"],item["lease"]):return None
        owner=uuid.uuid4().hex
        if item["owner"]:
            db.execute("INSERT INTO audit VALUES (?,?,?,?)",(name,now,"recovered","expired lease"))
        db.execute("UPDATE jobs SET owner=?,lease=?,last_attempt=? WHERE name=?",(owner,now+900,now,name))
        return owner


def _incomplete(result):
    """Distinguish an expected wait from a blocked or incomplete observation."""
    # Not due yet (waiting / pending), no new rows and duplicates are normal.
    # A wait for a missing dependency still carries diagnostic reasons.
    return any(result.get(k) for k in (
        "failed","partial","error","errors","problem","reasons","unavailable",
        "overdue","missed","version_errors","gaps","held",
    ))


def finish(root,name,owner,now,result,*,error=None):
    with _db(root) as db:
        row=db.execute("SELECT failures FROM jobs WHERE name=? AND owner=?",(name,owner)).fetchone()
        if not row:return False
        fails=row[0]+1 if error else 0
        pause=bool(error) and ((fails>=5 and name not in {"targets","quotes","public_news","finra","nasdaq","fc","eps","ib","filings"}) or
                              error in ("authentication","missing_token","invalid_token"))
        wait=WINDOWS[name] if not error else min(3600,120*2**min(fails,5))
        if error=="rate_limit":wait=86400
        partial=not error and _incomplete(result)
        if partial:wait=900 if name in ("quotes","targets") else WINDOWS[name]
        # Keep raw failed counts intact. A missed decision and an HTTP failure
        # are distinct, even when neither should advance the last success time.
        outcome={"error":error} if error else dict(result,incomplete=True) if partial else result
        msg=json.dumps(outcome,ensure_ascii=False,allow_nan=False)
        db.execute("""UPDATE jobs SET due=?,lease=0,owner=NULL,failures=?,result=?,
            last_ok=CASE WHEN ? THEN last_ok ELSE ? END,enabled=CASE WHEN ? THEN 0 ELSE enabled END
            WHERE name=? AND owner=?""",(now+wait,fails,msg,bool(error or partial),now,pause,name,owner))
        db.execute("INSERT INTO audit VALUES (?,?,?,?)",
                   (name,now,"paused" if pause else "retry" if error else "partial" if partial else "ok",msg))
        return True


def _check_sql(path):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:raise ValueError("snapshot invalid")


def backup(root):
    """Online SQLite copy; only our research stores. Validate before rolling a daily slot."""
    base=home(root)/"backups"
    base.mkdir(parents=True,exist_ok=True)
    if shutil.disk_usage(base).free<1024**3:raise OSError("low disk space")
    receipt={}
    with tempfile.TemporaryDirectory(dir=base) as td:
        tmp=Path(td)
        archive=tmp/"bundle.zip"
        with ZipFile(archive,"w",compression=ZIP_DEFLATED) as z:
            for name,rel in FILES.items():
                source=Path(root)/rel
                if not source.is_file():continue
                if not source.resolve().is_relative_to(Path(root).resolve()):raise ValueError("unsafe store")
                out=tmp/(name+".sqlite3")
                start=time.monotonic()
                def guard(*args):
                    if time.monotonic()-start>60:raise TimeoutError("busy")
                with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as src,closing(sqlite3.connect(out)) as dst:
                    src.backup(dst,pages=128,progress=guard)
                _check_sql(out)
                receipt[name]=sha256(out.read_bytes()).hexdigest()
                z.write(out,out.name)
            z.writestr("manifest.json",json.dumps(receipt))
        if not receipt:return {"stores":0}
        slot=base/("research-"+str(datetime.now(UTC).date().toordinal()%7)+".zip")
        restore_check(archive,tmp/"check")
        os.replace(archive,slot)
        return dict(stores=len(receipt),sha256=sha256(slot.read_bytes()).hexdigest(),file=slot.name)


def restore_check(archive,empty_dir):
    """Reconstruct into a new directory only. Never replace a working database."""
    empty_dir.mkdir(parents=True,exist_ok=False)
    with ZipFile(archive) as z:
        if sum(i.file_size for i in z.infolist())>2*1024**3 or len(z.namelist())>len(FILES)+1:
            raise ValueError("backup limits")
        manifest=json.loads(z.read("manifest.json"))
        if not manifest or not set(manifest)<=FILES.keys(): raise ValueError("invalid manifest")
        for name,expected in manifest.items():
            target=empty_dir/(name+".sqlite3")
            data=z.read(target.name)
            if sha256(data).hexdigest()!=expected:raise ValueError("invalid backup")
            target.write_bytes(data)
            _check_sql(target)
    return len(manifest)


def _run(root,name):
    if name=="health":
        from .evidence_data import quality_report
        q=quality_report(root)
        from .evidence_forward import plans
        p=plans(root)
        if shutil.disk_usage(root).free<1024**3:raise OSError("low disk space")
        # Capture log heads separately from the main ledger for later comparison.
        heads={v["id"]:v["head"] for v in p}
        path=home(root)/"observations.jsonl"
        if path.exists():
            with path.open(encoding="utf8") as stream:
                history={(k,h) for line in stream for k,h in json.loads(line)["heads"].items()}
            if history:
                ledger=root/FILES["forward"]
                with closing(sqlite3.connect(ledger.resolve().as_uri()+"?mode=ro",uri=True)) as db:
                    for key,head in history:
                        if not db.execute("SELECT 1 FROM events WHERE plan=? AND hash=?",(key,head)).fetchone():
                            raise ValueError("forward head missing")
        if heads:
            path.parent.mkdir(parents=True,exist_ok=True)
            with path.open("a",encoding="utf8") as stream:
                stream.write(json.dumps(dict(utc=datetime.now(UTC).isoformat(),heads=heads))+"\n")
        from . import evidence_targets as auto
        drift=sum(not i["frozen_version_matches"] or (i["plan"]["kind"]=="linked" and
                  i["plan"]["target_version"]!=auto._version()) for i in p)
        return dict(records=q["records"],gaps=len(q["gaps"]),pending=q["pending"],
                    missed=sum(i["missed"] for i in p),overdue=sum(i["overdue"] for i in p),
                    version_errors=drift)
    if name=="inbox":
        from .evidence_targets import ingest_inbox
        report=ingest_inbox(root)
        if report["errors"]:raise ValueError("invalid inbox")
        return report
    if name=="panel":
        from .evidence_feed import sync_panel
        return sync_panel(root)
    if name=="backup":return backup(root)
    if name=="public_news":
        from . import news_signal_channels as channels
        # Existing user settings are honoured by refresh. Never enqueue notifications.
        wanted={"apple","nvidia","costco_ir","finra_news","bls_cpi","bls_employment"}
        sources=[s for s in channels.catalog() if s.id in wanted]
        out=channels.refresh(path=root/"engine/modules/news/data/news.sqlite3",sources=sources)
        return dict(added=out["added"],updated=out["updated"],
                    sources={x["id"]:x["status"] for x in out["sources"]},
                    failed=sum(x["status"] in {"unavailable","partial","reference_only"} for x in out["sources"]))
    if name=="targets":
        from .evidence_targets import collect_ready
        return collect_ready(root,refresh=True)
    if name=="filings":
        from .evidence_filings import refresh
        out=refresh(root,limit=1)
        return {**out,"failed":out["unavailable"]}
    if name in ("finra","nasdaq","ib","fc","eps"):
        from .evidence_market import refresh
        return refresh(root,name)
    if name=="quotes":
        from .evidence_quotes import collect_ready
        report=collect_ready(root)
        return report
    if name=="investat":
        from .evidence_feed import TOPICS,sync
        slot=int(time.time()//WINDOWS[name])%len(TOPICS)
        return sync(root,ticker=TOPICS[slot],limit=4,details=1)
    raise ValueError("unknown job")


def tick(root,*,lane="all",stop=None):
    """Manual ticks still run all jobs synchronously. Only maintenance emits a heartbeat."""
    if lane not in ("all","maintenance","targets"):
        raise ValueError("unknown worker")
    if not (home(root)/"queue.sqlite3").is_file():return
    with _db(root) as db:
        if lane!="targets":
            db.execute("INSERT OR REPLACE INTO heartbeat VALUES(1,?)",(time.time(),))
        enabled=[r[0] for r in db.execute("SELECT name FROM jobs WHERE enabled=1")]
    for name in sorted(enabled,key=lambda n:n!="targets"):
        if stop is not None and stop.is_set():return
        if lane=="targets" and name!="targets":continue
        if lane=="maintenance" and name=="targets":continue
        if name not in WINDOWS: continue
        owner=claim(root,name,time.time())
        if not owner:continue
        try:
            result=_run(root,name)
        except Exception as ex:
            category=getattr(ex,"category",None)
            error=category if category in ("rate_limit","authentication","missing_token","invalid_token","timeout") else type(ex).__name__
            if name in ("quotes","targets") and isinstance(ex,ConnectionRefusedError):error="rate_limit"
            finish(root,name,owner,time.time(),{},error=error)
        else: finish(root,name,owner,time.time(),result)


def start(root):
    """Independent clocks keep a slow public source or model from blocking the other worker."""
    stop=threading.Event()
    def worker(lane):
        while not stop.wait(POLL_SECONDS):
            try:tick(root,lane=lane,stop=stop)
            except Exception:
                import logging
                logging.getLogger(__name__).warning("Winter %s queue unavailable. Retrying in %s seconds.",lane,POLL_SECONDS)
    for lane in ("maintenance","targets"):
        threading.Thread(target=worker,args=(lane,),daemon=True,name="winter-research-"+lane).start()
    return stop
