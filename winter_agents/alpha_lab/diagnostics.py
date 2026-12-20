"""Frozen policy, state and alternative-fill contrasts. Never pick a winner."""
from __future__ import annotations

from collections import Counter

import numpy as np

from . import checks, protocol, regimes, replay
from .events import CLOCK


def complete(book):
    return bool(checks._settled(book))


def _states(tape,frame,primary,control):
    usable = tape.active & ~tape.diagnostic & (tape.fold>0)
    current = tape.states[tape.clock//CLOCK]
    labelled = np.isfinite(frame.target.to_numpy(dtype=float))
    both = complete(primary) and complete(control)
    rows = []
    for i,state in enumerate(regimes.STATES):
        chosen = usable & (current==i)
        a,b = (row["state_pnl"][state] for row in (primary,control))
        n = a["trades"]
        rows.append(dict(state=state,days=int(((tape.states==i)&(tape.daily_fold>0)).sum()),
                         candidates=int(chosen.sum()), labels=int((chosen & labelled).sum()),
                         trades=n, control_trades=b["trades"], net=a["profit"] if both else None,
                         control_net=b["profit"] if both else None, matched=both,
                         mean_bps=a["return_sum"]*10000/n if n and both else None,
                         win_rate=a["wins"]/n if n and both else None))
    for k,book in (("",primary),("control_",control)):
        if (sum(row[k+"trades"] for row in rows)!=book["trades"]
                or (both and abs(sum(row[k+"net"] for row in rows)-book["net"])>1e-8)):
            raise ArithmeticError("入場市況損益與組合對帳不符。")
    return rows


def _metrics(key,a,b,stress,ref_stress):
    ok,b_ok = complete(a),complete(b)
    strong,ref_strong=complete(stress),complete(ref_stress)
    return dict(key=key,trades=a["trades"], matched=ok, control_matched=b_ok,
                stress_matched=strong, control_stress_matched=ref_strong,
                net=a["net"] if ok else None,cost=a["cost"] if ok else None,
                turnover=a["turnover"] if ok else None,drawdown=a["drawdown"] if ok else None,
                stress_net=stress["net"] if strong else None,
                control_stress_net=ref_stress["net"] if ref_strong else None,
                control_trades=b["trades"],control_net=b["net"] if b_ok else None,
                control_turnover=b["turnover"] if b_ok else None, control_cost=b["cost"] if b_ok else None,
                control_drawdown=b["drawdown"] if b_ok else None,
                intents=a["intents"],unresolved=a["unresolved"], rejected=a["rejected"],
                quality_issues=a["quality_issues"],cooldown_skips=a["cooldown_skips"],
                fold_returns=a["fold_returns"] if ok else [], fingerprint=a["trades_sha256"],
                control_fingerprint=b["trades_sha256"],stress_fingerprint=stress["trades_sha256"])


def summarize(frame,panel,scores,witness,cfg,plan,books,*,tick=lambda:None):
    tape=replay.Tape(frame,panel,scores.fold,witness,cfg)
    a,b=plan["primary"],plan["control"]
    policy=cfg.get("policy","standard")
    accounting=Counter()
    def pair(key,*,rule=policy,alternate=None,dynamic=False,fill="base"):
        accounting["replays"]+=4
        def run(method,friction):
            predict = alternate if method==a and alternate is not None else scores[method]
            return tape.run(predict,method=method,policy=rule,dynamic=dynamic and method==a,
                            fill=fill,friction=friction,tick=tick)[0]
        return _metrics(key,run(a,1.),run(b,1.),run(a,2.),run(b,2.))
    states = _states(tape,frame,books[a],books[b])
    accounting["state_contrasts"]=len(states)
    policies=[pair(k,rule=k) for k in protocol.POLICIES]
    current=next(v for v in policies if v["key"]==policy)
    if current["fingerprint"]!=books[a]["trades_sha256"] or current["control_fingerprint"]!=books[b]["trades_sha256"]:
        raise ValueError("診斷和事前主要對照的成交指紋不一致。")
    left,right=(("filtered","xgb_filtered") if a in ("filtered","xgb_filtered") else ("lightgbm","xgboost"))
    wa,wb=protocol.GUARDS["ensemble_weights"]
    # Missing component scores propagate. No switching or renormalising after observing a failure.
    blend=wa*scores[left]+wb*scores[right]
    ensemble=[pair("equal",alternate=blend), pair("dynamic",alternate=blend,dynamic=True)]
    fills=[pair(k,fill=k) for k in ("open1m","vwap1m")] if "minute_audit" in cfg.get("extras",[]) else []
    return dict(policy=policy,buffer_bps=cfg.get("buffer_bps",10),regime_definition=regimes.DEFINITION,
                buffer_definition=regimes.BUFFER,ensemble_definition=regimes.ENSEMBLE,policies=policies,
                state_sha256=protocol.digest(tape.states.tolist()),regimes=states,ensemble=ensemble,fills=fills,
                trials=sum(accounting.values()),trial_breakdown=dict(accounting),promotion_allowed=False)


def extension(previous,current,trials):
    """Secondary contrast for a single added/removed pack on identical scored days."""
    a,b=(current["agenda"][k] for k in ("primary","control"))
    before,after=previous["portfolio"],current["portfolio"]
    cov0,cov1=previous["coverage"],current["coverage"]
    if (previous["kind"]!="development" or current["kind"]!="development"
            or previous["agenda"]!=current["agenda"]
            or previous["trace"]["days"]!=current["trace"]["days"]
            or cov0["comparison_signature"]!=cov1["comparison_signature"]
            or cov0["selection"]!=cov1["selection"] or previous["id"]!=cov1["cohort_source"]
            or previous["learning"]["score_sha256"][b]!=current["learning"]["score_sha256"][b]
            or before[b]["trades_sha256"]!=after[b]["trades_sha256"]):
        raise ValueError("更換數學因子組後，樣本、標籤、基礎對照評分或成交發生變動，拒絕配對。")
    pack0,pack1=map(lambda cov:{f["key"] for f in cov["factor_catalog"]},(cov0,cov1))
    if not bool(pack0)^bool(pack1) or set(cov0["features"])^set(cov1["features"])!=pack0|pack1:
        raise ValueError("因子組變動範圍不符。")
    x,y=before[a],after[a]
    info=dict(added=bool(pack1),source=previous["id"],control_unchanged=True,aligned=True,
              features=sorted(pack0|pack1),matched=all(complete(book) for book in (x,y,before[b],after[b])),
              days=len(current["trace"]["days"]),trials=trials)
    if info["matched"]:
        def series(doc):
            wealth=np.r_[1.,1.+np.asarray(doc["trace"]["curves"][a],dtype=float)]
            if (len(wealth)!=info["days"]+1 or not np.isfinite(wealth).all() or (wealth<=0).any()
                    or abs(wealth[-1]-1.-doc["portfolio"][a]["net"])>1e-8):
                raise ValueError("配對曲線無法對帳。")
            return wealth[1:]/wealth[:-1]-1.
        width=max(5,current["config"]["horizon"]) if current["config"]["mode"]=="daily" else 5
        info.update(previous_net=x["net"],current_net=y["net"],
                    delta={k:y[k]-x[k] for k in ("net","gross","cost","turnover","drawdown","trades")},
                    paired=checks.paired(series(current)-series(previous),trials,width))
    return info


def audit_gate(gate,cfg,coverage,report=None):
    """A missing check cannot produce a positive result. No signal eligibility is changed."""
    if "minute_audit" not in cfg.get("extras",[]):
        return
    info=coverage.get("minute_audit",{})
    n=info.get("eligible",0)
    ok = (n>0 and n==coverage["eligible_rows"] and info.get("status")=="available" and
          all(info.get(k)==n for k in ("verified","delay_verified","open1m_verified","vwap_verified")))
    if report is not None:
        rows=report.get("diagnostics",{}).get("fills",[])
        ok &= ({r["key"] for r in rows}=={"open1m","vwap1m"}
               and all(r[k] for r in rows for k in ("matched","control_matched","stress_matched","control_stress_matched")))
    if not ok:
        gate["reasons"].append("一分鐘成交、延遲或持倉路徑未能全部核實。")
        gate["passed"]=False
