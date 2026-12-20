"""Explicit, offline, post-hoc review. No strategy search or change to the source verdict."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import time

import runtime
from ..alpha_lab import protocol,registry,worker
from ..alpha_lab.phase10 import design
from ..strategy_rsi import journal


def review(source_id,raw,*,expected_hash=None):
    from . import core
    from ..continuous import resources
    doc=registry.read(source_id)
    settings=core.normalize_plan(doc,raw)
    if expected_hash and settings["plan_sha256"]!=expected_hash:
        raise ValueError("補充核對檔案的指紋不同。")
    if resources.inspect({"disk_gb":2})["free_gb"]<2:
        raise ValueError("可用磁碟少於 2 GiB。")
    with runtime.try_file_lock(registry.folder()/"worker.lock") as owns,journal.research_slot() as free:
        if not owns or not free:raise ValueError("其他研究尚未結束。")
        with registry.db() as db:
            if db.execute("""select 1 from jobs where state='completed'
                 and json_extract(seal,'$.kind')=? and json_extract(seal,'$.source')=?
                 and json_extract(seal,'$.plan_sha256')=?""",
                 (core.KIND,source_id,settings["plan_sha256"])).fetchone():
                raise ValueError("已完成相同的補充核對。")
        cfg=doc["config"]
        title="補充核對 · "+doc["days"][0]+" 至 "+doc["days"][-1]
        rid=registry.submit(cfg,title,settings)
        try:
            registry.claim(rid)
            last=time.monotonic()
            message="已登記事後帳務核對。原研究結論維持不變。"
            def tick():
                nonlocal last
                if time.monotonic()-last>.8:
                    registry.update(rid,"running",message)
                    last=time.monotonic()
            def stage(x,note):
                nonlocal message
                message=note
                registry.update(rid,"running",message,x)
            previous=registry.prior_trials(cfg["start"],cfg["end"])
            registered=dict(id=rid,config=cfg,seal=settings,plan=raw.decode("utf-8"),prior_trials=previous,
                            engine=settings["engine"],research_only=True,post_hoc=True,promotion_allowed=False)
            signature=registry.register(rid,1,registered)
            stage(.06,"核對已登記的開發範圍。只檢查已結案的原始持倉。")
            req=settings["requests"]
            tape,receipt=core.rebuild(doc,req,tick) if req else (None,None)
            records={}
            for i,model in enumerate(design.METHODS):
                stage(.28+i*.33,model+" · 核對凍結意圖及相同日期的選股名額。")
                records[model]=core.run_model(doc,tape,model,tick)
            stage(.96,"核對補充資料和原始結果的指紋。")
            if core.normalize_plan(registry.read(source_id),raw)!=settings:
                raise ValueError("原程式或原始結果發生變動，拒絕發布核對。")
            extra=sum(v["trials"] for v in records.values())
            result=dict(id=rid,kind=core.KIND,version=core.VERSION,config=cfg,title=title,plan_sha256=settings["plan_sha256"],
                        source=source_id,source_hash=doc["signature"],source_verdict=doc["verdict"],
                        source_study=settings["study"],days=doc["days"],engine=settings["engine"],
                        protocol_hash=signature,results=records,quotes=receipt,post_hoc=True,state="completed",
                        gate=dict(passed=False,previous_trials=previous,new_trials=extra,trials=previous+extra),
                        original_unchanged=True,model_fitting=False,research_only=True,cloud=False,
                        independent_release=False,execution_authorized=False,promotion_allowed=False,
                        verdict="事後核對只解釋原研究的資料和名額差異，不能改寫原驗收結果。")
            registry.save(rid,1,result,extra)
            registry.update(rid,"completed",result["verdict"],1.)
            return rid
        except registry.Stopped:
            try:registry.update(rid,"stopped","已停止補充核對，保留已完成的原研究。")
            except registry.Stopped:pass
            raise
        except Exception as exc:
            try:registry.update(rid,"failed","補充核對中斷，原研究不變。請核對資料版本及原始附件。")
            except registry.Stopped:pass
            raise


if __name__=="__main__":
    sys.addaudithook(worker._offline)
    runtime.configure()
    if len(sys.argv)!=4:raise SystemExit("需要原研究編號、核對方案 JSON 和已確認的 SHA-256。")
    path=Path(sys.argv[2]).resolve(strict=True)
    if path.suffix.lower()!=".json" or path.stat().st_size>128000:
        raise SystemExit("補充核對方案格式不正確。")
    print(review(sys.argv[1],path.read_bytes(),expected_hash=sys.argv[3]),flush=True)
