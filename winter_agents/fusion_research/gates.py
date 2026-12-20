"""Pre-registration and read-only decision checks. Cannot submit an order or open a sample."""
from __future__ import annotations
import math, statistics, json, hashlib
from datetime import date,datetime,timezone
from ..continuous import evaluator,store
from . import mission
from .boundary import require
HORIZONS=(1,7,30,90,180)
COLUMNS=('candidate','benchmark','eren','macro')
def digest(item):
    return hashlib.sha256(json.dumps(item,allow_nan=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def clock(stamp):
    at=datetime.fromisoformat(stamp)
    require(at.utcoffset() is not None,'需要可核實時間')
    return at.astimezone(timezone.utc)

def locked(candidate,terms,stamp):
    """Freeze the exact program and risk envelope. No order or execution rights."""
    require(candidate.get('decision',{}).get('status')=='passed' and not candidate.get('research_only',False)
        and candidate.get('independent_test') is True and candidate.get('engine_hash')
        and candidate.get('final') and candidate.get('assignment',{}).get('code_hash')
        and candidate['assignment']['policy']['forward_days']==evaluator.PROTOCOL['forward_days'],
        '開發實驗或未通過獨立驗證的研究不能進入前瞻比較')
    require(candidate['assignment']['code_hash']==evaluator.fingerprint(),'驗收實作已改變')
    index=candidate['final']['index']
    require(type(index) is int and 0<=index<len(candidate['attempts']),'版本未鎖定')
    version=candidate['attempts'][index]
    require(terms.get('currency')=='USD' and terms.get('cash_flows')=='none' and
            all(terms.get(k) for k in ['cost','risk','benchmark','clock','universe','implementation']),
            '缺少成本、風控、時間或基準')
    when=clock(stamp)
    doc=dict(run=candidate['id'],engine=candidate['engine_hash'],program=digest(version),version=index+1,
             terms=json.loads(json.dumps(terms,allow_nan=False)),strategy=digest(candidate['plan']),
             evaluation=candidate['assignment']['code_hash'],after=candidate['periods']['final']['end'],
             stamp=when.isoformat(),days=evaluator.PROTOCOL['forward_days'],execution_authorized=False)
    return dict(document=doc,sha256=digest(doc))

def from_registry(run,terms):
    """Resolve an actual sealed Strategy RSI run. Never infer a pass from a backtest score."""
    from ..strategy_rsi import journal,judge
    with store.connect() as db:
        row=db.execute("SELECT status,after_day,at FROM cr_forward WHERE run=?",(run,)).fetchone()
    require(row and row[0]=='waiting','只容許已通過並等候觀察的正式候選')
    doc=journal.load(run)
    require(doc['id']==run and doc['engine_hash']==judge.engine_hash() and
            doc['periods']['final']['end']<=row[1] and doc['decision']['status']=='passed',
            '獨立驗收或引擎收據失效')
    program=journal.read_file(doc,'program-v'+str(doc['final']['index']+1)+'.py')
    require(hashlib.sha256(program).hexdigest()==terms['implementation'],'實作指紋不符')
    now=datetime.now(timezone.utc).isoformat()
    return locked(dict(doc,independent_test=True),terms,now)

def aligned(lock,observations,expected,*,asof,receipt):
    """Describe qualified, synchronized, time-stamped USD returns after the frozen date."""
    from .. import vibe_paper_quotes as cal
    doc=lock['document']
    require(lock['sha256']==digest(doc)==receipt and doc['execution_authorized'] is False and
            doc['days']==evaluator.PROTOCOL['forward_days'] and doc['evaluation']==evaluator.fingerprint(),
            '登記已改變')
    cut=max(date.fromisoformat(doc['after']),clock(doc['stamp']).astimezone(cal.NY).date())
    require(len(expected)==doc['days'] and len(observations)==len(expected) and
            len(set(expected))==len(expected),'只接受完整的新交易日')
    latest=clock(asof)
    # Cutoff may be a weekend or holiday. The next open must be verified.
    prev=cut.isoformat()
    series={k:[] for k in COLUMNS}
    for day,record in zip(expected,observations):
        require(cal.following(prev)==day==record['day'] and record['lock']==receipt and
                record['implementation']==doc['terms']['implementation'] and
                record['terms_hash']==digest(doc['terms']),'時段或實作不一致')
        prev=day
        end=cal.opens(day).replace(hour=13 if day in cal.EARLY else 16,minute=15)
        require(end<=clock(record['known_at'])<=latest and record['macro_eligible'] is True,
                '存在未結算或監察不完整的交易日')
        for k in COLUMNS:
            leg=record[k]
            v=leg['net']
            require(type(v) in (int,float) and math.isfinite(v) and v>=-1 and
                    leg['verified'] is True and leg['currency']=='USD' and leg['flows']==0 and
                    leg.get('day')==day and leg['fee_included'] is True and leg['outstanding']==0,
                    '帳戶未完成或未扣費')
            series[k].append(v)
    outputs={}
    for k,r in series.items():
        nav,peak,dd=1.,1.,0.
        for v in r:
            nav*=1+v
            peak=max(peak,nav)
            dd=max(dd,1-nav/peak)
        cov=statistics.correlation(series['candidate'],r) if min(statistics.pstdev(series['candidate']),statistics.pstdev(r))>0 else None
        outputs[k]=dict(net=nav-1,drawdown=dd,correlation=cov)
    return dict(first=expected[0],last=expected[-1],days=len(expected),accounts=outputs,
            automatic_promotion=False,execution_authorized=False)

def continuity(checks,heartbeat=60):
    start=last=None
    longest=gaps=success=0
    for at,ok in checks:
        require(type(at) is int and (last is None or at>last),'工作時間不一致')
        if last is not None and at-last>heartbeat*2+10:
            gaps+=1
            start=None
        last=at
        if not ok:
            gaps+=1
            start=None
            continue
        if start is None:start=at
        success+=1
        longest=max(longest,at-start)
    return dict(longest=longest,gaps=gaps,success=success,observations=len(checks),
          elapsed_only={str(day):longest>=day*86400 for day in HORIZONS})

def dashboard(d):
    """No request for a held-out record. Summaries about other departments stay separate."""
    rid=d['project']['id']
    with mission.connect() as db:
        checks=list(db.execute('select at,ok from cr_fusion_checks where project=? order by at',(rid,)))
        formal=dict(db.execute('select status,count(*) from cr_forward group by status'))
        finished=db.execute('select count(*) from cr_reviews where legacy=0').fetchone()[0]
    return dict(probes=continuity(checks),formal_forward=formal,formal_reviews=finished,
        forward_days=evaluator.PROTOCOL['forward_days'],development_only=True,execution_authorized=False,
        independent_observations=0,forward_observations=0)
