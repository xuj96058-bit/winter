"""Isolated Qlib historical fill calculation for a verified fixed schedule."""
import argparse
from datetime import date
from importlib.metadata import version
import json
from pathlib import Path
import qlib_portfolio_worker as q

def _due(prev,day,frequency):
    a,b=date.fromisoformat(prev),date.fromisoformat(day)
    return frequency=="daily" or (frequency=="weekly" and a.isocalendar()[:2]!=b.isocalendar()[:2]) or (frequency=="monthly" and prev[:7]!=day[:7])

def run(job):
    data,cal=q._bars(job["bars"])
    if len(cal)<2 or cal[1]!=job["start"] or cal[-1]!=job["end"] or job["frequency"] not in ("daily","weekly","monthly"):
        raise ValueError("Unexpected historical calendar")
    days=cal[1:]
    initial_entry = job.get("initial_entry", True)
    needed=[(cal[i],day) for i,day in enumerate(days) if (initial_entry and not i) or _due(cal[i],day,job["frequency"])]
    plans={}
    configured = "initial_cash" in job
    for key in (("blend",) if configured else ("blend","momentum")):
        schedule=job["schedules"][key]
        if [(r["signal_date"],r["trade_date"]) for r in schedule]!=needed or any(
            len(r["selected"])!=job["top_k"] or len(set(r["selected"]))!=job["top_k"] or not set(r["selected"])<=set(q.SECTORS)
            for r in schedule):
            raise ValueError("Invalid selection or prior-close signal schedule")
        plans[key]={r["trade_date"]:r for r in schedule}
    if configured:
        cash = q._number(job["initial_cash"], "initial_cash", positive=True)
        fee = q._number(job["commission_bps"], "commission_bps") / 10000
        slip = q._number(job["slippage_bps"], "slippage_bps") / 10000
        if max(fee, slip) > .01:
            raise ValueError("Costs must be at most 100 bps per side")
        exchange = q._build_exchange(data, days, slip, fee)
        return dict(qlib_version=version("pyqlib"),
                    book=q._run_book("ranked", exchange, data, days, plans["blend"], cash, fee, slip))
    answer={}
    for case,rate in (("base",5),("double",10)):
        fee=rate/10000
        exchange=q._build_exchange(data,days,fee,fee)
        books={k:q._run_book("equal_hold" if k=="equal" else "ranked",exchange,data,days,plans["momentum" if k=="equal" else k],100000.,fee,fee) for k in ("blend","momentum","equal")}
        for b in books.values():
            for f in b["fills"]:
                f["reference_price"]=f["open"];f["time"]="09:30"
        answer[case]=dict(commission_bps=rate,slippage_bps=rate,books=books)
    return dict(qlib_version=version("pyqlib"),scenarios=answer)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--input",type=Path,required=True);p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    a.output.write_text(json.dumps(run(json.loads(a.input.read_text(encoding="utf-8"))),allow_nan=False,separators=(",",":")),encoding="utf-8")
