"""One explicit, offline, precommitted experiment. No automatic promotions."""
from __future__ import annotations

import json
import numpy as np

from .. import protocol, registry, service
from . import artifacts, contrasts, design, evidence, source, ten_attribution, ten_execution, ten_models


def _context(job, root):
    cfg,seal,parent=design.verify(job)
    cal=design.calendar(root,cfg)
    names,witness,coverage=protocol.cohort(root,cfg,job["id"],cal,source=parent["registration"] if parent else None)
    if seal.get("expected_selection") and coverage["selection"]!=seal["expected_selection"]:
        raise ValueError("可用股票與已登記的識別碼集合不同，停止載入價格。")
    if seal["preregistration"]:
        ext=seal["preregistration"]
        ref=json.loads(ext["text"])["studies"][ext["key"]]
        actual=dict(witness_sha256=protocol.digest(witness),stocks=len(names),ordinary=len(names)-len(witness),
                    alias_keys=coverage["conflict_keys"],warmup_start=coverage["protected_from"],
                    first_scored=cal[cfg["train_days"]],last_day=cal[-1],sessions=len(cal),
                    test_days=len(cal)-cfg["train_days"],reused_symbols=coverage["reused_symbols"])
        if any(v!=ref.get(k) for k,v in actual.items()):
            raise ValueError("日曆、暖機、證券別名或跨股組與事前登記不符。")
    prior=registry.prior_trials(cfg["start"],cfg["end"])
    record=dict(id=job["id"],seal=seal,selection=coverage,config=cfg,agenda=design.PLAN,
                names=names,witness=witness,prior_trials=prior,guards=protocol.GUARDS,rules=design.rules())
    signature=registry.register(job["id"],1,record)
    return cfg,seal,parent,cal,names,witness,coverage,prior,signature


def _compact(diagnosis):
    return dict(diagnosis,**{key:{a:{k:v for k,v in values.items() if k!="daily"} for a,values in diagnosis[key].items()}
                              for key in ("signals","attribution")})


def _hide(d):
    return {k:v for k,v in d.items() if k!="daily"}


def analyse(rid,signature,model,config,calendar,rows,panel,features,basic,witness,parent,step,tick):
    step(.02,"按交易日向前擬合，固定訓練池並在同日內置換 64 次。")
    scores,audit=ten_models.predict(rows,features=features,basic=basic,model=model,
                                   train_days=config["train_days"],folds=config["folds"],witness=witness,
                                   seed=protocol.SEED,seeds=design.SEEDS,tick=tick)
    boundaries=source.precheck(rows,scores,audit,config,witness)
    step(.42,"獨立現金帳戶與凍結意圖壓測，核對每日持倉與費用。")
    executed=ten_execution.evaluate(rows,panel,scores,witness,config,design.PLAN,tick=tick)
    if executed["spec"]!=design.rules()["cost"]:
        raise ValueError("實際成交參數和事前登記不符。")
    books=executed["variants"]
    checks=evidence.verify_books(books,scores,config,calendar)
    reproduction=evidence.reproduce(parent,model,books,audit)
    pairs,permutations=contrasts.economic(books,audit)
    step(.60,"在共同可買時點抽股，核對排名、標籤分布及市場敏感度。")
    matched=contrasts.matched_draws(rows,scores,books,tick=tick)
    rank=contrasts.rank_placebo(rows,scores,witness,tick)
    beta=contrasts.exposure(panel,config,witness,books)
    step(.68,"啟動隔離 Qlib 核對訊號並拆解選股、擇時、曝險和交易成本。")
    diagnosis=ten_attribution.summarize(rows,panel,scores,witness,config,design.PLAN,books,tick=tick)
    step(.87,"重新擬合去除主要貢獻股票及最高增益特徵的反證版本。")
    ablations=evidence.ablate(rows,panel,features,basic,witness,config,books,audit,model,tick,scores)
    counts=evidence.count(audit,books,diagnosis,ablations)
    step(.96,"封存逐筆稽核及共同名額配對。")
    receipts={}
    for k in design.ACTIONS:
        tick()
        receipts[k]=artifacts.save(rid,model,k,signature,ten_execution.detail(books[k]))
    detail=dict(models=audit,signal=diagnosis,draws=matched,rank=rank,
                random_accounts={k:ten_execution.detail(b) for k,b in books.items() if k not in design.ACTIONS})
    receipts["ranking"]=artifacts.save(rid,model,"ranking",signature,detail)
    dates=calendar[config["train_days"]:]
    verified=evidence.checks_for_models(audit)
    brief=[]
    for f in audit["folds"]:
        brief.append(dict(fold=f["fold"],train_rows=f["train_rows"],filtered_rows=f["filtered_train_rows"],
                          first=f["test_start"],last=f["test_end"],label_end=f.get("label_end"),embargo=f["embargo"],
                          comparison=f["comparison"],errors=f["errors"],
                          verified_shuffles=sum(x.get("verified") is True for i,x in f["shuffles"].items() if i.startswith("E_")),
                          features={k:v.get("features",[]) for k,v in f["views"].items()},
                          excluded={k:v.get("excluded",{}) for k,v in f["views"].items()}))
    perf={k:r.tolist() for k,r in contrasts.net_series(books,audit).items() if not k.startswith("E_")}
    compact={k:ten_execution.public(b) for k,b in books.items() if not k.startswith("E_")}
    return dict(model=model,artifacts=receipts,folds=brief,models_verified=verified,
                arm_coverage=audit["complete_by_arm"],scores_sha256=audit["ordinary_score_sha256"],
                top_feature=audit["top_feature"],effects=audit["effects"],fitted_models=audit["fitted_models"],
                learning_trials=audit["trial_detail"],trial_detail=counts,warnings=audit["warnings"],
                reproduction=reproduction,time_check=boundaries,accounts=compact,balances=checks,pairs=pairs,
                permutation_rejections=[dict(key=k,trades=v["trades"],rejected=v["rejected"],unresolved=v["unresolved"],
                                              stale_marks=v["stale_marks"],missing_liquidity=v["missing_liquidity"])
                                         for k,v in books.items() if k.startswith("E_") and not contrasts.valid(v)],
                daily_returns=perf,permutations=permutations,matched_draws=_hide(matched),rank=_hide(rank),
                exposure=beta,diagnosis=_compact(diagnosis),sensitivity=ablations)


def execute(job,progress,tick):
    rid=registry.check_id(job["id"])
    root=service.market_root()
    progress(.015,"核對選股登記、程式指紋與允許的開發資料。")
    cfg,seal,parent,calendar,names,witness,coverage,prior,signature=_context(job,root)
    progress(.04,"已登記並鎖定開發用途。載入 "+str(len(names))+" 個歷史代號的日線與延伸資料。")
    panel,rows,fx,basic,usage=source.inputs(root,cfg,calendar,coverage,names,seal["market"],tick,parent)
    results={}
    for i,model in enumerate(design.METHODS):
        def step(fraction,note):
            progress(.15+.825*(i+fraction)/len(design.METHODS),
                     ("XGBoost" if model=="xgboost" else "LightGBM")+" · "+note)
        result=analyse(rid,signature,model,cfg,calendar,rows,panel,fx,basic,witness,parent,step,tick)
        q=result["diagnosis"]["qlib"]
        if q["verified"] and q["version"]!=seal["qlib"]["versions"]["pyqlib"]:
            raise ValueError("實際 Qlib 版本與登記不同。")
        results[model]=result
    if results["xgboost"]["accounts"]["A"]["intent_digest"]!=results["lightgbm"]["accounts"]["A"]["intent_digest"]:
        raise ValueError("兩個模型的公式對照不一致。")
    progress(.98,"核對已結算帳戶、多次搜尋校正及原有開發門檻。")
    gate=evidence.decide(results,prior,cfg)
    plan=seal.get("preregistration")
    role=plan["key"] if plan else "local"
    gate.update(study=role,primary_registered=bool(plan and role=="primary"),meets_thresholds=gate["passed"])
    if plan and role!="primary":
        gate["passed"]=False
        gate["reasons"].append("此時段事前指定為次要對照，不能替換主檢驗。")
    verdict=("通過本輪歷史開發條件，仍須另作獨立驗證。" if gate["passed"] else
             "只供次要對照，符合數值條件也不可替代主檢驗。" if gate["meets_thresholds"] else
             "未達開發門檻。" if gate["comparable"] else "主組或對照有缺口，證據不足。")
    doc=dict(id=rid,title=job["title"],created=job["created"],version=design.VERSION,kind=design.KIND,
             state="completed",coverage=usage,results=results,days=calendar[cfg["train_days"]:],gate=gate,
             protocol_hash=signature,engine=seal["engine"],versions=seal["versions"],config=cfg,
             verdict=verdict,agenda=design.PLAN,research_only=True,execution_authorized=False,
             cloud=False,independent_release=False,origin="舊期同股票重播" if parent else "本機開發樣本",
             warnings=list(dict.fromkeys([*usage["warnings"],
                "所有結果只供本機開發研究，共同市場資料和重疊持有期會影響獨立性。",
                "開盤採價格及成交量代理，沒有競價逐筆成交。不可將模擬當作實際交易。",
                "D 對 F 可能同時涉及訓練列、前處理和葉節點最少樣本，以各折紀錄為準。"])))
    design.verify(job)
    tick()
    registry.save(rid,1,doc,gate["new_trials"])
    return "完成兩個模型的選股與成交驗證。"+verdict
