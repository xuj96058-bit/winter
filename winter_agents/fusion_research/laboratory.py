"""Manual entry point for the local registered development laboratory. One click, one question."""
from __future__ import annotations
import os,sys,argparse,subprocess,time
if __name__=='__main__':
    import runtime
    runtime.configure()
import runtime
from ..alpha_lab import protocol,registry
from . import notebook,diagnostic as dg,boundary as b
from .boundary import require
def available():
    raw=notebook.inspect()
    if not raw:return None
    expected={}
    for r in raw['decisions']:
        d=dg.verified(registry.read(r['proof']),'fusion_choice')
        require(r['signature']==d['signature'] and r['proposal']==d['next'] and d['campaign']==raw['campaign'] and
             d['iteration']==r['iteration'] and r['body']==d['snapshot'],'已登記的決策內容有變')
        require(all(q['source'] and q['proof'] and not q['eligible'] and not q['independent'] for q in d['memory']),
                '研究記憶不可取得下單權限')
        expected.update({q['key']:q for q in d['memory']})
    for obs in raw['completed']:
        d=dg.verified(registry.read(obs['run']),'fusion_probe')
        q=raw['decisions'][obs['iteration']]
        require(d['campaign']==raw['campaign'] and d['iteration']==obs['iteration'] and d['signature']==obs['signature']
            and d['protocol_hash'] and obs['body']==d['lesson'] and q['proposal']==d['plan']
            and d['decision']==q['proof'] and d['decision_signature']==q['signature']
            and all(x['proof']==d['protocol_hash'] and x['source']==d['id'] for x in d['findings']),
            '複盤與登記不符')
        expected.update({m['key']:m for m in d['findings']})
    require(expected=={v['key']:v for v in raw['claims']},'研究記憶有缺漏')
    return raw
def busy():
    with registry.db() as db:
        row=db.execute("""SELECT id,title,state,progress,message,updated,json_extract(seal,'$.kind') AS kind,
            json_extract(seal,'$.design.campaign') AS campaign FROM jobs WHERE state in ('queued','running','stopping') LIMIT 1""").fetchone()
    return dict(row) if row else None
def stop(current,campaign):
    job=busy()
    require(job and job['id']==current and job['kind']=='fusion_probe' and job['campaign']==campaign,'只可停止本次實驗')
    registry.stop(expected=current)
def can_launch(d,expected):
    require(os.environ.get('WINTER_ISOLATED_TEST')!='1','隔離環境禁止正式研究')
    require(d and d['pending'] and d['pending']['proof']==expected and
            len(d['completed'])<d['pending']['body']['limit'],'本次選題已完成或額度已用完')
    registry.check_id(expected)
    require(not busy(),'其他研究正佔用本機工作者')
def advance(expected,decision_only=False):
    from . import choice_engine as engine
    with runtime.try_file_lock(b.folder()/'inquiry.lock') as own:
        require(own,'另一個研究程序在核對相同題目')
        if decision_only:return engine.advise()
        available_before=available()
        can_launch(available_before,expected)
        question=engine.advise()
        require(question['id']==expected and question['next'],'研究狀態剛有變，請重新整理')
        family=question['next']['design']['family']
        if family=='review':
            from .review_probe import execute
        elif family=='schedule':
            from .schedule_probe import execute
        elif family in ('blend','target','learner'):
            from .forecast_probe import execute
        else:raise ValueError('未實作的研究操作')
        answer=execute(expected)
        next_question=engine.advise()
        require(next_question['iteration']==question['iteration']+1 and
            next_question['history'][-1]['run']==answer['id'],'選題更新不完整')
        current=available()
        print('完成研究',len(current['completed']),answer['summary'],flush=True)
        print('下一題',next_question['summary'],flush=True)
        return next_question
def launch(expected,repair=False):
    from .station import clean_env
    state=available()
    if repair:
        require(os.environ.get('WINTER_ISOLATED_TEST')!='1' and not busy() and state and not state['pending'] and
             state['completed'] and state['completed'][-1]['run']==expected,'不符合恢復條件')
        args=['--recover']
    else:
        can_launch(state,expected)
        args=['--decision',expected]
    logdir=b.folder()/'logs'
    logdir.mkdir(exist_ok=True,parents=True)
    require(logdir.resolve()==logdir,'記錄位置有變')
    logfile=logdir/('lab-'+str(time.time_ns())+'.log')
    command=[str(runtime.ROOT/'engine/.venv/Scripts/python.exe'),'-B','-s','-X','utf8','-m',
             'winter_agents.fusion_research.laboratory',*args]
    with logfile.open('xb') as log:
        task=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,cwd=runtime.ROOT,
               env=clean_env(),creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    return task.pid
def main():
    parser=argparse.ArgumentParser(description='只使用本機已開發樣本。每次執行一個已登記的課題。')
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--status',action='store_true')
    group.add_argument('--recover',action='store_true')
    group.add_argument('--decision',metavar='ID')
    args=parser.parse_args()
    dg.offline()
    if args.status:
        d=available()
        print(protocol.encode(dict(count=len(d['completed']),claims=len(d['claims']),
              pending=d['pending']['proof'] if d['pending'] else None,question=d['pending']['proposal']['question'] if d['pending'] else None,
              active=busy()) if d else {}))
        return
    advance(args.decision,decision_only=args.recover)
if __name__=='__main__':main()
