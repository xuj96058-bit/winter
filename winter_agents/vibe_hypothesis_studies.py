"""Summaries of sealed historical artifacts for links on research hypotheses."""
from contextlib import closing
from hashlib import sha256
import json
import re
import sqlite3

from . import blend_backtest, long_factor_research, vibe_enriched_factors as extended
from . import vibe_strategy_hub_store as validation_store


def _extended_records(key=None):
    path=extended.a1.PRIVATE/"extended_factor_runs.sqlite3"
    if not path.is_file():
        return
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
        query=("SELECT id,body FROM results ORDER BY rowid DESC" if key is None
               else "SELECT id,body FROM results WHERE id=?")
        for identifier,body in db.execute(query,() if key is None else (key,)):
            if identifier!="XF-"+sha256(body).hexdigest():
                raise ValueError("Extended factor study digest mismatch")
            doc=json.loads(body)
            r=doc["report"]
            if r["research_only"] is not True or not re.fullmatch("[0-9a-f]{64}",doc["dataset_sha256"]):
                raise ValueError("Invalid extended factor study identity")
            yield dict(id=identifier,archive="extended",research_only=True,dataset_sha256=doc["dataset_sha256"],
                       factor_ids=[row[0] for row in r["factors"]],start=r["days"][0]["date"],end=r["last_trade"],
                       first_signal=r["first_signal"],sessions=len(r["days"]),fee_bps=r["fee_bps"],
                       return_pct=r["return_pct"],drawdown_pct=r["drawdown_pct"],securities=len(r["universe"]))


def _walk_summary(run):
    folds=run["folds"]
    if not folds or folds[-1]["kind"]!="final" or not re.fullmatch("[0-9a-f]{64}",run["input_sha256"]):
        raise ValueError("Invalid walk-forward or held-out period")
    summary=dict(id=run["id"],archive="walk_forward",research_only=True,result_id=run["result_id"],
                 draft_id=run["draft_id"],confirmation_id=run["confirmation_id"],plan_sha256=run["plan_sha256"],
                 input_sha256=run["input_sha256"],start=folds[0]["start"],end=folds[-1]["end"],
                 validation_folds=len(folds)-1,holdout_start=folds[-1]["start"],holdout_end=folds[-1]["end"],
                 holdout_return_pct=folds[-1]["filtered"]["base"]["return_pct"])
    for cost in ("base","double"):
        dd,ret,n=validation_store._dd([f["filtered"][cost]["closing_nav"] for f in folds])
        summary["return_pct" if cost=="base" else "double_cost_return_pct"]=ret
        if cost=="base":summary.update(drawdown_pct=dd,sessions=n)
    return summary


def catalog():
    records=[dict(row,archive=kind) for service,kind in ((blend_backtest,"blend"),(long_factor_research,"factor"))
             for row in service.history()]
    records.extend(_extended_records())
    records.extend(_walk_summary(run) for run in validation_store.verified_records("VWF"))
    return records


def linked(key):
    """Reload the selected artifact and its bound data/parent; never trust UI metrics."""
    if not isinstance(key,str) or not re.fullmatch(r"(BR|FL|XF|VWF)-[0-9a-f]{64}",key):
        raise ValueError("Unknown historical backtest")
    if key.startswith("XF-"):
        record=next(_extended_records(key),None)
        if record is None:raise ValueError("Extended factor study not found")
        # Resolves and verifies SHA-256 of the archived CSV, including private imported data.
        extended.input_for(record["dataset_sha256"])
        return record
    if key.startswith("VWF-"):
        run=validation_store.load(key)
        from . import blend_risk_review, vibe_strategy_hub
        parent=blend_risk_review._bind(run["result_id"])
        index=run["period_index"]
        if (parent["draft_id"]!=run["draft_id"] or parent["confirmation_id"]!=run["confirmation_id"]
                or parent["source"]!=run["source"] or parent["spec"]["capital"]!=run["budget_usd"]
                or type(index) is not int or not 0<=index<len(parent["periods"])
                or vibe_strategy_hub.periods(parent)[index]!=run["period"]):
            raise ValueError("Walk-forward study parent identity mismatch")
        reproduced=vibe_strategy_hub.validation(parent["id"],index)
        if any(run[field]!=value for field,value in reproduced.items()):
            raise ValueError("Walk-forward study differs from its historical inputs or plan")
        return _walk_summary(run)
    if key.startswith("BR-"):
        r=blend_backtest.load(key)
        summary=blend_backtest._summary(r)
        book="blend"
        kind="blend"
    else:
        r=long_factor_research.load(key)
        summary=long_factor_research._summary(r,key)
        book="factor"
        kind="factor"
    # If the artifact spans several windows, show the widest window only.
    period=max(r["periods"],key=lambda p:p["sessions"])
    metrics=period["scenarios"]["base"]["books"][book]["metrics"]
    return dict(summary,archive=kind,research_only=True,start=period["start"],end=period["end"],
                sessions=period["sessions"],return_pct=metrics["return_pct"],
                drawdown_pct=metrics["max_drawdown_pct"],drawdown_basis="archived_portfolio_marks")
