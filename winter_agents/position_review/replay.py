"""Replay a predeclared risk intervention or change just one cash entitlement clock."""
from __future__ import annotations

from copy import deepcopy
from ..alpha_lab import protocol
from ..phase11 import clearing, portfolio, experiments as ex
from . import rules,design


def guarded(arm,pressure,data,tick=lambda:None):
    if arm not in design.ARMS:
        raise ValueError("未登記的預留倉位帳戶。")
    method,mode=arm.split("/")
    days,states,sectors,scores,prices,calendar=data
    account=clearing.Account(scenario=pressure)
    relative=mode=="subset"
    last=None
    decisions=[]
    for i,day in enumerate(days):
        if i%40==0:
            tick()
        view=account.advance(day,prices[day],calendar.get(day,()))
        groups=sectors[day]
        state=states[day]
        if relative:
            state=portfolio.verified_state(state,groups)
        chosen=None
        if i<len(days)-2 and view["nav"]>0:
            if i:
                view["brake"]=last
            forecast=scores[method][day]
            action=portfolio.decide("neutral" if relative else mode,state,forecast,groups,view,i)
            last=action["brake"]
            target=rules.target(action,view,state,groups,relative)
            reason=action["reason"]
            held=view["weights"]
            raw=action["targets"]
            if target is not None:
                limit=held if raw is None else raw
                for s,w in target.items():
                    if w>limit.get(s,0.)+rules.E:
                        raise ArithmeticError("預留規則擴大了原本的指令。")
                    if w>held.get(s,0.)+rules.E and (not action["can_increase"] or forecast.get(s,0.)<=0):
                        raise ArithmeticError("不可增加風控禁止或未獲當日正分的證券。")
                if reason=="hold":
                    reason="mandatory_reduction"
                account.submit(day,target,reason)
            planned=held if target is None else target
            audit=portfolio.audit(state,planned,groups)
            chosen=dict(reason=reason,brake=action["brake_reason"],cap=action["gross_cap"],
                        proposed_gross=audit["gross"],risk_limits=audit["risk_limits"],
                        neutral=audit["neutral"],full_neutral=audit["full_neutral"],
                        actions=portfolio._actions(held,planned),rejections=action["rejections"],
                        rebalance=action["rebalance"],refill=action["refill"],swaps=action["swaps"],
                        raw_plan=raw,reset=target is not None,plan=target)
        elif i==len(days)-2:
            account.submit(day,{},"final_exit")
        decisions.append(ex._settled(day,view,state,groups,chosen))
    report=account.report()
    notes=ex._summary(report,decisions)
    report["decisions"]=decisions
    return report,notes


def rights(calendars,days,evidence):
    """A completed acquisition establishes an entitlement, not a broker cash receipt."""
    old="2017-08-29"
    stamp=evidence["effective"]
    j=days.index(stamp)
    if (stamp!="2017-08-28" or j<1 or j+5>=len(days) or days[j-1]!="2017-08-25" or days[j+1]!=old
        or evidence["published_et"]!="06:02:19" or evidence["known_on"]!=stamp or evidence["legal_effective"]!=stamp
        or evidence["cash"]!=42. or evidence["symbol"]!="WFM~201708"
        or evidence["accession"]!="0001193125-17-269093" or set(calendars)!={"strict","conditional"}):
        raise ValueError("收購時間與事先取得的公告或交易日不符。")
    changed=deepcopy(calendars)
    tests={}
    for side,calendar in changed.items():
        rows=[(date,r) for date,items in calendar.items() for r in items if r["id"]==evidence["id"]]
        if len(rows)!=1 or rows[0][0]!=old:
            raise ValueError("舊版收購紀錄缺少或重複。")
        row=rows[0][1]
        if (row["kind"]!="cash" or row["effective"]!=old or not row["confirmed"] or row["locked"]
            or row["conditional"]!=(side=="conditional") or row["before_open"]
            or any(row[k]!=evidence[k] for k in ("id","known_on","legal_effective","cash","symbol"))
            or row["source"] not in evidence["references"] or
            side=="strict" and protocol.digest(row)!=evidence["old_hash"]):
            raise ValueError("收購條件與存證不符。")
        calendar[old].remove(row)
        if not calendar[old]:
            del calendar[old]
        row.update(effective=stamp,before_open=True,published_et=evidence["published_et"],
                   last_trade=days[j-1],available_on=days[j+5] if side=="conditional" else None,
                   references=list(evidence["references"]),source=evidence["references"][1],
                   reason="Amazon 8-K 於美東 06:02:19 獲接收，確認已完成收購。每股現金 42 美元。")
        calendar.setdefault(stamp,[]).append(row)
        tests[side]={stamp:[deepcopy(row)]}
    return changed,tests
