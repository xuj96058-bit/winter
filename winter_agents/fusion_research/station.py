"""Bounded local research worker. No scheduled jobs, broker, network, cloud key or hidden autorun."""
from __future__ import annotations
from datetime import datetime,timezone
from contextlib import contextmanager
import argparse,os,sys,time,subprocess,json,sqlite3,hashlib
from pathlib import Path
import runtime
if __name__=='__main__':runtime.configure()
from ..continuous import service,store,planner,review,resources,evidence_quality
from ..strategy_rsi import journal
from ..alpha_lab import registry,protocol
from . import agenda,mission,followup
from .boundary import db_file,folder,require,artifact

HEARTBEAT=60
def clean_env():
    env={k:v for k,v in os.environ.items() if k.upper() in
         {'SYSTEMROOT','WINDIR','SYSTEMDRIVE','TEMP','TMP','PATH','PROGRAMFILES','PROGRAMFILES(X86)','NUMBER_OF_PROCESSORS'}}
    env.update(PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1',
               OPENBLAS_NUM_THREADS='1',NUMEXPR_MAX_THREADS='1',ARROW_NUM_THREADS='1')
    return env
def child_args(module,*args):
    require(module in ('station','followup'),'未知的研究程序')
    return [str(runtime.ROOT/'engine/.venv/Scripts/python.exe'),'-B','-s','-X','utf8','-m',
           'winter_agents.fusion_research.'+module,*args]
def worker(project,t):
    if os.environ.get('WINTER_ISOLATED_TEST')=='1':raise ValueError('測試不得呼叫實機研究')
    logs=folder()/'logs'
    logs.mkdir(parents=True,exist_ok=True)
    require(logs.resolve()==logs and t['id'].startswith('ft-') and len(t['id'])==35 and
            all(a in 'abcdef0123456789' for a in t['id'][3:]),'課題編號無效')
    path=logs/(t['id']+'-'+str(t['attempts'])+'.log')
    active=0.
    last=time.monotonic()
    stop=None
    with path.open('xb') as stream:
        proc=subprocess.Popen(child_args('followup',t['id']),stdin=subprocess.DEVNULL,stdout=stream,
              stderr=subprocess.STDOUT,cwd=runtime.ROOT,env=clean_env(),creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        last_beat=0
        while proc.poll() is None:
            try:proc.wait(timeout=2)
            except subprocess.TimeoutExpired:pass
            if proc.returncode is not None:break
            with mission.connect() as db:
                p=mission.get(db,project)
                current=mission.topic(db,t['id'])
            now=time.monotonic()
            if p['state']=='run':active+=now-last
            last=now
            if now-last_beat>=12:
                mission.heartbeat(project)
                pulse(project)
                last_beat=now
            if (p['state'] in ('stopping','revoked','stopped') or current['state']=='cancelling'
                  or store.now()>=p['deadline'] or active>p['config']['seconds_per_trial']):
                if stop is None:
                    stop=now
                    if current.get('registered'):
                        try:registry.stop(current['registered'])
                        except ValueError:pass
                elif now-stop>60:
                    proc.terminate()
                    proc.wait(timeout=15)
                    return 'timeout'
    return 'ok' if proc.returncode==0 else 'worker_error'

def pulse(project):
    with mission.connect() as db:
        latest=db.execute('select max(at) from cr_fusion_checks where project=?',(project,)).fetchone()[0] or 0
    if store.now()-latest<HEARTBEAT:return
    note={}
    try:
        d=db_file()
        with registry.db() as jobs:n=jobs.execute('select count(*) from jobs').fetchone()[0]
        with mission.connect() as db:tasks=db.execute('select count(*) from tasks').fetchone()[0]
        note.update(fusion=d.stat().st_size,jobs=n,tasks=tasks)
        ok=True
    except (OSError,ValueError,sqlite3.Error) as err:
        ok=False
        note['error']=type(err).__name__
    with mission.connect(True) as db:
        p=mission.get(db,project)
        mission.probe(db,p,ok,note)

def retrieve(t):
    if not t['registered']:return None
    rid=t['registered']
    with registry.db(True) as db:
        registry.reclaim(db)
        row=db.execute('select state from jobs where id=?',(rid,)).fetchone()
    if row and row[0] in registry.BUSY:return 'busy'
    if not row or row[0]!='completed':return None
    result=registry.read(rid)
    require(result['project']==t['project'] and result['topic']==t['id'] and result['commit']==t['signature'] and
       result['attempt']==t['attempts'] and result['window']==t['window'] and result['boundary']['witness_quotes']==0
       and result['kind']==followup.KIND,'課題收據無效')
    for name in result['artifacts']:artifact(result,name)
    return result
def reconcile(project,task_id,exit_state='recovery'):
    with mission.connect() as db:t=mission.topic(db,task_id)
    result=retrieve(t)
    if result=='busy':
        mission.heartbeat(project)
        return 'busy'
    with mission.connect(True) as db:
        p=mission.get(db,project)
        t=mission.topic(db,task_id)
        if p['current']!=task_id:return 'changed'
        if p['state'] in ('revoked','stopping','stopped') or t['state']=='cancelling' or store.now()>=p['deadline'] and not result:
            mission.end_topic(db,p,t,'cancelled','已停止，保留先前研究及樣本使用紀錄。')
            return 'cancelled'
        if result:
            lesson=review.fusion_lesson(result)
            detail={'signed':result['signature'],'delta':result['pairs']['average_delta'],
                'stress_delta':result['pairs']['stress_delta'],'neutral':result['pairs']['neutral']['increment'],
                'span':result['pairs']['interval'],'strict_net':result['cash']['strict']['net'],
                'double_net':result['cash']['double']['net'],'first_gap':result['cash']['strict']['first_gap'],
                'pairs':result['pairs']['pairs'],'plan_id':result['commit']}
            note=evidence_quality.ROUTES[lesson['classification']][1]
            from . import standing
            lesson,note=standing.annotate(t,result,lesson,note)
            mission.end_topic(db,p,t,'completed',note,lesson=lesson,details=detail)
            return 'completed'
        mission.end_topic(db,p,t,'failed','未取得完整收據。保留失敗紀錄及研究次數。'+exit_state,retry=True)
        return 'failed'
def resource_check(p):
    with registry.db(True) as db:
        registry.reclaim(db)
        if db.execute("select 1 from jobs where state in ('running','queued','stopping')").fetchone():
            return '等待現有 Alpha Lab 研究完成。'
    with journal.research_slot() as acquired:
        if not acquired:return '等待其他研究釋放運算資源。'
    stats=resources.inspect(p['config'])
    if not stats['ok']:return '、'.join(stats['issues'])
    return None

def step(project):
    pulse(project)
    with mission.connect() as db:
        doc=mission.get(db,project)
        current=mission.topic(db,doc['current']) if doc and doc['current'] else None
    if not doc:return 'closed'
    if current and current['state'] in ('running','cancelling'):
        return reconcile(project,current['id'])
    with mission.connect(True) as db:
        p=mission.get(db,project)
        if p['state'] in ('revoked','finished','stopped'):return 'closed'
        if p['deadline']<=store.now() or p['state']=='stopping':
            if p['current']:mission.end_topic(db,p,mission.topic(db,p['current']),'cancelled','本次驗收時間結束。')
            mission.close(db,p,'已按時結束，保留研究收據及可用性記錄。')
            return 'closed'
        if p['state']=='pause':
            mission.phase(db,p,'paused','已暫停，沒有派發新研究。',15)
            return 'paused'
        if p['wake']>store.now():
            db.execute('update cr_fusion_projects set heartbeat=? where id=?',(store.now(),project))
            return 'waiting'
        usage=mission.budget(db,p)
        if not usage['allowed']:
            if usage['total']>=usage['max_total']:until=p['deadline']
            else:until=store.next_day(month=usage['month']>=usage['max_month'])
            mission.phase(db,p,'budget','已達預設的研究次數上限，只檢查狀態。',max(1,until-store.now()))
            return 'waiting'
        if p['errors']>=3:
            db.execute("update cr_fusion_projects set state='pause' where id=?",(project,))
            mission.phase(db,p,'fault','多次技術失敗，已停止派題，等候診斷。')
            return 'paused'
        history=mission.past(db,project)
    block=resource_check(p)
    if block:
        with mission.connect(True) as db:mission.phase(db,mission.get(db,project),'resources',block,30)
        return 'busy'
    try:
        db_file()
        version=agenda.version()
        require(version==p['release'],'來源變更')
        sources=agenda.initial()
    except (OSError,KeyError,ValueError) as exc:
        with mission.connect(True) as db:
            mission.phase(db,mission.get(db,project),'data','需要驗證原資料與上游收據，停用新實驗。'+type(exc).__name__,300)
        return 'data'
    if not current:
        with mission.connect() as db:
            done=db.execute("""select t.branch,t.window from cr_fusion_topics t join cr_fusion_projects p on p.id=t.project
                 where p.release=? and t.state='completed' and p.id<>?""",(p['release'],p['id'])).fetchall()
        from . import standing
        plan=standing.propose(planner,p,history,sources,[tuple(r) for r in done])
    with mission.connect(True) as db:
        live=mission.get(db,project)
        if live['revision']!=p['revision'] or live['state']!='run':return 'changed'
        if not current:
            if not plan:
                mission.phase(db,live,'await_new_data','已完成可分辨的假設。等待有新版本或其他研究問題，不重複擬合。',900)
                return 'waiting'
            current=mission.assign(db,live,plan)
            live=mission.get(db,project)
        mission.reserve(db,live,current,followup.code())
        current=mission.topic(db,current['id'])
    print('topic',store.now(),current['ordinal'],current['question'],flush=True)
    try:state=worker(project,current)
    except (OSError,subprocess.SubprocessError) as exc:state=type(exc).__name__
    return reconcile(project,current['id'],state)
def supervise(rid):
    require(os.environ.get('WINTER_ISOLATED_TEST')!='1','禁止在測試環境啟動實機工作')
    base=folder()
    base.mkdir(exist_ok=True,parents=True)
    with runtime.try_file_lock(base/'worker.lock') as locked:
        require(locked,'已有使用中的融合研究服務')
        fails=0
        while True:
            try:
                state=service.fusion_step(rid)
                fails=0
                if state=='closed':return
                if state not in ('waiting','busy','paused'):print(store.now(),state,flush=True)
                time.sleep(5 if state in ('busy','paused','waiting','data') else 1)
            except (sqlite3.Error,OSError) as exc:
                fails+=1
                print('storage',type(exc).__name__,fails,flush=True)
                if fails>4:raise
                time.sleep(min(30,2**fails))
def open_project(goal,deadline,config=None):
    db_file()
    version=agenda.version()
    rid=mission.start(goal,deadline,version,config)
    with mission.connect(True) as db:mission.requests(db,version,agenda.needs())
    return rid
def main():
    from ..alpha_lab.worker import _offline
    sys.addaudithook(_offline)
    runtime.configure()
    cli=argparse.ArgumentParser()
    cli.add_argument('action',choices=['begin','continue','status','pause','cancel','stop','revoke','resume','retry'])
    cli.add_argument('--goal',default=mission.DEFAULT)
    cli.add_argument('--hours',type=float,default=24.)
    cli.add_argument('--until')
    cli.add_argument('--project')
    args=cli.parse_args()
    if args.action=='begin':
        if args.until:
            t=datetime.fromisoformat(args.until)
            require(t.tzinfo is not None,'時間必須有時區')
            end=int(t.timestamp())
        else:end=store.now()+int(args.hours*3600)
        rid=open_project(args.goal,end)
    else:
        status=mission.status(args.project)
        if not status:
            if args.action=='status':print('no project');return
            raise ValueError('沒有已登記的任務')
        p=status['project']
        rid=p['id']
        if args.action=='status':
            print(json.dumps(dict(project=p,usage=status['usage'],checks=status['checks'],topics=len(status['topics'])),ensure_ascii=False))
            return
        if args.action!='continue':
            print(mission.command(rid,args.action,expected=p['revision']))
            return
    print('offline',rid,flush=True)
    supervise(rid)
if __name__=='__main__':main()
