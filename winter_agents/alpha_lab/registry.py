"""Crash-safe run queue and immutable per-round result snapshots, local to this installation."""
from __future__ import annotations

from contextlib import contextmanager, closing
import json
import re
import sqlite3
import time
from uuid import uuid4

import runtime
from .protocol import encode, digest


def folder():
    return runtime.storage_root() / "data" / "strategy_rsi" / "alpha_lab"


def path():
    return folder() / "jobs.sqlite3"


def check_id(rid):
    if type(rid) is not str or not re.fullmatch("al-[0-9a-f]{32}",rid):
        raise ValueError("研究編號無效。")
    return rid


@contextmanager
def db(write=False):
    if write:
        folder().mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path().as_uri()+("?mode=rwc" if write else "?mode=ro"),
                                 uri=True, timeout=12)) as con, con:
        con.row_factory=sqlite3.Row
        if write:
            con.executescript("""
            CREATE TABLE IF NOT EXISTS jobs(
              id TEXT PRIMARY KEY, created REAL, updated REAL, state TEXT, message TEXT,
              progress REAL, title TEXT, config TEXT, parent TEXT UNIQUE, seal TEXT, trials INTEGER DEFAULT 0
            );
            CREATE UNIQUE INDEX IF NOT EXISTS single_busy ON jobs((1)) WHERE state IN ('queued','running','stopping');
            CREATE TABLE IF NOT EXISTS stages(
              id TEXT, n INTEGER, signature TEXT, body TEXT, PRIMARY KEY(id,n)
            );
            CREATE TABLE IF NOT EXISTS protocols(
              id TEXT, n INTEGER, signature TEXT, body TEXT, PRIMARY KEY(id,n)
            );
            """)
            con.execute("BEGIN IMMEDIATE")
        yield con


BUSY = ("queued","running","stopping")


def reclaim(con):
    """Allow recovery only after a quiet interval *and* release of the old OS process lock."""
    r=con.execute("SELECT id,updated,state FROM jobs WHERE state IN ('queued','running','stopping')").fetchone()
    if r and time.time()-r["updated"]>120:
        with runtime.try_file_lock(folder()/"worker.lock") as idle:
            if idle:
                con.execute("UPDATE jobs SET state='failed',message=?,updated=? WHERE id=?",
                            ("上一次程序已中斷，已保留完成的輪次及樣本使用紀錄。",time.time(),r["id"]))


def submit(cfg, title, seal, parent=None):
    rid = "al-"+uuid4().hex
    now = time.time()
    with db(True) as con:
        reclaim(con)
        if con.execute("SELECT 1 FROM jobs WHERE state IN ('queued','running','stopping')").fetchone():
            raise ValueError("已有本機研究在執行。")
        if parent is not None and con.execute("SELECT 1 FROM jobs WHERE parent=?", (parent,)).fetchone():
            raise ValueError("此方案已申請獨立驗證，不能重開。")
        con.execute("INSERT INTO jobs VALUES(?,?,?,'queued',?,0,?,?,?,?,0)",
                    (rid,now,now,"已登記，等候本機運算。",title,encode(cfg),parent,encode(seal)))
    return rid


class Stopped(Exception):
    pass


def claim(rid):
    with db(True) as con:
        row=con.execute("SELECT * FROM jobs WHERE id=?",(check_id(rid),)).fetchone()
        if not row or row["state"]!="queued":
            raise Stopped()
        con.execute("UPDATE jobs SET state='running',updated=? WHERE id=?",(time.time(),rid))
        return dict(row)


def stop(expected=None):
    with db(True) as con:
        row=con.execute("SELECT id,state FROM jobs WHERE state IN ('queued','running','stopping')").fetchone()
        if row and (expected is None or row["id"]==check_id(expected)):
            new="stopped" if row["state"]=="queued" else "stopping"
            con.execute("UPDATE jobs SET state=?,message=?,updated=? WHERE id=?",
                        (new,"已停止。" if new=="stopped" else "正在等待安全停止點。",time.time(),row["id"]))
        elif expected:
            raise ValueError("本次研究已結束，未改動其他任務。")


def update(rid, state, message, progress=None):
    with db(True) as con:
        found=con.execute("SELECT state FROM jobs WHERE id=?", (rid,)).fetchone()
        if not found or found["state"] not in BUSY:
            raise Stopped()
        if found["state"]=="stopping" and state not in ("failed","stopped"):
            raise Stopped()
        if found["state"]=="stopping":
            state,message="stopped","已停止。已使用的樣本仍保留用途紀錄。"
        con.execute("UPDATE jobs SET state=?,updated=?,message=?,progress=coalesce(?,progress) WHERE id=?",
                    (state,time.time(),message,progress,rid))


def register(rid,n,body):
    signature=digest(body)
    with db(True) as con:
        con.execute("INSERT INTO protocols VALUES(?,?,?,?)",(rid,n,signature,encode(body)))
    return signature


def save(rid,n,result,trials):
    body=encode(result)
    signature=digest(result)
    with db(True) as con:
        state=con.execute("SELECT state FROM jobs WHERE id=?", (rid,)).fetchone()
        if not state or state[0]!="running":
            raise Stopped()
        con.execute("INSERT INTO stages VALUES(?,?,?,?)",(rid,n,signature,body))
        con.execute("UPDATE jobs SET trials=trials+? WHERE id=?", (int(trials),rid))


def prior_trials(start,end):
    with db() as con:
        return int(con.execute("""SELECT coalesce(sum(trials),0) FROM jobs
            WHERE json_extract(config,'$.start')<=? AND json_extract(config,'$.end')>=?""",(end,start)).fetchone()[0])


def read(rid):
    with db() as con:
        rows=con.execute("""SELECT s.n,s.signature AS sign,s.body AS report,p.signature AS seal,p.body AS plan
            FROM stages s JOIN protocols p USING(id,n) WHERE s.id=? ORDER BY s.n""",(check_id(rid),)).fetchall()
        job=con.execute("SELECT state FROM jobs WHERE id=?", (rid,)).fetchone()
        child=con.execute("SELECT id FROM jobs WHERE parent=?", (rid,)).fetchone()
    if not rows or not job:
        raise ValueError("尚無可查閱的完整輪次。")
    for row in rows:
        result=json.loads(row["report"])
        if (result.get("id")!=rid or digest(result)!=row["sign"] or digest(json.loads(row["plan"]))!=row["seal"]
                or result["protocol_hash"]!=row["seal"]):
            raise ValueError("本機研究紀錄指紋不符，拒絕使用。")
    return dict(result,signature=rows[-1]["sign"], validated_by=child[0] if child else None,
                state=job["state"], registration=json.loads(rows[-1]["plan"]))


def summary():
    if not path().is_file():
        return []
    with db() as con:
        result = [dict(r) for r in con.execute("""SELECT j.id,created,updated,state,message,progress,title,parent,
                   EXISTS(SELECT 1 FROM stages s WHERE s.id=j.id) AS readable
                   FROM jobs j ORDER BY created DESC LIMIT 100""")]
    if result and result[0]["state"] in BUSY and time.time()-result[0]["updated"]>120:
        with db(True) as con:
            reclaim(con)
            row=con.execute("SELECT state,message FROM jobs WHERE id=?", (result[0]["id"],)).fetchone()
            result[0].update(dict(row))
    return result
