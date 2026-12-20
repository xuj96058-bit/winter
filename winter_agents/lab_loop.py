"""Budgeted research, chronological evaluation and a persistent lock before final testing."""
import ast
from contextlib import closing
from datetime import date
import re
import sqlite3
import json
import math
from statistics import fmean, stdev
from time import monotonic

from . import lab_formula, lab_portfolio
from .lab_instruments import digest, require


class Ledger:
    def __init__(self, root, job):
        self.path = root / "winter_lab.sqlite3"
        self.job = job
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS trials (
                    job TEXT, n INTEGER, artifact TEXT, PRIMARY KEY(job,n));
                CREATE TABLE IF NOT EXISTS locks (
                    job TEXT PRIMARY KEY, signature TEXT, frozen TEXT, unlocked_at TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE IF NOT EXISTS periods (
                    job TEXT, ticker TEXT, start TEXT, end TEXT, PRIMARY KEY(job,ticker));
                CREATE INDEX IF NOT EXISTS overlap ON periods(ticker,start,end);
            """)

    def record(self, n, result):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO trials VALUES (?,?,?)",
                       (self.job,n,json.dumps(result,allow_nan=False,ensure_ascii=False)))

    def freeze(self, config, start, end):
        signature = digest(config)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT signature FROM locks WHERE job=?",(self.job,)).fetchone()
            require(not prior or prior[0]==signature, "測試版本已鎖定，請新建研究。")
            overlaps = set()
            for symbol in config["spec"]["symbols"]:
                overlaps.update(row[0] for row in db.execute(
                    "SELECT job FROM periods WHERE ticker=? AND start<=? AND end>=? AND job<>?",
                    (symbol,end,start,self.job)))
                db.execute("INSERT OR IGNORE INTO periods VALUES (?,?,?,?)",(self.job,symbol,start,end))
            db.execute("INSERT OR IGNORE INTO locks(job,signature,frozen) VALUES (?,?,?)",
                       (self.job,signature,json.dumps(config,ensure_ascii=False,allow_nan=False)))
        return dict(signature=signature,frozen=config,previous_overlaps=len(overlaps),
                    first_exposure=not overlaps,scope="winter_lab",start=start,end=end)


def candidates(formula, previous, prefer=None):
    """Propose a single change per round. No final-period information is accepted."""
    root = lab_formula.normalize(formula)
    tested = {p["formula"] for p in previous}
    if not previous:
        return root,"原始假設"
    anchor = max((p for p in previous if "score" in p),key=lambda p:p["score"],default={})
    noisy = anchor.get("stress",{}).get("return_pct",0) < 0 or anchor.get("critic")=="成本敏感"
    choices = []
    for ratio in (0.5,1.5,0.75,2,1.25,0.25,2.5,3,0.9,1.1,1.75,0.6):
        node = ast.parse(root,mode="eval")
        changed = False
        for call in ast.walk(node):
            if isinstance(call,ast.Call) and call.args and isinstance(call.args[-1],ast.Constant):
                n = call.args[-1].value
                if type(n) is int and n>1:
                    call.args[-1].value = min(504,max(2,round(n*ratio)))
                    changed = changed or n!=call.args[-1].value
        if changed:
            choices.append((ast.unparse(node),"縮短回看" if ratio<1 else "延長回看"))
    for n in (3,5,10,2,15,20,30,40,50,60,90,120,150,180,210,252,280,320,360,400):
        choices.append((f"sma({root},{n})","平滑因子"))
    intent = prefer or ("平滑因子" if noisy else "縮短回看" if not anchor else "延長回看")
    choices.sort(key=lambda p:p[1]!=intent)
    trees={ast.dump(ast.parse(expr,mode="eval")) for expr in tested}
    for option,reason in choices:
        if option not in tested and ast.dump(ast.parse(option,mode="eval")) not in trees:
            return option, reason
    raise ValueError("沒有其他可重現的候選版本。")


def _targets(spec, bars, scores, rules):
    names = spec["symbols"]
    rows = bars[names[0]]
    book = {}
    gross = spec.get("gross_pct",100)
    longs, shorts = spec.get("long_k",1), spec.get("short_k",0)
    prev = None
    invested = False
    for i,row in enumerate(rows):
        stamp = row["date"]
        d = date.fromisoformat(stamp[:10])
        freq = spec.get("frequency","bar")
        period = {"weekly":d.isocalendar()[:2],"monthly":stamp[:7],"daily":stamp[:10],"bar":stamp}[freq]
        if period==prev:
            continue
        prev = period
        values = {s:scores[s][i] for s in names if scores[s][i] is not None and bars[s][i].get("eligible",True)}
        selected = {}
        if len(names)==1:
            name=names[0]
            score=values.get(name)
            if score is None:
                invested=False
            elif invested:
                invested = score >= rules["exit"] if rules.get("strict_exit") else score > rules["exit"]
            else:
                invested = score > rules["entry"]
            if invested:
                selected={name:gross}
        elif len(values)>=longs+shorts:
            rank=sorted(values,key=lambda s:(-values[s],s))
            selected={s:gross/longs/(2 if shorts else 1) for s in rank[:longs]}
            if shorts:
                selected.update({s:-gross/2/shorts for s in rank[-shorts:]})
        book[stamp]=selected
    return book


def _period(spec,bars,targets,start,end,stress=False):
    core = {k:v for k,v in spec.items() if k not in ("frequency","long_k","short_k","lookback")}
    rows = {key:[dict(row,warmup=row["date"][:10]<start) for row in series if row["date"][:10]<=end]
            for key,series in bars.items()}
    times=[r["date"] for r in next(iter(rows.values()))]
    signals = {times[i+int(stress)]:targets[t] for i,t in enumerate(times)
               if t in targets and i+int(stress)<len(times)}
    if stress:
        for k in ("commission_bps","slippage_bps"):
            core[k]=min(1000,2*core.get(k,5)+1)
        core["borrow_bps"]=min(100000,2*core.get("borrow_bps",300))
        rows={k:[dict(r,borrow_bps=2*r["borrow_bps"]) if "borrow_bps" in r else r for r in values]
              for k,values in rows.items()}
    return lab_portfolio.run(dict(core,kind="targets",targets=signals,start_date=start,end_date=end),rows)


def stats(report):
    by_day={row["date"][:10]:row["nav"] for row in report["nav"]}
    previous=report["metrics"]["initial_cash"]
    returns=[]
    for value in by_day.values():
        if previous<=0:
            return dict(sharpe=None,cagr_pct=None)
        returns.append(value/previous-1)
        previous=value
    days=(date.fromisoformat(max(by_day))-date.fromisoformat(min(by_day))).days
    freq=report["spec"].get("interval","1d")
    periods={"1wk":52,"1mo":12}.get(freq,252)
    sd=stdev(returns) if len(returns)>1 else 0
    ratio=previous/report["metrics"]["initial_cash"]
    return dict(sharpe=(math.sqrt(periods)*fmean(returns)/sd if sd and len(returns)>=20 else None),
                cagr_pct=100*(ratio**(365.25/days)-1) if days>=365 and ratio>0 else None)


def _ask(role,facts,choices,job):
    from .quant_agents import _ask as select
    return select(role,facts,choices,"rules",None,job)


def _propose(rules,trials,job,cloud=None):
    choices={"longer":"延長回看","shorter":"縮短回看","smooth":"平滑因子"}
    latest=trials[-1]
    if cloud and len(trials)==1:
        from . import lab_expert
        return lab_expert.proposal(cloud,latest,choices)
    if "error" in latest:
        first="shorter"
    elif latest["stress"]["return_pct"]<0:
        first="smooth"
    else:
        first="longer"
    facts=dict(factor=rules["formula"],decision=latest["critic"],validation=latest.get("validation"),
               stress=latest.get("stress"),attempts=len(trials))
    return _ask("researcher",facts,{first:choices[first],**choices},job)


def _counterexample(report,trial,job):
    from .quant_agents import ATTACKS
    choices={k:ATTACKS[k] for k in ("trim","exclude_best_year")}
    yearly=len({r["date"][:4] for r in report["nav"]})>1
    if not yearly:
        choices.pop("exclude_best_year")
    receipt=_ask("critic",dict(metrics=trial["validation"],stress=trial["stress"]),choices,job)
    eod={r["date"][:10]:r["nav"] for r in report["nav"]}
    returns={}
    last=trial["validation"]["initial_cash"]
    for day,equity in eod.items():
        if last>0:
            returns[day]=equity/last-1
        last=equity
    if receipt["tool"]=="trim":
        skip=set(sorted(returns,key=returns.get,reverse=True)[:10])
    else:
        years={d[:4] for d in returns}
        best=max(sorted(years),key=lambda y:math.prod(1+r for d,r in returns.items() if d.startswith(y)))
        skip={d for d in returns if d.startswith(best)}
    receipt["return_pct"]=100*(math.prod(1+r for d,r in returns.items() if d not in skip)-1)
    receipt["omitted_days"]=len(skip)
    return receipt


def _critique(train, validation, stress):
    # Use net returns and downside in percentage points. No reward for empty strategies.
    require(train["trade_count"]>0 and validation["trade_count"]>0,"開發期或驗證期沒有成交。")
    net = validation["return_pct"]
    score = (net - validation["max_drawdown_pct"] - 0.5*max(0,net-stress["return_pct"])
             - 0.25*max(0,-train["return_pct"]))
    label = ("成本敏感" if stress["return_pct"]<0<=net else "驗證虧損" if net<0
             else "交易稀少" if validation["trade_count"]<5 else "可供覆核")
    return score,label


def study(spec, bars, rules, dataset, ledger, notify, audit,cloud=None):
    times = sorted({row["date"][:10] for row in next(iter(bars.values())) if not row.get("warmup")})
    require(len(times)>=15,"三段研究至少需要 15 個交易日，請拉長期間或使用單次回測。")
    va = rules.get("validation_start",times[int(0.6*len(times))])
    ts = rules.get("test_start",times[int(0.8*len(times))])
    for row in next(iter(bars.values())):
        for cut in (va,ts):
            require(not row["date"][:10]<cut<=row.get("available_at",row["date"])[:10],
                    "資料公布時間跨過驗證或測試分界，請改用下一根開盤日切分。")
    sections = [[t for t in times if t<va],[t for t in times if va<=t<ts],[t for t in times if t>=ts]]
    require(all(len(part)>=3 for part in sections),"開發、驗證和最終測試各需至少 3 個交易日。")
    ((a,b),(c,d),(e,f)) = audit["periods"] = [[v[0],v[-1]] for v in sections]
    from .continuous import samples
    earliest = min(row["date"][:10] for series in bars.values() for row in series)
    samples.lab(ledger.path.parent,"lab-"+ledger.job, spec["symbols"], {"lab_train":(earliest,b), "lab_validation":(c,d)})
    development = {s:[row for row in rows if row["date"][:10]<=d] for s,rows in bars.items()}
    trials = audit["trials"]
    deadline=monotonic()+rules["seconds"]
    for n in range(1,rules["count"]+1):
        if deadline-monotonic()<1:
            audit["warnings"].append("已到研究時間上限，停止增加候選版本。")
            break
        proposal=_propose(rules,trials,ledger.job,cloud) if trials else None
        expr,reason = candidates(rules["formula"],trials,proposal["description"] if proposal else None)
        trial = dict(n=n,formula=expr,change=reason)
        if proposal:
            trial["researcher"]=proposal
            notify("Researcher","Quant Developer","根據上一輪證據調整候選 · "+reason)
        notify("Quant Developer","Researcher",f"第 {n} 輪 · {reason}")
        try:
            compiled = lab_formula.compile_formula(expr)
            scores = lab_formula.calculate(compiled,development,timeout=min(28,max(1,deadline-monotonic())))
            targets = _targets(spec,development,scores,rules)
            for name,first,last in (("train",a,b),("validation",c,d),("stress",c,d)):
                part=_period(spec,development,targets,first,last,name=="stress")
                trial[name]=dict(part["metrics"],**stats(part))
                if name=="validation":
                    validation=part
            trial["attack"]=_counterexample(validation,trial,ledger.job)
            trial["score"],trial["critic"]=_critique(trial["train"],trial["validation"],trial["stress"])
            trial["test_status"]="前綴一致"
        except ValueError as exc:
            trial.update(error=str(exc),critic="不合格")
        ledger.record(n,trial)
        trials.append(trial)
        notify("Critic","Researcher",f"第 {n} 輪 · "+trial["critic"])
    valid=[t for t in trials if "score" in t]
    require(valid, "沒有候選通過檢查，尚未打開最終測試期。"+(trials[0].get("error","") if trials else ""))
    winner=max(valid,key=lambda t:t["score"])
    if cloud:
        from . import lab_expert
        notify("Researcher","Critic","雲端反方只接收候選公式與開發、驗證及壓力指標")
        critique=audit["challenge"]=lab_expert.challenge(cloud,trials,winner)
        require(critique["decision"]!="halt","雲端反方發現實驗設計問題，已停止，未開啟最終測試。")
        if critique["decision"]=="diagnostic":
            audit["warnings"].append("雲端反方認為證據不足，最終測試只作診斷用途。")
    compiled=lab_formula.compile_formula(winner["formula"])
    audit.update(selected=winner["n"],developer=compiled)
    config = dict(spec=spec,rules=rules,formula=winner["formula"],selected=winner["n"],
                  challenge=audit.get("challenge"),periods=audit["periods"],dataset_id=dataset,
                  trial_digest=digest(trials),protocol="chronological-v2")
    exposed = samples.lab(ledger.path.parent,"lab-"+ledger.job, spec["symbols"], {"lab_final":(e,f)})
    lock = audit["lock"] = ledger.freeze(config,e,f)
    if exposed:
        lock.update(first_exposure=False, previous_overlaps=max(1,lock["previous_overlaps"]))
    notify("Researcher","A3",f"已鎖定第 {winner['n']} 版 · {lock['signature'][:12]}，開始最終測試")
    if not lock["first_exposure"]:
        audit["warnings"].append("本實驗室曾查看重疊標的與測試時段。此輪屬重測，不能當作全新樣本。")
    if winner["score"]<=0:
        audit["warnings"].append("最佳驗證評分仍非正值，結果只供診斷。")
    if winner["attack"]["return_pct"]<=0:
        audit["warnings"].append("反方研究員移除關鍵獲利時段後，驗證期回報不再為正。")
    scores=lab_formula.calculate(compiled,bars)
    return _period(spec,bars,_targets(spec,bars,scores,rules),e,f)


def single(spec,bars,rules,audit):
    compiled=audit["developer"]=lab_formula.compile_formula(rules["formula"])
    scores=lab_formula.calculate(compiled,bars)
    times=[r["date"][:10] for r in next(iter(bars.values())) if not r.get("warmup")]
    require(len(times)>=2,"至少需要兩根行情。")
    return _period(spec,bars,_targets(spec,bars,scores,rules),times[0],times[-1])
