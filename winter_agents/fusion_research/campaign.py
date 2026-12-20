"""Multi-period development registrations in the existing Alpha Lab ledger."""
from __future__ import annotations
from contextlib import contextmanager
import json,shutil
import runtime
from ..alpha_lab import registry,protocol
from ..strategy_rsi import journal
from ..phase11 import contract,run as original
from . import boundary as b
from .boundary import require

@contextmanager
def registered(kind,title,config,source,design,modules,cap):
    require(kind.startswith('fusion_') and type(cap) is int and 0<cap<100000,'試驗登記無效')
    cfg=protocol.checked(config)
    require(shutil.disk_usage(runtime.storage_root()).free>3*1024**3,'磁碟空間不足')
    b.db_file()
    code=sorted(set(modules+['campaign']))
    engine=contract.engine_hash()
    seal=dict(kind=kind,window='campaign',design=design,plan_sha256=b.PLAN,source=source,
              modules=code,code=b.fingerprint(code),fusion=b.EXPECTED,engine=engine,**b.LIMITS)
    rid=registry.submit(cfg,'美股融合研究 · '+title,seal)
    try:
        with runtime.try_file_lock(registry.folder()/'worker.lock') as owns,journal.research_slot() as free:
            require(owns and free,'有其他研究工作正在執行')
            registry.claim(rid)
            signed=dict(id=rid,version=b.VERSION,config=cfg,trial_reservation=cap,
                        prior_trials=registry.prior_trials(cfg['start'],cfg['end']),**seal)
            signature=registry.register(rid,1,signed)
            original._reserve_count(rid,0,cap)
            out=b.folder()/'evidence'/rid
            require(out.resolve()==out,'輸出路徑不符')
            out.mkdir(parents=True,exist_ok=False)
            run=b.Run('campaign',rid,signed,signature,{},{},{},out)
            run.note(.01,'已登記研究條件、試驗額度和程式版本')
            yield run
            require(getattr(run,'done',False),'研究工作未封存')
    except BaseException as exc:
        try:
            stopped=isinstance(exc,registry.Stopped)
            registry.update(rid,'stopped' if stopped else 'failed','保留登記及樣本軌跡，不採用未完成績效 · '+type(exc).__name__)
        except registry.Stopped:pass
        raise

def close(run,result,n):
    require(contract.engine_hash()==run.signed['engine'],'運行中主引擎版本有變')
    require(run.boundary['witness_quotes']==0 and run.boundary['independent_quotes']==0,'隔離紀錄未完成')
    return run.complete(result,n)

def checked(kind):
    doc=b.latest(kind,'campaign')
    plan=doc['registration']
    require(doc['fusion']==b.EXPECTED and doc['code']==b.fingerprint(plan['modules']) and
            doc['code']==plan['code'] and plan['engine']==contract.engine_hash() and
            doc['boundary']['witness_quotes']==doc['boundary']['independent_quotes']==0 and
            not doc['gate']['passed'] and not doc['gate']['selection_permitted'],'研究證據版本無效')
    return doc
