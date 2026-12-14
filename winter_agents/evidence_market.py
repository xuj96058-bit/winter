"""Versioned public market observations. No orders, positions or personal universes.

Three dates matter: economic period, source publication/change (if known)
and local receipt. Historic EPS surprises may never be used as prior signals.
Volumes and execution reports never become affirmative short locates or NBBO.
"""
from __future__ import annotations
from contextlib import closing,contextmanager
from datetime import date,datetime,UTC,timedelta
from hashlib import sha256
import csv,io,json,math,re,sqlite3,zipfile
from pathlib import Path
from zoneinfo import ZoneInfo

UNIVERSE=tuple("NVDA MSFT INTC MRVL COST AAPL GOOGL META TSLA AMD AVGO AMZN NFLX QCOM TXN CSCO MU JPM PLD PFE PGR XOM WMT GS BAC UNH CVX KO CAT DIS".split())
LOAN_URL="https://ibdesk.com/tools/stock-loan/data.csv"
FEEDS={"finra":"FINRA_TRF","nasdaq":"Nasdaq_calendar","eps":"Nasdaq_surprise","fc":"Nasdaq_forecast",
       "borrow":"ChartExchange_IBKR","ib":"IBDesk_IBKR","605":"Cboe_BZX_legacy","nyse":"NYSE_605"}
NY=ZoneInfo("America/New_York")
MM="Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
LIMITS={"finra":3000000,"ib":25000000,"nasdaq":3000000,"eps":500000,"fc":500000,"borrow":2000000,"605":35000000,"nyse":45000000}
SCHEMA="""
CREATE TABLE IF NOT EXISTS batch(id INTEGER PRIMARY KEY,feed TEXT,scope TEXT,received TEXT,raw_hash TEXT,
    rows INTEGER,ignored INTEGER,seal TEXT);
CREATE INDEX IF NOT EXISTS feed_scope ON batch(feed,scope,id);
CREATE TABLE IF NOT EXISTS last_check(feed TEXT,scope TEXT,checked TEXT,PRIMARY KEY(feed,scope));
CREATE TABLE IF NOT EXISTS observations(batch_id INTEGER REFERENCES batch(id),sym TEXT,period TEXT,
    metric TEXT,detail TEXT,digest TEXT,PRIMARY KEY(batch_id,sym,period,metric));
CREATE INDEX IF NOT EXISTS obs_symbol ON observations(sym,metric,period);
CREATE TABLE IF NOT EXISTS failures(feed TEXT,scope TEXT,retries INTEGER,due TEXT,problem TEXT,PRIMARY KEY(feed,scope));
CREATE TABLE IF NOT EXISTS cursor(name TEXT PRIMARY KEY,value INTEGER);
"""
def _now():return datetime.now(UTC)
def _iso(t):
    if isinstance(t,str):t=datetime.fromisoformat(t)
    if t.tzinfo is None:raise ValueError("UTC required")
    return t.astimezone(UTC).isoformat(timespec="microseconds")
def _digest(v):return sha256(json.dumps(v,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def location(root):
    root=Path(root).resolve()
    p=root/"data/evidence_market/public.sqlite3"
    if p.is_symlink() or not p.resolve().is_relative_to(root):raise ValueError("path")
    return p

@contextmanager
def _db(root,write=False):
    p=location(root)
    if write:p.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(p.resolve().as_uri()+("?mode=rwc" if write else "?mode=ro"),uri=True,timeout=15)) as db,db:
        db.row_factory=sqlite3.Row
        if write:
            db.executescript(SCHEMA)
            for t in ('batch','observations'):
                for op in ('UPDATE','DELETE'):
                    db.execute(f"CREATE TRIGGER IF NOT EXISTS protect_{t}_{op} BEFORE {op} ON {t} BEGIN SELECT RAISE(ABORT,'append only'); END")
            db.execute("BEGIN IMMEDIATE")
        else:db.execute("BEGIN")
        yield db

def universe(root):
    from .evidence_data_ndx import load_reference
    ref=load_reference(root)
    base=set(UNIVERSE)|{"QQQ","SPY"}
    if ref:base.update(r["code"].removeprefix("US.") for r in ref["episodes"])
    return base

def _number(v,low=-1e12,high=1e15):
    if isinstance(v,bool):raise ValueError("bool")
    if isinstance(v,str):
        v=v.replace("$","").replace(",","").strip()
        if v.startswith("(") and v.endswith(")"):v="-"+v[1:-1]
    x=float(v)
    if not math.isfinite(x) or not low<=x<=high:raise ValueError("out of range")
    return x

def _month(s):
    mo,y=s.replace("/"," ").split()
    if mo not in MM or not re.fullmatch(r"20\d\d",y):raise ValueError("fiscal month")
    return f"{y}-{MM.index(mo)+1:02d}"

def _finra(raw,key,names):
    stamp=date.fromisoformat(key).strftime("%Y%m%d")
    lines=raw.decode("utf-8-sig").strip().splitlines()
    if (lines[0]!="Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market" or
        len(lines)-2!=int(lines[-1])):raise ValueError("missing file trailer")
    for line in lines[1:-1]:
        d,s,short,ex,total,fac=line.split("|")
        if d!=stamp:raise ValueError("wrong session")
        if s not in names:continue
        short,ex,total=(_number(x,0) for x in (short,ex,total))
        if (max(short,ex)>total or not re.fullmatch(r"[A-Z,]{1,20}",fac)):raise ValueError("FINRA volume")
        yield s,key,"off_exchange",dict(short_shares=short,exempt_shares=ex,shares=total,facilities=fac)

def _ib(raw,names):
    for r in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
        s=r["symbol"]
        if (s not in names or r["source_market"]!="US" or r["source_provider"]!="interactive-brokers" or
                r["source_id"]!="ibkr-us" or r["currency"]!="USD" or r["presence"]!="reported"):continue
        bound=r["availability_kind"]
        if bound not in {"exact","gt","unknown"} or not r["fee_rate_pct"]:continue
        stamp=_iso(r["last_changed_at"])
        if stamp>_iso(_now()):raise ValueError("future observation")
        quantity=None if bound=="unknown" else int(r["availability_shares"])
        if quantity is not None and quantity<0:raise ValueError("availability")
        yield s,stamp,"indicative_loan",dict(annual_bps=round(_number(r["fee_rate_pct"],0,100000)*100,6),
               shares=quantity,bound=bound,con_id=int(r["con_id"]),locate_confirmed=False)

def _changes(raw,key):
    t=raw.decode("utf-8")
    if ("Data from Interactive Brokers" not in t or f"{key}<!-- --> Borrow Fee" not in t
        or "Fee<sup>2</sup> %" not in t):raise ValueError("unexpected loan history")
    rows=re.findall(r'<tr id="([\d: -]+)"><td class="bf-ts">([^<]+)</td><td>([\d.]+)</td><td>([\d,]+)</td><td>([-\d.]+)</td>',t)
    if not rows:raise ValueError("no loan history")
    for k,shown,rate,shares,rebate in rows:
        at=datetime.fromisoformat(k).replace(tzinfo=NY)
        if at>_now() or at.strftime("%Y-%m-%d %I:%M:%S %p %Z")!=shown:raise ValueError("wrong loan timestamp")
        yield key,_iso(at),"loan_change",dict(annual_bps=round(_number(rate,0,100000)*100,6),
                 shares=int(shares.replace(",","")),bound="displayed",locate_confirmed=False)

def _rule605(raw,key,names):
    if not re.fullmatch(r"202[456](0[1-9]|1[0-2])",key) or not "202408"<=key<="202607":raise ValueError("legacy period")
    with zipfile.ZipFile(io.BytesIO(raw)) as f:
        if len(f.infolist())!=1 or f.infolist()[0].file_size>70000000:raise ValueError("605 archive")
        with f.open(f.namelist()[0]) as stream:
            for line in stream:
                p=line.decode("ascii").rstrip("\r\n").split("|")
                if p[:3]!=["Z","BATS",key]:raise ValueError("wrong venue or period")
                if p[3] not in names or p[4] not in ("11","12"):continue
                if len(p)!=26 or p[5] not in ("21","22","23","24"):raise ValueError("legacy schema")
                vol=int(p[9])+int(p[10])
                if not vol or not p[17] or not p[16]:continue
                # Legacy fields 12–16 stop at 30 minutes. Cross-check any residual
                # against *all* price improvement / at quote / outside quote shares.
                buckets=list(map(int,p[11:16]))
                residual=vol-sum(buckets)
                if not 0<vol<=int(p[7]) or min(*buckets,residual)<0:raise ValueError("605 execution totals")
                if residual:
                    classes=list(map(int,(p[18],p[21],p[23])))
                    if min(classes)<0 or sum(classes)!=vol:raise ValueError("605 execution classes")
                yield p[3],key[:4]+"-"+key[4:],"BZX_"+p[4]+"_"+p[5],dict(executed_shares=vol,
                      effective_usd=_number(p[17]),realized_usd=_number(p[16]),covered_orders=int(p[6]),
                      **({"outside_time_buckets":residual} if residual else {}))

def _nyse(raw,key,names):
    """Revised Rule 605 schema. Keep coverage by order class and original notional bucket."""
    if not re.fullmatch(r"20\d{2}(0[1-9]|1[0-2])",key) or key<"202608":raise ValueError("605 month")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if z.namelist()!=[f"XNYS{key}.txt"] or z.infolist()[0].file_size>150000000:raise ValueError("605 archive")
        with z.open(z.namelist()[0]) as stream:
            header=next(stream).decode("ascii").strip().split("|")
            if (len(header)!=55 or header[:7]!=["DsgntParticipant","RprtEntityCd","RptDate","Symbol","LotSizeFlag","OrderSize","OrderType"]
                    or header[11:13]!=["CvrdOrderExctdQty","CvrdOrderExctdAwayQty"]
                    or header[29:35]!=["AvgRealSprd5min","AvgRealSprdPct5min","ExctdOrderMidPtAvg","ExctdOrderAvgQuotSprd","AvgEffctvSprd","AvgEffctvSprdPct"]):
                raise ValueError("NYSE schema")
            wanted={s.encode("ascii") for s in names}
            prefix=[b"N",b"XNYS",key.encode("ascii")]
            for line in stream:
                p=line.rstrip(b"\r\n").split(b"|")
                if len(p)!=55 or p[:3]!=prefix:raise ValueError("wrong venue, period or layout")
                if p[3] not in wanted or p[6] not in (b"MXXNN",b"LYNNN"):continue
                p=[s.decode("ascii") for s in p]
                if p[4] not in ("ODD","ROUND","FRACT") or not p[5].isdigit():raise ValueError("order bucket")
                vol=_number(p[11],0)+_number(p[12],0)
                if not vol:continue
                if (vol>_number(p[9],0)+.0001 or abs(sum(_number(x,0) for x in p[13:21])-vol)>.0001
                        or int(p[7])<=0):raise ValueError("NYSE execution totals")
                yield p[3],key[:4]+"-"+key[4:],"NYSE_"+"_".join(p[4:7]),dict(executed_shares=vol,
                    effective_usd=_number(p[33]),realized_usd=_number(p[29]),midpoint_usd=_number(p[31],0),
                    quoted_usd=_number(p[32],0),effective_bps=round(_number(p[34])*10000,6),covered_orders=int(p[7]))

def _earnings(raw,kind,key,names,at,info):
    doc=json.loads(raw)
    if doc["status"]["rCode"]!=200:raise ValueError("service failure")
    d=doc["data"]
    if kind=="nasdaq":
        dt=date.fromisoformat(key)
        reported=d["asOf"].split(", ",1)[1]
        if reported!=f"{MM[dt.month-1]} {dt.day}, {dt.year}":raise ValueError("calendar mismatch")
        source=d["rows"] or []
        if not isinstance(source,list):raise ValueError("calendar layout")
        headers=d.get("headers") or {}
        scheduled=("eps" not in headers and headers.get("epsForecast")=="Consensus EPS* Forecast"
                   and {"lastYearRptDt","lastYearEPS","fiscalQuarterEnding","noOfEsts"}<=set(headers))
    else:
        if d['symbol'].upper()!=key:raise ValueError("issuer mismatch")
        if kind=="fc":
            for k,label in (("quarterlyForecast","quarter"),("yearlyForecast","year")):
                for r in (d[k] or {}).get("rows") or []:
                    try:
                        period=_month(r["fiscalEnd"])
                        mean,lo,hi=(_number(r[n]) for n in ("consensusEPSForecast","lowEPSForecast","highEPSForecast"))
                        n=int(r["noOfEstimates"])
                        if n<1 or not lo-.011<=mean<=hi+.011:raise ValueError("estimate dispersion")
                    except (TypeError,ValueError):
                        info["ignored"]+=1
                        continue
                    yield key,period,"forecast_"+label,dict(eps_usd=mean,high=hi,low=lo,analysts=n,
                            vintage="received_snapshot",basis="Nasdaq EPS",fiscal_precision="month")
            return
        source=d["earningsSurpriseTable"]["rows"]
    for r in source:
        s=r["symbol"] if kind=="nasdaq" else key
        if s not in names:continue
        estimate=r["epsForecast" if kind=="nasdaq" else "consensusForecast"]
        if kind=="nasdaq" and scheduled:
            if "eps" in r:raise ValueError("mixed calendar layouts")
            if estimate in (None,"","N/A","--","N/M"):
                info["ignored"]+=1
                continue
            period=_month(r["fiscalQuarterEnding"])
            if period>key[:7]:raise ValueError("calendar quarter")
            yield s,period,"calendar_estimate",dict(eps_usd=_number(estimate),scheduled_date=key,
                         vintage="retrospective_only",basis="Nasdaq EPS",fiscal_precision="month")
            continue
        if any(x in (None,"","N/A","--","N/M") for x in (estimate,r["eps"])):
            info["ignored"]+=1
            continue
        if kind=="nasdaq":
            period=_month(r["fiscalQuarterEnding"])
            day=key
        else:
            period=_month(r["fiscalQtrEnd"])
            day=datetime.strptime(r['dateReported'],"%m/%d/%Y").date().isoformat()
        mean=_number(estimate)
        actual=_number(r["eps"])
        if not period<=day[:7] or day>at[:10]:raise ValueError("report date")
        yield s,period,"reported_eps",dict(eps_usd=mean,actual_eps_usd=actual,reported_date=day,
                  vintage="retrospective_only",basis="Nasdaq EPS",fiscal_precision="month")

def _parse(kind,key,raw,names,at):
    if not raw or len(raw)>LIMITS[kind]:raise ValueError("length")
    if kind in ("eps","fc","borrow") and key not in names:raise ValueError("unknown issue")
    if kind in ("nasdaq","finra") and date.fromisoformat(key)>date.fromisoformat(at[:10]):raise ValueError("future")
    if kind in ("605","nyse") and key>=at[:7].replace("-",""):raise ValueError("incomplete month")
    info=dict(ignored=0)
    if kind=="finra":rows=_finra(raw,key,names)
    elif kind=="ib":rows=_ib(raw,names)
    elif kind=="borrow":rows=_changes(raw,key)
    elif kind=="605":rows=_rule605(raw,key,names)
    elif kind=="nyse":rows=_nyse(raw,key,names)
    else:rows=_earnings(raw,kind,key,names,at,info)
    parsed=list(rows)
    if kind!="nasdaq" and not parsed:raise ValueError("empty source")
    if len({(s,d,m) for s,d,m,_ in parsed})!=len(parsed):raise ValueError("ambiguous observations")
    return parsed,info["ignored"]

def ingest(root,kind,key,raw):
    """No supplied receipt date. Even a verified archive starts at local ingestion."""
    if kind not in FEEDS or not re.fullmatch(r"[0-9A-Za-z.-]{1,20}",key):raise ValueError("feed")
    if kind=="ib" and key!=_now().date().isoformat():raise ValueError("current snapshot required")
    h=sha256(raw).hexdigest()
    rows,n=_parse(kind,key,raw,universe(root),_iso(_now()))
    with _db(root,True) as db:
        now=_iso(_now())
        prior=db.execute("SELECT received FROM batch ORDER BY id DESC LIMIT 1").fetchone()
        if prior and prior[0]>now:raise ValueError("clock rollback")
        checks=[_digest([s,d,m,r]) for s,d,m,r in rows]
        seal=_digest([kind,key,now,h,n,sorted(checks)])
        last=db.execute("SELECT raw_hash FROM batch WHERE feed=? AND scope=? ORDER BY id DESC LIMIT 1",(kind,key)).fetchone()
        changed=not last or h!=last[0]
        if changed:
            run=db.execute("INSERT INTO batch(feed,scope,received,raw_hash,rows,ignored,seal) VALUES(?,?,?,?,?,?,?)",
                           (kind,key,now,h,len(rows),n,seal))
            db.executemany("INSERT INTO observations VALUES(?,?,?,?,?,?)",[
                (run.lastrowid,s,d,m,json.dumps(r,sort_keys=True,allow_nan=False,separators=(',',':')),c)
                for (s,d,m,r),c in zip(rows,checks)])
        db.execute("DELETE FROM failures WHERE feed=? AND scope=?",(kind,key))
        db.execute("INSERT OR REPLACE INTO last_check VALUES(?,?,?)",(kind,key,now))
        return dict(inserted=len(rows) if changed else 0,duplicates=0 if changed else len(rows),ignored=n)

def verify(root):
    total=0
    with _db(root) as db:
        if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ValueError("market DB")
        for b in db.execute("SELECT * FROM batch ORDER BY id"):
            seals=[]
            for r in db.execute("SELECT * FROM observations WHERE batch_id=?",(b['id'],)):
                key=_digest([r["sym"],r["period"],r["metric"],json.loads(r["detail"])])
                if key!=r['digest']:raise ValueError("observation changed")
                seals.append(key)
            if len(seals)!=b['rows'] or b['seal']!=_digest([b['feed'],b['scope'],b['received'],b['raw_hash'],b['ignored'],sorted(seals)]):
                raise ValueError("source receipt changed")
            total+=len(seals)
        if total!=db.execute("SELECT count(*) FROM observations").fetchone()[0]:raise ValueError("unlinked observation")
    return total

def history(root,symbol,*,as_of=None,research_archive=False):
    if not location(root).is_file():return []
    key=symbol.upper().strip().removeprefix('US.')
    cutoff=min(_iso(as_of or _now()),_iso(_now()))
    seen=set();out=[]
    with _db(root) as db:
        for r in db.execute("""SELECT b.*,o.* FROM batch b JOIN observations o ON o.batch_id=b.id
             WHERE o.sym=? AND b.received<=? ORDER BY b.id DESC,o.period DESC""",(key,cutoff)):
            if r["metric"] in ("reported_eps","calendar_estimate") and not research_archive:continue
            tag=(r["feed"],r["metric"],r["period"])
            if tag in seen and not research_archive:continue
            seen.add(tag)
            v=json.loads(r["detail"])
            if _digest([key,r["period"],r["metric"],v])!=r["digest"]:raise ValueError("unverified observation")
            out.append(dict(symbol=key,period=r["period"],metric=r["metric"],source=FEEDS[r["feed"]],
                  batch_id=r["batch_id"],received_at=r["received"],source_sha256=r["raw_hash"],**v))
    return out

def summary(root):
    if not location(root).is_file():return dict(feeds=[],errors=[])
    with _db(root) as db:
        out=[dict(x) for x in db.execute("""SELECT feed,count(*) AS files, count(distinct scope) AS scopes,
                sum(rows) AS versions,sum(ignored) AS excluded,max(received) AS latest FROM batch GROUP BY feed""")]
        for b in out:
            b.update(dict(db.execute("""SELECT count(distinct sym) AS symbols,min(period) AS first,max(period) AS last
                        FROM observations o JOIN batch b ON b.id=o.batch_id WHERE b.feed=?""",(b['feed'],)).fetchone()))
        failures=[dict(r) for r in db.execute("SELECT * FROM failures ORDER BY due LIMIT 100")]
    return dict(feeds=out,errors=failures)

def _download(kind,key):
    import requests
    if kind=="finra":url="https://cdn.finra.org/equity/regsho/daily/CNMSshvol"+date.fromisoformat(key).strftime("%Y%m%d")+".txt"
    elif kind=="nasdaq":url="https://api.nasdaq.com/api/calendar/earnings?date="+date.fromisoformat(key).isoformat()
    elif kind=="ib":url=LOAN_URL
    elif kind in ("fc","eps") and key in UNIVERSE:
        url=("https://api.nasdaq.com/api/analyst/"+key+"/earnings-forecast" if kind=="fc" else
             "https://api.nasdaq.com/api/company/"+key+"/earnings-surprise")
    else:raise ValueError("not a public job")
    with requests.get(url,timeout=(5,22),allow_redirects=False,stream=True,
                       headers={"User-Agent":"Winter research data verification/1.0"}) as r:
        if r.status_code in (403,429):raise ConnectionRefusedError("source paused")
        if r.status_code!=200:raise ValueError("source status")
        buf=bytearray()
        for chunk in r.iter_content(65536):
            buf.extend(chunk)
            if len(buf)>LIMITS[kind]:raise ValueError("length")
        return bytes(buf)

def _fail(root,kind,key,ex):
    with _db(root,True) as db:
        last=db.execute("SELECT retries FROM failures WHERE feed=? AND scope=?",(kind,key)).fetchone()
        n=(last[0] if last else 0)+1
        seconds=86400 if isinstance(ex,ConnectionRefusedError) else min(86400,600*2**min(n,7))
        db.execute("INSERT OR REPLACE INTO failures VALUES(?,?,?,?,?)",
                   (kind,key,n,_iso(_now()+timedelta(seconds=seconds)),type(ex).__name__))

def refresh(root,kind,*,fetch=_download):
    """One bounded unit per source. Prefer most recent, then oldest uncollected day."""
    from .evidence_forward import CAL
    if kind not in ("finra","nasdaq","ib","fc","eps"):raise ValueError("job")
    now=_now()
    today=now.date().isoformat()
    with _db(root,True) as db:
        blocked={r["scope"] for r in db.execute("SELECT * FROM failures WHERE feed=? AND due>?",(kind,_iso(now)))}
        if db.execute("SELECT 1 FROM failures WHERE feed=? AND problem='ConnectionRefusedError' AND due>?",(kind,_iso(now))).fetchone():
            return dict(held=1,failed=0)
        if kind in ("fc","eps"):
            recent={r[0]:r[1] for r in db.execute("SELECT scope,max(received) FROM batch WHERE feed=? GROUP BY scope",(kind,))}
            candidates=sorted(UNIVERSE,key=lambda k:recent.get(k,''))
            # A successful but unchanged file also advances the rotation.
            ix=db.execute("SELECT value FROM cursor WHERE name=?",(kind,)).fetchone()
            if ix:
                j=ix[0]%len(UNIVERSE)
                candidates=list(UNIVERSE[j:]+UNIVERSE[:j])
        elif kind=="ib":candidates=[today]
        else:
            seen={r[0] for r in db.execute("SELECT scope FROM batch WHERE feed=?",(kind,))}
            days=[d for d in CAL if "2024-08-13"<=d<now.astimezone(NY).date().isoformat()]
            missing=[d for d in days if d not in seen]
            checks=dict(db.execute("SELECT scope,checked FROM last_check WHERE feed=?",(kind,)))
            due=[d for d in days[-5:] if d in seen and checks.get(d,"")<_iso(now-timedelta(hours=12))]
            due.sort(key=lambda d:checks.get(d,""))
            last=db.execute("SELECT value FROM cursor WHERE name=?",(kind,)).fetchone()
            count=(last[0] if last else 0)+1
            candidates=missing[-1:]+missing[:-1]
            candidates=(due+candidates) if count%8==0 else (candidates+due)
            db.execute("INSERT OR REPLACE INTO cursor VALUES(?,?)",(kind,count))
        key=next((c for c in candidates if c not in blocked),None)
        if not key:return dict(waiting=1,failed=0)
        if kind in ("fc","eps"):
            db.execute("INSERT OR REPLACE INTO cursor VALUES(?,?)",(kind,UNIVERSE.index(key)+1))
    try:return dict(scope=key,**ingest(root,kind,key,fetch(kind,key)),failed=0)
    except Exception as ex:
        _fail(root,kind,key,ex)
        return dict(scope=key,failed=1,problem=type(ex).__name__)

def cost_context(root,symbol,*,as_of=None,venue="BZX"):
    """Diagnostics only. No synthetic quote spread, lendable inventory or execution approval."""
    if venue not in ("BZX","NYSE"):raise ValueError("venue")
    at=min(_iso(as_of or _now()),_iso(_now()))
    rows=history(root,symbol,as_of=at)
    latest={}
    if location(root).is_file():
        with _db(root) as db:
            latest=dict(db.execute("""SELECT feed,max(id) FROM batch WHERE feed IN ('ib','605','nyse')
                           AND received<=? GROUP BY feed""",(at,)))
    reports=[r for r in rows if r["metric"].startswith(venue+"_")]
    month=max((r["period"] for r in reports),default=None)
    # Revisions replace the month's entire snapshot, including removed buckets.
    if month:
        with _db(root) as db:
            latest_month=db.execute("SELECT max(id) FROM batch WHERE feed=? AND scope=? AND received<=?",
                    ("605" if venue=="BZX" else "nyse",month.replace("-",""),at)).fetchone()[0]
        reports=[r for r in reports if r["period"]==month and r["batch_id"]==latest_month]
    qty=sum(r["executed_shares"] for r in reports)
    loans=[r for r in rows if r["metric"]=="indicative_loan" and r["batch_id"]==latest.get("ib")
           and _iso(datetime.fromisoformat(r["received_at"])+timedelta(hours=24))>=at]
    loan=loans[0] if loans else None
    return dict(venue=venue,month=month,covered_shares=qty,
      effective_bps=sum(r["effective_bps"]*r["executed_shares"] for r in reports)/qty if qty and venue=="NYSE" else None,
      effective_usd=sum(r["effective_usd"]*r["executed_shares"] for r in reports)/qty if qty else None,
      realized_usd=sum(r["realized_usd"]*r["executed_shares"] for r in reports)/qty if qty else None,
      indicative_bps=loan["annual_bps"] if loan else None,changed_at=loan["period"] if loan else None,
      snapshot_at=loan["received_at"] if loan else None,
      locate_confirmed=False,executable=False,nbbo=None)
