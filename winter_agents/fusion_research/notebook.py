"""Append-only index alongside the original autonomous research tables, never rewrite an older result."""
from __future__ import annotations
import json,sqlite3
from contextlib import closing
from ..alpha_lab import protocol
from ..continuous import store
from ..strategy_rsi import sources
from . import mission,diagnostic as dg
from .boundary import require
SCHEMA="""
CREATE TABLE IF NOT EXISTS cr_fusion_decisions(
 campaign TEXT NOT NULL, iteration INTEGER NOT NULL, at INTEGER NOT NULL, proof TEXT NOT NULL UNIQUE,
 signature TEXT NOT NULL UNIQUE, after_run TEXT, proposal TEXT, design_key TEXT, body TEXT NOT NULL,
 PRIMARY KEY(campaign,iteration), UNIQUE(campaign,design_key)
);
CREATE TABLE IF NOT EXISTS cr_fusion_lessons(
 campaign TEXT NOT NULL, key TEXT NOT NULL, start_iteration INTEGER NOT NULL, origin TEXT NOT NULL, status TEXT NOT NULL,
 method TEXT NOT NULL, scope TEXT NOT NULL, component TEXT NOT NULL, body TEXT NOT NULL,
 PRIMARY KEY(campaign,key), CHECK(status IN ('keep','reject','open'))
);
CREATE INDEX IF NOT EXISTS cr_fusion_lessons_by_method ON cr_fusion_lessons(campaign,method,status);
CREATE TABLE IF NOT EXISTS cr_fusion_observations(
 campaign TEXT NOT NULL, iteration INTEGER NOT NULL, at INTEGER NOT NULL, choice TEXT NOT NULL, run TEXT NOT NULL UNIQUE,
 signature TEXT NOT NULL UNIQUE, design_key TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(campaign,iteration), UNIQUE(campaign,design_key)
);
"""
def exists(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cr_fusion_decisions'").fetchone())
def initialize():
    with mission.connect() as db:db.executescript(SCHEMA)
def immutable(db,table,where,params,cols,values):
    old=db.execute('SELECT '+','.join(cols)+' FROM '+table+' WHERE '+where,params).fetchone()
    if old:
        require(tuple(old)==tuple(values),'同一登記已有不同的研究內容')
        return False
    db.execute('INSERT INTO '+table+'('+','.join(cols)+') VALUES ('+','.join('?' for i in cols)+')',values)
    return True
def add_claims(db,campaign,step,claims):
    for r in claims:
        require(r['key']==protocol.digest({k:v for k,v in r.items() if k!='key'}) and r['eligible'] is False
            and r['independent'] is False,'研究記憶內容已變')
        existing=db.execute('SELECT body FROM cr_fusion_lessons WHERE campaign=? AND key=?',(campaign,r['key'])).fetchone()
        enc=protocol.encode(r)
        if existing:require(existing[0]==enc,'相同識別碼的記憶不同')
        else:
            db.execute('INSERT INTO cr_fusion_lessons VALUES(?,?,?,?,?,?,?,?,?)',
                (campaign,r['key'],step,r['source'],r['status'],r['method'],r['scope'],r['component'],enc))
def current(db,campaign=None):
    if not exists(db):return None
    if not campaign:
        row=db.execute('SELECT campaign FROM cr_fusion_decisions ORDER BY rowid DESC LIMIT 1').fetchone()
        if not row:return None
        campaign=row[0]
    reports=[dict(r) for r in db.execute('SELECT * FROM cr_fusion_decisions WHERE campaign=? ORDER BY iteration',(campaign,))]
    if not reports:return None
    observed=[dict(r) for r in db.execute('SELECT * FROM cr_fusion_observations WHERE campaign=? ORDER BY iteration',(campaign,))]
    require(len(observed) in (len(reports),len(reports)-1),'決策或實驗記錄不完整')
    for n,r in enumerate(reports):
        require(n==r['iteration'] and r['after_run']==(observed[n-1]['run'] if n else None),'研究時間線不連續')
        r['body']=json.loads(r['body'])
        if r['proposal']:
            r['proposal']=json.loads(r['proposal'])
            require(r['design_key']==r['proposal']['key']==protocol.digest(r['proposal']['design']),'選題設計指紋不同')
        if n<len(observed):
            z=observed[n]
            require(z['iteration']==n and z['choice']==r['proof'] and z['design_key']==r['design_key'],'研究題目與實驗不符')
            z['body']=json.loads(z['body'])
    claims=[json.loads(r[0]) for r in db.execute('SELECT body FROM cr_fusion_lessons WHERE campaign=? ORDER BY rowid',(campaign,))]
    require(all(c['key']==protocol.digest({k:v for k,v in c.items() if k!='key'}) for c in claims),'記憶指紋不一致')
    return dict(campaign=campaign,decisions=reports,completed=observed,claims=claims,
            pending=reports[-1] if len(reports)>len(observed) and reports[-1]['proposal'] else None)
def inspect(campaign=None):
    path=sources.root()/'research.sqlite3'
    if not path.is_file():return None
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        return current(db,campaign)
def post_decision(d):
    dg.verified(d,'fusion_choice')
    initialize()
    c,i=d['campaign'],d['iteration']
    q=d['next']
    with mission.connect(True) as db:
        n=db.execute('SELECT count(*) FROM cr_fusion_observations WHERE campaign=?',(c,)).fetchone()[0]
        require(i<=n and len(d['history'])==i,'研究決策缺少先前實驗')
        old=db.execute('SELECT at FROM cr_fusion_decisions WHERE campaign=? AND iteration=?',(c,i)).fetchone()
        added=immutable(db,'cr_fusion_decisions','campaign=? AND iteration=?',(c,i),
            ('campaign','iteration','at','proof','signature','after_run','proposal','design_key','body'),
            (c,i,old[0] if old else store.now(),d['id'],d['signature'],d['history'][-1]['run'] if i else None,
            protocol.encode(q) if q else None,q['key'] if q else None,protocol.encode(d['snapshot'])))
        add_claims(db,c,i,d['memory'])
        if added:store.log(db,'fusion','研究方法已按證據選題 · '+(q['question'] if q else '已到本輪研究上限'),d['id'])
        current(db,c)
def post_outcome(d):
    dg.verified(d,'fusion_probe')
    c,i=d['campaign'],d['iteration']
    with mission.connect(True) as db:
        row=db.execute('SELECT proof,signature,design_key FROM cr_fusion_decisions WHERE campaign=? AND iteration=?',(c,i)).fetchone()
        require(row and tuple(row)==(d['decision'],d['decision_signature'],d['plan']['key']),'不得採用未經登記的研究')
        old=db.execute('SELECT at FROM cr_fusion_observations WHERE campaign=? AND iteration=?',(c,i)).fetchone()
        added=immutable(db,'cr_fusion_observations','campaign=? AND iteration=?',(c,i),
            ('campaign','iteration','at','choice','run','signature','design_key','body'),
            (c,i,old[0] if old else store.now(),d['decision'],d['id'],d['signature'],d['plan']['key'],protocol.encode(d['lesson'])))
        add_claims(db,c,i+1,d['findings'])
        if added:store.log(db,'fusion','自主研究複盤 · '+d['lesson']['short'],d['id'])
        current(db,c)
