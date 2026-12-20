"""One bounded poll or one complete research job. All transitions survive loss of the process."""
from __future__ import annotations

import sqlite3
from ..strategy_rsi import cloud, journal, sources
from ..lab_cloud import CloudError
from . import data, forward, funding, planner, protocol, resources, review, samples, store


class Interrupted(Exception):
    pass


def fusion_step(project_id):
    """One bounded development step under the same journal, planner, review and compute locks."""
    from ..fusion_research.station import step as local_step
    return local_step(project_id)


def availability():
    rows=samples.snapshot()
    sizes=[len(set(symbols)-data._blocked(rows,a,b)) for a,b,symbols in data.pools()]
    return max([0,len(data.approved()),len(sources.available()),*sizes]),sum(x//6 for x in sizes)


def _agenda(external=()):
    catalog=data.catalog_id()
    available,capacity=availability()
    with store.connect(True) as db:
        s=store.control(db)
        if s["intent"]!="run" or s["current"]:
            return None
        if s["config"].get("science") and not s["config"]["cloud"]:
            from ..alpha_lab.service import proposals
            external=[*external, *proposals()]
        planner.propose(db,available,catalog,external=external)
        db.execute("UPDATE cr_control SET catalog=? WHERE id=1",(catalog,))
        t=planner.choose(db)
        if t:
            t["capacity"]=capacity
            t["revision"]=s["revision"]
        return t


def _heartbeat():
    s=store.status()
    if s["intent"]!="run" or s["current"]:
        raise Interrupted


def _finish(doc):
    rid=doc["id"]
    if doc["plan"]["cloud"]:
        cloud.finish(doc)
    report,memory=review.examine(doc)
    now=store.now()
    with store.connect(True) as db:
        s=store.control(db)
        if s["current"]!=rid:
            return
        status=report["status"]
        if not db.execute("UPDATE cr_jobs SET finished=?,status=? WHERE run=? AND finished IS NULL",
                          (now,status,rid)).rowcount:
            return
        db.execute("INSERT OR IGNORE INTO cr_reviews VALUES(?,?,?,?,0)",
                   (rid,now,store.encode(report),store.encode(memory)))
        db.execute("UPDATE cr_topics SET status=?,updated=?,reason=? WHERE run=?",
                   ("completed" if status=="passed" else "retired",now,memory["next"],rid))
        # Exposed windows remain permanently in 'seen', even after cancellation or a crash.
        db.execute("DELETE FROM a3_holds WHERE run=?",(rid,))
        from ..quant_science import ledger
        ledger.record(db,doc)
        forward.enqueue(db,doc)
        intent="off" if s["intent"]=="stop" else s["intent"]
        phase={"off":"idle","pause":"paused","run":"resting"}[intent]
        delay=0 if intent!="run" else s["config"]["min_gap"]*60
        if status=="cancelled" and intent=="run":
            delay=1
        note=f"本題已收錄 {report['n']} 版，{report['validation']} 版參與驗證。"+memory["next"]
        if intent=="run" and doc.get("cloud_incident") and "本題研究預算不足" not in doc["cloud_incident"]:
            # Ambiguous transport failures must never trigger a fresh job under a different ID.
            intent,phase,delay="pause","attention",0
            note="模型請求未取得可核對的結果，已停止新付費請求。"+doc["cloud_incident"][:180]
        last=[r[0] for r in db.execute("SELECT status FROM cr_jobs ORDER BY n DESC LIMIT 3")]
        if intent=="run" and len(last)==3 and all(x in ("failed","blocked","expired") for x in last):
            intent,phase,delay="pause","attention",0
            note="連續三題出現執行問題，已暫停，請檢查資料和引擎。"
        db.execute("""UPDATE cr_control SET current=NULL,intent=?,phase=?,detail=?,wake=?,errors=0,updated=? WHERE id=1""",
                   (intent,phase,note,now+delay if delay else 0,now))
        store.log(db,"review",note,rid)
        if intent=="run":
            planner.propose(db,doc["assignment"]["selection"]["eligible"],s["catalog"],
                            external=doc.get("agenda",{}).get("proposals",[]))
    review.daily()


def _run(rid,observer):
    doc=journal.load(rid)
    if doc["state"] not in journal.TERMINAL:
        s=store.status()
        if s["intent"]=="run":
            store.phase("running","執行已鎖定的研究課題。",errors=s["errors"])
        doc=protocol.run(rid,observer)
    if doc["state"] in journal.TERMINAL:
        _finish(doc)
        return
    s=store.status()
    if s["intent"]=="pause":
        store.phase("paused","已在安全檢查點暫停，保留當前題目。",expected="pause")
    elif s["intent"]=="run" and doc.get("wait"):
        wait=doc["wait"]
        _wait(funding.Wait(wait["note"],kind=wait["kind"],wake=wait["wake"]))


def _wait(exc):
    if exc.kind=="consent":
        with store.connect(True) as db:
            if store.control(db)["intent"]=="run":
                db.execute("UPDATE cr_control SET intent='pause',phase='attention',detail=?,wake=0,updated=? WHERE id=1",
                           (str(exc),store.now()))
                store.log(db,"attention",str(exc))
    else:
        store.phase(exc.kind,str(exc),exc.wake or store.now()+300)


def _defer_data(exc,t):
    s=store.status()
    errors=s["errors"]+1 if exc.kind=="network" else 0
    if t and exc.kind=="data":
        with store.connect(True) as db:
            if store.control(db)["intent"]!="run":
                return
            db.execute("UPDATE cr_topics SET status='shelved',reason=?,updated=? WHERE id=? AND status='queued'",
                       (str(exc),store.now(),t["id"]))
            # If a narrower study can still be done, send it to the front of the queue.
            if t["plan"]["need"]=="breadth":
                db.execute("""UPDATE cr_topics SET status='shelved',reason=?,updated=? WHERE status='queued'
                             AND json_extract(plan,'$.need')='breadth'""",(str(exc),store.now()))
                if db.execute("SELECT 1 FROM cr_topics WHERE status='queued' LIMIT 1").fetchone():
                    exc.delay=20
    delay=max(exc.delay,min(6*3600,90*2**min(8,errors-1))) if errors else exc.delay
    store.phase(exc.kind,str(exc),store.now()+delay,errors=errors)


def _housekeeping():
    today=store.day()
    with store.connect() as db:
        last=db.execute("SELECT day,at FROM cr_reports ORDER BY day DESC LIMIT 1").fetchone()
    if not last or last[0]!=today:
        if last:
            review.daily(store.next_day(last[1])-6)
        review.daily()
        forward.check()


def step(*,observer=None,resource=resources.inspect):
    """A safe checkpoint for a scheduler or one-off isolated integration test."""
    with journal.research_slot() as locked:
        if not locked:
            s=store.status()
            if not s["current"] and s["intent"]=="run" and s["wake"]<=store.now():
                store.phase("resources","正在等候另一項策略研究完成，同一時間只執行一題。",store.now()+15)
            return "busy"
        t=None
        try:
            s=store.status()
            if s["intent"]=="off":
                return "off"
            if s["intent"]=="pause" and not s["current"]:
                return "pause"
            if s["current"] and (s["intent"]=="stop" or journal.request(s["current"])=="cancel"):
                _run(s["current"],observer)
                return "cancel"
            if s["intent"]=="pause":
                if s["phase"]=="pausing":
                    _run(s["current"],observer)
                return "pause"
            if s["intent"]!="run":
                return "off"
            _housekeeping()
            if s["wake"]>store.now():
                # A newly published approved dataset can end a wait early.
                if s["phase"]!="data" or s["catalog"]==data.catalog_id():
                    return "waiting"
            stats=resource()
            store.beat(stats)
            if not stats["ok"]:
                store.phase("resources","、".join(stats.get("issues",[]))+"，稍後再查。",store.now()+180)
                return "resources"
            rid=s["current"]
            if not rid:
                store.phase("planning","讀取開發期經驗及已批准的美股資料目錄。",errors=s["errors"])
                review.import_history()
                t=_agenda()
                if not t:
                    raise data.Waiting("暫無新的可檢驗課題，等待資料版本或研究使命更新。")
                s=store.status()
                if t["revision"]!=s["revision"]:
                    return "changed"
                cfg=s["config"]
                cap=funding.preflight(cfg)
                store.phase("sourcing",t["why"]+" 正在核對可用資料。",errors=s["errors"])
                selection,uploads=data.find(t,cfg,_heartbeat)
                _heartbeat()
                if cfg["science"] and cfg["paper_search"]:
                    from ..quant_science import papers,mandate as science
                    with store.connect() as db:
                        ordinal=db.execute("SELECT COUNT(*)+1 FROM cr_jobs").fetchone()[0]
                    role=science.theme(t["plan"],cfg["goal"],ordinal)
                    store.phase("sourcing","檢索公開期刊與預印本，核對日期和可用公式。",errors=s["errors"])
                    papers.refresh(role,selection["start"],_heartbeat)
                    _heartbeat()
                rid=protocol.create(t,selection,uploads,s,cap)
            _run(rid,observer)
            return "studied"
        except Interrupted:
            return "changed"
        except data.Waiting as exc:
            if exc.kind=="data":
                from ..quant_science import papers
                try:
                    papers.while_waiting(_heartbeat)
                except Interrupted:
                    return "changed"
            _defer_data(exc,t)
            return exc.kind
        except funding.Wait as exc:
            _wait(exc)
            return exc.kind
        except CloudError as exc:
            _wait(funding.Wait(str(exc),kind="consent"))
            return "consent"
        except (ValueError,OSError,sqlite3.Error,RuntimeError,ArithmeticError,KeyError) as exc:
            fail(exc)
            return "error"


def fail(exc):
    s=store.status()
    n=s["errors"]+1
    reason=(str(exc)[:160] if isinstance(exc,ValueError) and
            not any(k in str(exc) for k in ("sk-","http","\\","Bearer","password","token"))
            else "研究服務遇到 "+type(exc).__name__)
    if n>=4:
        with store.connect(True) as db:
            if store.control(db)["intent"] in ("run","stop"):
                db.execute("UPDATE cr_control SET phase='attention',intent='pause',detail=?,errors=?,wake=0 WHERE id=1",
                           ("同一步驟多次未完成，請檢查。"+reason,n))
                store.log(db,"attention",reason,s["current"])
    else:
        store.phase("error",reason+"，將在安全檢查點恢復。",store.now()+min(1800,30*2**(n-1)),
                    errors=n,expected=s["intent"])
