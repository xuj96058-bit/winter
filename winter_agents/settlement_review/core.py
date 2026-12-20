"""Read-only accounting inputs. Only the exact signed development rows can be reused."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import date
import hashlib
import json
from pathlib import Path
import sqlite3

import numpy as np
import pandas as pd

from ..alpha_lab import hub,identity,protocol,registry,service,validation
from ..alpha_lab.hub_io import Snapshot
from ..alpha_lab.phase10 import artifacts,design,source
from ..continuous import samples

KIND="settlement_review"
VERSION="settlement-review-1"
CASES=("base","fixed","double","thin","delay","10x")


def engine_hash():
    files={p.name:hashlib.sha256(p.read_bytes()).hexdigest()
           for p in sorted(Path(__file__).parent.glob("*.py")) if p.name!="console.py"}
    return protocol.digest(dict(phase10=design.engine_hash(),supplement=files))


def check_source(doc,request):
    """No inheritance from a validation run, another audit or a partially saved run."""
    reg=doc.get("registration",{})
    if (doc.get("kind")!=design.KIND or doc.get("version")!=design.VERSION or doc.get("state")!="completed"
            or doc.get("research_only") is not True or doc.get("execution_authorized") is not False
            or doc.get("cloud") is not False or doc.get("independent_release") is not False
            or doc.get("validated_by") or reg.get("id")!=doc.get("id") or doc.get("protocol_hash")!=protocol.digest(reg)
            or doc.get("engine")!=design.engine_hash() or doc.get("config")!=reg.get("config")
            or doc["config"]!=design.checked(doc["config"])
            or reg["selection"]["selection"]!=protocol.digest(reg["names"])
            or doc["coverage"]["selection"]!=reg["selection"]["selection"]):
        raise ValueError("僅可核對相同引擎、已完整結案的 Phase 10 開發紀錄。")
    eligible=set(reg["names"])-set(reg["witness"])
    if type(request) is not list or len(request)>16:
        raise ValueError("單次最多核對 16 個指定缺口。")
    seen=set()
    for row in request:
        if (type(row) is not list or len(row)!=2 or not all(type(x) is str for x in row)
                or row[0] not in eligible or row[1] not in doc["days"] or tuple(row) in seen):
            raise ValueError("補充資料必須屬於原開發股票與交易日期，不能包含跨股組或重複日期。")
        seen.add(tuple(row))


def use_boundary(doc,root):
    """Verify current protected roles and original ownership before reading price or feature rows."""
    cfg=doc["config"]
    reg=doc["registration"]
    cal=design.calendar(root,cfg)
    lo=reg["selection"]["protected_from"]
    if (cal[cfg["train_days"]:]!=doc["days"] or hub.warmup_start(root,cal[0],protocol.WARMUP)!=lo
            or hub.inventory(root)["version"]!=doc["coverage"]["version"]):
        raise ValueError("歷史數據或交易日曆與原紀錄不同。")
    aliases=identity.aliases(root,lo,cal[-1])
    required={key for k in reg["names"] for key in identity.keys(k,aliases)}
    with closing(sqlite3.connect(service._ledger().as_uri()+"?mode=ro",uri=True)) as con:
        con.row_factory=sqlite3.Row
        data=samples.rows(con)
        reserved={x[0] for x in con.execute("SELECT symbol FROM a3_external WHERE run=? AND role='alpha_dev' AND lo=? AND hi=?",
                                             (doc["id"],lo,cal[-1]))}
    if required!=reserved or len(required)!=doc["coverage"]["conflict_keys"]:
        raise ValueError("原用途紀錄不完整，停止核對。")
    for row in data:
        if row["role"] in protocol.ALLOW or row["hi"]<lo or row["lo"]>cal[-1]:continue
        symbol=protocol._key(row["symbol"])
        if symbol and identity.keys(symbol,aliases)&required:
            raise ValueError("歷史用途已與保留樣本重疊。")
    return cal


def normalize_plan(doc,raw):
    if type(raw) is not bytes or len(raw)>128000:
        raise ValueError("請提供完整的補充核對方案。")
    data=json.loads(raw.decode("utf-8"))
    safety=dict(kind=KIND,research_only=True,execution_authorized=False,post_hoc=True,cloud=False,
                model_fitting=False,independent_release=False,promotion_allowed=False)
    if not isinstance(data,dict) or any(data.get(k)!=v if type(v) is str else data.get(k) is not v for k,v in safety.items()):
        raise ValueError("補充核對方案缺少研究限制。")
    studies=data.get("studies")
    if not isinstance(studies,dict):raise ValueError("未指定原研究。")
    matches=[(k,v) for k,v in studies.items() if isinstance(v,dict) and v.get("id")==doc["id"]]
    if len(matches)!=1:raise ValueError("原研究與補充核對方案不一致。")
    key,item=matches[0]
    if (key!=doc["gate"]["study"] or item.get("role")!=key
            or item.get("selection")!=doc["coverage"]["selection"]
            or item.get("signature")!=doc["signature"] or item.get("protocol_hash")!=doc["protocol_hash"]):
        raise ValueError("原研究的股票清單或紀錄指紋不符。")
    req=item.get("requests")
    check_source(doc,req)
    return dict(study=key,requests=req,plan_sha256=hashlib.sha256(raw).hexdigest(),
                source=doc["id"],source_hash=doc["signature"],protocol_hash=doc["protocol_hash"],
                engine=engine_hash(),version=VERSION,**safety)


def rebuild(doc,req,tick):
    """Keep signal inputs as recorded. The completed close never reaches the scoring matrix."""
    from . import quote_check
    root=service.market_root()
    reg=doc["registration"]
    cal=use_boundary(doc,root)
    cfg=doc["config"]
    panel,events,fx,basic,coverage=source.inputs(root,cfg,cal,reg["selection"],reg["names"],
                                               doc["coverage"]["version"],tick)
    for k in ("event_signature","comparison_signature","selection","label_audit","raw_quote","version","tables"):
        if protocol.encode(coverage[k])!=protocol.encode(doc["coverage"][k]):
            raise ValueError("原始候選、價格、特徵或時鐘無法重建。")
    witness=reg["witness"]
    cv=validation.calendar(events,fx,basic,cfg["train_days"],cfg["folds"],witness)
    fold=pd.Series(cv.fold,index=events.index,name="fold")
    if not np.array_equal((fold>0).to_numpy(),events.day.isin(pd.to_datetime(doc["days"])).to_numpy()):
        raise ValueError("重播時鐘和原始向前分段不一致。")
    src=Snapshot(root,tick)
    if src.version!=doc["coverage"]["version"]:raise ValueError("補充來源版本不符合。")
    marked,changes=quote_check.apply_close(panel.copy(),src,req)
    if not panel.index.equals(marked.index) or not panel.columns.equals(marked.columns) or len(changes)!=len(req):
        raise ValueError("補充資料改變了面板大小。")
    keys=["close","high","low","volume","_quote"]
    if not panel.drop(columns=keys).equals(marked.drop(columns=keys)):
        raise ValueError("不得改動開盤價、成分標記或訊號。")
    changed=((panel[keys]!=marked[keys])&~(panel[keys].isna()&marked[keys].isna())).any(axis=1)
    allowed={(c["symbol"],c["day"]) for c in changes if c.get("applied") is True}
    actual=set(zip(panel.symbol[changed],panel.day[changed].dt.strftime("%Y-%m-%d")))
    if (allowed!=actual or not actual.issubset(set(map(tuple,req)))
            or panel.loc[changed,"close"].notna().any() or not np.isfinite(marked.loc[changed,keys].to_numpy()).all()):
        raise ValueError("收市修補範圍、可用日期或資料不符。")
    tape=(events,panel,marked,fold,witness,cfg)
    receipt=dict(quotes=changes,original_event=coverage["event_signature"],original_prices=coverage["raw_quote"]["digest"],
                 original_rows=len(events),changed_rows=int(changed.sum()),source_tables=src.used,unchanged_open=True,
                 no_new_symbol=True,unchanged_score_inputs=True)
    return tape,receipt


def failure_events(book,days,cfg,panel=None):
    """The first missing close may predate a failed sale. Keep both dates separate."""
    reasons=Counter()
    rows=[]
    for x in book["orders"]:
        if not x["filled"]:
            reasons.update(x["reasons"])
            rows.append(dict(symbol=x["symbol"],day=x["day"],side=x["side"],reasons=x["reasons"]))
    missing=[]
    if panel is not None and book["stale_marks"]:
        problem=panel.loc[~np.isfinite(panel.close)|(panel.close<=0),["day","symbol"]]
        bad=set(zip(problem.symbol,problem.day.dt.strftime("%Y-%m-%d")))
        for t in book["ledger"]:
            start=t["start"]//100-cfg["train_days"]
            stop=(t["finish"]//100-cfg["train_days"]) if t["finish"] is not None else len(days)
            if not 0<=start<=stop<=len(days):raise ValueError("持倉超出核對時段。")
            invalid=[day for day in days[start:stop] if (t["symbol"],day) in bad]
            if invalid:
                missing.append(dict(symbol=t["symbol"],first=invalid[0],last=invalid[-1],count=len(invalid)))
        if sum(x["count"] for x in missing)!=book["stale_marks"]:
            raise ValueError("持倉缺價日無法由原面板重現。")
    gap_days=[x["first"] for x in missing]+[x["day"] for x in rows if
              any(v in ("missing_entry","missing_exit","missing_liquidity","price_basis_mismatch") for v in x["reasons"])]
    return dict(earliest=min(gap_days,default=None),orders=rows,missing_marks=missing,
                unclosed=book["unresolved"],stale_marks=book["stale_marks"],counts=dict(reasons))


def run_model(doc,tape,model,tick):
    from . import ranking,replay
    results={}
    evidence={}
    first=[]
    count=0
    for arm in design.ACTIONS:
        tick()
        book=artifacts.load(doc["id"],model,arm)
        if doc["results"][model]["accounts"][arm]["intent_digest"]!=protocol.digest(book["decisions"]):
            raise ValueError("原帳戶委託指紋不符。")
        evidence[arm]={}
        for key in CASES:
            b=book if key=="base" else book["scenarios"][key]
            issue=failure_events(b,doc["days"],doc["config"],None if tape is None else tape[1])
            if key=="base" and arm in "ACD" and issue["earliest"]:
                first.append(issue["earliest"])
            if issue["orders"] or issue["missing_marks"]:evidence[arm][key]=issue
        if tape is not None:
            result=replay.compare(*tape,book,tick=tick)
            if not result["original_verified"] or set(result["cases"])!=set(CASES):
                raise ValueError("原意圖或壓力情境未能全部核對。")
            results[arm]=result
            count+=2*len(CASES)
    report=artifacts.load(doc["id"],model,"ranking")
    if doc["results"][model]["scores_sha256"]!=report["models"]["ordinary_score_sha256"]:
        raise ValueError("原有模型與排名附件不相符。")
    checks=ranking.summary(report,doc["config"],doc["days"],first_failure=min(first,default=None))
    # Count every scheduled descriptive family including offsets, without adding candidates to the old gate.
    attempts=dict(replay=count,weights=4*2*3,offsets=(doc["config"]["horizon"]+1)*(2*3+1),rank=1)
    return dict(replay=results,problems=evidence,ranking=checks,counts=attempts,trials=sum(attempts.values()))
