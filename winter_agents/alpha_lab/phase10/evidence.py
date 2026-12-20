"""Independent cross-checks and decision rules for the registered D versus C question."""
from __future__ import annotations

import math
import numpy as np

from .. import checks, protocol, replay
from . import design, ten_models, ten_execution as execution
from .contrasts import valid


def verify_books(books, scores, config, dates):
    """Recompute the accounting results and signatures without calling the simulator."""
    worst,checked,blocked=0.,0,0
    first=config["train_days"]
    for k,b in books.items():
        if k not in scores or b.get("variant")!=k:
            raise ValueError("帳本版本混用。")
        for v in (b,*b.get("scenarios",{}).values()):
            if (v.get("intent_digest")!=b["intent_digest"] or v["peak_positions"]>config["top_k"]
                    or v["min_cash"]< -1e-10 or v["days"]!=len(dates)-first):
                raise ValueError("重播名單、現金、持倉上限或日曆錯配。")
            if "orders" in v:
                if (protocol.digest(v["orders"])!=v["execution_digest"] or
                        protocol.digest(v["decisions"])!=v["intent_digest"] or
                        protocol.digest(v["ledger"])!=v["trades_sha256"] or
                        protocol.digest(v["daily"])!=v["curve_sha256"]):
                    raise ValueError("逐筆明細與簽章不符。")
                if [x["day"] for x in v["daily"]]!=list(dates[first:]):
                    raise ValueError("權益日曆與交易日不符。")
                if any(row["start"]!=row["clock"]+20 or row["scheduled_finish"]-row["start"]!=100*config["horizon"]
                       or row["budget"]<0 for row in v["decisions"]):
                    raise ValueError("訊號與委託時間不一致。")
                if any(row["as_of"]>=row["day"] for row in v["orders"]):
                    raise ValueError("成本估計使用了未完成的日線。")
            if not v["matched"]:
                if any(v.get(f) is not None for f in ("net","drawdown","gross","fold_returns","daily_returns")):
                    raise ValueError("未結算帳戶不得顯示績效。")
                blocked+=1
                continue
            r=np.asarray(v["daily_returns"],float)
            if len(r)!=len(dates)-first or not checks._path(r):
                raise ArithmeticError("淨回報時序不完整。")
            nav=np.cumprod(1+r)
            errors=[abs(float(nav[-1]-1)-v["net"]),abs((v["gross"]-v["cost"])-v["net"]),
                    abs(math.fsum(v["fees"].values())-v["cost"]),abs(float(np.prod(1+np.asarray(v["fold_returns"])))-1-v["net"]),
                    abs(replay._drawdown(nav)-v["drawdown"])]
            if "daily" in v:
                errors.extend([abs(math.fsum(z["cost"] for z in v["daily"])-v["cost"]),
                               abs(math.fsum(z["gross"] for z in v["daily"])-v["gross"]),
                               abs(math.fsum(z["profit"] for z in v["ledger"])-v["net"]),
                               max(abs(z["nav"]-z["cash"]-z["exposure"]) for z in v["daily"])])
            if not np.isfinite(errors).all() or max(errors)>1e-8:
                raise ArithmeticError("逐日權益與成交帳本無法獨立重建。")
            worst=max(worst,max(errors));checked+=1
    return dict(checked=checked,unsettled=blocked,max_abs_error=worst,all_reconciled=not blocked)


def reproduce(source, model, books, audit):
    if not source:
        return None
    aliases=({"A":"formula","B":"xgboost","D":"xgb_filtered","G":"xgb_filtered_shuffled"}
             if model=="xgboost" else {"A":"formula","B":"lightgbm","D":"filtered","G":"filtered_shuffled"})
    comparisons={}
    for k,old in aliases.items():
        previous=source["portfolio"][old]
        fixed=books[k].get("phase9")
        score=(audit["ordinary_score_sha256"][k]==source["learning"]["ordinary_score_sha256"][old])
        compare=dict(scores=score)
        if fixed:
            compare.update(orders=previous["trades_sha256"]==fixed["trades_sha256"],
                           nav=previous["curve_sha256"]==fixed["curve_sha256"],
                           matched=(bool(previous["matched"] and not previous["rejected"].get("no_fill"))==fixed["matched"]))
        comparisons[k]=compare
    return dict(matches=all(all(row.values()) for row in comparisons.values()),checks=comparisons,
                scope="G 核對分數。A、B、D 另核對原先固定費用的獨立帳戶。保留原有估值缺口。")


def ablate(frame,panel,features,basic,witness,config,books,audit,model,tick,original):
    """Full refits. Exclude a name from training, selection and matching, not only from P&L."""
    pnl=books["D"].get("attribution",{})
    positive=[name for name in sorted(pnl) if pnl[name]>0]
    top=max(positive,key=pnl.get) if positive else None
    tasks=(("symbol",top),("feature",audit.get("top_feature")))
    result=[]
    for kind,drop in tasks:
        tick()
        if not drop:
            result.append(dict(kind=kind,matched=False,changed=False,trials=0,net=None,control_net=None,
                               reason="無正貢獻股票或無法確認最高增益特徵。"))
            continue
        held=[*witness,drop] if kind=="symbol" else list(witness)
        fx=[f for f in features if kind!="feature" or f!=drop]
        scores,info=ten_models.predict(frame,features=fx,basic=[f for f in basic if f in fx],
                                     train_days=config["train_days"],folds=config["folds"],witness=held,
                                     seed=protocol.SEED,model=model,tick=tick,reduced=True)
        smaller=execution.evaluate(frame,panel,scores,held,config,design.PLAN,tick=tick,reduced=True)["variants"]
        a,b=smaller["D"],smaller["C"]
        before=audit["ordinary_score_sha256"]["D"]
        if kind=="symbol":
            # On a smaller universe a different-length fingerprint is not proof of a change.
            old_mask=~frame.symbol.isin(held).to_numpy()
            from ..learning import _fingerprints
            before=_fingerprints(original[["D"]], old_mask)["D"]
        changed=before!=info["ordinary_score_sha256"]["D"]
        ok=bool(info["complete"] and valid(a) and valid(b) and changed)
        result.append(dict(kind=kind,omitted=drop,matched=ok,changed=changed,
                           net=a["net"] if valid(a) else None,control_net=b["net"] if valid(b) else None,
                           complete=info["complete"], trials=info["trials"]+2,
                           model_fits=info["fitted_models"],base_sha256=before,after_sha256=info["ordinary_score_sha256"]["D"],
                           trades=a["trades"],control_trades=b["trades"]))
    return result


def checks_for_models(audit):
    if not (audit["complete"] and audit["c_reuse_verified"] and audit["identical_C_D_rows"]
            and list(audit["seeds"])==list(design.SEEDS)):return False
    for f in audit["folds"]:
        ref=f["fits"].get("D",{})
        canonical=f["shuffles"]
        if (not f.get("label_end") or not f["label_end"]<f["embargo"]<f["test_start"]
                or not f["comparison"].get("identical_C_D_rows")):return False
        for i in range(len(design.SEEDS)):
            key=f"E_{i}"
            alt=f["fits"].get(key,{})
            perm=canonical.get(key,{})
            if not (perm.get("verified") and perm.get("same_day") and perm.get("bijective")
                    and not perm["cross_day_rows"] and perm["changed_rows"]>0
                    and alt.get("target_sha256")!=ref.get("target_sha256")
                    and all(alt.get(k)==ref.get(k) and ref.get(k) is not None
                            for k in ("seed","rows","predictions","design_sha256","ordinary_rows_sha256"))):
                return False
    return True


def count(audit, books, diagnosis, sensitivity):
    return dict(model=audit["trials"],independent=len(books),
                stresses=sum(len(x.get("scenarios",{}))+int("phase9" in x) for x in books.values()),
                paired_delay=sum(int(x.get("scenarios",{}).get("delay",{}).get("boundary_excluded",0)>0)
                                 for x in books.values()),attribution=diagnosis["trials"],
                ablations=sum(x.get("trials",0) for x in sensitivity),conditional_baskets=len(design.SEEDS),
                contrasts=len(design.PAIRS),rank_permutations=1,beta=7)


def decide(result, prior, cfg):
    """Keep the Phase 9 statistics and limits. This tool never opens its own final sample."""
    trials_by_model={m:sum(part["trial_detail"].values()) for m,part in result.items()}
    trials=prior+sum(trials_by_model.values())
    report=result[design.PLAN["model"]]
    books=report["accounts"]
    a,c=books["D"],books["C"]
    why=[]
    def require(ok, reason):
        if not ok:why.append(reason)
    ok_pair=valid(a) and valid(c) and report["models_verified"]
    baseline=protocol.GUARDS
    require(report["models_verified"],"主模型、同日置換或逐折範圍核對不完整。")
    require(all(z["diagnosis"]["qlib"]["verified"] for z in result.values()),
            "Qlib 交叉核對未全部通過。")
    require(all(not z.get("reproduction") or z["reproduction"]["matches"] for z in result.values()),
            "原方案的評分、成交或權益無法重現。")
    require(all(valid(b) and b["trades"]>=baseline["min_trades"] for b in (a,c)),
            "主要比較有未核實的成交、估值，或不足 30 筆平倉。")
    require(all(report["diagnosis"]["attribution"][arm]["complete"] for arm in ("D","C")),
            "部分交易的同時點市場籃子無法完整估值，選股歸因未獲全面核實。")
    require(report["matched_draws"]["usable_dates"]>0,"沒有可比較的同日名額。")
    if ok_pair:
        require(a["days"]>=100,"可比較交易日少於 100 日。")
        require(a["net"]>max(0.,c["net"]),"D 未同時盈利並超越 C。")
        require(a["drawdown"]<=min(c["drawdown"],baseline["maximum_drawdown"]),"D 回撤高於 C 或超過 15%。")
        require(a["positive_folds"]*2>cfg["folds"],"D 正收益時段未過半。")
        require(a["active_names"]>=3 and a["concentration"]<=baseline["max_concentration"],"盈利過度集中。")
        require(all(valid(books[v]) and a["net"]>books[v]["net"] and report["arm_coverage"][v]
                    for v in ("A","G")),"D 未同時超越公式及跨日打亂，或對照不完整。")
        for name,label in [("double","雙倍成本"),("thin","流動性下降"),("delay","延後一日")]:
            b=a["scenarios"][name]
            require(valid(b) and b["net"]>0 and (name!="delay" or b["paired_evaluable"]),
                    label+"後未盈利或無法完整評估。")
    else:
        why.append("D 或 C 的完整帳戶或模型未能確認，停止相對績效推論。")
    e=report["permutations"]
    require(e["complete"] and e["right_tail"]<.05,"未勝過 64 組同日置換的預定門檻，或有未結算對照。")
    require(len(report["sensitivity"])==2 and all(s["matched"] and s["changed"] and
            s["net"]>max(s["control_net"],0) for s in report["sensitivity"]),
            "移除最大盈利股票或最高增益特徵後，未能確認穩健的相對改善。")
    paths={key:np.asarray(v,float) for key,v in report["daily_returns"].items()
           if key in (*design.ACTIONS,"market","stock")}
    metrics=checks.statistical(paths,books,"D",trials,"C",cfg["horizon"]) if ok_pair else {}
    if metrics.get("samples") and trials/(metrics["samples"]+1)>=.05:
        why.append("舊有累計嘗試次數已超過現有抽樣精度可分辨的校正門檻。")
    require((metrics.get("lower_excess") or 0)>0 and metrics.get("p_adjusted") is not None
            and metrics["p_adjusted"]<baseline["level"],"每日收益差的分塊抽樣或搜尋校正未達標。")
    require((metrics.get("dsr") or {}).get("probability",0)>=.95,"搜尋偏差校正後的夏普比率證據不足。")
    require((metrics.get("pbo") or {}).get("probability",1)<.5,"過擬合風險偏高或不可估計。")
    return dict(passed=not why,comparable=bool(ok_pair),reasons=why,statistics=metrics,
                trials=trials,new_trials=sum(trials_by_model.values()),previous_trials=prior,by_model=trials_by_model,
                execution_authorized=False,research_only=True,independent_release=False)
