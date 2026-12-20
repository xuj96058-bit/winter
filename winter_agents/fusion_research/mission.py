"""Durable autonomous US development lane, in the Continuous Research journal."""
from __future__ import annotations
from contextlib import contextmanager
import json,sqlite3,time,uuid,hashlib,math,re
from ..continuous import store

PREFIX='cr_fusion_'
VERSION=1
DEFAULT='修復資料缺口後，哪些美股選股方法可在相同風險及成本下增加價值？失敗時尋找反例，證據不足即停止。'
CANONICAL=dict(daily=12,monthly=36,topic=2,total=18,disk_gb=5,seconds_per_trial=720,
               usd_day=0,usd_month=0,usd_topic=0,online=False,paid=False,trading=False,independent=False)
SCHEMA="""
CREATE TABLE IF NOT EXISTS cr_fusion_projects(
 id TEXT PRIMARY KEY,created INTEGER NOT NULL,deadline INTEGER NOT NULL,goal TEXT NOT NULL,
 state TEXT NOT NULL,phase TEXT NOT NULL,heartbeat INTEGER NOT NULL,wake INTEGER NOT NULL,
 config TEXT NOT NULL,release TEXT NOT NULL,note TEXT NOT NULL,current TEXT,revision INTEGER DEFAULT 1,
 closed INTEGER,operator_count INTEGER DEFAULT 0,errors INTEGER DEFAULT 0,spent REAL DEFAULT 0 CHECK(spent=0)
);
CREATE UNIQUE INDEX IF NOT EXISTS cr_fusion_current ON cr_fusion_projects((1))
 WHERE state IN ('run','pause','stopping');
CREATE TABLE IF NOT EXISTS cr_fusion_topics(
 id TEXT PRIMARY KEY,project TEXT NOT NULL,ordinal INTEGER NOT NULL,created INTEGER NOT NULL,
 plan TEXT NOT NULL,signature TEXT NOT NULL,question TEXT NOT NULL,branch TEXT NOT NULL,window TEXT NOT NULL,
 parent TEXT,state TEXT NOT NULL,attempts INTEGER DEFAULT 0,registered TEXT,finished INTEGER,
 note TEXT NOT NULL,lesson TEXT,development TEXT,elapsed REAL DEFAULT 0,
 UNIQUE(project,branch,window),UNIQUE(project,ordinal)
);
CREATE TABLE IF NOT EXISTS cr_fusion_attempts(
 project TEXT,topic TEXT,attempt INTEGER,at INTEGER,day TEXT,ended INTEGER,state TEXT NOT NULL,run TEXT,
 code TEXT,cost REAL DEFAULT 0 CHECK(cost=0),PRIMARY KEY(topic,attempt)
);
CREATE TABLE IF NOT EXISTS cr_fusion_events(
 seq INTEGER PRIMARY KEY,project TEXT,at INTEGER,kind TEXT NOT NULL,topic TEXT,note TEXT NOT NULL,operator INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS cr_fusion_checks(
 project TEXT,at INTEGER,phase TEXT,ok INTEGER,detail TEXT,PRIMARY KEY(project,at)
);
CREATE TABLE IF NOT EXISTS cr_fusion_requests(
 release TEXT,need TEXT,team TEXT,priority INTEGER,reason TEXT,status TEXT,updated INTEGER,
 PRIMARY KEY(release,need)
);
"""
def check(ok,note):
    if not ok:raise ValueError(note)
def sign(d):
    return hashlib.sha256(store.encode(d).encode('utf8')).hexdigest()
def migrate():
    with store.connect() as db:
        db.executescript(SCHEMA)
@contextmanager
def connect(write=False):
    with store.connect(write) as db:yield db
def get(db,rid=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='cr_fusion_projects'").fetchone():return None
    r=db.execute('select * from cr_fusion_projects where id=?',(rid,)).fetchone() if rid else db.execute(
        'select * from cr_fusion_projects order by created desc,rowid desc limit 1').fetchone()
    if r is None:return None
    doc=dict(r)
    doc['config']=json.loads(doc['config'])
    return doc
def topic(db,rid):
    raw=db.execute('select * from cr_fusion_topics where id=?',(rid,)).fetchone()
    if not raw:return None
    d=dict(raw)
    for k in ['plan','lesson','development']:
        if d[k]:d[k]=json.loads(d[k])
    check(d['signature']==sign(d['plan']) and d['plan']['branch']==d['branch'] and
          d['plan']['window']==d['window'] and d['plan']['project']==d['project'],'課題事前紀錄不符')
    return d
def past(db,rid):
    return [topic(db,row[0]) for row in db.execute('select id from cr_fusion_topics where project=? order by ordinal',(rid,))]
def event(db,project,kind,note,task=None,human=False):
    stamp=store.now()
    db.execute('INSERT INTO cr_fusion_events(project,at,kind,topic,note,operator) VALUES(?,?,?,?,?,?)',
             (project,stamp,kind,task,str(note)[:350],int(human)))
    store.log(db,'fusion','美股融合研究 · '+note)
def start(goal,deadline,release,config=None):
    now=store.now()
    check(type(goal)==str and 3<=len(goal.strip())<=300 and type(deadline)==int and
          now<deadline<=now+181*86400 and bool(re.fullmatch('[a-f0-9]{64}',release)),'目標、時間或版本不符')
    cfg=dict(CANONICAL,**(config or {}))
    for name,default in CANONICAL.items():
        if name in ('daily','monthly','total','topic','seconds_per_trial'):
            check(type(cfg[name])==int and 0<cfg[name]<=default,'無效或超額的研究預算')
        else:check(cfg[name]==default and type(cfg[name])==type(default),'不支持付費、交易、網絡或改動隔離設定')
    check(set(cfg)==set(CANONICAL),'不支援的設定')
    migrate()
    rid='fc-'+uuid.uuid4().hex
    with connect(True) as db:
        old=get(db)
        check(not old or old['state'] not in ('run','pause','stopping'),'已有工作')
        db.execute("""INSERT INTO cr_fusion_projects(id,created,deadline,goal,state,phase,heartbeat,wake,config,release,note)
            VALUES(?,?,?,?,'run','planning',?,0,?,?,?)""",(rid,now,deadline,goal.strip(),now,store.encode(cfg),release,'等候第一次選題'))
        event(db,rid,'start','本機開發任務已登記。每題、每日及每月外部費用上限均為零。')
    return rid
def command(rid,op,*,expected=None):
    check(op in ('pause','resume','cancel','stop','revoke','retry'),'未知的人手操作')
    with connect(True) as db:
        doc=get(db,rid)
        check(doc and (expected is None or doc['revision']==expected),'狀態已更新，請重新檢查')
        check(doc['state'] in ('run','pause','stopping'),'任務已完結')
        task=doc['current']
        next_state=doc['state']
        if op=='pause':
            check(doc['state']=='run','任務不在運行')
            next_state='pause'
        if op=='resume':
            check(doc['state']=='pause' and doc['deadline']>store.now(),'不可繼續已過期的任務')
            next_state='run'
        if op=='cancel':
            check(task,'沒有可取消的課題')
            db.execute("UPDATE cr_fusion_topics SET state='cancelling' WHERE id=?",(task,))
        if op in ('revoke','stop'):
            next_state='revoked' if op=='revoke' else ('stopping' if task else 'stopped')
            if task:db.execute("UPDATE cr_fusion_topics SET state='cancelling' WHERE id=?",(task,))
        msg={'pause':'已要求暫停','resume':'已要求繼續','cancel':'已取消這一題，其他研究可繼續',
             'stop':'已要求停止','revoke':'本次本機研究授權已撤銷','retry':'已要求重新檢查資料及資源'}[op]
        db.execute("""UPDATE cr_fusion_projects SET state=?,revision=revision+1,wake=0,operator_count=operator_count+1,
           note=?,closed=CASE WHEN ? IN ('revoked','stopped') THEN ? ELSE NULL END WHERE id=?""",
            (next_state,msg,next_state,store.now(),rid))
        event(db,rid,'operator',msg,task,True)
        return next_state
def phase(db,doc,name,note,delay=0):
    t=store.now()
    db.execute('update cr_fusion_projects set heartbeat=?,phase=?,wake=?,note=? where id=?',
               (t,name,t+max(0,int(delay)),note[:350],doc['id']))
    if name!=doc['phase'] or note!=doc['note']:event(db,doc['id'],name,note,doc['current'])
def heartbeat(rid):
    with connect(True) as db:
        db.execute('update cr_fusion_projects set heartbeat=? where id=?',(store.now(),rid))
def close(db,doc,reason):
    final={'stopping':'stopped','revoked':'revoked','stopped':'stopped'}.get(doc['state'],'finished')
    db.execute('update cr_fusion_projects set state=?,phase=?,closed=?,heartbeat=?,note=?,current=NULL where id=?',
               (final,final,store.now(),store.now(),reason,doc['id']))
    event(db,doc['id'],final,reason)
def budget(db,doc,at=None):
    day=store.day(at)
    cfg=doc['config']
    a,b,n=db.execute("""select coalesce(sum(day=?),0),coalesce(sum(substr(day,1,7)=?),0),
        coalesce(sum(project=?),0) from cr_fusion_attempts""",(day,day[:7],doc['id'])).fetchone()
    return dict(today=a,month=b,total=n,max_day=cfg['daily'],max_month=cfg['monthly'],max_total=cfg['total'],
                allowed=a<cfg['daily'] and b<cfg['monthly'] and n<cfg['total'],spent=0)
def assign(db,doc,plan):
    check(doc['state']=='run' and not doc['current'] and store.now()<doc['deadline'] and plan['project']==doc['id'] and
          plan['release']==doc['release'] and plan['window'] in ('primary','daily','legacy'),'不可預約研究')
    task='ft-'+uuid.uuid4().hex
    number=db.execute('select count(*)+1 from cr_fusion_topics where project=?',(doc['id'],)).fetchone()[0]
    db.execute("""insert into cr_fusion_topics(id,project,ordinal,created,plan,signature,question,branch,window,parent,state,note)
        values(?,?,?,?,?,?,?,?,?,?,'queued',?)""",
        (task,doc['id'],number,store.now(),store.encode(plan),sign(plan),plan['question'],plan['branch'],
         plan['window'],plan['parent'],plan['why']))
    db.execute('update cr_fusion_projects set current=?,wake=0 where id=?',(task,doc['id']))
    event(db,doc['id'],'proposed',plan['question'],task)
    return topic(db,task)
def reserve(db,doc,t,code):
    stamp=store.now()
    check(budget(db,doc)['allowed'] and doc['state']=='run' and doc['current']==t['id'] and stamp<doc['deadline']
       and t['state'] in ('queued','retry') and t['attempts']<doc['config']['topic'],'預算、狀態或課題不符')
    n=t['attempts']+1
    db.execute("""insert into cr_fusion_attempts(project,topic,attempt,at,day,state,code) values(?,?,?,?,?,'running',?)""",
               (doc['id'],t['id'],n,stamp,store.day(stamp),code))
    db.execute("update cr_fusion_topics set state='running',attempts=?,registered=NULL where id=?",(n,t['id']))
    phase(db,doc,'research',t['question'])
    return n
def bind(t,run):
    with connect(True) as db:
        p=get(db,t['project'])
        check(p['state']=='run' and p['current']==t['id'] and topic(db,t['id'])['state']=='running','已中止')
        db.execute('update cr_fusion_topics set registered=? where id=?',(run,t['id']))
        db.execute('update cr_fusion_attempts set run=? where topic=? and attempt=?',(run,t['id'],t['attempts']))
def end_topic(db,p,t,state,note,*,lesson=None,details=None,retry=False):
    now=store.now()
    check(p['current']==t['id'] and t['state'] in ('running','cancelling','retry','queued'),'課題已經結束')
    retry=bool(retry and t['attempts']<p['config']['topic'] and p['state'] in ('run','pause'))
    db.execute("""update cr_fusion_attempts set ended=?,state=? where topic=? and attempt=? and state='running'""",
               (now,state,t['id'],t['attempts']))
    total=db.execute('select coalesce(sum(max(0,ended-at)),0) from cr_fusion_attempts where topic=?',(t['id'],)).fetchone()[0]
    db.execute("""update cr_fusion_topics set state=?,finished=?,lesson=?,development=?,note=?,elapsed=? where id=?""",
        ('retry' if retry else state,None if retry else now,store.encode(lesson) if lesson else None,
         store.encode(details) if details else None,note[:300],total,t['id']))
    db.execute("""update cr_fusion_projects set current=?,errors=?,wake=?,heartbeat=?,phase=?,note=? where id=?""",
        (t['id'] if retry else None,0 if state=='completed' else p['errors']+int(state=='failed'),
         now+(30 if retry else 0),now,'retry' if retry else 'review',note[:300],p['id']))
    event(db,p['id'],'retry' if retry else state,note,t['id'])
def probe(db,p,ok,detail):
    db.execute('insert or ignore into cr_fusion_checks values(?,?,?,?,?)',
             (p['id'],store.now(),p['phase'],int(ok),store.encode(detail)))
def requests(db,release,needs):
    for k,team,priority,reason in needs:
        db.execute("""insert into cr_fusion_requests values(?,?,?,?,?,'pending',?)
                    on conflict(release,need) do update set reason=excluded.reason,priority=excluded.priority""",
               (release,k,team,priority,reason,store.now()))
def status(rid=None):
    with connect() as db:
        p=get(db,rid)
        if not p:return {}
        rid=p['id']
        days=budget(db,p)
        q=[dict(r) for r in db.execute("select * from cr_fusion_requests where release=? order by priority,need",(p['release'],))]
        pulses=db.execute('select count(*),coalesce(sum(ok),0),min(at),max(at) from cr_fusion_checks where project=?',(rid,)).fetchone()
        logs=[dict(r) for r in db.execute("select * from cr_fusion_events where project=? order by seq desc limit 20",(rid,))]
        return dict(project=p,usage=days,topics=past(db,rid),requests=q,events=logs,
            checks=dict(zip(('total','ok','from','until'),pulses)),stale=p['state'] in ('run','pause','stopping') and store.now()-p['heartbeat']>130)
