"""Daily Winter targets on the native NDXBots selection and sizing rules.

Only the last primary v0.4 selection is carried forward. It is never retrained.
Each branch has its own observed holdings, ceilings and policy state.
"""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import tempfile

import numpy as np
import pandas as pd

from . import evidence_forward as f


ENGINE = Path(__file__).resolve().parents[1] / "engine"
SELECTION = ENGINE / "runs/stage4-diagnosed-20261025/selected_parameters.json"
SELECTION_SHA = "706b0d39e06d2549b5f23db1eda7377ee174fe3b7732d94f069dc0250dcf11a1"
V04 = dict(fold_id="fold05", procedure="primary", candidate_id="h006",family="half_centered",
           parameters=dict(enable_boost=True,shadow_vol_limit=.25,shadow_stop_drawdown=-.08,
                           confirmation_sessions=3,cooldown_sessions=5))


def settings():
    # The frozen stage-4 settings have the same strategy fields as the vendor
    # YAML, with strict missing-data handling. No live account settings.
    from early_winter.runner import load_configuration
    _,cfg=load_configuration(ENGINE,ENGINE/"config/agent.json")
    from early_winter.training_v4 import candidates_v4
    rule=next(v for v in candidates_v4() if v["candidate_id"]==V04["candidate_id"])
    if any(V04[k]!=v for k,v in rule.items()):
        raise ValueError("v04_candidate_drift")
    if SELECTION.is_file():
        raw=SELECTION.read_bytes()
        last=json.loads(raw)["primary"][-1]
        if sha256(raw).hexdigest()!=SELECTION_SHA or any(last[k]!=v for k,v in V04.items()):
            raise ValueError("v04_selection_drift")
    return cfg


def _inputs(root,day,refresh):
    from . import ndxbots_market
    for base in (root,f.location(root)/"market"):
        try:
            panel,meta=ndxbots_market.prepare_market(base,refresh=False)
        except (OSError,KeyError,ValueError):
            continue
        if meta["as_of"]==day:
            return base,panel,meta
    if not refresh:
        raise ValueError("panel_not_current")
    base=f.location(root)/"market"
    panel,meta=ndxbots_market.prepare_market(base,refresh=True)
    return base,panel,meta


def _bound(meta,panel,day,now):
    from datetime import datetime
    lower=f._at(day,16)
    stamps=[datetime.fromisoformat(meta[k]) for k in ("membership_observed_at","fetched_at")]
    if (meta["as_of"]!=day or not lower<=stamps[0]<=stamps[1]<=now
            or meta["benchmark"]!="QQQ" or meta["missing_symbols"]):
        raise ValueError("stale_universe_or_prices")
    members=meta["members"]
    symbols={m["symbol"] for m in members}
    nasdaq={m["symbol"] for m in members if "nasdaq100" in m["indices"]}
    sp={m["symbol"] for m in members if "sp500" in m["indices"]}
    if (symbols!=set(meta["symbols"]) or len(symbols)!=len(members)
            or not 100<=len(nasdaq)<=110 or not 500<=len(sp)<=520 or nasdaq|sp!=symbols
            or "QQQ" in symbols or not meta["sources"]):
        raise ValueError("incomplete_observed_universe")
    stamp=pd.Timestamp(day)
    dates=pd.to_datetime(panel.date)
    live=set(panel.loc[dates==stamp,"code"])
    valid={"US."+s for s in symbols|{"QQQ"}}
    if (live!=valid or set(panel.code)!=valid or dates.max()!=stamp or panel.duplicated(["date","code"]).any()
            or not all((np.isfinite(panel[k]) & panel[k].gt(0)).all() for k in
                       ("open","high","low","close","raw_close","volume"))
            or (panel.low>panel[["open","close"]].min(axis=1)*1.000001).any()
            or (panel.high<panel[["open","close"]].max(axis=1)*.999999).any()):
        raise ValueError("invalid_market_panel")
    at=f.CAL.index(day)
    benchmark=sorted(dates[panel.code=="US.QQQ"].dt.strftime("%Y-%m-%d"))
    if len(benchmark)<320 or benchmark!=f.CAL[at+1-len(benchmark):at+1]:
        raise ValueError("benchmark_warmup_gap")
    return nasdaq


def _regime(panel,day,base,cfg,nasdaq):
    from ndxbots.regime.compute import compute_regime
    from ndxbots.regime.exposure import exposure_by_date
    from ndxbots.regime.membership import membership_candidates
    from ndxbots.regime.leverage import leverage_candidates
    # Update only today's mask from observed members. Never backdate a new constituent.
    path=next((p for p in membership_candidates(cfg) if p.is_file()),None)
    if path is None:
        raise ValueError("missing_membership_history")
    leverage_cfg=replace(cfg,data_root=base/"data/ndxbots_market/regime_inputs")
    finra=next((p for p in leverage_candidates(leverage_cfg) if p.is_file()),None)
    if finra is None:
        raise ValueError("missing_margin_history")
    members=pd.read_csv(path,dtype=str)[["code","start","end"]]
    members=members.loc[members.start<day].copy()
    members.loc[members.end.isna() | (members.end>=day),"end"]=f.CAL[f.CAL.index(day)-1]
    observed=pd.DataFrame({"code":["US."+s for s in sorted(nasdaq)],"start":day,"end":day})
    with tempfile.TemporaryDirectory(prefix="winter-ndx-mask-") as tmp:
        root=Path(tmp)
        (root/"meta").mkdir()
        pd.concat([members,observed],ignore_index=True).to_csv(root/"meta/ndx_membership.csv",index=False)
        regime=compute_regime(panel,replace(cfg,data_root=root),leverage_settings=leverage_cfg)
    latest=regime.iloc[-1]
    if (not latest.regime_data_valid or latest.regime_data_degraded or latest.leverage_stale
            or latest.membership_static_snapshot or latest.membership_coverage<.9999):
        raise ValueError("invalid_regime_"+str(latest.regime_data_reason)[:90])
    diag=exposure_by_date(regime,cfg,required_dates=pd.DatetimeIndex([day]))
    if diag.iloc[-1].gross_data_fallback or regime.tail(cfg.gross_smooth).regime_data_degraded.any():
        raise ValueError("regime_window_incomplete")
    return float(diag.iloc[-1].gross_target),dict(membership_sha256=sha256(path.read_bytes()).hexdigest(),
        finra_sha256=sha256(finra.read_bytes()).hexdigest(),reason=str(diag.iloc[-1].gross_reason),
        margin_reference=str(latest.leverage_reference_month),coverage=float(latest.membership_coverage))


def scan(root,day,refresh):
    cfg=settings()
    from ndxbots.factors.compute import compute_factor_table
    from ndxbots.factors.custom import hurst_batched
    from ndxbots.strategy.scores import build_score_table
    from early_winter.policies import market_observations
    base,panel,meta=_inputs(root,day,refresh)
    panel=panel.copy()
    panel["date"]=pd.to_datetime(panel.date)
    nasdaq=_bound(meta,panel,day,f._now())
    panel=panel.sort_values(["date","code"]).reset_index(drop=True)
    regime,quality=_regime(panel,day,base,cfg,nasdaq)
    factors=compute_factor_table(panel,cfg.benchmark,hurst_calculator=hurst_batched)
    scored=build_score_table(factors,cfg)
    stamp=pd.Timestamp(day)
    today=scored.loc[scored.date==stamp]
    stats=factors.loc[factors.date==stamp].set_index("code")
    hurst=float(stats.at[cfg.benchmark,"my_hurst_126"])
    if not np.isfinite(hurst) or today.empty:
        raise ValueError("missing_signals")
    scale=1.3 if hurst>.75 else .5 if hurst<.55 else 1.
    gross=float(np.clip(regime*scale,0,1.5))
    selected=today.loc[today.in_hold]
    if (len(selected)>cfg.max_hold or cfg.benchmark in set(selected.code) or
            not selected.side.isin(["long","short"]).all()):
        raise ValueError("invalid_native_selection")
    signs={r.code[3:]:1 if r.side=="long" else -1 for r in selected.itertuples()}
    blocked=[s for s in signs if cfg.hurst_gate_mode=="strict_entry" and
             not float(stats.at["US."+s,"my_hurst_126"])>.67]
    market=market_observations(panel,cfg.benchmark).iloc[-1]
    if not np.isfinite(market).all():
        raise ValueError("invalid_benchmark_features")
    prices={r.code[3:]:float(r.raw_close) for r in panel.loc[panel.date==stamp].itertuples()}
    return dict(day=day,regime=quality,selection=signs,blocked=blocked,regime_gross=regime,
                gross=gross,hurst=hurst,review=list(cfg.rebalance_weekdays),market=market.to_dict(),
                prices={s:prices[s] for s in signs},roster_count=len(meta["symbols"]),
                capture=meta["capture"],fetched=meta["fetched_at"],panel_sha256=meta["panel_sha256"],
                meta_sha256=f.committee.digest(meta),source="ndxbots_market")


def _policy(events,signal,state):
    from early_winter.training_v4 import make_policy_v4
    from early_winter.half_centered_policy import build_shadow_observations
    # Restart confirmation after missing days. Never substitute simulated
    # historical returns for the yet-unobserved forward native shadow path.
    prior=[]
    for e in reversed(events):
        saved=e["sources"].get("quant")
        if not saved or not saved.get("states",{}).get("v04"):
            break
        prior.insert(0,saved)
    history=[*prior,dict(signal=signal,input_state=state)]
    dates=pd.DatetimeIndex([r["signal"]["day"] for r in history])
    obs=pd.DataFrame([r["signal"]["market"] for r in history],index=dates)
    curve=pd.DataFrame(dict(date=dates,equity=[r["input_state"]["shadow_nav"] for r in history]))
    policy=make_policy_v4(V04,build_shadow_observations(obs,curve))
    for row in history:
        decision=policy(dict(row["input_state"],date=pd.Timestamp(row["signal"]["day"])))
    return decision


def targets(plan,events,signal,books,tape):
    from ndxbots.strategy.targets import decide_quantity_targets
    day=pd.Timestamp(signal["day"])
    review=day.weekday() in signal["review"]
    previous=next((e["sources"]["quant"]["states"] for e in reversed(events)
                   if "quant" in e["sources"]),{})
    prior=previous.get("v04",{})
    state=dict(scheduled_review=review,previous_multiplier=prior.get("multiplier",1.),
               effective_gross_budget=prior.get("effective_gross",1.),
               actual_gross=sum(abs(n)*tape[s]["close"] for s,n in books["v04"]["qty"].items())/books["v04"]["nav"],
               shadow_nav=books["native"]["nav"])
    policy=_policy(events,signal,state)
    result,states={},{}
    for group,mult in (("native",1.),("half",.5),("v04",policy["multiplier"])):
        book=books[group]
        last=previous.get(group,{})
        keys=sorted(set(signal["selection"])|set(book["qty"]))
        marks=np.array([tape[s]["close"] if s in tape else signal["prices"][s] for s in keys],dtype=float)
        qty=np.array([book["qty"].get(s,0.) for s in keys],dtype=float)
        signs=np.array([signal["selection"].get(s,0) for s in keys],dtype=int)
        ceilings={i:last["ceilings"][s]*tape[s]["split"] for i,s in enumerate(keys)
                  if s in last.get("ceilings",{}) and s in tape}
        decision=decide_quantity_targets(day,signs,qty,marks,book["nav"],signal["gross"]*mult,
                                         last.get("effective_gross",1.),ceilings,signal["review"])
        wish={}
        for i,s in enumerate(keys):
            n=float(decision.quantities[i])
            if n>0 and qty[i]<=1e-10 and s in signal["blocked"]:
                n=0.
            if n:
                wish[s]=float(n*marks[i]/book["nav"])
        states[group]=dict(multiplier=float(mult),effective_gross=float(decision.effective_gross),
                           ceilings={keys[int(k)]:float(v) for k,v in decision.reduction_targets.items()},
                           requested=wish)
        if not review and book["qty"] and all(
                abs(wish.get(s,0.)*book["nav"]/marks[j]-qty[j])<1e-8 for j,s in enumerate(keys)):
            # A hold is in shares. Resubmitting closing weights at tomorrow's
            # opening prices would trade on an unintended overnight rebalance.
            states[group]["hold_shares"]=True
            result[group]=None
            continue
        # Preserve the original instruction in evidence. Do not silently scale
        # a levered target into another strategy or imply it can be financed.
        result[group]=wish if sum(map(abs,wish.values()))<=1.000001 else None
    info=dict(signal=signal,states=states,input_state=state,policy=policy)
    return result,info
