"""Daily, local-only observation for Winter. No broker or remote-data dependencies.

Each close is a single receipt. First settle yesterday's previously committed
target against today's open, then seal a new target. Late files can mark the
book and catch up data but never resurrect missed decisions. The local hash
chain detects accidental changes, not replacement of the workstation or clock.
"""
from __future__ import annotations

from bisect import bisect_right
from contextlib import contextmanager, closing
import csv
from datetime import datetime, time, timezone
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
import sqlite3
import zlib

import numpy as np
import pandas as pd

from . import quant_committee as committee, quant_forward as calendar, quant_replay as replay
from . import evidence_forward_cost as costs

KINDS = {k: v["title"] for k,v in committee.RULES.items()}
KINDS["external"] = "外部目標對照 · 原生／半倉／v0.4／新聞／全流程"
CONTROL = ("native","half","v04","news","full")
EXTERNAL = ("native","v04","news","full")
FIELDS = ("date","symbol","open","close","volume","dividend","split","halted","spread_bps",
          "open_volume","locate","borrow_bps","source","captured_utc")
BENCH = ("QQQ","SPY")
NY = calendar._NY
CAL = [x.isoformat() for x in calendar._DAYS]
ERRORS = (ValueError, ArithmeticError, OSError, sqlite3.Error, csv.Error, zlib.error)


def _now():
    return datetime.now(timezone.utc)


def _at(day, hour):
    return datetime.combine(datetime.fromisoformat(day).date(), time(hour), NY).astimezone(timezone.utc)


def _version():
    files = [Path(__file__), Path(costs.__file__)]
    return committee.digest(dict(protocol=committee.protocol(), dates=CAL, stresses=costs.SCENARIOS,
                                 files=[sha256(p.read_bytes().replace(b"\r\n",b"\n")).hexdigest() for p in files],
                                 pandas=pd.__version__, numpy=np.__version__))


def location(root):
    path=Path(root) / "data" / "evidence_forward"
    if not path.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError("觀察日誌位置超出工作區")
    return path


@contextmanager
def _db(root, write=False):
    path = location(root) / "ledger.sqlite3"
    if path.is_symlink() or not path.resolve().is_relative_to(location(root).resolve()):
        raise ValueError("觀察日誌檔案位置異常")
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    if not write and not path.exists():
        yield None
        return
    uri = path.resolve().as_uri() + ("?mode=rwc" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=20)) as db, db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if write:
            db.execute("""CREATE TABLE IF NOT EXISTS events(
                plan TEXT NOT NULL,n INTEGER NOT NULL,body BLOB NOT NULL,hash TEXT NOT NULL,
                PRIMARY KEY(plan,n))""")
            db.execute("CREATE TABLE IF NOT EXISTS heads(plan TEXT PRIMARY KEY,n INTEGER,hash TEXT)")
        if {r[0] for r in db.execute("SELECT DISTINCT plan FROM events")} != {
                r[0] for r in db.execute("SELECT plan FROM heads")}:
            raise ValueError("登記清單不完整")
        yield db


def _digest(key, n, last, body):
    return committee.digest([key,n,last,sha256(body).hexdigest()])


def _append(db, key, n, last, doc):
    blob = zlib.compress(committee.encode(doc))
    h = _digest(key,n,last,blob)
    db.execute("INSERT INTO events VALUES(?,?,?,?)", (key,n,blob,h))
    db.execute("INSERT OR REPLACE INTO heads VALUES(?,?,?)", (key,n,h))
    return h


def _read(db, key):
    if db is None:
        raise ValueError("未登記")
    events, last = [], ""
    for n,raw,h in db.execute("SELECT n,body,hash FROM events WHERE plan=? ORDER BY n",(key,)):
        if n != len(events) or _digest(key,n,last,raw) != h:
            raise ValueError("觀察日誌指紋不符")
        events.append(json.loads(zlib.decompress(raw)))
        last = h
    if not events or db.execute("SELECT n,hash FROM heads WHERE plan=?",(key,)).fetchone() != (len(events)-1,last):
        raise ValueError("日誌不完整或找不到登記")
    plan = events.pop(0)
    if committee.digest(plan) != key:
        raise ValueError("登記指紋不符")
    return plan,events,last


def register(root, kind, *, symbols=(), capital=20000., sessions=63, rates=None):
    """New diagnostic cohort, independent of legacy CSV settlement and real accounts."""
    if kind not in KINDS or type(sessions) is not int or sessions not in (63,126,252):
        raise ValueError("規則或交易日數不符")
    if type(capital) not in (int,float) or not 100 <= capital <= 1e9:
        raise ValueError("獨立模擬本金超出範圍")
    if kind == "external":
        if isinstance(symbols,str) or not all(re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}",s) for s in symbols):
            raise ValueError("外部投資池須使用美元市場代碼")
        universe = sorted(set(symbols) | set(BENCH))
        if len(universe) > 150:
            raise ValueError("外部對照限 150 個標的")
    else:
        universe = ["SPY","^VIX"] if kind == "vrp" else sorted(replay.archive.SYMBOLS)
    with _db(root,True) as db:
        now = _now()
        pos = bisect_right(CAL,now.astimezone(NY).date().isoformat())
        warm = 21 if kind == "external" else 300
        if pos < warm or pos+sessions >= len(CAL):
            raise ValueError("已核實交易日曆不足以涵蓋全期")
        days = CAL[pos:pos+sessions+1]
        for (old,) in db.execute("SELECT plan FROM heads"):
            existing,_,_ = _read(db,old)
            if existing["kind"] == kind and existing["days"][-1] >= days[0]:
                raise ValueError("同類規則已有重疊觀察期")
        plan = dict(kind=kind, version=_version(), created=now.isoformat(),
                    universe=universe, symbols=sorted(set(universe)|set(BENCH)),
                    warmup=CAL[pos-warm:pos], days=days, capital=capital, sessions=sessions,
                    groups=list(CONTROL if kind == "external" else ("strategy",))+list(BENCH),
                    rates=costs.settings(rates), scenarios=costs.SCENARIOS,
                    rule=committee.RULES.get(kind,{"source":"external_unverified","half":"native * 0.5"}),
                    primary="QQQ", scope="diagnostic_only", source_verified=False,
                    benchmarks={s:dict(target={s:1.},entry=days[1],rule="buy_and_hold") for s in BENCH},
                    execution_authorized=False, promotion_authorized=False,
                    policy="NY 17:00 to next session 09:00 exclusive. Mark to close. No terminal exit. Cash interest 0.")
        key = committee.digest(plan)
        _append(db,key,0,"",plan)
        return key


def _status(key, plan, events, h):
    now = _now()
    i,days = len(events),plan["days"]
    day = days[i] if i < len(days) else None
    deadline = _at(days[i+1],9) if i < len(days)-1 else None
    overdue = sum(now>=_at(d,9) for d in days[i+1:])
    state = ("complete" if not day else "late" if overdue else "waiting" if now < _at(day,17)
             else "final_mark" if not deadline else "ready")
    return dict(id=key,plan=plan,head=h,next_day=day,status=state,overdue=overdue,
                deadline=deadline.isoformat() if deadline else None,
                missed=sum(e["status"]=="missed" for e in events),
                settled=max(i-1,0), frozen_version_matches=plan["version"]==_version())


def plans(root):
    with _db(root) as db:
        if db is None:
            return []
        return [_status(k,*_read(db,k)) for (k,) in db.execute("SELECT plan FROM heads ORDER BY rowid DESC")]


def _fields(plan):
    return FIELDS + (EXTERNAL if plan["kind"]=="external" else ())


def _expected(plan, i):
    if i >= len(plan["days"]):
        raise ValueError("觀察期已完成")
    return (plan["warmup"] if i==0 else []) + [plan["days"][i]]


def template(root, key):
    with _db(root) as db:
        plan,events,_ = _read(db,key)
    out = StringIO(newline="")
    writer = csv.DictWriter(out,fieldnames=_fields(plan))
    writer.writeheader()
    for day in _expected(plan,len(events)):
        for s in plan["symbols"]:
            writer.writerow(dict(date=day,symbol=s,split=1,dividend=0,halted=0,volume=0 if s=="^VIX" else ""))
    return out.getvalue().encode("utf-8-sig")


def _number(raw, lo, hi, optional=False):
    if optional and raw == "":
        return None
    if not isinstance(raw,str) or len(raw)>40 or not re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[Ee][+-]?\d+)?",raw):
        raise ValueError("缺失數字或格式錯誤")
    value = float(raw)
    if not lo<=value<=hi:
        raise ValueError("數字超出範圍")
    return value


def _parse(plan,i,raw,now):
    days = _expected(plan,i)
    if now < _at(days[-1],17):
        raise ValueError("須待當日紐約時間 17:00 才能鎖定")
    if type(raw) is not bytes or not 0<len(raw)<=12*1024**2:
        raise ValueError("請使用 12 MiB 以內的 UTF-8 CSV")
    reader = csv.DictReader(StringIO(raw.decode("utf-8-sig"),newline=""),strict=True)
    if tuple(reader.fieldnames or ()) != _fields(plan):
        raise ValueError("請保留原範本欄名及次序")
    rows = {day:{} for day in days}
    for line,r in enumerate(reader,2):
        s,d = r["symbol"],r["date"]
        if (None in r or None in r.values() or s not in plan["symbols"] or d not in rows or s in rows[d]):
            raise ValueError(f"第 {line} 列的日期、標的、重複值或欄數錯誤")
        try:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,63}",r["source"]) or re.search(
                    r"(?i)sk-|bearer|api.key|token",r["source"]):
                raise ValueError("source 只填公開資料商簡稱，不可填網址或密鑰")
            try:
                stamp = datetime.fromisoformat(r["captured_utc"].replace("Z","+00:00"))
            except ValueError:
                raise ValueError("擷取時間格式不符") from None
            if not r["captured_utc"].endswith(("Z","+00:00")) or not _at(d,16)<=stamp<=now:
                raise ValueError("擷取時間須為收盤後且不可在未來")
            q = dict(open=_number(r["open"],.000001,1e8), close=_number(r["close"],.000001,1e8),
                     volume=_number(r["volume"],0,1e13), dividend=_number(r["dividend"],0,1e7),
                     split=_number(r["split"],.001,1000), halted=r["halted"]=="1",
                     spread_bps=_number(r["spread_bps"],0,5000,True),
                     open_volume=_number(r["open_volume"],0,1e13,True),
                     locate=_number(r["locate"],0,1e13,True),
                     borrow_bps=_number(r["borrow_bps"],0,1e5,True),
                     captured_utc=stamp.isoformat(), source=r["source"])
            if r["halted"] not in ("0","1") or (q["open_volume"] or 0)>q["volume"]:
                raise ValueError("停牌欄或開盤成交量錯誤")
            if s=="^VIX" and (q["dividend"] or q["split"]!=1):
                raise ValueError("指數不可含股息或拆股")
            if s!="^VIX" and not q["volume"] and not q["halted"]:
                raise ValueError("無成交日須明示停牌")
            if plan["kind"]=="external":
                q["targets"] = {name:_number(r[name],-1,1,True) for name in EXTERNAL}
                if (d!=days[-1] or i==plan["sessions"]) and any(r[name] for name in EXTERNAL):
                    raise ValueError("預熱或末次結算日不可提交決策")
        except ValueError as exc:
            raise ValueError(f"第 {line} 列 {d} {s}：{exc}") from None
        rows[d][s]=q
    if any(set(x)!=set(plan["symbols"]) for x in rows.values()):
        raise ValueError("缺少預熱或交易日行情，須逐股齊備")
    return rows


def _features(history,plan):
    # Raw quotes. Convert distributions and splits causally to a total-return
    # signal. For capacity use strictly lagged shares in today's split units.
    days = sorted(history)
    frames = {k:pd.DataFrame([{s:history[d][s][k] for s in plan["symbols"]} for d in days],
                              index=pd.to_datetime(days)) for k in ("close","split","dividend","volume")}
    close,split,div,vol = frames.values()
    ratio = split*(close+div)/close.shift()
    if ((ratio.iloc[1:]<.2)|(ratio.iloc[1:]>5)).any().any():
        raise ValueError("異常隔夜跳動，請核對未復權價格和拆股")
    returns = ratio.iloc[-21:-1].sub(1)
    units = split.cumprod()
    adv = (vol/units).iloc[-21:-1].mean()*units.iloc[-1]
    sigma = returns.std(ddof=1)
    prev = close.iloc[-2]/split.iloc[-1]
    tape = {s:dict(q, prev=float(prev[s]), adv=float(adv[s]), sigma=float(sigma[s]))
            for s,q in sorted(history[days[-1]].items()) if s!="^VIX"}
    ratio.iloc[0] = close.iloc[0]
    signals = ratio.cumprod()
    if "^VIX" in signals:
        signals["^VIX"] = close["^VIX"]
    if not np.isfinite(signals.to_numpy()).all() or not np.isfinite(sigma.to_numpy()).all():
        raise ValueError("行情無法計算")
    return tape,signals


def _decision(plan,i,tape,signals):
    targets, reasons = {}, {}
    for s in BENCH:
        targets[s] = {s:1.} if i==0 else None
        reasons[s] = "buy_and_hold" if i==0 else "hold"
    if plan["kind"]=="external":
        for k in EXTERNAL:
            values = {s:q["targets"][k] for s,q in tape.items()}
            blanks = sum(v is None for v in values.values())
            if blanks and blanks != len(values):
                raise ValueError(k+" 權重須全部填妥或全留空")
            if not blanks and sum(map(abs,values.values()))>1.000001:
                raise ValueError(k+" 總曝險超過 100%")
            targets[k] = None if blanks else values
            reasons[k] = "missing_external" if blanks else "external_unverified"
        targets["half"] = None if targets["native"] is None else {k:v*.5 for k,v in targets["native"].items()}
        reasons["half"] = "missing_external" if targets["half"] is None else "half_native"
    else:
        kind = plan["kind"]
        due = replay.scheduled(kind,pd.to_datetime(plan["days"][i:i+2]))[-1]
        if due:
            weights = replay.targets(kind,signals[plan["universe"]]).iloc[-1]
            targets["strategy"] = {s:float(v) for s,v in weights.items() if s!="^VIX"}
            reasons["strategy"] = "rebalance" if weights.abs().sum() else "target_cash"
        else:
            targets["strategy"],reasons["strategy"] = None,"scheduled_hold"
    return targets,reasons


def _settle(plan,events,tape):
    if not events:
        return {}
    settled = {}
    for group in plan["groups"]:
        settled[group] = {}
        for scenario,spec in plan["scenarios"].items():
            offset = 1 + spec.get("delay",0)
            decision = events[-offset] if len(events)>=offset else None
            # Passive controls are precommitted at registration. Missing the
            # first active decision cannot convert the benchmark to all cash.
            if group in BENCH:
                target = plan["benchmarks"][group]["target"] if len(events)==offset else None
            else:
                target = decision["targets"].get(group) if decision else None
            book = (events[-1]["settled"][group][scenario]["book"] if len(events)>1
                    else costs.initial(plan["capital"]*spec.get("scale",1)))
            record = costs.advance(book,target,tape,plan["rates"],scenario)
            legs=record["legs"]
            record["proxy_fills"]=sum(bool(x["filled"]) and (x["estimated_spread"] or x["missing_open_volume"])
                                      for x in legs.values())
            record["borrow_fallbacks"]=sum(x["fallback_borrow"] for x in legs.values())
            record["blocked_locates"]=sum("locate" in x["reasons"] for x in legs.values())
            if scenario!="base":
                # Keep full per-leg detail on the primary book. A year of 150
                # symbols × seven books × six cases would otherwise exceed RAM.
                record["leg_pnl"]={s:x["net_pnl"] for s,x in legs.items()}
                record["legs_sha256"]=committee.digest(legs)
                record.pop("legs")
            record["decision_day"] = decision["day"] if decision else None
            if group in BENCH:
                record["precommitted_at"] = plan["created"]
            settled[group][scenario] = record
    return settled


def submit(root,key,raw):
    """Process precisely the next session. Time is never an input from the caller."""
    with _db(root,True) as db:
        plan,events,last = _read(db,key)
        if plan["version"]!=_version():
            raise ValueError("凍結版本不符，請用登記時的版本續跑")
        i = len(events)
        now = _now()
        if now<datetime.fromisoformat(events[-1]["sealed"] if events else plan["created"]):
            raise ValueError("本機時間倒退")
        rows = _parse(plan,i,raw,now)
        day = plan["days"][i]
        history = {d:x for e in events for d,x in e["rows"].items()}
        history.update(rows)
        tape,signals = _features(history,plan)
        settled = _settle(plan,events,tape)
        final = i==plan["sessions"]
        late = not final and now>=_at(plan["days"][i+1],9)
        targets,reasons = ({},{}) if final or late else _decision(plan,i,tape,signals)
        stamp = _now()
        if stamp < now:
            raise ValueError("本機時間倒退")
        if not final and stamp>=_at(plan["days"][i+1],9):
            late = True
            targets,reasons = {},{name:"missed" for name in plan["groups"]}
        status = "final_mark" if final else "missed" if late else "sealed"
        event = dict(day=day,sealed=stamp.isoformat(),status=status,rows=rows,settled=settled,
                     targets=targets,reasons=reasons,input_sha256=sha256(raw).hexdigest(),
                     previous_hash=last,execution_authorized=False)
        head = _append(db,key,i+1,last,event)
        if status=="sealed" and _now()>=_at(plan["days"][i+1],9):
            # Do not allow an unusually slow write to cross the cutoff.
            raise ValueError("寫入時已超過截止，請以補錄方式重新提交")
        return dict(day=day,status=status,head=head)


def ingest_inbox(root):
    """Idempotent offline poll. Never watches or calls a market / broker API."""
    result = dict(processed=0,waiting=0,errors=[],overdue=0)
    try:
        current = plans(root)
    except ERRORS as e:
        result["errors"].append(type(e).__name__)
        return result
    for item in current:
        if item["status"]=="complete":
            continue
        key,plan = item["id"],item["plan"]
        i = plan["days"].index(item["next_day"])
        for day in plan["days"][i:]:
            path = location(root)/"inbox"/key/(day+".csv")
            try:
                if _now()<_at(day,17) or not path.is_file():
                    result["waiting"]+=1
                    break
                if path.stat().st_size>12*1024**2 or not path.resolve().is_relative_to(location(root).resolve()):
                    raise ValueError("不支援的檔案大小或路徑")
                submit(root,key,path.read_bytes())
                result["processed"]+=1
                i+=1
            except ERRORS as exc:
                result["errors"].append(f"{key[:10]} {day} {type(exc).__name__}")
                break
        result["overdue"]+=sum(_now()>=_at(d,9) for d in plan["days"][i+1:])
    return result


def verify(root,key,*,expected_head=None):
    """Replay the committed prefix only. No current vendor data or new writes."""
    with _db(root) as db:
        plan,events,head = _read(db,key)
    if expected_head is not None and head!=expected_head:
        raise ValueError("日誌與覆核指定的指紋不符")
    if plan["version"]!=_version():
        raise ValueError("需要凍結的研究版本才能重播")
    history={}
    previous=datetime.fromisoformat(plan["created"])
    books=0
    for i,e in enumerate(events):
        stamp=datetime.fromisoformat(e["sealed"])
        day=plan["days"][i]
        if (e["day"]!=day or set(e["rows"])!=set(_expected(plan,i))
                or stamp<previous or stamp<_at(day,17)):
            raise ValueError(day+" 封存時間或行情窗口錯誤")
        history.update(e["rows"])
        tape,signals=_features(history,plan)
        if i==plan["sessions"]:
            status,targets,reasons="final_mark",{},{}
        elif stamp>=_at(plan["days"][i+1],9):
            status,targets,reasons="missed",{},{g:"missed" for g in plan["groups"]}
        else:
            status="sealed"
            targets,reasons=_decision(plan,i,tape,signals)
        if e["status"]!=status or targets!=e["targets"] or reasons!=e["reasons"]:
            raise ValueError(day+" 訊號或時限無法重現")
        result=_settle(plan,events[:i],tape)
        if committee.digest(result)!=committee.digest(e["settled"]):
            raise ValueError(day+" 成交或持倉無法重現")
        books+=sum(len(x) for x in result.values())
        previous=stamp
    return dict(head=head,events=len(events),books=books,verified=True,source_verified=False,
                execution_authorized=False)


def report(root,key,*,expected_head=None,include_events=False):
    with _db(root) as db:
        plan,events,h = _read(db,key)
    if expected_head is not None and h!=expected_head:
        raise ValueError("與外部保存的最新雜湊不符")
    out = _status(key,plan,events,h)
    out["journal"] = [{k:e[k] for k in ("day","status","sealed","targets","reasons","input_sha256")}
                      for e in events]
    out["curve"] = [dict(day=e["day"],**{g:v["base"]["book"]["nav"] for g,v in e["settled"].items()})
                    for e in events[1:]]
    out["metrics"] = {}
    if len(events)>1:
        for g in plan["groups"]:
            table = {}
            for scenario in plan["scenarios"]:
                series = [e["settled"][g][scenario] for e in events[1:]]
                benchmark = [e["settled"]["QQQ"][scenario] for e in events[1:]]
                record = costs.compare(series,benchmark,[e["day"] for e in events[1:]])
                record["missing_decisions"] = (0 if g in BENCH else sum(
                    e["reasons"].get(g) in ("missed","missing_external") for e in events[:-1]))
                for diagnostic in ("proxy_fills","borrow_fallbacks","blocked_locates"):
                    record[diagnostic] = sum(d[diagnostic] for d in series)
                table[scenario]=record
            out["metrics"][g]=table
    out["contrasts"] = {}
    if plan["kind"]=="external" and len(events)>1:
        for left,right in zip(("native","half","v04","news"),("half","v04","news","full")):
            a,b = (out["metrics"][x]["base"] for x in (left,right))
            complete = not (a["missing_decisions"] or b["missing_decisions"])
            out["contrasts"][right] = dict(reference=left,complete=complete,
                net_change_pp=b["return_pct"]-a["return_pct"] if complete else None,
                drawdown_change_pp=b["max_drawdown_pct"]-a["max_drawdown_pct"] if complete else None,
                cost_change_usd=sum(b["costs"].values())-sum(a["costs"].values()) if complete else None)
    if include_events:
        out["events"]=events
    out.update(execution_authorized=False,promotion_authorized=False,profitability_proven=False)
    return out
