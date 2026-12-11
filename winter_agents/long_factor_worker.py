"""Replay one already scored candidate in the original Qlib exchange. Historical only."""
import argparse
from importlib.metadata import version
import json
from pathlib import Path

import qlib_portfolio_worker as q


def run(job):
    data,days=q._bars(job["bars"])
    period=[d for d in days if job["start"] <= d <= job["end"]]
    if not period or (period[0],period[-1])!=(job["start"],job["end"]):
        raise ValueError("Candidate calendar changed")
    expected=[(signal,trade) for _,signal,trade in q.qlib_ranking.decision_windows(days,q.qlib_ranking.DEFAULT)
              if period[0]<=trade<=period[-1]]
    decisions=job["decisions"]
    if (not expected or expected[0][1]!=period[0] or
        [(d["signal_date"],d["trade_date"]) for d in decisions]!=expected or
        any(len(set(d["selected"]))!=3 or len(d["selected"])!=3 or not set(d["selected"])<=set(q.SECTORS)
            for d in decisions)):
        raise ValueError("Expected one prior-week signal and next open with exactly three ETFs")
    schedule={d["trade_date"]:d for d in decisions}
    cases={}
    for case,bps in (("base",5),("double",10)):
        rate=bps/10000
        exch=q._build_exchange(data,period,rate,rate)
        book=q._run_book("ranked",exch,data,period,schedule,100000.0,rate,rate)
        cases[case]=dict(commission_bps=bps,slippage_bps=bps,books=dict(factor=book))
    return dict(qlib_version=version("pyqlib"),scenarios=cases)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--input",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    result=run(json.loads(args.input.read_text(encoding="utf8")))
    args.output.write_text(json.dumps(result,allow_nan=False,separators=(",",":")),encoding="utf8")
