"""Precommitted automatic controls on the existing daily observations ledger.

This adapter has its own version. No changes to the frozen execution kernel
or its hand-entered control cohorts. All accounts are internal research paths.
"""
from __future__ import annotations

from bisect import bisect_right
from datetime import datetime,timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
import tempfile

from . import evidence_forward as f, evidence_quotes as quotes
from . import evidence_targets_news as news, evidence_targets_quant as quant

LABEL="自動組 · NDXBots、半倉、v0.4、新聞、五部門"
GROUPS=(*f.CONTROL,*f.BENCH)
FREEZE_MINUTES=35


def _version():
    root=quant.ENGINE
    paths=[Path(__file__),Path(news.__file__),Path(quant.__file__),Path(quotes.__file__)]
    paths.extend(root/"config"/name for name in ("baseline_settings.json","agent.json"))
    paths.extend(root/"src/early_winter"/name for name in (
        "half_centered_policy.py","training_v4.py","policies.py","runner.py"))
    paths.extend(Path(__file__).with_name(name+".py") for name in (
        "ndxbots_market","news_signal_events","news_signal_dispatch","news_risk_manager","news_signal_risk",
        "investment_research","local_trading_desk","vibe_local_model","vibe_news","vibe_news_versions",
        "news_model_context","news_signal_market","equity_etfs"))
    paths.extend(sorted((root/"vendor/ndxbots/src/ndxbots").rglob("*.py")))
    return f.committee.digest([f._version(),*[sha256(p.read_bytes().replace(b"\r\n",b"\n")).hexdigest() for p in paths]])


def register(root,*,sessions=63,capital=20000.,rates=None):
    if type(sessions)!=int or sessions not in (63,126,252) or type(capital) not in (float,int) or not 100<=capital<=1e9:
        raise ValueError("無效觀察期或本金")
    quant.settings()
    with f._db(root,True) as db:
        now=f._now()
        pos=bisect_right(f.CAL,now.astimezone(f.NY).date().isoformat())
        if pos<320 or pos+sessions>=len(f.CAL):
            raise ValueError("登記日期超出已核對日曆")
        days=f.CAL[pos:pos+sessions+1]
        for (k,) in db.execute("SELECT plan FROM heads"):
            past,_,_=f._read(db,k)
            if past["kind"]=="linked" and past["days"][-1]>=days[0]:
                raise ValueError("自動組觀察期重疊")
        # No user-editable membership, market template or target CSV.
        plan=dict(kind="linked",version=f._version(),target_version=_version(),created=now.isoformat(),
                  warmup=[],symbols=[],universe="observed NDX100 + SP500, dynamic public news",
                  rule=dict(v04=quant.V04,source="stage4-diagnosed-20261025",
                            selected_sha256=quant.SELECTION_SHA,forward_choice="last primary",
                            native="NDXBots",half="fixed 0.5 multiplier",news="reported earnings with ATR",
                            full="local Qwen five-department review",preclose_minutes=FREEZE_MINUTES),
                  days=days,capital=capital,sessions=sessions,groups=list(GROUPS),
                  rates=f.costs.settings(rates),scenarios=f.costs.SCENARIOS,primary="QQQ",
                  benchmarks={s:dict(target={s:1.},entry=days[1],rule="buy_and_hold") for s in f.BENCH},
                  scope="diagnostic_only",source_verified=False,execution_authorized=False,promotion_authorized=False,
                  policy="Seal after NY 17:00, before next open 09:00. No backfill. No broker or cloud calls.")
        key=f.committee.digest(plan)
        f._append(db,key,0,"",plan)
    return key


def _chart(symbol,days):
    import requests
    if not re.fullmatch(r"[A-Z][A-Z0-9-]{0,11}",symbol):
        raise ValueError("unsupported_market_symbol")
    url="https://query1.finance.yahoo.com/v8/finance/chart/"+symbol
    params=dict(period1=int(f._at(days[0],0).timestamp())-86400,period2=int(f._now().timestamp()),
                interval="1d",events="div,splits,capitalGains")
    with requests.get(url,params=params,headers={"User-Agent":"Winter local research/1.0"},
                      timeout=(5,12),allow_redirects=False) as res:
        if res.status_code in (429,403,503):
            raise ConnectionRefusedError("quote_rate_limit")
        if res.status_code!=200 or len(res.content)>4000000:
            raise ValueError("quote_unavailable")
        payload=res.json()
    bars=quotes.parse_chart(payload,symbol,set(days))
    doc=payload["chart"]["result"][0]
    if doc["meta"].get("instrumentType") not in ("EQUITY","ETF"):
        raise ValueError("instrument_identity")
    for i,ts in enumerate(doc["timestamp"]):
        day=quotes._day(ts)
        if day in bars:
            row=doc["indicators"]["quote"][0]
            ratio=bars[day]["close"]/row["close"][i]
            bars[day].update(low=row["low"][i]*ratio,high=row["high"][i]*ratio)
    return bars


def _quote(root,symbol,day,refresh):
    if not re.fullmatch(r"[A-Z][A-Z0-9-]{0,11}",symbol):
        raise ValueError("invalid_issuer_symbol")
    base=f.location(root)/"target_quotes"/day
    if not base.resolve().is_relative_to(f.location(root).resolve()):
        raise ValueError("unsafe_cache")
    dest=base/(symbol+".json")
    i=f.CAL.index(day)
    days=f.CAL[i-21:i+1]
    if dest.is_file():
        record=json.loads(dest.read_bytes())
    else:
        if not refresh:
            raise ValueError("quote_cache_pending")
        rows=_chart(symbol,days)
        record=dict(source="Yahoo-chart-single-source",symbol=symbol,day=day,rows=rows,
                    captured=f._now().isoformat())
        record["sha256"]=f.committee.digest(record)
        base.mkdir(exist_ok=True,parents=True)
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            p=Path(tmp)/"incoming"
            p.write_bytes(f.committee.encode(record))
            p.replace(dest)
    digest=record.pop("sha256")
    stamp=datetime.fromisoformat(record["captured"])
    if (record["symbol"]!=symbol or record["day"]!=day or digest!=f.committee.digest(record)
            or record["source"]!="Yahoo-chart-single-source" or not f._at(day,17)<=stamp<=f._now()
            or sorted(record["rows"])!=days):
        raise ValueError("quote_version_invalid")
    for row in record["rows"].values():
        if (not 0<row["low"]<=min(row["open"],row["close"])<=max(row["open"],row["close"])<=row["high"]<1e8
                or not 0<row["volume"]<=1e13 or not .001<=row["split"]<=1000 or not 0<=row["dividend"]<1e7):
            raise ValueError("invalid_quote")
    return record["rows"],dict(symbol=symbol,source=record["source"],sha256=digest,captured=record["captured"])


def _priced(events):
    symbols=set(f.BENCH)
    if events:
        for groups in events[-1]["settled"].values():
            for item in groups.values():
                symbols.update(item["book"]["qty"])
        for e in events[-2:]:
            for target in e["targets"].values():
                symbols.update(target or {})
    return symbols


def _tape(rows):
    history={d:{} for d in sorted(next(iter(rows.values())))}
    for s,data in sorted(rows.items()):
        for d,q in data.items():
            history[d][s]=dict(q,halted=False,locate=None,open_volume=None,borrow_bps=None,spread_bps=None)
    return f._features(history,dict(symbols=sorted(rows)))[0]


def _issue(exc):
    reason=str(exc)
    return reason if isinstance(exc,ValueError) and re.fullmatch(r"[a-z_]{2,54}",reason) else type(exc).__name__


def _books(plan,settled):
    return {g:(settled[g]["base"]["book"] if settled else f.costs.initial(plan["capital"])) for g in GROUPS}


def _first_signal(root,plan,day,refresh):
    """Reuse the first complete panel calculation while another department retries."""
    key=f.committee.digest(plan)
    with f._db(root,True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS target_scan(
            plan TEXT, day TEXT, stamp TEXT, payload BLOB, sha TEXT, PRIMARY KEY(plan,day))""")
        found=db.execute("SELECT stamp,payload,sha FROM target_scan WHERE plan=? AND day=?",(key,day)).fetchone()
    if found:
        stamp,raw,digest=found
        signal=json.loads(raw)
        if (signal["day"]!=day or not f._at(day,17)<=datetime.fromisoformat(stamp)<=f._now()
                or f.committee.digest([key,day,stamp,signal])!=digest):
            raise ValueError("invalid_frozen_scan")
        return signal
    signal=quant.scan(root,day,refresh)
    stamp=f._now().isoformat()
    digest=f.committee.digest([key,day,stamp,signal])
    with f._db(root,True) as db:
        db.execute("INSERT INTO target_scan VALUES(?,?,?,?,?)",(key,day,stamp,f.committee.encode(signal),digest))
    return signal


def _prepare(root,plan,events,refresh,progress):
    i=len(events)
    day=plan["days"][i]
    terminal=i==plan["sessions"]
    deadline=f._at(plan["days"][i+1],9) if not terminal else None
    raw,receipts={},{}
    for s in sorted(_priced(events)):
        raw[s],receipts[s]=_quote(root,s,day,refresh)
    tape=_tape(raw)
    settled=f._settle(plan,events,tape)
    books=_books(plan,settled)
    targets,reasons,sources,errors={},{},{},{}
    if not terminal and f._now()<deadline:
        for s in f.BENCH:
            targets[s]={s:1.} if not events else None
            reasons[s]="buy_and_hold" if not events else "hold"
        try:
            signal=_first_signal(root,plan,day,refresh)
            result,info=quant.targets(plan,events,signal,books,tape)
            sources["quant"]=info
            for g,w in result.items():
                targets[g]=w
                reasons[g]="native_policy" if w is not None else "missing_external"
                if info["states"][g].get("hold_shares"):
                    reasons[g]="native_hold_shares"
                elif w is None:
                    errors[g]="gross_above_research_limit"
        except ConnectionRefusedError:
            raise
        except Exception as exc:
            errors["quant"]=_issue(exc)
        if "quant" in errors and f._now()<deadline-timedelta(minutes=FREEZE_MINUTES):
            progress.update(waiting=1,reasons=["quant:"+errors["quant"]])
            return None
        try:
            at=f._now()
            batch=news.read_events(root,day,at)
            for s in sorted({e["symbol"] for e in batch[0]}-set(raw)):
                raw[s],receipts[s]=_quote(root,s,day,refresh)
        except ConnectionRefusedError:
            raise
        except Exception as exc:
            errors["news"]=_issue(exc)
            errors["full"]="news_unavailable"
        else:
            for group in ("news","full"):
                try:
                    weight,record=news.run(group,batch,events,books[group],raw,day,at)
                    targets[group]=weight
                    reasons[group]="research_hold" if weight is None else "research_decision"
                    sources[group]=record
                except Exception as exc:
                    errors[group]=_issue(exc)
        if errors.keys() & {"news","full"} and f._now()<deadline-timedelta(minutes=FREEZE_MINUTES):
            progress.update(waiting=1,reasons=[g+":"+m for g,m in errors.items()])
            return None
        for g in f.CONTROL:
            if g not in targets:
                targets[g],reasons[g]=None,"missing_external"
    if terminal:
        status="final_mark"
    elif f._now()>=deadline or not sources:
        status="missed"
        targets,sources,reasons={},{},{g:"missed" for g in GROUPS}
    else:
        status="sealed"
    sources["errors"]=errors
    sources["quotes"]=receipts
    if errors:
        progress["reasons"]=[g+":"+m for g,m in errors.items()]
    return dict(day=day,status=status,rows=raw,sources=sources,settled=settled,
                targets=targets,reasons=reasons,input_sha256=f.committee.digest([sources,raw]),
                execution_authorized=False)


def _advance(root,key,refresh,progress):
    with f._db(root) as db:
        plan,events,h=f._read(db,key)
    if (plan["kind"]!="linked" or plan["target_version"]!=_version() or plan["version"]!=f._version()):
        raise ValueError("frozen_version_changed")
    status=f._status(key,plan,events,h)
    if status["status"] in ("waiting","complete"):
        progress["waiting"]=int(status["status"]=="waiting")
        return
    if f._now()<datetime.fromisoformat(events[-1]["sealed"] if events else plan["created"]):
        raise ValueError("clock_rollback")
    event=_prepare(root,plan,events,refresh,progress)
    if not event:
        return
    with f._db(root,True) as db:
        if f._read(db,key)[2]!=h:
            raise ValueError("observation_already_processed")
        now=f._now()
        if now<f._at(event["day"],17):
            raise ValueError("clock_rollback")
        event.update(sealed=now.isoformat(),previous_hash=h)
        f._append(db,key,len(events)+1,h,event)
        if event["status"]=="sealed" and f._now()>=f._at(plan["days"][len(events)+1],9):
            raise ValueError("decision_deadline_passed")
    progress.update(processed=1,missed=int(event["status"]=="missed"))


def collect_ready(root,*,refresh=False):
    """Bounded scheduled unit. Public market refresh only when explicitly enabled."""
    result=dict(processed=0,missed=0,waiting=0,failed=0,reasons=[])
    for p in f.plans(root):
        if p["plan"]["kind"]!="linked" or p["status"]=="complete":
            continue
        from .news_signal_auto import _machine_lock
        try:
            with _machine_lock(f.location(root)/"target_job") as acquired:
                if acquired:
                    _advance(Path(root),p["id"],refresh,result)
                else:
                    result.update(waiting=1,reasons=["already_running"])
        except ConnectionRefusedError:
            raise
        except Exception as exc:
            result.update(failed=1,reasons=[_issue(exc)])
        break
    return result


def ingest_inbox(root):
    """Only manual cohorts have CSV receivers. Linked cohorts have no writable inbox."""
    result=dict(processed=0,waiting=0,errors=[],overdue=0)
    for item in f.plans(root):
        if item["status"]=="complete" or item["plan"]["kind"]=="linked":
            continue
        key,days=item["id"],item["plan"]["days"]
        i=days.index(item["next_day"])
        for day in days[i:]:
            path=f.location(root)/"inbox"/key/(day+".csv")
            try:
                if f._now()<f._at(day,17) or not path.is_file():
                    result["waiting"]+=1
                    break
                if path.stat().st_size>12*1024**2 or not path.resolve().is_relative_to(f.location(root).resolve()):
                    raise ValueError("unsafe_inbox")
                f.submit(root,key,path.read_bytes())
                result["processed"]+=1
                i+=1
            except f.ERRORS as exc:
                result["errors"].append(f"{key[:10]} {day} {type(exc).__name__}")
                break
        result["overdue"]+=sum(f._now()>=f._at(d,9) for d in days[i+1:])
    return result


def report(root,key,*,expected_head=None,include_events=False):
    out=f.report(root,key,expected_head=expected_head,include_events=include_events)
    if out["plan"]["kind"]!="linked":
        return out
    out["frozen_version_matches"] &= out["plan"]["target_version"]==_version()
    if out["metrics"]:
        # Only compare matched controls. The news desk has its own mandate.
        for left,right in (("native","half"),("half","v04"),("news","full")):
            a,b=(out["metrics"][x]["base"] for x in (left,right))
            complete=not (a["missing_decisions"] or b["missing_decisions"])
            out["contrasts"][right]=dict(reference=left,complete=complete,
                net_change_pp=b["return_pct"]-a["return_pct"] if complete else None,
                drawdown_change_pp=b["max_drawdown_pct"]-a["max_drawdown_pct"] if complete else None,
                cost_change_usd=sum(b["costs"].values())-sum(a["costs"].values()) if complete else None)
    return out


def verify(root,key,*,expected_head=None):
    with f._db(root) as db:
        plan,events,h=f._read(db,key)
    if ((expected_head and h!=expected_head) or plan["kind"]!="linked"
            or plan["target_version"]!=_version() or plan["version"]!=f._version()):
        raise ValueError("自動組設定或封存指紋已變更")
    books=0
    for i,e in enumerate(events):
        d=plan["days"][i]
        stamped=datetime.fromisoformat(e["sealed"])
        src=e["sources"]
        if (e["day"]!=d or stamped<f._at(d,17) or f.committee.digest([src,e["rows"]])!=e["input_sha256"]
                or (e["status"]=="sealed" and stamped>=f._at(plan["days"][i+1],9))):
            raise ValueError("自動組輸入或日期錯誤")
        tape=_tape({s:e["rows"][s] for s in _priced(events[:i])})
        settled=f._settle(plan,events[:i],tape)
        if f.committee.digest(settled)!=f.committee.digest(e["settled"]):
            raise ValueError("成交或費用重播不一致")
        if "quant" in src:
            result,receipt=quant.targets(plan,events[:i],src["quant"]["signal"],_books(plan,settled),tape)
            if receipt!=src["quant"] or any(v!=e["targets"].get(k) for k,v in result.items()):
                raise ValueError("原生或凍結策略目標不一致")
        for group in ("news","full"):
            if group not in src:
                if e["targets"].get(group) is not None:
                    raise ValueError("新聞決策缺少證據")
                continue
            record=src[group]
            when=datetime.fromisoformat(record["receipt"]["as_of"])
            opening=f._at(plan["days"][i+1],9)+timedelta(minutes=30)
            if (not f._at(d,17)<=when<=stamped or record["receipt"]["opening"]!=opening.isoformat()
                    or (group=="full" and set(record["routes"])!={"News","A1","A3","Risk","Execution"})):
                raise ValueError("決策時窗或部門紀錄不完整")
            for fact in record["sources"]:
                pub,obs,exp=(datetime.fromisoformat(fact[k].replace("Z","+00:00")) for k in ("published","available","expires"))
                if not pub<=obs<=when<opening<exp<=min(when+timedelta(hours=24),pub+timedelta(hours=72)):
                    raise ValueError("來源或執行時窗錯誤")
        books+=sum(len(x) for x in settled.values())
    return dict(head=h,events=len(events),books=books,verified=True,model_reinferred=False,source_verified=False)
