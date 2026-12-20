"""Independent measurement. The designer cannot supply returns, thresholds or test outcomes."""
from __future__ import annotations

import json
import math
import numpy as np
import pandas as pd

from . import catalog,evidence
from .. import quant_statistics
from ..strategy_rsi import journal,portfolio,signals


def net(outcome,cash):
    curve=outcome["curve"]
    v=np.asarray([cash,*[t[1] for t in curve]],float)
    if len(v)<2 or not np.isfinite(v).all() or (v<=0).any():
        raise ValueError("無法取得完整的淨值路徑。")
    return pd.Series(v[1:]/v[:-1]-1,index=pd.DatetimeIndex([r[0] for r in curve]))


def hac(x):
    x=np.asarray(x,float)
    n=len(x)
    if n<12 or not np.isfinite(x).all():
        return None
    d=x-x.mean()
    s=float(d@d)
    for k in range(1,6):
        s+=2*(1-k/6)*float(d[k:]@d[:-k])
    se=math.sqrt(max(0.,s))/n
    return dict(n=n,mean_bp=round(float(x.mean())*1e4,5),se_bp=round(se*1e4,5),lags=5,
                t=round(float(x.mean())/se,5) if se>1e-12 else None,
                lo_t=float(x.mean())/se*math.sqrt((n-1)/n) if se*se*n/(n-1)>1e-24 else None)


def paired(x,y):
    if not x.index.equals(y.index):
        raise ValueError("模型對照的淨值日期不一致。")
    a=(x-y).to_numpy()
    n=len(a)
    rng=np.random.default_rng(412)
    blocks=rng.integers(0,n,size=(999,(n+4)//5))
    idx=((blocks[:,:,None]+np.arange(5))%n).reshape(len(blocks),-1)[:,:n]
    sample=a[idx].mean(axis=1)*1e4
    return dict(hac=hac(a),mean_bp=round(float(a.mean()*1e4),5),block=5,draws=999,
                lower_bp=round(float(np.quantile(sample,.025)),5),upper_bp=round(float(np.quantile(sample,.975)),5))


def joint_null(table):
    """Recenter all series on zero, sharing 5-day bootstrap blocks across program versions."""
    z=table.to_numpy()
    if len(z)<40 or z.shape[1]<2 or not np.isfinite(z).all():
        return None
    best=z.mean(0).max()
    z=z-z.mean(0)
    rng=np.random.default_rng(413)
    ge=0
    for _ in range(20):
        idx=rng.integers(0,len(z),size=(50,(len(z)+4)//5))
        idx=((idx[:,:,None]+np.arange(5))%len(z)).reshape(50,-1)[:,:len(z)]
        ge+=int((z[idx].mean(1).max(1)>=best).sum())
    return dict(draws=1000,block=5,p_max=(ge+1)/1001,programs=z.shape[1],best_daily_bp=round(float(best)*1e4,5))


def benford(volume):
    a=volume.to_numpy().ravel()
    a=a[np.isfinite(a)&(a>0)]
    if a.size<100:
        return {"n":int(a.size),"mad":None}
    lead=np.floor(a/10**np.floor(np.log10(a))+1e-9).astype(int).clip(1,9)
    observed=np.bincount(lead,minlength=10)[1:]/len(a)
    return dict(n=len(a),mad=round(float(abs(observed-np.log10(1+1/np.arange(1.,10.))).mean()),7),
                interpretation="限定股票池的成交量可能不符合首位數律，不作操縱判定。")


def capacity(outcome,panel,cash):
    """Additional impact scenario using yesterday's information, never an execution model."""
    adv=panel["amount"].rolling(20).mean().shift()
    sigma=np.log(panel["close"]).diff().rolling(20).std().shift()
    missing=legs=0
    total=peak=0.
    for t in outcome["trades"]:
        for flag in ("entry","exit"):
            legs+=1
            when=pd.Timestamp(t[flag+"_time"])
            if when.tz:
                when=when.tz_convert("America/New_York")
            day=when.normalize().tz_localize(None)
            s=t["symbol"]
            if day not in adv.index or s not in adv:
                missing+=1
                continue
            amount=adv.loc[day,s]
            vol=sigma.loc[day,s]
            if not (np.isfinite(amount) and amount>0 and np.isfinite(vol) and vol>0):
                missing+=1
                continue
            value=t["shares"]*t[flag]
            fraction=float(value/amount)
            peak=max(peak,fraction)
            total+=float(value*vol*math.sqrt(fraction))
    pct=total/cash*100.
    # Use coefficient 1.0 vs .5 in the primary impact proxy. Do not invent missing fills.
    return dict(legs=legs,missing=missing,peak_adv_pct=round(peak*100,6),stress_cost_pct=round(pct,6),
                net_after_extra_pct=round(outcome["metrics"]["return_pct"]-pct,6),complete=bool(legs and not missing))


def diagnostic(outcome,panel,cash,*,windows=None,fee=0.,replicate=False):
    x=net(outcome,cash)
    trade=np.array([t["pnl"] for t in outcome["trades"]])
    kelly=None
    if len(trade)>=30 and (trade>0).any() and (trade<0).any():
        odds=float(-trade[trade>0].mean()/trade[trade<0].mean())
        p=float((trade>0).mean())
        kelly=round(.25*(p-(1-p)/odds),6)
    q=float(x.quantile(.05))
    ref=panel["close"].pct_change(fill_method=None).mean(axis=1,skipna=False).reindex(x.index)
    ok=ref.notna()
    adjusted=None
    if ok.sum()>=40 and ref[ok].std()>1e-10:
        a,b=x[ok],ref[ok]
        beta=float(a.cov(b)/b.var())
        adjusted=dict(beta=round(beta,6),intercept=hac(a-beta*b),overlap=int(ok.sum()),
                      benchmark="研究股票等權日收益，零無風險利率，描述性事後歸因")
    result=dict(hac=hac(x),var95_pct=round(-q*100,6),es95_pct=round(-float(x[x<=q].mean())*100,6),
                quarter_kelly=kelly,capacity=capacity(outcome,panel,cash),risk_adjusted=adjusted,
                recovery=evidence.recovery(x),
                trade_totals=[len(trade),int((trade>0).sum()),int((trade<0).sum()),
                              math.fsum(v for v in trade if v>0),-math.fsum(v for v in trade if v<0)])
    if windows is not None:
        result["execution"]=evidence.execution(outcome,windows,fee)
    if replicate:
        result["evidence"]=evidence.confidence(x,result["hac"])
        result["crosscheck"]=evidence.verification({"locked":x},{"locked":result})
    return result


def condition_counts(doc):
    """Include all compared thresholds even if no usable remedy or tree survived."""
    split=dict(pairs=int(doc.get("discovery",{}).get("tested",0)),tree=0,adverse=0)
    for t in doc.get("attempts",[]):
        minimum=dict(tree=(t.get("partitions") or {}).get("tested",0),
                     adverse=(t.get("diagnosis",{}).get("adverse_pattern") or {}).get("tested",0))
        totals=dict(tree=0,adverse=0)
        for record in t.get("condition_searches",{}).values():
            k,n=record["kind"],record["tested"]
            if k not in totals or type(n) is not int or n<0:
                raise ValueError("分組搜索紀錄無效。")
            totals[k]+=n
        for k,v in minimum.items():
            if "condition_searches" in t and totals[k]<v:
                raise ValueError("分組搜索紀錄遺漏已知比較。")
            split[k]+=max(v,totals[k])
    return split


def count(doc):
    from ..continuous import store
    with store.connect() as db:
        programs=db.execute("SELECT COUNT(*) FROM cr_trials WHERE run=?",(doc["id"],)).fetchone()[0]
    proxies=int(doc["science"]["search"]["tries"])
    breakdown=condition_counts(doc)
    conditions=sum(breakdown.values())
    reproduction=doc["science"]["replication"]["trials"]
    fits=doc["science"].get("locked",{}).get("fits",{})
    trained=sum(len(s["trials"]) for s in fits.get("history",{}).values())
    if trained!=fits.get("trials",0):
        raise ValueError("學習參數的嘗試紀錄不全。")
    return dict(programs=programs,formula_directions=proxies,conditions=conditions,reproduction=reproduction,
                calibration=trained,condition_breakdown=breakdown,
                total=programs+proxies+conditions+reproduction+trained)


def search_correction(frame,name,total):
    """All variants count for selection; only realised P&Ls can be resampled as strategies.

    Resolve a tail probability well below .05 / total. The cap can make the test inconclusive,
    never silently reduce the family size. Recenter the shared daily block null on zero.
    """
    if type(total) is not int or total<len(frame.columns) or total<2 or name not in frame:
        raise ValueError("搜尋次數未完整登記。")
    data=frame.to_numpy(dtype=float)
    out=dict(total=total,paths=len(frame.columns),adjusted_p=None,dsr=None,passed=False,
             basis="全搜尋次數的 Bonferroni 與 DSR。Sharpe 離散程度只來自實際交易路徑。")
    if len(data)<252 or data.shape[1]<2 or not np.isfinite(data).all():
        return out
    x=frame[name].to_numpy(dtype=float)
    try:
        out["dsr"]=quant_statistics._dsr(x,quant_statistics._scores(data),total)
    except (ValueError,ArithmeticError):
        return out
    n=len(x)
    block=5
    draws=min(262143,max(9999,80*total-1))
    rng=np.random.default_rng(30872)
    mu=float(np.mean(x))
    z=x-mu
    # Circular moving blocks. Last incomplete block is truncated, not padded.
    prefix=np.r_[0.,np.cumsum(np.r_[z,z[:block]])]
    count=0
    for i in range(0,draws,512):
        m=min(512,draws-i)
        starts=rng.integers(n,size=(m,n//block))
        vals=(prefix[starts+block]-prefix[starts]).sum(1)
        if n%block:
            last=rng.integers(n,size=m)
            vals+=prefix[last+n%block]-prefix[last]
        count+=int(np.sum(vals>=n*mu))
    p=(1+count)/(draws+1)
    adj=min(1.,p*total)
    out.update(adjusted_p=adj,raw_p=p,draws=draws,seed=30872,block=block,
               resolution=total/(draws+1),passed=bool(mu>0 and adj<=.05 and out["dsr"]["probability"]>=.95))
    return out


def _brief(r):
    return {k:r[k] for k in ("status","passes","reason_codes","selected","failure_flags","observations",
                             "total_trials","thresholds","dsr","pbo","multiple_testing","bootstrap","walk_forward",
                             "concentration","risk_weighted","equal_weight","correlations") if k in r}


def advise(item,row,stat,sim,crosscheck):
    """Spend future development effort only. Neither a promotion nor permission to trade."""
    e=row["evidence"]
    if not crosscheck["passed"]:
        action,issue="retire","numerical"
    elif not sim["passed"]:
        action,issue="redesign","simulation"
    elif item.get("duplicate") or item.get("ablation",{}).get("passed") is False:
        action,issue="retire","redundant"
    elif item["train"]["return_pct"]<=0:
        issue=("silent" if not item["train"]["trades"] else
               "cost" if item["train"].get("gross_pct",0)>0 else "negative")
        action="retire" if issue=="negative" and item.get("outcome")=="disproved" else "redesign"
    elif item.get("dev_reasons"):
        action,issue="redesign","unstable"
    elif e["n"]<252 or e.get("remaining") or e.get("benchmark") is None:
        action,issue="more_data","short_sample"
    elif e.get("minimum") is None or (e.get("lo_t") or 0)<1.645:
        action,issue="redesign","selection_bias"
    elif item.get("model") and not stat.get("admitted"):
        action,issue="redesign","selection_bias"
    else:
        action,issue="continue",""
    return dict(action=action,issue=issue,additional=e.get("remaining"),
                simulated_active=sim["active"],tested_paths=len(sim["tests"]))


def development(doc,lab):
    from . import stress
    panel=lab._daily("train")
    windows=evidence.benchmarks({s:f.loc[lab.start:lab.last] for s,f in lab.markets.items()})
    tables={}
    rows={}
    cash=doc["plan"]["book"]["initial_cash"]
    trials=count(doc)
    unique=[]
    for a in doc["attempts"]:
        if not a.get("train"):
            continue
        name=f"V{a['index']+1}"
        result=json.loads(journal.read_file(doc,f"train-{name.lower()}.json"))
        x=net(result,cash)
        tables[name]=x
        if x.std()>1e-12 and not any(x.equals(tables[y]) for y in unique):
            unique.append(name)
        rows[name]=diagnostic(result,panel,cash,windows=windows,fee=doc["plan"]["book"]["fee_bps"])
        lab.tick()
    comparisons={}
    if "V1" in tables:
        for name,series in tables.items():
            if name!="V1":
                comparisons[name+"-V1"]=paired(series,tables["V1"])
    if all(k in tables for k in ("V3","V4","V5")) and doc["attempts"][4].get("intervention")=="model_AB":
        for k in ("V3","V4"):
            comparisons["V5-"+k]=paired(tables["V5"],tables[k])
    frame=pd.DataFrame({k:tables[k] for k in unique})
    statistics={}
    for name in unique:
        if name.lower() in {f"v{a['index']+1}" for a in doc["attempts"] if a.get("model")}:
            completed=_brief(quant_statistics.assess(frame,total_trials=len(unique),selected=name))
            family=search_correction(frame,name,trials["total"])
            statistics[name]=dict(**completed,full_search=family,
                                  admitted=bool(completed["passes"] and family["passed"]))
    allocation=_brief(quant_statistics.allocate(frame))
    common=next((v["full_search"]["dsr"] for v in statistics.values() if v["full_search"]["dsr"]),None)
    if not common and len(unique)>1 and len(frame)>=252:
        try:
            common=quant_statistics._dsr(frame.iloc[:,0].to_numpy(),quant_statistics._scores(frame.to_numpy()),trials["total"])
        except (ValueError,ArithmeticError):
            pass
    benchmark=common["benchmark_sharpe"]/math.sqrt(252) if common else None
    for k,x in tables.items():
        rows[k]["evidence"]=evidence.confidence(x,rows[k]["hac"],benchmark)
    stock,refs=evidence.allocation(panel)
    lab.tick()
    crosscheck=evidence.verification(tables,rows,market=(panel,lab.banks["train"],stock,refs))
    for name,stat in statistics.items():
        dsr=stat["full_search"]["dsr"]
        if dsr:
            crosscheck["checks"]+=1
            adjusted=rows[name]["evidence"].get("adjusted")
            if adjusted is None or not math.isclose(dsr["probability"],adjusted,abs_tol=1e-10):
                crosscheck["passed"]=False
                crosscheck["mismatches"].append(name+".DSR")
    lab.tick()
    simulation=stress.run(doc["plan"],lab.plan["simulation"],doc["science"]["locked"],doc["attempts"],lab.tick)
    advice={}
    for item in doc["attempts"]:
        name=f"V{item['index']+1}"
        if name in rows:
            advice[name]=advise(item,rows[name],statistics.get(name,{}),simulation["versions"][name],crosscheck)
    return dict(attempts=trials,diagnostics=rows,statistics=statistics,allocation=allocation,paired=comparisons,
                unique_paths=unique,omitted=[x for x in tables if x not in unique],max_test=joint_null(frame),
                crosscheck=crosscheck,stock_risk=stock,simulation=simulation,advice=advice,
                qc=benford(panel["volume"]),survivorship=dict(
                    verified=False,selection=doc["assignment"]["selection"].get("selection","retrospective"),
                    composition=doc["assignment"]["selection"].get("universe_audit",{}),
                    warning="全段覆蓋篩選可能排除退市或資料中斷股票。研究股票池限定，不能外推全市場。"),
                scope="開發診斷，淨收益路徑只涵蓋真正完成的交易程式。方向及條件另計入搜尋總數。")


def admission(doc,candidates):
    """No OOS access for already rejected or statistically ineligible estimators."""
    stats=doc["model_audit"]["statistics"]
    eligible=[]
    for item in candidates:
        if not item.get("train") or item.get("duplicate") or item["dev_reasons"]:
            continue
        name=f"V{item['index']+1}"
        audit=doc["model_audit"]
        if not audit["crosscheck"]["passed"] or not audit["simulation"]["versions"][name]["passed"]:
            issue=audit["advice"][name]["issue"]
            item["model_failure"]=issue
            item["outcome"]="inconclusive"
            item["dev_reasons"].append("獨立數值覆核失敗。" if issue=="numerical" else
                                        "人工情境未完成或超出原有回撤限制。")
            continue
        if item.get("model"):
            entry=stats.get(name,{})
            decision=audit["advice"][name]
            if entry.get("admitted") and decision["action"]!="continue":
                item["model_failure"]=decision["issue"]
                item["outcome"]="inconclusive"
                item["dev_reasons"].append("目前的最低證據長度或自相關調整結果不支持進入獨立驗證。")
                continue
            if not entry.get("admitted"):
                if entry.get("observations",0)<252:
                    issue="short_sample"
                    note="可比較的開發期淨收益路徑或觀察日數不足。"
                else:
                    issue="selection_bias"
                    note="完整交易路徑或全搜尋校正未通過，保留獨立樣本。"
                item["model_failure"]=issue
                item["outcome"]="inconclusive"
                item["dev_reasons"].append(note)
                continue
        eligible.append(item)
    return eligible


def withdrawal(trial,history):
    """Remove a redundant model before any OOS observation is opened."""
    kind=trial.get("intervention","")
    if kind not in ("model_A","model_B","model_AB"):
        return
    controls=[0] if kind!="model_AB" else [0,2,3]
    reasons=[]
    for i in controls:
        ref=history[i].get("train")
        m=trial["train"]
        if not ref or min(ref["trades"],m["trades"])==0:
            reasons.append("對照資料不足，無法識別額外貢獻。")
        elif m["return_pct"]<=ref["return_pct"] or m["drawdown_pct"]>ref["drawdown_pct"]:
            reasons.append(f"相對 V{i+1} 未同時提高淨回報並保持回撤。")
    trial["ablation"]=dict(controls=controls,passed=not reasons,reasons=reasons)
    if reasons:
        trial["dev_reasons"].extend(reasons)
        if not trial["duplicate"]:
            trial["outcome"]="disproved"


def validate(doc,trial,frames,lab):
    """Locked placebo and matched controls. A failed winner never triggers selection of another."""
    from . import ledger
    from ..continuous import store
    i=trial["index"]
    p=doc["plan"]
    cash=p["book"]["initial_cash"]
    selected=json.loads(journal.read_file(doc,f"validation-v{i+1}.json"))
    stats=doc["model_audit"]["statistics"].get(f"V{i+1}",{})
    risk=diagnostic(selected,lab.panels["validation"],cash,windows=evidence.benchmarks(frames),
                    fee=p["book"]["fee_bps"],replicate=True)
    reasons=[] if risk["crosscheck"]["passed"] else ["驗證期淨值和風險的獨立計算不符。"]
    if not stats.get("admitted"):
        reasons.append("扣除搜尋自由度後，開發期的 DSR、PBO、區塊或滾動驗證尚未全部通過。")
    with store.connect() as db:
        if not ledger.eligible(db,trial["model"]):
            reasons.append("該模型已有衰減隔離紀錄。")
    cap=risk["capacity"]
    if not cap["complete"] or cap["net_after_extra_pct"]<=0 or cap["peak_adv_pct"]>1:
        reasons.append("驗證期的成交額、參與率或額外衝擊壓力未達要求。")
    adjusted=risk["risk_adjusted"]
    if not adjusted or adjusted["intercept"]["mean_bp"]<=0:
        reasons.append("驗證期對等權組合的風險調整截距缺失或非正。")
    checks={}
    for j in trial.get("ablation",{}).get("controls",[]):
        ref=doc["attempts"][j]
        other=lab.project(ref,frames,"validation")
        result=portfolio.run(other,signals.execute(ref["source"],other),p)
        value=paired(net(selected,cash),net(result,cash))
        checks[f"V{j+1}"]=value
        if value["mean_bp"]<=0 or not result["metrics"]["trades"]:
            reasons.append(f"樣本外無法重現相對 V{j+1} 的淨增量。")
    from . import algebra,daily
    bank=lab.values("validation",trial["model"]["inputs"])
    score=algebra.compute(trial["formula"],bank)
    placebo=daily.project(score.shift(5),frames)
    lagged=portfolio.run(placebo,signals.execute(trial["source"],placebo),p)
    checks["lag5"]=paired(net(selected,cash),net(lagged,cash))
    if checks["lag5"]["mean_bp"]<=0:
        reasons.append("相較延遲五日的安慰劑對照，原訊號未顯示增量。")
    return dict(risk=risk,paired=checks,reasons=reasons,passed=not reasons)
