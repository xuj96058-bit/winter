"""Register only fresh, completed native research. No prompt, credentials or model calls.

Structured estimates, analyst calculation scenarios and mechanical benchmarks are
three disjoint cohorts. No prose inference, historic imports or price predictions.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, timedelta
import re
import sqlite3

from early_winter import analyst_track as track
from early_winter.analyst_forecast import historical
from early_winter.analyst_sector import _INDUSTRIES
from early_winter.analyst_sector_projection import fiscal_next
from early_winter.analyst_track_market import read_object, digest, encoded, clock
from . import evidence_analyst as book

REASONS = {
    "incomplete":"研究未完成", "expired":"已超過即時登記期限", "access":"研究授權或版本失效",
    "unsafe":"研究目錄不符", "unverified":"證據缺失、時點或指紋不符",
    "missing":"沒有可核對的收入、攤薄 EPS 或毛利率基期", "duplicate":"同一來源類別、分析師及財期已登記",
    "ambiguous":"同一指標有相互矛盾的版本", "uncited":"缺有效評閱、引用或計算證據",
    "unsupported":"資料不足或幣別、報表口徑不明", "no_trend":"缺少連續兩年同期數值，無法估算機械趨勢",
    "late":"預測期已結束", "invalid":"預測值超出允許範圍", "blocked":"研判存在未決分歧或未通過覆核",
}


def _evidence(run,raw,cutoff):
    folder = run/"evidence"
    if folder.is_symlink() or folder.resolve().parent!=run.resolve():
        raise ValueError("invalid_evidence_folder")
    sources = {}
    seen=set()
    for meta in raw["sources"]:
        eid = meta["id"]
        if not track._valid_ids([eid]) or eid in seen:
            raise ValueError("invalid_evidence_ids")
        seen.add(eid)
        if meta.get("tool") not in ("get_company_info","get_financials","research_filing_financials"):
            continue
        file = folder/(eid+".json")
        if file.resolve().parent!=folder.resolve():
            raise ValueError("invalid_evidence_path")
        row = read_object(file)
        if (row["id"]!=eid or row["sha256"]!=digest(encoded(row["data"]))
                or any(meta[k]!=row[k] for k in ("sha256","tool","arguments","available_at"))
                or clock(row["available_at"])>cutoff):
            raise ValueError("unverified_source")
        sources[eid]=row
    return sources


def _issuer(row):
    symbol = row["arguments"]["symbol"]
    if (not re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?",symbol) or row["data"].get("symbol")!=symbol
            or row["data"].get("resolved_symbol",symbol)!=symbol):
        raise ValueError("invalid_issuer")
    return symbol


def _sec_pairs(row):
    """Compare only matched annual / quarterly windows. Never extrapolate a half-year as a quarter."""
    data=row["data"]
    metric,unit = {"revenue":("revenue","USD"),"diluted_eps":("eps","USD/shares"),
                   "gross_margin":("gross_margin_pct","%")}[data["metric"]]
    if data["unit"]!=unit or row.get("content_scope")!="official_filing_financials":
        raise ValueError("invalid_sec_basis")
    for freq,key,previous,lo,hi in (("year","fiscal_ytd","prior_year_ytd",350,380),
                                    ("quarter","quarter","prior_year_quarter",80,100)):
        current = data["periods"].get(key)
        prior = data["periods"].get(previous)
        if not current or not prior or current["end"]!=data["report_end"]:
            continue
        if date.fromisoformat(current["end"])>clock(row["available_at"]).date():
            raise ValueError("unpublished_fiscal_period")
        if not 355<=(date.fromisoformat(current["end"])-date.fromisoformat(prior["end"])).days<=375:
            continue
        if not all(lo<=(date.fromisoformat(p["end"])-date.fromisoformat(p["start"])).days+1<=hi
                   for p in (current,prior)):
            continue
        for p in (current,prior):
            if not p["sources"] or any(not s.get("accession") or clock(s["accepted_at"])>clock(row["available_at"])
                    or s.get("form") not in ("10-K","10-Q","10-K/A","10-Q/A") for s in p["sources"]):
                raise ValueError("unverified_filing")
        yield freq,current["end"],metric,current["value"],prior["value"]


def _annual(income,profile,cutoff):
    data=income["data"]
    if (data.get("freq")!="annual" or data.get("statement")!="income"
            or any(income["arguments"].get(k,data[k])!=data[k] for k in ("freq","statement"))
            or data.get("scale",1)!=1 or data.get("unit","USD")!="USD"
            or not data.get("rows")):
        raise ValueError("annual_income_required")
    p=profile["data"] if profile else {}
    currencies={o[k] for o in (data,p) for k in ("currency","financialCurrency") if o.get(k)}
    if (currencies!={"USD"} or not (data.get("currency") or data.get("financialCurrency") or p.get("financialCurrency"))
            or p.get("quoteType","EQUITY")!="EQUITY" or any(r.get("currency","USD")!="USD" for r in data["rows"])):
        raise ValueError("unsupported_currency")
    dates=sorted({k for r in data["rows"] for k,v in r.items()
                  if re.fullmatch(r"\d{4}-\d\d-\d\d",k) and v is not None},reverse=True)
    if not dates or date.fromisoformat(dates[0])>min(cutoff,clock(income["available_at"])).date():
        raise ValueError("future_period")
    prior = {}
    if len(dates)>1 and 355<=(date.fromisoformat(dates[0])-date.fromisoformat(dates[1])).days<=375:
        prior=historical(data,dates[1])
    return dates[0],historical(data,dates[0]),prior


def _collect(public,sources,cutoff,diagnostics):
    profiles=defaultdict(list)
    for row in sources.values():
        if row["tool"]=="get_company_info":
            profiles[_issuer(row)].append(row)
    sectors={}
    for sym,rows in profiles.items():
        if len(rows)==1:
            industry=str(rows[0]["data"].get("industry",""))
            sectors[sym]=next((k for k,pat in _INDUSTRIES.items() if re.search(pat,industry,re.I)),"other")
    candidates=[]
    def add(origin,actor,sym,freq,period,metric,pred,base,ids,version,calc=""):
        try:
            pred=book._num(pred,metric)
            base=book._num(base,metric)
            if metric=="revenue" and min(pred,base)<0:
                raise ValueError("negative_sales")
        except (ValueError,OverflowError):
            diagnostics["invalid"]+=1
            return
        end=fiscal_next(period)
        identity=[origin,actor,sym,freq,end,metric]
        candidates.append(dict(kind="forecast",id=digest(encoded(identity)),analyst=actor,origin=origin,
                sector=sectors.get(sym,"other"),ticker=sym,security_id="US."+sym,metric=metric,frequency=freq,
                period_end=end,base_period=period,baseline_type="prior_year_same_period",prediction=pred,
                unit={"eps":"USD/share","gross_margin_pct":"pp","revenue":"USD"}[metric],
                baseline=base,evidence=" ".join(ids),version=version,calculation_id=calc,condition="",
                source_hashes={eid:sources[eid]["sha256"] for eid in ids},
                source_times={eid:sources[eid]["available_at"] for eid in ids}))
    def trend(sym,freq,period,metric,a,b,ids):
        if b is None:
            diagnostics["no_trend"]+=1
            return
        # A fixed, damped absolute change. EPS can cross zero, so no growth denominator.
        a,b=book._num(a,metric),book._num(b,metric)
        add("mechanical","Winter",sym,freq,period,metric,a+.5*(a-b),a,ids,"damped-difference-v1")
    annual={}
    for eid,row in sources.items():
        sym=_issuer(row)
        try:
            if row["tool"]=="research_filing_financials":
                pairs=list(_sec_pairs(row))
                if not pairs:
                    diagnostics["no_trend"]+=1
                for args in pairs:
                    trend(sym,*args,[eid])
            elif row["tool"]=="get_financials" and row["data"].get("statement")=="income":
                profile=profiles[sym][0] if len(profiles[sym])==1 else None
                period,vals,previous=_annual(row,profile,cutoff)
                ids=[eid]+([profile["id"]] if profile else [])
                annual[eid]=(period,vals)
                for metric,value in vals.items():
                    trend(sym,"year",period,metric,value,previous.get(metric),ids)
        except (TypeError,ValueError,KeyError,OverflowError):
            diagnostics["unsupported"]+=1
    reviews={}
    for r in public.get("company_reviews",[]):
        sym=r.get("ticker") or r.get("subject")
        reviews[r["analyst"],sym]=r
    for item in public.get("finance_records",[]):
        kind=item["kind"]
        if kind not in ("forecast","sector","statements"):
            continue
        actor,v,ids=item["actor"],item["values"],item["evidence_ids"]
        sym=v["symbol"]
        review=reviews.get((actor,sym),{})
        if actor!="A1" and (review.get("status")!="reviewed" or review.get("scope","company")!="company"
                or item["calculation_id"] not in review.get("calculation_ids",[])
                or not set(ids)<=set(review["evidence_ids"])):
            diagnostics["uncited"]+=1
            continue
        income=[eid for eid in ids if eid in annual]
        if (len(income)!=1 or not all(eid in sources and _issuer(sources[eid])==sym for eid in ids)
                or annual[income[0]][0]!=v["period"] or v["currency"]!="USD"):
            diagnostics["unsupported"]+=1
            continue
        period,base=annual[income[0]]
        if kind=="forecast":
            values=v["predictions"]
            if v["target_period"]!=fiscal_next(period) or any(v["baseline"][k]!=base.get(k) for k in values):
                diagnostics["ambiguous"]+=1
                continue
        elif kind=="statements":
            if item["status"]!="ok" or v["years"][0]["period"]!=fiscal_next(period):
                diagnostics["unsupported"]+=1
                continue
            values={k:v["years"][0][k] for k in ("revenue","eps") if k!="eps" or v["share_basis"]=="weighted_diluted"}
        else:
            values=dict(v["scenarios"]["base"])
            if v.get("projection"):
                values.update(v["projection"]["cases"]["base"]["years"][0])
        metrics=set(base).intersection(values,{"revenue","eps","gross_margin_pct"})
        if not metrics:
            diagnostics["missing"]+=1
        for key in ("revenue","eps","gross_margin_pct"):
            if key in base and key in values:
                add("explicit" if kind=="forecast" else "scenario",actor,sym,"year",period,key,
                    values[key],base[key],ids,kind+"-v1",item["calculation_id"])
    return candidates


def register_completed(root,run):
    """Called once on a new native completion. No historical projections."""
    from early_winter.investment_agent import load_public_result
    if run.is_symlink():
        return dict(locked=0,reasons={"unsafe":1})
    root,run=root.resolve(),run.resolve()
    runs=root/"engine/memory_training/private/investment_agent_runs"
    if run.parent!=runs.resolve() or not run.is_relative_to(root) or not track._NATIVE.fullmatch(run.name):
        return dict(locked=0,reasons={"unsafe":1})
    path=run/"result.json"
    raw=read_object(path)
    if raw.get("status")!="completed":
        return dict(locked=0,reasons={"incomplete":1})
    cutoff,completed=clock(raw["as_of"]),clock(raw["completed_at"])
    now=book._now()
    if not track._live_window(raw,cutoff,completed,now):
        return dict(locked=0,reasons={"expired":1})
    public=load_public_result(path,knowledge_db=runs.parent/"knowledge.db")
    if not public or digest(encoded(raw))!=digest(encoded(read_object(path))):
        return dict(locked=0,reasons={"access":1})
    diagnostics=Counter()
    try:
        sources=_evidence(run,raw,cutoff)
        if (any(r.get("status")=="open" for r in public.get("disputes",[]))
                or any(r.get("status")=="blocked" for r in public.get("quality_checks",{}).values())):
            diagnostics["blocked"]+=1
            candidates=[]
        else:
            candidates=_collect(public,sources,cutoff,diagnostics)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
        candidates=[]
        diagnostics["unverified"]+=1
    if not candidates and not diagnostics:
        diagnostics["missing"]+=1
    eligible=defaultdict(list)
    for item in candidates:
        eligible[item["id"]].append(item)
    db=book._db(root)
    db.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(db,timeout=10)) as con, con:
        events,tail,now=track._open_register(con,book._MODE,book._now())
        if (not track._live_window(raw,cutoff,completed,now) or
                digest(encoded(read_object(path)))!=digest(encoded(raw))
                or not track._access(raw.get("knowledge_receipts",[]),runs)):
            raise ValueError("native_result_changed")
        run_id=digest(run.name.encode())
        previous=next((e for e in events if e["kind"]=="automatic_review" and e["run_id"]==run_id),None)
        if previous:
            return dict(locked=0,reasons={"duplicate":1})
        link=dict(at=now.isoformat(),run_id=run_id,native_run_id=run.name,result_sha256=digest(encoded(raw)),
                  report_cutoff=cutoff.isoformat(),completed_at=completed.isoformat(),
                  research_started_at=(raw.get("research_clock") or {}).get("started_at"),
                  requires_knowledge=bool(raw.get("knowledge_receipts")))
        existing={e.get("id") for e in events}
        locked=Counter()
        for key,items in eligible.items():
            if key in existing:
                diagnostics["duplicate"]+=1
                continue
            if len({(v["baseline"],v["prediction"]) for v in items})>1:
                diagnostics["ambiguous"]+=1
                continue
            item=items[0]
            if item["period_end"]<=now.date().isoformat():
                diagnostics["late"]+=1
                continue
            locked[item["origin"]]+=1
            tail=track._append(con,events,tail,dict(item,**link))
        summary=dict(locked=sum(locked.values()),origins=dict(locked),reasons=dict(diagnostics))
        track._append(con,events,tail,dict(kind="automatic_review",**link,**summary))
        return summary
