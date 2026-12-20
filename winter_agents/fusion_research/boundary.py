"""Run supplements under Alpha Lab ownership without changing a sealed source or holdout."""
from contextlib import contextmanager
from pathlib import Path
from dataclasses import dataclass
import hashlib, json, os, shutil, time
import runtime
from ..alpha_lab import registry, protocol, service
from ..alpha_lab.hub_io import Snapshot
from ..phase11 import contract, run as original
from ..strategy_rsi import journal

KEYS=('primary','daily','legacy')
EXPECTED='43820c27e4b7e903949e53dac23b39d2fc3659df58000bc3bc83108e057d03b8'
PLAN='9c6fe027311fcd3979ff10037c6104d4134564293113a87af6520e96a85f4ac8'
VERSION='C-1'
LIMITS={**contract.LIMITS,'point_in_time_verified':False,'research_only':True,
        'independent_test':False,'selection_permitted':False,'paid_usd':0}
def require(ok,reason):
    if not ok:raise ValueError(reason)
def sha(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()
def fingerprint(modules):
    root=Path(__file__).parent
    return protocol.digest({s:sha(root/(s+'.py')) for s in sorted({'boundary',*modules})})
def folder():
    base=runtime.storage_root().resolve()
    p=base/'data/strategy_rsi/fusion'
    require(p.resolve()==p,'研究位置不符')
    return p
def db_file():
    path=runtime.storage_root().resolve()/'data/market_hub/fusion/Winter-US-A.duckdb'
    require(path.resolve()==path and sha(path)==EXPECTED,'融合庫指紋或路徑不符')
    return path
def latest(kind,key):
    require(key in KEYS or key=='campaign','窗口不符')
    with registry.db() as con:
        entry=con.execute("""select id from jobs where state='completed' and json_extract(seal,'$.kind')=?
           and json_extract(seal,'$.window')=? order by created desc,id desc limit 1""",(kind,key)).fetchone()
    require(entry,'沒有對應的完成紀錄 '+kind+' '+key)
    result=registry.read(entry[0])
    require(result.get('kind')==kind and result.get('window')==key and result['research_only'] is True
            and result['execution_authorized'] is False and not result.get('allow_witness',True),'研究來源不符')
    return result
def baseline(key):
    require(key in KEYS,'只容許三段已開發窗口')
    doc,plan,_=contract.check(key,PLAN)
    old=latest(contract.KIND,key)
    require(old['source']==doc['id'] and old['plan_sha256']==PLAN and old['days']==doc['days']
        and old['scores']['witnesses_read']==0 and old['source_hash']==doc['signature']
        and old['engine']==plan['engine'] and old['boundary']['witness_quotes']==0,'原有帳簿版本不符')
    return doc,plan['windows'][key],old
def artifact(result,name):
    registry.check_id(result['id'])
    entry=result['artifacts'][name]
    base=folder()/'evidence'/result['id']
    p=base/name
    require(p.resolve()==p and p.parent==base and p.is_file() and sha(p)==entry['sha256'],'研究附件指紋不符')
    return p
def frozen(doc,folder0):
    with (folder0/'receipt.json').open('xb') as f:f.write(protocol.encode(doc).encode('utf8'))

@dataclass
class Run:
    key:str
    rid:str
    signed:dict
    protocol_hash:str
    doc:dict
    win:dict
    old:dict
    at:Path
    progress:float=0.
    message:str='準備本機研究'
    last:float=0.
    def tick(self):
        if time.monotonic()-self.last>2.0:
            registry.update(self.rid,'running',self.message,self.progress)
            self.last=time.monotonic()
    def note(self,progress,message):
        self.progress=min(.996,float(progress))
        self.message=str(message)[:200]
        self.last=0.
        self.tick()
        print(time.strftime('%H:%M:%S'),self.key,self.rid[:11],self.message,flush=True)
    def admit(self):
        require(self.key in KEYS,'缺少原研究窗口')
        cal,names,receipt=contract.reserve(self.rid,self.doc,self.win)
        require(len(names)==154 and receipt['witness_quotes']==0 and receipt['excluded_names']==38,
                '樣本隔離核對失敗')
        self.cal,self.names,self.boundary=cal,names,receipt
        self.root=service.market_root()
        self.src=Snapshot(self.root,self.tick)
        require(self.src.version==self.win['snapshot'],'歷史資料版本有變')
    def complete(self,result,used):
        require(type(used) is int and 0<used<=self.signed['trial_reservation'],'超出登記預留')
        self.tick()
        require(fingerprint(self.signed['modules'])==self.signed['code'],'研究實作在運行中被改動')
        if self.key in KEYS:
            require(contract.check(self.key,PLAN,tick=self.tick)[0]['signature']==self.doc['signature'],'版本不符')
        db_file()
        files={p.name:dict(sha256=sha(p),bytes=p.stat().st_size) for p in self.at.iterdir() if p.is_file()}
        out={**result,**LIMITS,'state':'completed','kind':self.signed['kind'],'id':self.rid,
             'version':VERSION,'window':self.key,'protocol_hash':self.protocol_hash,'fusion':EXPECTED,
             'source':self.signed['source'],'code':self.signed['code'],'config':self.signed['config'],
             'boundary':getattr(self,'boundary',{}),'artifacts':files,'gate':dict(passed=False,
             new_trials=used,prior=self.signed['prior_trials'],selection_permitted=False,
             trials=self.signed['prior_trials']+used,independent_test=False),
             'verdict':'僅限已見樣本的研究，無獨立驗證或交易授權。'}
        frozen(out,self.at)
        registry.save(self.rid,1,out,0)
        original._reserve_count(self.rid,self.signed['trial_reservation'],used)
        registry.update(self.rid,'completed',out['verdict'],1.)
        self.done=True
        print('complete',self.rid,used,flush=True)
        return out

@contextmanager
def registered(key,kind,design,modules,max_trials):
    require(key in KEYS and kind.startswith('fusion_') and max_trials>0,'登記無效')
    require(shutil.disk_usage(runtime.storage_root()).free>3*1024**3,'磁碟空間不足')
    db_file()
    doc,win,old=baseline(key)
    cfg=doc['config']
    seal=dict(kind=kind,window=key,design=design,plan_sha256=PLAN,source=old['id'],
              source_signature=old['signature'],modules=modules,code=fingerprint(modules),
              fusion=EXPECTED,engine=old['engine'],**LIMITS)
    rid=registry.submit(cfg,'美股融合研究 · '+kind+' · '+win['title'],seal)
    try:
        with runtime.try_file_lock(registry.folder()/'worker.lock') as owns,journal.research_slot() as free:
            require(owns and free,'有其他研究工作正在執行')
            registry.claim(rid)
            signed=dict(id=rid,version=VERSION,config=cfg,trial_reservation=int(max_trials),
                        prior_trials=registry.prior_trials(cfg['start'],cfg['end']),**seal)
            signature=registry.register(rid,1,signed)
            original._reserve_count(rid,0,int(max_trials))
            out=folder()/'evidence'/rid
            require(out.resolve()==out,'輸出路徑不符')
            out.mkdir(parents=True,exist_ok=False)
            run=Run(key,rid,signed,signature,doc,win,old,out)
            run.note(.01,'核實來源版本、已用開發樣本及保留邊界')
            run.admit()
            yield run
            require(getattr(run,'done',False),'研究工作未封存')
    except BaseException as exc:
        try:
            stopped=isinstance(exc,registry.Stopped)
            registry.update(rid,'stopped' if stopped else 'failed','保留登記及樣本軌跡，未採用部分績效 · '+type(exc).__name__)
        except registry.Stopped:pass
        raise
