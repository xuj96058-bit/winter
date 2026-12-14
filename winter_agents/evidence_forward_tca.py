"""Read-only implementation-shortfall check for de-identified, reported fills.

An opening-price reference and an uploaded VWAP cannot disentangle waiting,
price drift and impact. Calibration is descriptive, never changes a frozen plan.
"""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import csv
from io import StringIO

from . import evidence_forward as desk
from . import evidence_forward_cost as costs


HEADER = ("date","symbol","side","shares","vwap","commission","tax")


def _orders(report,group):
    if group not in report["plan"]["groups"]:
        raise ValueError("未登記組別")
    orders={}
    for event in report["events"][1:]:
        for symbol,leg in event["settled"][group]["base"]["legs"].items():
            if leg["requested"]:
                side="buy" if leg["requested"]>0 else "sell"
                orders[(event["day"],symbol,side)]=leg
    return orders


def template(report,group):
    out=StringIO(newline="")
    writer=csv.writer(out)
    writer.writerow(HEADER)
    for key in _orders(report,group):
        writer.writerow([*key,"","","",""])
    return out.getvalue().encode("utf-8-sig")


def _score(rows,bias_bps=0.):
    notional=sum(x["notional"] for x in rows)
    def average(field):
        return sum(x[field]*x["notional"] for x in rows)/notional
    return dict(rows=len(rows),notional=notional,observed_bps=average("observed_bps"),
                modeled_bps=average("modeled_bps")+bias_bps,
                bias_bps=average("residual_bps")-bias_bps,
                mae_bps=sum(abs(x["residual_bps"]-bias_bps)*x["notional"] for x in rows)/notional)


def reconcile(report,group,raw):
    if type(raw) is not bytes or not 0<len(raw)<=8*1024**2:
        raise ValueError("請提供 8 MiB 以內的成交核對 CSV")
    orders = _orders(report,group)
    reader=csv.DictReader(StringIO(raw.decode("utf-8-sig"),newline=""),strict=True)
    if tuple(reader.fieldnames or ())!=HEADER:
        raise ValueError("請使用不含帳號的成交核對範本")
    seen=set()
    matched=[]
    rates=report["plan"]["rates"]
    for r in reader:
        key=r["date"],r["symbol"],r["side"]
        if None in r or None in r.values() or key in seen or key not in orders:
            raise ValueError("重複、日期、方向或標的與封存要求不符")
        seen.add(key)
        if not any(r[k] for k in HEADER[3:]):
            continue
        leg=orders[key]
        shares=desk._number(r["shares"],1e-10,abs(leg["requested"])+1e-6)
        vwap=desk._number(r["vwap"],1e-6,1e8)
        commission=desk._number(r["commission"],0.,1e9)
        tax=desk._number(r["tax"],0.,1e9)
        signed=shares if key[2]=="buy" else -shares
        mark=leg["opening_price"]
        notional=shares*mark
        # Re-price the same reported quantity. Borrow accrual is separate.
        model=costs._fees(signed,mark,rates,leg["spread_bps"],leg["lagged_sigma"],leg["effective_adv"],1.)
        modeled=sum(model.values())*10000/notional
        observed=(signed*(vwap-mark)+commission+tax)*10000/notional
        matched.append(dict(day=key[0],symbol=key[1],side=key[2],notional=notional,
                            reported_shares=shares,simulated_shares=abs(leg["filled"]),
                            exceeds_simulated_capacity=shares>leg["cap"]+1e-6,
                            observed_bps=observed,modeled_bps=modeled,residual_bps=observed-modeled))
    if not matched:
        raise ValueError("沒有可比的外部成交")
    by_day=defaultdict(list)
    for m in matched:
        by_day[m["day"]].append(m)
    days=sorted(by_day)
    calibration=None
    if len(days)>=30:
        cut=len(days)*2//3
        train=[x for d in days[:cut] for x in by_day[d]]
        test=[x for d in days[cut:] for x in by_day[d]]
        bias=_score(train)["bias_bps"]
        calibration=dict(train_through=days[cut-1],test_from=days[cut],
                         fitted_bias_bps=bias,original_test=_score(test),offset_test=_score(test,bias))
    return dict(id=report["id"],journal_head=report["head"],group=group,source_sha256=sha256(raw).hexdigest(),
                evidence="self_reported_unverified",requests=len(orders),reported_days=len(days),
                matched=len(matched),missing=len(orders)-len(matched),summary=_score(matched),
                calibration=calibration,rows=matched,plan_modified=False,execution_authorized=False)
