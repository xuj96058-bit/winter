"""Single-use, non-adaptive confirmation. Prior validation or reserved data is never re-opened."""
from __future__ import annotations

from . import checks, diagnostics, hub, identity, learning, protocol, registry, study, regimes
from ..continuous import samples
from ..strategy_rsi import journal

LENGTH = 126


def _guard(old, names, lo, hi, future, rid, *, consume=False, dev_map=None, final_map=None):
    # A fresh check in the same transaction as the irreversible mark; the preflight alone
    # cannot authorize access. Reserve only this exact identifier set, never a replacement.
    keys = {protocol._key(s) for s in names}
    if not keys or "" in keys or len(keys)!=len(names):
        raise ValueError("獨立驗證的證券代號不符。")
    dev_keys = {key for name in names for key in identity.keys(name,dev_map or {})}
    groups = [identity.keys(name,final_map or {}) for name in names]
    final_keys = set().union(*groups)
    if len(final_keys)!=sum(map(len,groups)):
        raise ValueError("獨立驗證期有無法區分的歷史別名。")
    temporal_overlap=False
    with journal.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        samples.sync(db)
        registered=set()
        for row in samples.rows(db):
            if row["lo"]<=future[-1] and row["hi"]>=future[0]:
                if row["symbol"] in final_keys:
                    raise ValueError("其後 126 日與已用或保留樣本有重疊，不能驗證。")
                temporal_overlap=True
            if row["symbol"] in dev_keys and row["lo"]<=hi and row["hi"]>=lo:
                if row["role"] not in protocol.ALLOW:
                    raise ValueError("舊用途已變動，不能重新讀取開發樣本。")
                if row["run"]==old["id"] and row["role"]=="alpha_dev" and row["lo"]==lo and row["hi"]==hi:
                    registered.add(row["symbol"])
        if registered!=dev_keys:
            raise ValueError("找不到對應的完整開發用途登記。")
        if temporal_overlap and "13f" in old.get("config",{}).get("extras",[]):
            raise ValueError("市場共用的 13F 活動特徵要求其後 126 日沒有其他研究使用或保留。")
        if consume:
            for key in sorted(final_keys):
                samples._append(db,rid,key,future[0],future[-1],"final")
            marked=db.execute("SELECT count(*) FROM a3_external WHERE run=? AND role='final'",(rid,)).fetchone()[0]
            if marked!=len(final_keys):
                raise ValueError("未能完整登記盲測樣本。")
    return dict(temporal_overlap=temporal_overlap,conflict_keys=len(final_keys),
                additional_aliases=len(final_keys)-len(keys))


def assess(books, returns, agenda, horizon):
    a,b = (agenda[k] for k in ("primary","control"))
    w,reference=books[a],books[b]
    test=checks.paired(returns[a]-returns[b],1,max(5,horizon))
    reasons=[]
    if any(not row["matched"] or not row["diagnostics_matched"] or row["rejected"].get("no_fill")
           for row in books.values()):
        reasons.append("驗證期有成交或估值缺口。")
    if any(row["trades"]<30 for row in books.values()):
        reasons.append("任一組驗證交易不足 30 筆。")
    if w["net"]<=max(0.,reference["net"]) or w["drawdown"]>min(.15,reference["drawdown"]):
        reasons.append("未能同時符合盈利、相對收益與回撤條件。")
    if min(w["stress_net"],w["delayed_net"])<=0 or w["concentration"]>.65:
        reasons.append("未能通過雙倍成本、延後成交或集中度要求。")
    if (test["lower_excess"] or 0)<=0 or (test["p_adjusted"] or 1)>=.05:
        reasons.append("配對抽樣證據不足。")
    return dict(**test,reasons=reasons,trials=1,passed=not reasons,research_only=True,execution_authorized=False)


def validate(job, root, cfg, seal, progress, tick):
    rid=job["id"]
    old=registry.read(job["parent"])
    if (old["kind"]!="development" or old["state"]!="completed" or old["gate"]["passed"] is not True
            or old["validated_by"]!=rid or old["engine"]!=seal["engine"] or old["versions"]!=seal["versions"]
            or old["coverage"]["version"]!=seal["market"]):
        raise ValueError("開發結果或驗證登記無效。")
    original=old["config"]
    cal=protocol.dates(root,original)
    future=[d for d in hub.sessions(root) if d>original["end"]][:LENGTH]
    names=old["registration"]["names"]
    witness=old["registration"]["witness"]
    lo=old["coverage"]["protected_from"]
    if (len(future)!=LENGTH or cfg!={**original,"start":future[0],"end":future[-1],"rounds":1,"use_agenda":False}
            or hub.warmup_start(root,future[0],protocol.WARMUP)<lo):
        raise ValueError("獨立驗證時段或設定與開發登記不符。")
    progress(.06,"檢查開發登記及其後 126 日的用途，尚未開啟價格。")
    maps=dict(dev_map=identity.aliases(root,lo,cal[-1]),final_map=identity.aliases(root,future[0],future[-1]))
    _guard(old,names,lo,cal[-1],future,rid,**maps)
    panel,meta=study._panel(root,names,cal,original,lo,seal["market"],tick)
    dev,features,basic,usage=study.prepare(root,panel,original,meta,tick)
    reference=regimes.observations(panel,witness).tail(protocol.GUARDS["volatility_history"]+1)
    del panel
    if usage["event_signature"]!=old["coverage"]["event_signature"]:
        raise ValueError("開發事件與原本紀錄不一致。")
    plan=old["agenda"]
    progress(.28,"只擬合預先指定的主要版本與對照，凍結模型。")
    pair=(plan["primary"],plan["control"])
    locked=learning.freeze(dev,features=features,basic=basic,variants=pair,
                           witness=tuple(witness),seed=protocol.SEED,tick=tick)
    if "xbrl" in original["extras"]:
        from .fundamentals import XBRL
        if any(set(XBRL).intersection(v.get("features",[]))
               for f in locked.audit["folds"] for v in f["views"].values()):
            raise ValueError("凍結模型選用了探索用途的 XBRL 資料，未開啟獨立時段。")
    del dev
    signature=registry.register(rid,1,dict(id=rid,parent=job["parent"],parent_signature=old["signature"],
        lock=locked.audit,config=cfg,agenda=plan,seal=seal,guards=protocol.GUARDS))
    study.verify(root,seal)
    progress(.46,"保留這次唯一的獨立時段。之後即使中止也不會重開。")
    scope=_guard(old,names,lo,cal[-1],future,rid,consume=True,**maps)
    left=hub.warmup_start(root,future[0],protocol.WARMUP)
    # Recursively filtered factors need the original, already registered initial condition.
    if "factors" in cfg["extras"]:
        panel,meta=study._panel(root,names,future,cfg,lo,seal["market"],tick,disclosure_start=lo,
                                warmup=usage["warmup_sessions"]+len(cal))
    else:
        panel,meta=study._panel(root,names,future,cfg,left,seal["market"],tick,disclosure_start=lo)
    blind,fx,raw,coverage=study.prepare(root,panel,cfg,meta,tick)
    if fx!=features or raw!=basic:
        raise ValueError("驗證及訓練特徵清單不一致。")
    progress(.73,"凍結模型單向預測，沒有重新訓練、選模或改動假設。")
    # Only the feature matrix crosses the prediction boundary.
    score,audit=locked.predict(blind[["day","symbol","eligible","formula",*features]],tick=tick)
    evaluation={**cfg,"folds":1,"train_days":0}
    books,returns=study.controls(blind,panel,evaluation,witness,plan,score,tick=tick,reference=reference)
    gate=assess(books,returns,plan,1 if cfg["mode"]=="breakout" else cfg["horizon"])
    diagnostics.audit_gate(gate,cfg,coverage)
    if not audit["complete"]:
        gate["passed"]=False
        gate["reasons"].append("主要比較有一組無法完成凍結評分。")
    coverage.update(train_symbols=len(names)-len(witness),witness_symbols=len(witness),selected_symbols=len(names))
    coverage.update(scope)
    if scope["temporal_overlap"]:
        coverage["warnings"].append("按股票及日期隔離。其他股票曾使用或保留同期資料，不等於全市場未見時段。")
    fold={**locked.audit["folds"][0],"test_start":future[0],"test_end":future[-1],"test_rows":audit["test_rows"]}
    held = blind.symbol.isin(witness)
    for group, prefix in ((held, "witness_"),(~held, "")):
        values=blind.loc[blind.eligible & group,"formula"]
        fold[prefix+"formula_available"]=int(values.notna().sum())
        fold[prefix+"formula_pass"]=int((values>0).sum())
        fold[prefix+"rows" if prefix else "ordinary_rows"]=len(values)
    result=study._doc(job,cfg,seal,signature,plan,seal["origin"],coverage)
    result.update(kind="validation",parent=job["parent"],learning={**audit,"folds":[fold],"trials":locked.audit["trials"]},
                  portfolio=books,gate=gate,trace=study.trace(future,evaluation,returns),insights={},rounds=[],
                  sensitivity=[],decay=[],warnings=[*coverage["warnings"],"一次性歷史驗證。不能據此授權交易或推論將來盈利。"],
                  verdict="通過這次獨立驗證，仍限研究。" if gate["passed"] else "未通過獨立驗證。此時段不再重開。")
    study.verify(root,seal)
    registry.save(rid,1,result,locked.audit["trials"]+1)
    return result["verdict"]
