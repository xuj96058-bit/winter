"""Passive post-registration observation. Never a broker, order, backfill or training input."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from ..strategy_rsi import journal, portfolio, signals, sources, judge
from . import data, evaluator, store


def enqueue(db, doc):
    if (doc.get("decision") or {}).get("status")!="passed":
        return
    cutoff=max(datetime.now(ZoneInfo(sources.NY)).date().isoformat(),doc["periods"]["final"]["end"])
    info=dict(days=evaluator.PROTOCOL["forward_days"])
    if doc.get("final") and doc["attempts"][doc["final"]["index"]].get("model"):
        from ..quant_science import observation
        info["warmup"]=observation.warmup(doc,cutoff)
    db.execute("INSERT OR IGNORE INTO cr_forward VALUES(?,?,?,?,?)",
               (doc["id"],"waiting",cutoff,store.now(),store.encode(info)))


def check():
    with store.connect() as db:
        row=db.execute("SELECT * FROM cr_forward WHERE status IN ('waiting','opening') ORDER BY at LIMIT 1").fetchone()
    if not row:
        return
    rid,cut=row["run"],row["after_day"]
    if row["status"]=="opening":
        _finish(rid,"blocked",{"reason":"觀察期曾中斷，不重開已用樣本。"})
        return
    doc=journal.load(rid)
    p=doc["plan"]
    with store.connect(True) as db:
        db.execute("UPDATE cr_forward SET at=? WHERE run=?",(store.now(),rid))
    if (doc["decision"]["status"]!="passed" or doc["engine_hash"]!=judge.engine_hash() or
            doc["assignment"]["code_hash"]!=evaluator.fingerprint()):
        _finish(rid,"blocked",dict(reason="原版引擎或獨立評估版本不符。"))
        return
    target=doc["assignment"]["policy"]["forward_days"]
    available=data.approved()
    now=datetime.now(ZoneInfo(sources.NY)).date().isoformat()
    if now<=cut:
        return
    idx=data.index()
    until=idx.get("us_sip_5m",{}).get("end","")
    if p["source"]=="hub" and until<=cut:
        return
    if p["source"]=="academic":
        # The academic release is fixed. Do not silently change provider.
        return
    from datetime import date, timedelta
    from ..lab_data_sources import sessions
    days=list(sessions("XNYS",date.fromisoformat(cut)+timedelta(days=1),
             min(date.fromisoformat(now)-timedelta(days=1),
                 date.fromisoformat(until) if p["source"]=="hub" else date.fromisoformat(now))))
    if len(days)<target:
        return
    span=dict(start=str(days[0]),end=str(days[target-1]))
    frames={}
    import json
    import pandas as pd
    context={}
    v=doc["final"]["index"]
    item=doc["attempts"][v]
    spec=json.loads(row["body"])
    window=spec.get("warmup",{})
    if item.get("model"):
        from ..quant_science import observation,ledger
        with store.connect() as db:
            allowed=ledger.eligible(db,item["model"])
        if not allowed or observation.warmup(doc,cut)!=window:
            _finish(rid,"blocked",dict(reason="前瞻暖機或模型狀態不符。"))
            return
    actual=dict(start=window.get("start") or span["start"],end=span["end"])
    for s in p["symbols"]:
        if p["source"]=="csv" and s not in available:
            return
        try:
            raw=available[s].read_bytes() if p["source"]=="csv" else None
            bars,rec=sources.market(s,p["source"],start=actual["start"],end=actual["end"],upload=raw)
            if window.get("include_sealed_tail"):
                old,receipt=sources.market(s,p["source"],start=p["start"],end=p["end"],upload=raw)
                if receipt["fingerprint"]!=doc["assignment"]["selection"]["signatures"][s]:
                    _finish(rid,"blocked",dict(reason="歷史暖機段的資料已修訂。"))
                    return
                take=max(0,504-window["n"])
                unique=old.index.normalize().unique()
                if take and len(unique):
                    bars=pd.concat([old.loc[unique[-min(take,len(unique))]:],bars])
            context[s]=bars
            bars=bars.loc[span["start"]:span["end"]]
            if bars.empty or sources._quality(bars,days[0],days[target-1])["coverage"]<judge.RULES["min_coverage"]:
                return
        except ValueError:
            return
        if rec["coverage"]<judge.RULES["min_coverage"]:
            return
        frames[s]=bars
    with store.connect(True) as db:
        if store.control(db)["intent"]!="run":
            return
        if not db.execute("UPDATE cr_forward SET status='opening' WHERE run=? AND status='waiting'",(rid,)).rowcount:
            return
    try:
        journal.register(rid,p["symbols"],actual,"forward",doc["seal"])
        code=journal.read_file(doc,f"program-v{v+1}.py").decode()
        prepared={s:signals.prepare(f,p) for s,f in frames.items()}
        if item.get("model"):
            prepared=observation.project(doc,item,context,prepared)
        out=portfolio.run(prepared,signals.execute(code,prepared),p)
        _finish(rid,"observed",dict(span=span,warmup=window,metrics=out["metrics"],curve=out["curve"],version=v+1),doc)
    except (OSError,ValueError,RuntimeError,KeyError):
        _finish(rid,"blocked",dict(span=span,reason="樣本已使用、資料或程式核對失敗，不重新測試。"))


def _finish(rid,state,body,doc=None):
    with store.connect(True) as db:
        if state=="observed" and doc:
            from ..quant_science import ledger
            ledger.observe(db,doc,body)
        db.execute("UPDATE cr_forward SET status=?,body=?,at=? WHERE run=?",
                   (state,store.encode(body),store.now(),rid))
        store.log(db,"forward","已記錄前瞻觀察狀態，無任何交易權限。",rid)
