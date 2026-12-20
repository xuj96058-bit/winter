"""Provenance-aware reading desk. Only fixed public queries and verified versioned arXiv IDs.

Paper prose is untrusted and ephemeral. Only identifiers, bibliographic metadata, page references,
approved concept names and reviewed mathematical transformations survive the extractor.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from datetime import date,timedelta
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

from ..continuous import store
from .catalog import fingerprint
from . import journals, transcription

MAX_CALLS=12
MAX_PDF=6*1024*1024
MAX_FEED=256*1024
ARXIV="https://export.arxiv.org/api/query"
ID=re.compile(r"[0-9]{4}\.[0-9]{4,5}v[1-9][0-9]?")
# The application's requests can never contain free-form mission text, symbols, personal notes or API keys.
TOPICS={
    "trend":("momentum","trend following","Kalman filter"),
    "regime":("regime switching","hidden Markov","change point"),
    "volatility":("realized volatility","GARCH","volatility forecasting"),
    "liquidity":("market impact","transaction costs","liquidity"),
    "reversion":("cointegration","mean reversion","statistical arbitrage"),
    "learning":("factor investing","regularization","return prediction"),
    "event":("Hawkes","jump detection","price jumps"),
    "exposure":("risk factors","covariance shrinkage","principal component"),
}
# arXiv metadata and paper text map to these controlled primitives only.
LEXICON={
    "kalman":r"kalman|state.space|卡爾曼|卡尔曼",
    "adaptive":r"adaptive (?:kalman|filter)|自適應|自适应",
    "hurst":r"hurst|long.range dependence|self.affine|赫斯特",
    "dfa":r"detrended fluctuation|去趨勢波動",
    "hurst_rs":r"rescaled range|重標極差",
    "entropy":r"entropy|熵",
    "transfer":r"transfer entropy|directed information|轉移熵|转移熵",
    "mi":r"mutual information|互資訊|互信息",
    "cusum":r"cusum|changepoint|change.point|structural break|變點|結構變化",
    "hmm":r"markov.switching|hidden markov|regime|馬爾可夫|狀態切換",
    "vr":r"variance ratio|random walk|隨機漫步",
    "ewma":r"ewma|exponentially weighted|指數加權",
    "rv":r"reali[sz]ed (?:volatility|variance)|quadratic variation|已實現波動",
    "har":r"heterogeneous autoregressive|\bhar[- ]?rv\b",
    "garch":r"garch|conditional heteros[ck]edastic|volatility clustering",
    "beta":r"market (?:risk|beta)|capm|factor exposure|市場風險",
    "resid":r"residual|market neutral|factor neutral|殘差",
    "adf":r"dickey.fuller|unit root|單位根",
    "kpss":r"\bkpss\b|stationarity|平穩性",
    "coint":r"cointegrat|pairs trading|協整",
    "ou":r"ornstein|mean.rever|statistical arbitrage|均值回歸",
    "half":r"half.life|半衰期",
    "pca":r"principal component|\bpca\b|主成分",
    "elastic":r"elastic net|lasso|regulari[sz]ation|正則化",
    "ridge":r"ridge regression|shrinkage regression|嶺回歸",
    "shrink":r"ledoit|covariance matrix|covariance shrinkage|協方差",
    "amihud":r"amihud|illiquidity|liquidity|流動性",
    "impact":r"market impact|execution cost|price impact|transaction costs?|交易成本",
    "hawkes":r"hawkes|self.exciting|jump cluster|自激",
    "mom":r"momentum|trend.follow|動量|趨勢",
    "tsmom":r"time.series momentum|時序動量",
    "statarb":r"statistical arbitrage|統計套利",
    "bab":r"betting against beta|low.beta|低貝塔",
    "gap":r"overnight|跳空",
    "volume":r"trading volume|turnover|成交量",
    "range":r"high.low range|price range|振幅",
    "drawdown":r"drawdown|downside risk|回撤",
    "js":r"jensen.shannon",
}
OPERATIONS={
    "normalize":r"normali[sz]|standardiz|standardis|z.score|標準化",
    "blend":r"exponential weights|mixture of experts|expert advice|aggregat(?:e|ing) (?:experts|forecasts)",
    "kernel":r"kernel (?:regression|smoothing|estimat)|nadaraya|gaussian kernel|核回歸",
    "state":r"recursive|autoregressive|state.space|feedback|dynamical system|遞迴",
    "adapt":r"adaptiv|time.varying|dynamic weight|動態",
    "rank":r"cross.section|rank(?:ing)?|橫截面",
    "interaction":r"interaction|non.?linear|multiplicative|非線性",
    "residual":r"residuali[sz]|orthogonal|neutraliz|中性化",
    "smooth":r"moving average|exponential smoothing|smoothed|平滑",
    "diff":r"first difference|differenc(?:e|ing)|差分",
    "robust":r"outliers?|median absolute deviation|robust regression|極端值",
}
# Explicitly named, reproducible starting references. The entries do not assert a new empirical result.
SEEDS=(
 ("0704.1338v1","True and Apparent Scaling", "2007-04-11",["hurst","hurst_rs","dfa","hmm"],["normalize"]),
 ("0710.3742v1","Bayesian Online Changepoint Detection","2007-10-19",["cusum","hmm"],["adapt"]),
 ("1502.04592v1","Hawkes processes in finance","2015-02-16",["hawkes","volume","impact"],["interaction"]),
 ("1705.00109v1","Multi-Period Trading via Convex Optimization","2017-04-29",["impact","shrink","beta"],["residual"]),
)
RECIPES={
    "rv":("日內平方收益和","rv","常規交易日的已實現方差再開平方"),
    "garch":("條件方差遞推","garch","先與固定係數的 GARCH(1,1) 基準比較"),
    "har":("多尺度實現波動","har","日、週、月窗口的 HAR 對照"),
    "ou":("均值回歸","ou","估算穩定價差的標準化偏離"),
    "hurst":("尺度估計","hurst","同窗隨機基準下比較滯後斜率"),
    "entropy":("方向不確定性","entropy","用兩類收益方向的 Shannon 熵作基準"),
    "transfer":("滯後資訊流","transfer","用當前及滯後日收益的方向估算雙向轉移熵差"),
    "impact":("成本與流動性","impact","用固定名義額平方根衝擊作敏感度對照"),
    "kalman":("狀態估計","kalman","測試過濾後的單向趨勢斜率"),
    "amihud":("流動性折價","amihud","絕對收益與日成交金額比值"),
}

def seeds():
    return [dict(id=i,title=t,date=dt,source="bibliography",concepts=c,operators=ops,
                 url="https://arxiv.org/abs/"+i,level="書目起點",evidence={},pages=0)
            for i,t,dt,c,ops in SEEDS]


def _clean(v,n):
    return " ".join(re.sub(r"[\x00-\x1f<>]"," ",str(v)).split())[:n]


def concepts(text):
    return [k for k,r in LEXICON.items() if re.search(r,text,re.I)]


def learn(metadata,pages,*,pdf_hash="",total=0):
    """Keep traceable concepts, operator relationships and equation locations, never executable prose."""
    sections=[metadata.get("title","")+" "+metadata.get("abstract","")]+pages
    evidence={}
    operations={}
    equations=[]
    links={}
    for p,txt in enumerate(sections):
        hits=concepts(txt)
        for k in hits:
            evidence.setdefault(k,[]).append(p)
        for k,rx in OPERATIONS.items():
            if re.search(rx,txt,re.I):
                operations.setdefault(k,[]).append(p)
        if p:
            for i,k in enumerate(hits):
                for b in hits[i+1:]:
                    pair=" ".join(sorted((k,b)))
                    links[pair]=links.get(pair,0)+1
            for k in hits:
                if k in RECIPES and len(equations)<10:
                    word=re.search(LEXICON[k],txt,re.I)
                    snippet=txt[max(0,word.start()-180):word.end()+350]
                    if "=" in snippet and re.search(r"∑|Σ|σ|α|β|Δ|√|[∫∏]|[a-zA-Z]\s*[_^]|\b(?:log|sqrt|exp|var|cov)\b",snippet):
                        equations.append(dict(page=p,operator=k,source_hash=sha256(snippet.encode()).hexdigest(),
                                              approximation=RECIPES[k][2]))
    rank=lambda d:sorted(d,key=lambda k:(-(len(d[k])+int(0 in d[k])*2),k))[:12]
    safe={k:metadata[k] for k in ("id","date","title","source","url","author","journal","pmcid","license") if k in metadata}
    return dict(**safe,level="正文節選" if pages else "摘要",concepts=rank(evidence),operators=rank(operations),
                evidence={k:evidence[k][:6] for k in rank(evidence)},operators_at=operations,
                equations=equations,relations=sorted(links,key=lambda k:(-links[k],k))[:8],
                abstract_hash=sha256(metadata.get("abstract","").encode()).hexdigest(),
                pages=len(pages),total_pages=total,pdf_hash=pdf_hash)


def parse_feed(raw):
    if not isinstance(raw,bytes) or not 0<len(raw)<=MAX_FEED:
        raise ValueError("論文索引大小不符。")
    data=raw.decode("utf8")
    if re.search(r"<!DOCTYPE|<!ENTITY",data,re.I) or "\x00" in data:
        raise ValueError("論文索引含未允許的宣告。")
    root=ET.fromstring(data)
    if root.tag!="{http://www.w3.org/2005/Atom}feed":
        raise ValueError("arXiv 索引格式不符。")
    rows=[]
    for e in root.findall("{*}entry")[:8]:
        ident=e.findtext("{*}id","")
        if not re.fullmatch(r"https?://arxiv\.org/abs/[0-9]{4}\.[0-9]{4,5}v[1-9][0-9]?",ident):
            continue
        i=ident.split("/")[-1]
        try:
            dt=max(date.fromisoformat(e.findtext("{*}"+k,"")[:10]) for k in ("updated","published"))
        except ValueError:
            continue
        title=_clean(e.findtext("{*}title",""),195)
        summary=_clean(e.findtext("{*}summary",""),3500)
        if (title and summary and dt<=date.today() and not journals.FLAG.search(title)
                and not re.search(r"paper (?:has been|is) withdrawn",summary,re.I)):
            rows.append(dict(id=i,title=title,abstract=summary,source="arXiv",date=str(dt),
                             author=_clean(e.findtext("{*}author/{*}name",""),80),url="https://arxiv.org/abs/"+i))
    return rows


def _read(raw):
    env={k:os.environ[k] for k in ("SystemRoot","WINDIR") if k in os.environ}
    script=Path(__file__).resolve().with_name("paper_worker.py")
    with tempfile.TemporaryDirectory(prefix="winter-read-") as tmp:
        res=subprocess.run([sys.executable,"-I","-B",str(script)],input=raw,env=env,cwd=tmp,
                           capture_output=True,timeout=25,check=False,
                           creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    if res.returncode or len(res.stdout)>800000:
        raise ValueError("論文正文解析失敗，保留摘要。")
    return json.loads(res.stdout)


def _fetch(kind,key):
    import requests
    if kind=="pdf" and ID.fullmatch(key):
        url="https://arxiv.org/pdf/"+key
        params=None
        limit=MAX_PDF
    elif kind=="feed" and journals.branch(key)[0] in TOPICS:
        role,batch=journals.branch(key)
        terms=" OR ".join('abs:"'+term+'"' for term in TOPICS[role])
        url=ARXIV
        categories="(cat:q-fin.* OR cat:stat.ML OR cat:physics.soc-ph OR cat:eess.SP OR cat:cs.SY OR cat:cs.IT)"
        params=dict(search_query=categories+' AND ('+terms+')',
                    start=batch*8,max_results=8,sortBy="relevance",sortOrder="descending")
        limit=MAX_FEED
    else:
        url,params,limit=journals.request(kind,key)
    with requests.Session() as session:
        session.trust_env=False
        with session.get(url,params=params,stream=True,timeout=(6,12),allow_redirects=False,
                         headers={"User-Agent":"WinterResearch/1.0 (individual educational research)",
                                  "Accept-Encoding":"identity"}) as resp:
            if resp.status_code!=200:
                raise ValueError("學術來源暫時未回傳資料。")
            if int(resp.headers.get("Content-Length",0))>limit or resp.headers.get("Content-Encoding","identity")!="identity":
                raise ValueError("回覆超過上限或編碼不支援。")
            raw=bytearray()
            start=time.monotonic()
            for block in resp.iter_content(65536):
                if time.monotonic()-start>24 or len(raw)+len(block)>limit:
                    raise ValueError("論文已超時或超出上限。")
                raw.extend(block)
            return bytes(raw)


def _request(kind,key,heartbeat):
    """Single-worker, durable reservation before network, cache, HK day cap and library-wide spacing."""
    from runtime import try_file_lock
    folder=store.folder()
    folder.mkdir(exist_ok=True,parents=True)
    lookup=kind+"/"+key
    with try_file_lock(folder/"paper-request.lock") as free:
        if not free:
            return None
        heartbeat()
        with store.connect(True) as db:
            s=store.control(db)
            if s["intent"]!="run" or not all(s["config"][k] for k in ("science","paper_search")):
                return None
            quota=db.execute("SELECT count(*) FROM cr_paper_queries WHERE hk_day=?",(store.day(),)).fetchone()[0]
            recent=db.execute("SELECT at,state FROM cr_paper_queries WHERE key=? ORDER BY at DESC LIMIT 1",(lookup,)).fetchone()
            if quota>=MAX_CALLS or (recent and time.time()-recent[0]<(86400 if recent[1]=="ok" else 3600)):
                return None
            last=db.execute("SELECT MAX(at) FROM cr_paper_queries").fetchone()[0]
        if last:
            wait=last+3.2-time.time()
            if wait>4:
                return None
            if wait>0:
                time.sleep(wait)
        heartbeat()
        with store.connect(True) as db:
            s=store.control(db)
            if s["intent"]!="run" or not s["config"]["science"] or not s["config"]["paper_search"]:
                return None
            seq=db.execute("INSERT INTO cr_paper_queries(hk_day,at,key,state) VALUES(?,?,?,'reserved')",
                           (store.day(),time.time(),lookup)).lastrowid
        try:
            raw=_fetch(kind,key)
            if kind=="feed":
                rows=parse_feed(raw)
                if not rows:
                    raise ValueError("empty feed")
            elif kind in ("journal","open"):
                rows=journals.parse(kind,raw)
                if not rows:
                    raise ValueError("no eligible journal article")
            elif kind=="full":
                rows=journals.full(raw)
                rows["math"]=transcription.checked(rows["math"])
            else:
                if not raw.startswith(b"%PDF-"):
                    raise ValueError("invalid PDF")
                rows=_read(raw)
            state="ok"
        except (OSError,ValueError,ET.ParseError,UnicodeError,subprocess.SubprocessError,KeyError,
                IndexError,TypeError,AttributeError,OverflowError,RecursionError):
            state,rows,raw="unavailable",None,b""
        with store.connect(True) as db:
            db.execute("UPDATE cr_paper_queries SET state=?,size=?,note=? WHERE id=?",
                       (state,len(raw),"已讀取" if rows is not None else "來源或正文暫不可用，沿用本機研究",seq))
        if kind=="pdf" and rows:
            rows["hash"]=sha256(raw).hexdigest()
        return rows


def archive(db,limit=160):
    items=[]
    for item,seal in db.execute("SELECT body,seal FROM cr_papers ORDER BY added DESC,rowid DESC LIMIT ?",(limit,)):
        x=json.loads(item)
        target="https://arxiv.org/abs/"+x["id"] if ID.fullmatch(x["id"]) else journals.url(x["id"])
        if fingerprint(x)!=seal or x["url"]!=target:
            raise ValueError("論文來源指紋不符。")
        items.append(x)
    return items


def prepare(card):
    from . import theory
    card=dict(card)
    card["theory"]=theory.synthesize(card)
    return card


def _store(feed,study,target):
    cards=[]
    for item in feed:
        key=item["id"]
        if item==target and study and key==study.get("id",key):
            card=learn(item,study["pages"],pdf_hash=study["hash"],total=study["n"])
            card.update(unit=study.get("unit","頁"),math=study.get("math",[]))
            if "licence_url" in study:
                card.update(licence_url=study["licence_url"],content_version="PMC.1")
        else:
            card=learn(item,[])
        cards.append(prepare(card))
    with store.connect(True) as db:
        written=0
        full_count=0
        for card in cards:
            key=card["id"]
            prior=db.execute("SELECT body,seal FROM cr_papers WHERE id=?",(key,)).fetchone()
            if prior:
                old=json.loads(prior[0])
                if fingerprint(old)!=prior[1]:
                    raise ValueError("論文版本指紋不符。")
                if old.get("pages") or (old["date"]>card["date"] and not card["pages"]):
                    continue
            db.execute("INSERT OR REPLACE INTO cr_papers VALUES(?,?,?,?,?)",
                       (key,store.now(),card["source"],store.encode(card),fingerprint(card)))
            written+=1
            full_count+=int(card["pages"]>0)
        if written:
            store.log(db,"papers",f"{feed[0]['source']} 收入 {written} 篇，讀取正文 {full_count} 篇。較晚發表的版本只收入書目。")


def while_waiting(heartbeat):
    """At most one new public theme per HK day in a genuine data wait. No paid author call."""
    with store.connect() as db:
        s=store.control(db)
        if (s["intent"]!="run" or s["current"] or not s["config"]["paper_search"]
            or not s["config"]["science"]):
            return
        if db.execute("SELECT 1 FROM cr_paper_queries WHERE hk_day=? LIMIT 1",(store.day(),)).fetchone():
            return
    role=tuple(TOPICS)[date.fromisoformat(store.day()).toordinal()%len(TOPICS)]
    refresh(role,store.day(),heartbeat,latest=True)


def refresh(role,start,heartbeat,*,latest=False):
    if role not in TOPICS:
        return
    with store.connect() as db:
        have={r[0] for r in db.execute("SELECT id FROM cr_papers WHERE json_extract(body,'$.pages')>0")}
        count=db.execute("SELECT COUNT(*) FROM cr_jobs").fetchone()[0]
        # Advance on a new search day only. This preserves the per-query cache on retries.
        n=db.execute("""SELECT COUNT(DISTINCT hk_day) FROM cr_paper_queries
                       WHERE hk_day<? AND (key=? OR key LIKE ?)""",
                     (store.day(),"feed/"+role,"feed/"+role+"~%")).fetchone()[0]
        suffix=f"~{n%4}" if n%4 else ""
    k=journals.key_for(role,start,latest=latest or count%4==3)
    # Alternate through reference disciplines over time. Always use an anonymous public API pool.
    for kind,key in (("journal",k+suffix),("open",k+suffix),("feed",role+suffix)):
        heartbeat()
        feed=_request(kind,key,heartbeat)
        if not feed:
            continue
        eligible=[m for m in feed if m["id"] not in have]
        def priority(m):
            tags=concepts(m["title"]+" "+m["abstract"])
            relevance=sum(k in tags for k in _role_keys(role))
            return (m["date"]<start,relevance,len(tags),m["date"])
        top=max(eligible,key=priority,default=None)
        study=None
        if top and kind=="feed":
            study=_request("pdf",top["id"],heartbeat)
        if top and kind=="open":
            study=_request("full",top["pmcid"],heartbeat)
        heartbeat()
        _store(feed,study,top)


def _role_keys(role):
    from . import catalog
    return [k for k,row in catalog.DEFS.items() if row[1]==role]


def select(db,start,role,keys,*,ordinal=1):
    from ..continuous import planner
    rows={m["id"]:m for m in seeds()+journals.seeds()}
    for r in archive(db,limit=1200):
        rows[r["id"]]=r
    def score(r):
        usable=any(x.get("formula") for x in r.get("math",[]))
        return (usable,sum(k in keys for k in r["concepts"]),int(r.get("pages",0)>0),r["date"])
    # A historical replay is still retrospective. Current metadata does not certify a point-in-time universe.
    allowed=[r for r in rows.values() if r["date"]<start and (r["concepts"] or any(x.get("formula") for x in r.get("math",[])))]
    ordered=sorted(allowed,key=score,reverse=True)
    # Keep both a question-specific anchor and an exploratory slot. Repeatedly retrieving a
    # single open paper must never monopolise the complete research agenda.
    matched=[r for r in ordered if score(r)[1]]
    math=[r for r in ordered if score(r)[0]]
    picks=[]
    def take(pool,rotation=0):
        candidates=[r for r in pool if r not in picks]
        if candidates:
            picks.append(candidates[rotation%len(candidates)])
    take(matched)
    take(math,(ordinal-1)//2)
    take(matched)
    take([r for r in matched if r.get("theory",{}).get("attempts")],ordinal-1)
    if len(picks)<4:
        take([r for r in ordered if r.get("pages")],ordinal-1)
    if len(picks)<4:
        take(ordered,ordinal-1)
    for item in ordered:
        if len(picks)>=4:
            break
        if item not in picks:
            picks.append(item)
    notes=[]
    for item in planner.readings(db):
        tags=concepts(item["title"]+" "+item["body"])
        if tags:
            notes.append(dict(id=item["id"],concepts=tags[:8]))
    return dict(papers=picks,notes=notes[:4],topic=role,cutoff=start,
                deferred=sum(r["date"]>=start for r in rows.values()))
