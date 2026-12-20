"""Paired local engineering checks. Inputs are previously sealed scores and authenticated market data."""
from __future__ import annotations
import pandas as pd

from ..alpha_lab import protocol, service, study as alpha
from ..alpha_lab.hub_io import Snapshot
from ..alpha_lab.phase10 import source as original
from ..phase11 import archive, contract, experiments as ex, filings, portfolio, predict, tape
from ..phase11.study import _surface
from . import design, records, replay, rules


def prepare(rid,parent,source,win,tick):
    cal,names,boundary=contract.reserve(rid,source,win)
    if boundary!=parent["boundary"] or boundary["witness_quotes"] or len(names)!=win["count"]:
        raise ValueError("研究範圍與保留股票邊界改變。")
    root=service.market_root()
    days=parent["days"]
    cfg={**source["config"],"extras":[]}
    panel,meta=alpha._panel(root,names,cal,cfg,win["protected_from"],win["snapshot"],tick)
    if (any(meta[k]!=parent["original"][k] for k in ("version","member_symbols","member_rows",
            "priced_member_rows","missing_member_prices","warmup_start","sessions","start","end"))
        or not pd.MultiIndex.from_product([pd.DatetimeIndex(cal),names]).equals(pd.MultiIndex.from_frame(panel[["day","symbol"]]))
        or original.add_raw_quote(panel,Snapshot(root,tick))!=parent["original"]["raw_quote"]):
        raise ValueError("價格或成員次序與原有研究不符。")
    facts,receipt=filings.build(root,names,cal,pack=contract.pack(),tick=tick)
    states=portfolio.prepare(panel[["day","symbol","close","member"]])
    sectors=ex.sectors_by_day(facts,days)
    if protocol.digest(receipt)!=protocol.digest(parent["filings"]) or _surface(states,sectors,days)!=parent["markets"]:
        raise ValueError("市況或申報時鐘不符。")
    prices,eligible,calendars,execution=tape.build(Snapshot(root,tick),panel,days,win["settlement_only"],tick)
    prior=archive.read(parent,"corporate")
    if (protocol.digest(execution)!=protocol.digest(parent["execution"])
        or protocol.digest(calendars)!=protocol.digest(prior["calendars"])):
        raise ValueError("執行、報價或原始公司行動不符。")
    scores=archive.read(parent,"forecasts")
    frame=pd.DataFrame(scores["rows"],columns=scores["columns"])
    frame["day"]=pd.to_datetime(frame.day)
    asof=predict.asof(frame,frame,names,days,eligible)
    return (days,states,sectors,asof,prices,calendars),boundary


def checked_control(parent,case,arm,pressure,data,tick):
    original=archive.read(parent,case+"_"+arm.replace("/","_"))
    control,reproduced=ex.run(arm,pressure,data,tick)
    if (protocol.digest(original)!=protocol.digest(control)
        or protocol.digest(reproduced)!=protocol.digest(parent["accounts"][case][arm])):
        raise ArithmeticError("原封存帳戶、決策、訂單或摘要未能逐項重現。")
    return original


def check_actual(book,summary,states,sectors,arm):
    marks=rules.attribute(book,states,sectors,arm=="X/subset")
    n=marks["invested"]
    if (marks["evaluable"]!=summary["risk_verified_days"] or n!=summary["invested_days"]
        or n-marks["violations"]!=summary["risk_compliant_days"]
        or arm=="X/subset" and n-marks["causes"].get("relative",0)!=summary["neutral_days"]
        or (summary["net"] is not None)!=bool(summary["matched"] and n)
        or summary["execution_authorized"] or summary["max_audit_error"]>1e-4):
        raise ArithmeticError("實際持倉、風險或資金核對失敗。")
    return marks


def compare(rid,sign,request,parent,data,tick,progress):
    days,states,sectors,scores,prices,calendars=data
    arms=request["arms"]
    risk=request["kind"]==design.RISK
    evidence={}
    if not risk:
        changed,subset=replay.rights(calendars,days,request["evidence"])
        stamp=request["evidence"]["effective"]
        probes=ex.event_probes(prices,subset,days,tick)
        if len(probes)!=2 or any(row["included_in_performance"] for row in probes):
            raise ValueError("指定持倉測試不可計入業績。")
        evidence=dict(probes=probes,clock=subset,original=protocol.digest(calendars),amended=protocol.digest(changed))
    results={}
    checks={}
    attachments={}
    for ci,(case,(calendar,pressure)) in enumerate(ex.CASES.items()):
        results[case],checks[case],attachments[case]={},{},{}
        base=(*data[:-1],calendars[calendar])
        for ai,arm in enumerate(arms):
            progress(.24+.70*(ci+ai/len(arms))/len(ex.CASES),"逐日重建原帳戶及補充帳戶 · "+case+" · "+arm)
            book=checked_control(parent,case,arm,pressure,base,tick)
            old=check_actual(book,parent["accounts"][case][arm],states,sectors,arm)
            if risk:
                revised,summary=replay.guarded(arm,pressure,base,tick)
            else:
                revised,summary=ex.run(arm,pressure,(*data[:-1],changed[calendar]),tick)
                for group,key in (("daily","day"),("decisions","day"),("orders","day"),("targets","day"),("closed","exit_day")):
                    def prefix(b):
                        return [v for v in b[group] if v[key]<stamp]
                    if prefix(book)!=prefix(revised):
                        raise ArithmeticError("收購補充改動了公告前的決策、交易或帳簿。")
            new=check_actual(revised,summary,states,sectors,arm)
            results[case][arm]=summary
            checks[case][arm]=dict(old=old,new=new,control_verified=True,
                unchanged=all(book[k]==revised[k] for k in ("daily","targets","orders","closed")))
            attachments[case][arm]=records.write(rid,case,arm,sign,revised)
    return dict(accounts=results,attachments=attachments,audit=checks,rights=evidence)


def execute(rid,signed,digest,request,parent,source,win,tick,progress):
    kind=signed["kind"]
    progress(.04,"重新核對原開發樣本、風險、證券身分及已封存的分數。")
    data,boundary=prepare(rid,parent,source,win,tick)
    progress(.20,"驗證現金、權益、成交及檔案。")
    comparison=compare(rid,digest,request,parent,data,tick,progress)
    progress(.97,"核對帳戶數量與交易限制，封存本次補充結果。")
    prior=signed["prior_trials"]
    used=sum(request["trials"].values())
    if (used!=design.TRIALS[kind] or request["trials"]["original_reproduction"]!=sum(
        len(r) for r in comparison["accounts"].values())):
        raise ValueError("補充檢查次數有誤。")
    return dict(id=rid,**design.sealed(kind,signed["window"],parent),boundary=boundary,
            config=source["config"],protocol_hash=digest,days=parent["days"],**comparison,
            gate=dict(passed=False,selection_permitted=False,independent_test=False,p_value=None,
                      prior=prior,new_trials=used,trials=prior+used),
            verdict=design.TITLES[kind]+"已完成。僅為事後診斷，保留原帳，未使用保留樣本，不能選取策略或下單。")
