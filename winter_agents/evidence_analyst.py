"""Supplementary fundamental forecasts. Manual evidence never becomes an A1 outcome."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timezone
import math
from pathlib import Path
import re
import sqlite3
from statistics import fmean

from early_winter import analyst_track
from early_winter.analyst_sector import MODELS
from early_winter.analyst_track_market import clock, digest, encoded

METRICS = {"revenue":"營收", "eps":"攤薄每股盈利", "gross_margin_pct":"毛利率（百分點）", "event":"事件機率"}
FREQUENCIES = {"quarter":"季度", "year":"財年", "event":"事件"}
_MODE = "manual_fundamentals_v1"
ORIGINS = {"manual":"人工登記","explicit":"研究員明確申報","scenario":"研究計算情境","mechanical":"機械趨勢"}


def local_research(root, ticker, cutoff=None):
    """Display-only Investat research. No model, feed client or subscription needed."""
    from .evidence_data import history
    ticker = ticker.strip().upper().removeprefix("US.")
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,12}",ticker):
        raise ValueError("invalid_research_ticker")
    when = _now() if cutoff is None else clock(cutoff)
    if when>_now():
        raise ValueError("future_cutoff")
    rows = history(root,when,kind="announcement",security_id="US."+ticker)
    result = []
    for row in rows:
        if row["source"]!="investat":
            continue
        result.append(dict(source="Investat",security_id=row["security_id"],title=row["title"][:320],
                           text=row.get("text","")[:7000] if row["level"]!="title" else "",
                           level=row["level"],published_at=row["published_at"],received_at=row["received_at"],
                           age_days=(when-clock(row["published_at"])).days,
                           event_id=row["event_id"],sha256=row["sha256"]))
    return sorted(result,key=lambda r:(r["published_at"],r["received_at"]),reverse=True)


def _now():
    return datetime.now(timezone.utc)


def _db(root):
    root = Path(root).resolve()
    db = root/"engine"/"memory_training"/"private"/"fundamental_forecasts.sqlite3"
    if db.is_symlink() or not db.resolve().is_relative_to(root):
        raise ValueError("unsafe_forecast_path")
    return db


def _text(value, low=1, high=160):
    if (not isinstance(value,str) or not low<=len(value.strip())<=high
            or not value.strip().isprintable()):
        raise ValueError("invalid_text_or_missing_reference")
    return value.strip()


def _num(n, metric, actual=False):
    if type(n) not in (int,float) or not math.isfinite(n) or abs(n)>1e20:
        raise ValueError("invalid_numeric_value")
    if metric=="event" and (not 0<=n<=1 or (actual and n not in (0,1))):
        raise ValueError("invalid_probability_or_outcome")
    if metric=="gross_margin_pct" and not -1000<=n<=100:
        raise ValueError("invalid_margin_percentage")
    return n


def _commit(root, build):
    db = _db(root)
    db.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(db,timeout=10)) as con, con:
        events, tail, now = analyst_track._open_register(con,_MODE,_now())
        event = build(events,now)
        analyst_track._append(con,events,tail,event)
        return event


def register(root, *, analyst, ticker, sector, metric, frequency, period_end, prediction, baseline,
             evidence, currency="", condition="", version="v1", security_id=""):
    """Lock before the period ends. The baseline is the same fiscal period last year
    or a predeclared event probability. Data and analyst attribution are manual.
    """
    def build(events,now):
        if (metric not in METRICS or sector not in MODELS or frequency not in FREQUENCIES
                or (metric=="event") != (frequency=="event")):
            raise ValueError("invalid_sector_metric_or_frequency")
        target = date.fromisoformat(period_end)
        if target.isoformat()!=period_end or target <= now.date():
            raise ValueError("period_must_be_future_utc")
        issuer = _text(ticker,1,25).upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,24}", issuer):
            raise ValueError("invalid_ticker")
        if metric in ("revenue","eps"):
            if not re.fullmatch("[A-Z]{3}", currency):
                raise ValueError("invalid_reporting_currency")
            unit = currency + ("/share" if metric=="eps" else "")
        else:
            unit = "probability" if metric=="event" else "pp"
        name = _text(analyst,1,60)
        rule = _text(condition,8,250) if metric=="event" else ""
        key = digest(encoded([name.casefold(),issuer,frequency,period_end,metric,rule.casefold()]))
        if any(e.get("id")==key for e in events):
            raise ValueError("forecast_already_locked")
        return dict(kind="forecast",at=now.isoformat(),id=key,analyst=name,ticker=issuer,
                    security_id=_text(security_id,1,200) if security_id else "",
                    sector=sector,metric=metric,frequency=frequency,period_end=period_end,unit=unit,
                    prediction=_num(prediction,metric),baseline=_num(baseline,metric),
                    evidence=_text(evidence,4,300),condition=rule,version=_text(version,1,64),
                    origin="manual",baseline_type="predeclared_probability" if rule else "prior_year_same_period")
    return _commit(root,build)


def sec_match(root,row):
    """Earliest *locally available* matching filing. Do not substitute YTD or average revisions."""
    if row["metric"]=="event" or not row.get("security_id"):
        return None
    from .evidence_data import history
    metric,unit = {"revenue":("revenue",row["unit"]),"eps":("diluted_eps","USD/shares"),
                   "gross_margin_pct":("gross_margin","%")}[row["metric"]]
    if row["metric"]=="eps" and row["unit"]!="USD/share":
        return None
    matches = []
    for record in history(root,kind="financial",security_id=row["security_id"]):
        if (record["source"]!="SEC" or record["metric"]!=metric or record["unit"]!=unit
                or record["period_end"]!=row["period_end"] or not record.get("period_start")
                or clock(record["published_at"]).date()<=date.fromisoformat(row["period_end"])):
            continue
        days = (date.fromisoformat(record["period_end"])-date.fromisoformat(record["period_start"])).days+1
        if (80<=days<=100 if row["frequency"]=="quarter" else 350<=days<=380):
            matches.append(record)
    if not matches:
        return None
    first = min(matches,key=lambda m:m["published_at"])
    if any(m["value"]!=first["value"] and m["published_at"]==first["published_at"] for m in matches):
        raise ValueError("conflicting_first_filings")
    return first


def resolve_sec(root,forecast_id,expected_sha):
    row = next((r for r in report(root)["records"] if r["id"]==forecast_id),None)
    if not row or row["status"]!="awaiting_release":
        raise ValueError("forecast_not_due")
    source = sec_match(root,row)
    if not source or source["sha256"]!=expected_sha:
        raise ValueError("filing_changed")
    return resolve(root,forecast_id=forecast_id,actual=source["value"],published_at=source["published_at"],
                   evidence="SEC "+source["accession"]+" "+expected_sha)


def resolve(root, *, forecast_id, actual, published_at, evidence):
    """Require a dated first public release or an event resolution after cutoff."""
    def build(events,now):
        row = next((e for e in events if e["kind"]=="forecast" and e["id"]==forecast_id),None)
        if not row or any(e["kind"]=="actual" and e["id"]==forecast_id for e in events):
            raise ValueError("unknown_or_resolved_forecast")
        if analyst_track._revoked([row],Path(root)/"engine/memory_training/private/investment_agent_runs",now):
            raise ValueError("forecast_access_revoked")
        released = clock(published_at)
        if released > now or released.date() <= date.fromisoformat(row["period_end"]):
            raise ValueError("release_must_be_after_period_end_and_available_now")
        return dict(kind="actual",at=now.isoformat(),published_at=released.isoformat(),id=forecast_id,
                    actual=_num(actual,row["metric"],True),actual_evidence=_text(evidence,4,300))
    return _commit(root,build)


def _score(group):
    done = [r for r in group if r["status"]=="resolved"]
    periods = len({r["period_end"] for r in done})
    instrument_periods = len({(r["ticker"],r["period_end"]) for r in done})
    result = dict(locked=len(group),pending=sum(r["status"]=="pending" for r in group),
                  awaiting_release=len(group)-len(done)-sum(r["status"]=="pending" for r in group),
                  resolved=len(done),periods=periods,issuer_periods=instrument_periods,
                  sample="descriptive" if len(done)>=20 and periods>=5 else "limited")
    if not done:
        return result
    if done[0]["metric"]=="event":
        for key,prefix in (("prediction",""),("baseline","baseline_")):
            result[prefix+"brier"] = fmean((r[key]-r["actual"])**2 for r in done)
        result["brier_improvement"] = result["baseline_brier"]-result["brier"]
    else:
        denom = sum(abs(r["actual"]) for r in done)
        for key,prefix in (("prediction",""),("baseline","baseline_")):
            errors = [abs(r[key]-r["actual"]) for r in done]
            result[prefix+"mae"] = fmean(errors)
            result[prefix+"wape_pct"] = 100*sum(errors)/denom if denom else None
        result["mae_improvement"] = result["baseline_mae"]-result["mae"]
    return result


def report(root):
    """Return only this separate ledger. No table is created during browsing."""
    db = _db(root)
    events, tail = [], None
    if db.exists():
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=10)) as con:
            con.execute("BEGIN")
            events, tail = analyst_track._read_events(con)
        if not events or events[0].get("mode")!=_MODE or clock(events[-1]["at"])>_now():
            raise ValueError("wrong_ledger_or_clock")
    runs = Path(root)/"engine/memory_training/private/investment_agent_runs"
    denied = analyst_track._revoked([e for e in events if e["kind"]=="automatic_review"],runs,_now())
    events = [e for e in events if e.get("run_id") not in denied]
    reviews = [e for e in events if e["kind"]=="automatic_review"]
    outcomes = {e["id"]:e for e in events if e["kind"]=="actual"}
    rows, matrix = [], defaultdict(list)
    fields = ("origin","analyst","version","sector","frequency","metric","unit")
    today = _now().date().isoformat()
    for forecast in events:
        if forecast["kind"]!="forecast":
            continue
        row = dict(forecast,status="awaiting_release" if forecast["period_end"]<today else "pending")
        if out := outcomes.get(row["id"]):
            row.update(status="resolved",actual=out["actual"],actual_evidence=out["actual_evidence"],
                       published_at=out["published_at"],resolved_at=out["at"])
        rows.append(row)
        matrix[tuple(row[k] for k in fields)].append(row)
    return dict(records=rows,head=tail,reviews=reviews,withheld=len(denied),
                matrix=[dict(zip(fields,k))|_score(v) for k,v in matrix.items()])


def direction_matrix(root):
    """Supplement native metrics with coverage and non-overlapping observation counts."""
    report = analyst_track.analyst_track_report(Path(root)/"engine")
    groups = defaultdict(list)
    for row in report["records"]:
        if row["origin"]!="prospective" or row["reason"] in {"duplicate_window","superseded"}:
            continue
        groups[(row["analyst"],row["version_sha256"],row["horizon_days"])].append(row)
    result = []
    for (analyst,version,horizon), rows in groups.items():
        stats = analyst_track._stats(rows)
        scored = sorted((r for r in rows if r["status"]=="scored"), key=lambda r:r["due_date"])
        latest, disjoint = "", 0
        for row in scored:
            if row["entry_date"] > latest:
                disjoint += 1
                latest = row["due_date"]
        result.append(dict(analyst=analyst,version=version[:12],days=horizon,
                           directional_pct=100*(1-stats["neutral"]/len(rows)),nonoverlap_windows=disjoint,
                           **stats))
    return result
