"""Preregister -> panel -> expanding predictions -> synchronized portfolios -> diagnosis."""
from __future__ import annotations

import hashlib
import json
import numpy as np
import pandas as pd

from . import checks, dependencies, diagnostics, events, hub, insights, learning, protocol, registry, replay
from .protocol import SEED, WARMUP, digest


def _panel(root, names, cal, cfg, lo, version, tick, *, disclosure_start=None,warmup=WARMUP):
    if hub.warmup_start(root,cal[0],warmup)!=lo:
        raise ValueError("暖機邊界與已登記用途不符。")
    panel, usage = hub.panel(root, names, cal[0], cal[-1], warmup=warmup,extras=tuple(cfg["extras"]),
                             tick=tick,disclosure_start=disclosure_start)
    if (usage["version"]!=version or usage["warmup_start"]!=lo
            or set(panel.symbol.unique())!=set(names)
            or not pd.DatetimeIndex(panel.day.unique()).equals(pd.DatetimeIndex(cal))):
        raise ValueError("日曆、股票或資料版本與預先登記不符。")
    return panel, usage


def _close_audit(src, panel, rows):
    """Close-only quality veto for matured labels and trades. No ex-post eligibility."""
    fields = ["symbol","day","available_on","complete","upstream_flag","close_gap_bps"]
    checks = src.read("us_intraday_checks", fields, panel.day.min().date(),panel.day.max().date(),
                      ids=sorted(panel.symbol.unique()))
    if checks.duplicated(["day","symbol"]).any():
        raise ValueError("盤中收市後核對表包含重複證券日。")
    joined = rows[["day","symbol"]].merge(checks, on=["day","symbol"], how="left",
                                         sort=False,validate="many_to_one")
    flags = {
        "unknown": (joined.available_on.isna() | (joined.available_on>joined.day) |
                    joined.complete.isna() | joined.upstream_flag.isna() | joined.close_gap_bps.isna()),
        "incomplete": joined.complete.eq(False),
        "upstream": joined.upstream_flag.eq(True),
        "gap": joined.close_gap_bps.abs().gt(protocol.GUARDS["intraday_check_max_bps"]),
    }
    fault = pd.DataFrame(flags).fillna(False).any(axis=1) & rows.eligible
    info = {k:int((v & rows.eligible).sum()) for k,v in flags.items()}
    info.update(affected=int(fault.sum()),unpriced=int((rows.eligible & rows.target.isna()).sum()),
                quarantined=int((fault & rows.target.notna()).sum()))
    # The model sees every test candidate. Remove only the suspect training outcomes.
    rows["quality_issue"] = fault
    rows.loc[fault,"target"] = np.nan
    return info


def prepare(root, panel, cfg, usage, tick):
    fx = list(usage["features"])
    audit = {**usage}
    if cfg["mode"]=="daily":
        rows = events.daily(panel,cfg,fx)
    else:
        from .hub_io import Snapshot
        rows = events.breakout(root,panel,cfg,fx,tick=tick)
        added = [s for s in rows.columns if s.startswith("f_") and s not in fx]
        fx.extend(added)
        src = Snapshot(root,tick)
        for name in ("us_sip_5m","us_intraday_checks"):
            src.path(name)
        audit["intraday_audit"] = quality = _close_audit(src,panel,rows)
        if "minute_audit" in cfg.get("extras",[]):
            from . import fills
            audit["minute_audit"]=minute=fills.audit(src,panel,rows,tick=tick)
            audit["warnings"]=[*audit["warnings"],
                f"一分鐘核對完成 {minute['verified']:,} / {minute['eligible']:,} 個候選。"
                f"隔離 {minute['quarantined']:,} 個額外訓練標籤。首分鐘開價及均價只供敏感度測試。"]
        audit["warnings"] = [*audit["warnings"],
            f"盤後核對有 {quality['affected']:,} 個候選事件涉及缺失、上游標記或收市差異。"
            f"其中 {quality['quarantined']:,} 個本有價格結果，已從訓練標籤隔離。盤中評分及成交次序不因這項核對改變。"]
        audit.update(tables={**audit["tables"],**src.used},signal_time="previous_close_and_complete_30m",
                     features=fx,feature_rows={k:int(rows.loc[rows.eligible,k].notna().sum()) for k in fx})
    audit.update(eligible_rows=int(rows.eligible.sum()),labels=int(rows.target.notna().sum()),
                 available_scores=int((rows.eligible & rows.formula.notna()).sum()),
                 pass_rows=int((rows.eligible & (rows.formula>0)).sum()),
                 formula_missing=int((rows.eligible & rows.formula.isna()).sum()),
                 candidate_symbols=int(rows.loc[rows.eligible,"symbol"].nunique()))
    if not audit["labels"]:
        raise ValueError("沒有成熟的候選交易結果，請檢查資料時段及候選規則。")
    # Audit the ordered label / price clock separately from the immutable source snapshot.
    audit["event_signature"] = hashlib.sha256(pd.util.hash_pandas_object(rows,index=False).to_numpy().tobytes()).hexdigest()
    basic = [k for k in events.BASIC if k in fx]
    if cfg["mode"]=="breakout":
        basic += [k for k in ("f_session_ret","f_break","f_bar_volume","f_bar_range") if k in fx]
    # Feature extensions must leave these observed clocks, base inputs and costs exactly fixed.
    fixed=rows[["day","symbol","clock","eligible","formula","entry_step","exit_step",
                "entry","exit","delayed","label_end","target",*basic]]
    audit["comparison_signature"]=hashlib.sha256(
        pd.util.hash_pandas_object(fixed,index=False).to_numpy().tobytes()).hexdigest()
    return rows, fx, basic, audit


def controls(frame, panel, cfg, witness, agenda, predictions, *, tick, reference=None):
    model, ref = agenda["primary"], agenda["control"]
    tape = replay.Tape(frame,panel,predictions.fold,witness,cfg,reference=reference)
    out, returns = {}, {}
    for key in (model,ref):
        row,r,_=tape.run(predictions[key],tick=tick,method=key)
        stress=tape.run(predictions[key],friction=2.,tick=tick,method=key)[0]
        delay=tape.run(predictions[key],delay=True,tick=tick,method=key)[0]
        separate=tape.run(predictions[key],witness=True,tick=tick,method=key)[0]
        row.update(stress_net=stress["net"],delayed_net=delay["net"],
                   delayed_matched=delay["matched"],delayed_trades=delay["trades"],
                   diagnostics_matched=all(diagnostics.complete(b) for b in (row,stress,delay)),
                   witness_net=separate["net"] if separate["matched"] and separate["trades"] else None,
                   witness_trades=separate["trades"])
        out[key],returns[key]=row,r
    return out,returns


def sensitivity(rows, panel, plan, books, learning_audit, args, cfg):
    model, ref = plan["primary"], plan["control"]
    attribution = books[model]["attribution"]
    effects = learning_audit[learning.EXPLAIN[model]+"effects"]
    tasks = []
    if attribution:
        tasks.append(dict(omit_symbol=max(attribution,key=attribution.get)))
    if effects and effects[0]["importance"]>0:
        tasks.append(dict(omit_feature=effects[0]["feature"]))
    reports = []
    for test in tasks:
        pred, detail = learning.ablate(rows,**args,variants=(model,ref),**test)
        # A removed stock cannot vote on market breadth or volatility either.
        scope=(*args["witness"],test["omit_symbol"]) if "omit_symbol" in test else args["witness"]
        sim = replay.Tape(rows,panel,pred.fold,scope,cfg)
        a,b = (sim.run(pred[name],tick=args["tick"],method=name)[0] for name in (model,ref))
        changed=detail["ordinary_score_sha256"][model]!=learning_audit["ordinary_score_sha256"][model]
        reports.append(dict(**test,net=a["net"],control_net=b["net"],trades=a["trades"],
                            changed=changed,ordinary_score_sha256=detail["ordinary_score_sha256"],
                            matched=(diagnostics.complete(a) and diagnostics.complete(b)
                                     and changed and detail["complete"]),
                            score_sha256=detail["score_sha256"], trials=detail["trials"]+2))
    return reports


def trace(cal, cfg, daily_returns):
    dates=cal[cfg["train_days"]:]
    return dict(days=dates, curves={k:np.round(np.cumprod(1+values)-1,10).tolist()
                                    for k,values in daily_returns.items()})


def _doc(job, cfg, seal, signature, plan, origin, coverage):
    return dict(id=job["id"], title=job["title"], created=job["created"], state="completed",
                version=protocol.VERSION, origin=origin, kind="development", config=cfg, agenda=plan,
                versions=seal["versions"], engine=seal["engine"], protocol_hash=signature,
                coverage=coverage, research_only=True, execution_authorized=False, cloud=False)


def verify(root, seal):
    if (protocol.engine_hash()!=seal["engine"] or dependencies.versions()!=seal["versions"]
            or hub.inventory(root)["version"]!=seal["market"] or seal["protocol"]!=protocol.VERSION):
        raise ValueError("研究期間程式、數據或套件版本變動，請重新登記。")


def execute(job,root,progress,tick):
    rid=job["id"]
    cfg=protocol.checked(json.loads(job["config"]))
    seal=json.loads(job["seal"])
    verify(root,seal)
    if digest(cfg)!=seal["configuration"]:
        raise ValueError("設定與預先登記不符。")
    if job["parent"]:
        from .independent import validate
        return validate(job,root,cfg,seal,progress,tick)
    progress(.02,"核對日曆、版本及全體已登記樣本。")
    calendar=protocol.dates(root,cfg)
    source=protocol.replay_source(cfg,seal)
    names,witness,selection=protocol.cohort(root,cfg,rid,calendar,source=source)
    origin=seal["origin"]
    completed=[]
    plan_keys=set()
    for i in range(cfg["rounds"]):
        def step(part,note):
            progress(.04+.95*(i+part)/cfg["rounds"],f"第 {i+1} 輪 · {note}")
        plan=insights.agenda(cfg)
        prior=registry.prior_trials(cfg["start"],cfg["end"])
        trial_key=(cfg["mode"],cfg["hypothesis"],cfg["horizon"],cfg["model"],cfg["policy"])
        if trial_key in plan_keys:
            break
        plan_keys.add(trial_key)
        signature=registry.register(rid,i+1,dict(id=rid, agenda=plan, config=cfg, names=names,
                witness=witness, guards=protocol.GUARDS, seal=seal, selection=selection, prior_trials=prior))
        if not i:
            step(.01,f"載入 {len(names)} 個歷史代號，分批計算日線及暖機。")
            panel,usage=_panel(root,names,calendar,cfg,selection["protected_from"],seal["market"],tick)
        else:
            verify(root,seal)
        step(.24,"按真實可見時點產生候選事件、費後標籤與拒絕對照。")
        rows,features,basic,coverage=prepare(root,panel,cfg,usage,tick)
        coverage.update(selection)
        report=_doc(job,cfg,seal,signature,plan,origin,coverage)
        step(.35,"依時間向前訓練線性模型和提升樹，排除跨界標籤。")
        args=dict(features=features,basic=basic,seed=SEED,folds=cfg["folds"],train_days=cfg["train_days"],
                  witness=tuple(witness),tick=tick)
        predictions,audit=learning.predict(rows,**args)
        report["learning"]=audit
        step(.63,"同步重播資金、成交及持倉，核對成本與延遲成交。")
        books,returns=replay.compare(rows,panel,predictions,witness,cfg,plan,tick=tick)
        report.update(portfolio=books,trace=trace(calendar,cfg,returns),
                      decay=events.decay(panel,cfg,witness) if cfg["mode"]=="daily" else [])
        step(.71,"核對預設市況、再入場限制、混合預測與成交方式。")
        report["diagnostics"]=diagnostics.summarize(rows,panel,predictions,witness,cfg,plan,books,tick=tick)
        if source and seal["action"] in ("add_factors","omit_factors"):
            report["diagnostics"]["trials"]+=1
            report["diagnostics"]["trial_breakdown"]["paired_extension"]=1
        step(.77,"移除主要盈利股票及最高增益特徵，分別重新訓練。")
        report["sensitivity"]=sensitivity(rows,panel,plan,books,audit,args,cfg)
        step(.94,"覆核時間分段、抽樣誤差及累計搜尋次數。")
        gate=checks.gate(report,returns,prior)
        if source and seal["action"] in ("add_factors","omit_factors"):
            prior_doc=registry.read(source["id"])
            if prior_doc["signature"]!=seal["cohort_signature"]:
                raise ValueError("原開發結果已變更，停止配對。")
            report["diagnostics"]["extension"]=diagnostics.extension(prior_doc,report,gate["trials"])
        diagnostics.audit_gate(gate,cfg,coverage,report)
        if "xbrl" in cfg["extras"]:
            # Issuer universe is partially reconstructed from a present-day directory and
            # later delisting notices. Even complete filing timestamps cannot undo that.
            from .fundamentals import XBRL
            used=sorted(set(XBRL).intersection(k for f in audit["folds"] for v in f["views"].values()
                                              for k in v.get("features",[])))
            coverage["xbrl_inputs"]=used
            if used:
                gate["passed"]=False
                gate["reasons"].append("本地 XBRL 公司清單有事後選樣風險，使用其特徵的模型只作探索。")
        report["gate"]=gate
        report["warnings"]=list(dict.fromkeys([*coverage["warnings"],*audit["warnings"],
                "此為開發研究，歷史觀察會重疊。跨股票組僅作診斷。獨立驗證另行鎖定。",
                "成本以每邊一半的假設費率計算。模擬固定金額、允許碎股，未估計市場衝擊。",
                "同一開盤的賣出回款及釋放倉位只可供下一個時點使用。每次買入只用事前可用的資金。",
                "組合回撤依日終權益計算，盤中損失可能更大。"]))
        if cfg["mode"]=="breakout":
            report["warnings"].append("盤中採日線成交額代理、同日 EMA 與收市前退出，並非原版 V5 的逐筆重現。")
        if any(not b["matched"] for b in books.values()):
            report["warnings"].append("部分版本有缺價、未結算持倉或盤後行情核對異常。相關淨值只能作診斷。")
        report["verdict"]=("符合申請一次獨立驗證的開發門檻。" if gate["passed"] else "未達獨立驗證門檻。")
        report["insights"]=lesson=insights.summarize(report)
        main,base=books[plan["primary"]],books[plan["control"]]
        completed.append(dict(hypothesis=cfg["hypothesis"],horizon=cfg["horizon"],primary=plan["primary"],
            model=cfg["model"],policy=cfg["policy"],
            control=plan["control"],trades=main["trades"],net=main["net"],control_net=base["net"],
            passed=gate["passed"],reason=lesson["reason"],outcome=lesson["outcome"],trials=gate["new_trials"]))
        report["rounds"]=list(completed)
        next_cfg=protocol.checked({**cfg,**lesson["next"]})
        if (next_cfg["mode"],next_cfg["hypothesis"],next_cfg["horizon"],next_cfg["model"],next_cfg["policy"]) in plan_keys:
            report["warnings"].append("下一個建議與本次已做的實驗相同，停止重複搜尋。")
        verify(root,seal)
        registry.save(rid,i+1,report,gate["new_trials"])
        del rows,predictions
        if gate["passed"]:
            break
        origin="上一輪開發診斷提出的反證實驗"
        cfg=next_cfg
    return f"完成 {len(completed)} 輪本機研究。"+report["verdict"]
