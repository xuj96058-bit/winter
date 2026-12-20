"""One bounded review per historical window, by explicit local CLI only."""
from __future__ import annotations

import json
import sys
import time

import runtime
from ..alpha_lab import registry,worker
from ..strategy_rsi import journal
from ..phase11 import contract
from ..phase11.run import _reserve_count
from . import design


def submit(kind,key,expected):
    if kind not in design.BOTH or expected!=design.PLANS[kind]:
        raise ValueError("補充研究登記指紋不符。")
    _,doc,_,win=design.inputs(kind,key)
    with registry.db() as con:
        completed=con.execute("""SELECT 1 FROM jobs WHERE state='completed'
           AND json_extract(seal,'$.kind')=? AND json_extract(seal,'$.source')=?""",
           (kind,doc["id"])).fetchone()
    if completed:
        raise ValueError("已有相符的補充結果，請直接查閱。")
    return registry.submit(doc["config"],design.TITLES[kind]+" · "+win["title"]+" · "+win["first_scored"]+" 至 "+win["end"],
                           design.sealed(kind,key,doc))


def execute(rid):
    from . import study
    from ..continuous import resources
    with runtime.try_file_lock(registry.folder()/"worker.lock") as owns,journal.research_slot() as free:
        if not owns or not free:
            registry.update(rid,"failed","其他本機研究已佔用運算位置。")
            raise ValueError("其他研究進行中。")
        job=registry.claim(rid)
        try:
            seal=json.loads(job["seal"])
            kind=seal.get("kind")
            if kind not in design.BOTH or resources.inspect({"disk_gb":2})["free_gb"]<2:
                raise ValueError("本機空間不足或任務種類不符。")
            key=seal["window"]
            request,parent,source,win=design.inputs(kind,key)
            if design.sealed(kind,key,parent)!=seal or parent["config"]!=json.loads(job["config"]):
                raise ValueError("覆核對象已變更。")
            cfg=parent["config"]
            signed=dict(**seal,id=rid,plan=request,config=cfg,trial_reservation=design.TRIALS[kind],
                        prior_trials=registry.prior_trials(cfg["start"],cfg["end"]))
            digest=registry.register(rid,1,signed)
            _reserve_count(rid,0,design.TRIALS[kind])
            at=0.
            status="核對本機證據。"
            def tick():
                nonlocal at
                if time.monotonic()-at>1.5:
                    registry.update(rid,"running",status)
                    at=time.monotonic()
            def progress(p,text):
                nonlocal at,status
                at,status=time.monotonic(),text
                registry.update(rid,"running",text,p)
                if sys.stdout is not None:
                    print(f"{p:.2f} {text}",flush=True)
            result=study.execute(rid,signed,digest,request,parent,source,win,tick,progress)
            if (design.sealed(kind,key,design.inputs(kind,key)[1])!=seal or result["protocol_hash"]!=digest
                    or result["source_hash"]!=parent["signature"] or result["plan_hash"]!=design.PLANS[kind]
                    or result["gate"]["new_trials"]!=design.TRIALS[kind]
                    or result["gate"]["passed"] or any(result[k] is not v for k,v in design.LIMITS.items())):
                raise ValueError("資料、程式或研究存證不一致。")
            registry.save(rid,1,result,0)
            registry.update(rid,"completed",result["verdict"],1.)
        except registry.Stopped:
            registry.update(rid,"stopped","覆核已停止，已登記內容保留。")
            raise
        except Exception as error:
            registry.update(rid,"failed","執行覆核未結案。保留使用紀錄與預留次數。"+type(error).__name__)
            raise
    return rid


if __name__=="__main__":
    sys.addaudithook(worker._offline)
    runtime.configure()
    if len(sys.argv)!=4 or sys.argv[1] not in design.BOTH or sys.argv[2] not in contract.WINDOWS:
        raise SystemExit("須提供補充種類、已登記的窗口及補充方案指紋。")
    identifier=submit(*sys.argv[1:])
    print("JOB",identifier,flush=True)
    print("DONE",execute(identifier),flush=True)
