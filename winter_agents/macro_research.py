"""Scheduled research for the macro paper account. The paper book owns every fill."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import math
import os
import re
import sqlite3
from threading import Lock
from time import monotonic
from uuid import uuid4

from . import macro_research_model as model_api, research_budget, vibe_paper_desk as desk
from .news_signal_auto import _machine_lock
from .paid_calls import job_scope

SUPPORTED_MODELS = frozenset(model_api.RATES)
_connections = {}
_rejected = set()
_lease_lock = Lock()
_SCHEMA = """
CREATE TABLE IF NOT EXISTS macro_runs(
 id TEXT PRIMARY KEY, account_id TEXT NOT NULL, epoch TEXT NOT NULL, created_at TEXT NOT NULL,
 done INTEGER NOT NULL, report TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS macro_run_history ON macro_runs(account_id,created_at DESC);
CREATE TABLE IF NOT EXISTS macro_reviewed(account_id TEXT, evidence_id TEXT, PRIMARY KEY(account_id,evidence_id));
CREATE TABLE IF NOT EXISTS macro_status(account_id TEXT PRIMARY KEY, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS macro_decisions(
 account_id TEXT NOT NULL, at TEXT NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL,
 PRIMARY KEY(account_id,at,state,reason));
"""


def is_investat_credential(value):
    return isinstance(value, str) and value.strip().startswith("ift_")


def set_connection(session_id, provider, model, key, *, investat_token=""):
    """Renew/revoke only the named Winter session; no credentials are persisted."""
    if not isinstance(session_id,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",session_id):
        raise ValueError("invalid_session")
    with _lease_lock:
        cloud_key = key if provider == "openai" and isinstance(model,str) and model in SUPPORTED_MODELS else ""
        for value in (cloud_key, investat_token):
            if not isinstance(value,str) or len(value) > 4096 or any(not 33 <= ord(c) <= 126 for c in value):
                raise ValueError("invalid_connection")
        # A news credential must never be used against the model provider.
        if is_investat_credential(cloud_key) or (cloud_key and cloud_key == investat_token):
            cloud_key = ""
        _connections.pop(session_id,None)
        if cloud_key or investat_token:
            _connections[session_id] = (monotonic()+180, model, cloud_key, investat_token)
        _prune()


def _prune():
    for session_id in [s for s,c in _connections.items() if c[0] <= monotonic()]:
        del _connections[session_id]


def _connection(*, allow_background=False):
    """Only forward paper research can opt into a background mandate. Never history jobs."""
    with _lease_lock:
        _prune()
        current = max((c for c in _connections.values() if c[2] and _identity(c[1], c[2]) not in _rejected),
                      key=lambda c:c[0],default=None)
        if current:
            return current[1:3]
    if allow_background:
        from . import background_mandate
        grant = background_mandate.connection()
        if grant:
            model, key = grant
            if model in SUPPORTED_MODELS and key and not is_investat_credential(key):
                with _lease_lock:
                    if _identity(model, key) not in _rejected:
                        return model, key
    return None


def _identity(model, credential):
    # Process-local only. A session renewal must not restart a rejected key.
    from hashlib import sha256
    return model, sha256(credential.encode()).digest()


def investat_connection():
    with _lease_lock:
        _prune()
        current = max((c for c in _connections.values() if c[3]), key=lambda c:c[0], default=None)
        return current[3] if current else None


def _path():
    return desk._db().with_name("macro_research.sqlite3")


def _json(value):
    return json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(",",":"))


def _stamp(value):
    moment = datetime.fromisoformat(value) if isinstance(value,str) else value
    if moment.utcoffset() is None:
        raise ValueError("timezone_required")
    return moment.astimezone(timezone.utc)


def _now():
    return _stamp(desk._now())


def _epoch(record):
    return record.get("resume_at") or record.get("authorized_at")


def _public(run):
    return {k:v for k,v in run.items() if k in {"id","created_at","stage","model","idea","strategy","risk","reason","authentication_error",
                                                "receipts","market","plan_id","evidence","updates","expires_at","charged_upper_usd"}}


def status(account_id):
    result = dict(state="waiting_cloud",reason="awaiting_winter_session",model=None,updated_at=None,next_at=None,reports=[])
    path = _path()
    if not path.is_file():
        return result
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=10)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='macro_status'").fetchone():
            return result
        row = db.execute("SELECT result FROM macro_status WHERE account_id=?",(account_id,)).fetchone()
        if row:
            result.update(json.loads(row[0]))
        result["reports"] = [_public(json.loads(row[0])) for row in db.execute(
            "SELECT report FROM macro_runs WHERE account_id=? ORDER BY created_at DESC LIMIT 12",(account_id,))]
    return result


def _set_status(db, key, state, reason, *, next_at=None, model=None):
    payload = dict(state=state, reason=reason, updated_at=_now().isoformat(),
                   next_at=next_at.isoformat() if next_at else None, model=model)
    db.execute("INSERT OR REPLACE INTO macro_status VALUES(?,?)",(key,_json(payload)))
    # Keep a compact, credential-free history even when a later successful poll
    # overwrites the current status. Repeated polls in the same minute coalesce.
    at = _stamp(payload["updated_at"]).replace(second=0, microsecond=0).isoformat()
    db.execute("INSERT OR IGNORE INTO macro_decisions VALUES(?,?,?,?)", (key,at,state,reason))
    db.commit()
    return payload


def _save(db, run, stage, *, done=False, reason=None):
    run.update(stage=stage,reason=reason)
    db.execute("INSERT OR REPLACE INTO macro_runs VALUES(?,?,?,?,?,?)",
               (run["id"],run["account_id"],run["epoch"],run["created_at"],int(done),_json(run)))
    db.commit()


def _batch(db, record, news_db, now):
    from . import macro_news
    key, epoch = record["id"], _epoch(record)
    row = db.execute("SELECT report FROM macro_runs WHERE account_id=? AND done=0 ORDER BY created_at DESC LIMIT 1",
                     (key,)).fetchone()
    if row:
        run = json.loads(row[0])
        if (run["epoch"] == epoch and run.get("entry_epoch","initial") == record.get("entry_epoch","initial")
                and _stamp(run["created_at"]) >= now-timedelta(hours=24)):
            return run, None
        _save(db,run,"closed",done=True,reason="previous_activation_or_stale")
    last = db.execute("SELECT created_at FROM macro_runs WHERE account_id=? AND epoch=? ORDER BY created_at DESC LIMIT 1",
                      (key,epoch)).fetchone()
    if last and (next_at := _stamp(last[0])+timedelta(hours=1)) > now:
        return None, _set_status(db,key,"watching","next_news_review",next_at=next_at)
    if not _connection(allow_background=True):
        return None, _set_status(db,key,"waiting_cloud","awaiting_winter_session")
    rows = macro_news.evidence(news_db,as_of=now,limit=100)
    if not rows:
        return None, _set_status(db,key,"waiting_news","no_current_evidence")
    ids = [r["id"] for r in rows]
    reviewed = {r[0] for r in db.execute(
        "SELECT evidence_id FROM macro_reviewed WHERE account_id=? AND evidence_id IN(SELECT value FROM json_each(?))",
        (key,_json(ids)))}
    fresh = [r for r in rows if r["id"] not in reviewed]
    if not fresh:
        return None, _set_status(db,key,"waiting_news","no_new_evidence_versions")
    # Retain the precise receipt, including a short verbatim excerpt, with the research.
    evidence = []
    for item in fresh[:16]:
        row = {k:item.get(k) for k in ("id","provider","source_id","publisher","title","url","published_at","available_at",
                                       "processed_at","event_type","quote","field","offset","symbols","content_scope")}
        row["quote"] = str(row["quote"] or "")[:1400]
        evidence.append(row)
    run = dict(id="MR-"+uuid4().hex, account_id=key, epoch=epoch, created_at=now.isoformat(),
               entry_epoch=record.get("entry_epoch","initial"),
               evidence=evidence, model=None, receipts=[], charged_upper_usd=0., failures=0)
    db.executemany("INSERT OR IGNORE INTO macro_reviewed VALUES(?,?)",[(key,r["id"]) for r in evidence])
    _save(db,run,"research")
    return run, None


def _account(record):
    account = record["account"]
    plans = record.get("macro_plans",[])
    open_theses = [{"symbol":p["symbol"],"thesis":p["thesis"][:950],"entered_at":p.get("opened_at"),
                    "entry_price":p.get("entry_price"),"take_profit":p["take_profit"],"stop_loss":p["stop_loss"]}
                   for p in plans if p["status"]=="open" and p["symbol"] in account["positions"]]
    return dict(positions=account["positions"],open_theses=open_theses,
                pending=[{"symbol":p["symbol"],"side":p["side"]} for p in plans if p["status"]=="pending"])


def _delay(db, run, stage, state, reason, minutes):
    until = _now()+timedelta(minutes=minutes)
    run["retry_at"] = until.isoformat()
    _save(db,run,stage,reason=reason)
    return _set_status(db,run["account_id"],state,reason,next_at=until,model=run.get("model"))


def _end(db, run, state, reason):
    _save(db,run,"closed",done=True,reason=reason)
    return _set_status(db,run["account_id"],state,reason,model=run.get("model"))


def _call(db, record, run, stage, context):
    key = record["id"]
    current = desk.get(key)
    if (current["state"] != "active" or _epoch(current) != run["epoch"] or
            current.get("entry_epoch","initial") != run.get("entry_epoch","initial")):
        return None, _end(db,run,"paused","execution_switch_changed")
    connection = _connection(allow_background=True)
    if not connection:
        return None, _set_status(db,key,"waiting_cloud","awaiting_winter_session")
    model, credential = connection
    payload, ceiling = model_api.request(stage,model,credential,context)
    cap = research_budget.task_limit()
    # The general chat transport can also run standalone without a Winter ledger.
    # Automated research must never enter that unmetered mode.
    if (not os.environ.get("WINTER_BUDGET_DB") or not 0 < research_budget.DAILY_LIMIT_USD <= 5.0
            or run["charged_upper_usd"] + ceiling > cap):
        return None, _delay(db,run,stage,"waiting_budget","winter_task_budget",5)
    run.pop("authentication_error", None)
    run.update(model=model,charged_upper_usd=run["charged_upper_usd"]+ceiling)
    # Reserve before sending. A restart during a paid call cannot resend it.
    _save(db,run,"sending_"+stage)
    _set_status(db,key,"researching" if stage=="research" else "planning","cloud_request",model=model)
    try:
        with job_scope(run["id"]):
            answer, receipt = model_api.send(payload,credential)
    except Exception as exc:
        if getattr(exc, "budget_blocked", False):
            run["charged_upper_usd"] -= ceiling
            return None, _delay(db,run,stage,"waiting_budget","winter_task_budget",5)
        code = getattr(exc,"http_status",None)
        if code in (401,403,429):
            run["charged_upper_usd"] -= ceiling
            run["failures"] += 1
            # Store only a known authentication code. Provider error messages can echo keys.
            if code == 401 and getattr(exc, "provider_error_code", None) == "invalid_api_key":
                run["authentication_error"] = "invalid_api_key"
            if code in (401, 403):
                with _lease_lock:
                    _rejected.add(_identity(model, credential))
            elif run["failures"] >= 3:
                return None, _end(db,run,"review_failed","provider_http_429")
            return None, _delay(db,run,stage,"waiting_cloud","provider_http_"+str(code),min(60,5*run["failures"]))
        run["receipts"].append(dict(stage=stage,model=model,reservation_usd=ceiling,status="unconfirmed"))
        return None, _end(db,run,"review_failed","unconfirmed_or_invalid_response")
    charged = receipt.get("upper_usd",ceiling)
    run["charged_upper_usd"] = max(0.,run["charged_upper_usd"]-ceiling+charged)
    run["receipts"].append(dict(stage=stage,**receipt,reservation_usd=ceiling))
    run["failures"] = 0
    return answer,None


def _risk(strategy, quote, record, symbol):
    """Wider two-ATR stop. Related asset-class exposure reduces the requested weight."""
    from . import macro_paper
    if strategy["action"]=="sell":
        return dict(stop_loss=None,weight_pct=None,rule="exit_held_shares")
    atr = quote.get("atr14")
    if type(atr) not in (int,float) or not math.isfinite(atr) or atr<=0:
        raise ValueError("atr_unavailable")
    entry = strategy["entry_limit"]
    stop = round(entry-2.0*atr,4)
    if not 0 < stop < entry:
        raise ValueError("unpriceable_stop")
    def group(ticker):
        if ticker in {"TLT","IEF","SHY","LQD","HYG"}: return "fixed_income"
        if ticker in {"GLD","UUP"}: return ticker
        return "equity"
    book = record["account"]
    overlap = sum(q*book["marks"].get(s,0) for s,q in book["positions"].items() if group(s)==group(symbol))
    overlap_fraction = max(0.,min(1.,overlap / book["nav"])) if book["nav"] > 0 else 0.
    weight = min(macro_paper.MAX_WEIGHT_PCT*(1.-0.5*overlap_fraction),
                 macro_paper.MAX_STOP_RISK_PCT*entry/(entry-stop))
    return dict(stop_loss=stop,weight_pct=round(weight,4),atr14=atr,related_exposure_pct=round(overlap_fraction*100,3),
                rule="two_atr_stop_with_exposure_and_cash_sizing")


def _deliver(db, run):
    from . import macro_paper
    strategy, idea, risk = run["strategy"], run["idea"], run["risk"]
    sources = [r for r in run["evidence"] if r["id"] in idea["evidence_ids"]]
    try:
        plan = macro_paper.submit_plan(run["account_id"],idea_id=run["id"],symbol=idea["symbol"],side=strategy["action"],
            entry_epoch=run.get("entry_epoch","initial"),
            entry_limit=strategy["entry_limit"],take_profit=strategy["take_profit"] if strategy["action"]=="buy" else None,
            stop_loss=risk["stop_loss"],weight_pct=risk["weight_pct"],expires_at=run["expires_at"],epoch=run["epoch"],
            thesis=idea["thesis"]+"\n"+strategy["rationale"],evidence=sources)
    except ValueError:
        return _end(db,run,"watching","account_or_plan_constraint")
    run["plan_id"] = plan["id"]
    return _end(db,run,"plan_ready","paper_plan_registered")


def _advance(db, record, run, news_db):
    from . import macro_news, macro_paper
    key, stage = record["id"], run["stage"]
    if stage.startswith("sending_"):
        return _end(db,run,"review_failed","interrupted_provider_request")
    if run.get("retry_at") and _stamp(run["retry_at"]) > _now():
        return status(key)
    run.pop("retry_at",None)
    if stage!="delivery" and not _connection(allow_background=True):
        return _set_status(db,key,"waiting_cloud","awaiting_winter_session")
    # An offline or interrupted handoff must not trade on a retracted/superseded receipt.
    def current_evidence():
        rows = macro_news.evidence(news_db,as_of=_now(),limit=100)
        ids = {r["id"] for r in rows}
        required = run["idea"]["evidence_ids"] if run.get("idea") else [r["id"] for r in run["evidence"]]
        return rows if set(required) <= ids else None
    if current_evidence() is None:
        return _end(db,run,"watching","evidence_updated_or_expired")
    if stage=="delivery":
        return _deliver(db,run)
    account = _account(record)
    if stage=="research":
        context = dict(as_of=_now().isoformat(),evidence=run["evidence"],paper_positions=account,
                       universe=model_api.universe(run["evidence"],account["positions"]))
        result, waiting = _call(db,record,run,"research",context)
        if waiting:
            return waiting
        try:
            run["idea"] = model_api.validate_idea(result,context)
        except ValueError:
            return _end(db,run,"review_failed","invalid_research_receipt")
        if run["idea"]["action"]=="hold":
            return _end(db,run,"watching","research_hold")
        _save(db,run,"strategy")
    idea = run["idea"]
    try:
        quote = macro_paper.reference(idea["symbol"],now=_now())
    except (OSError,ValueError,KeyError,IndexError):
        return _delay(db,run,"strategy","waiting_market","latest_close_unavailable",10)
    latest = current_evidence()
    if latest is None:
        return _end(db,run,"watching","evidence_updated_or_expired")
    originals = {r["id"] for r in run["evidence"]}
    updates = [r for r in latest if r["id"] not in originals and r.get("available_at")
               and _stamp(r["available_at"])>_stamp(run["created_at"])][:8]
    run["updates"] = updates
    account = _account(desk.get(key))
    context = dict(as_of=_now().isoformat(),idea=idea,evidence=[r for r in run["evidence"] if r["id"] in idea["evidence_ids"]],
                   subsequent_events=updates,market_reference=quote,paper_account=account)
    result, waiting = _call(db,record,run,"strategy",context)
    if waiting:
        return waiting
    run["market"] = quote
    try:
        run["strategy"] = model_api.validate_strategy(result,quote,account["positions"].get(idea["symbol"],0))
    except ValueError:
        return _end(db,run,"review_failed","invalid_strategy_receipt")
    if result["action"]=="hold":
        return _end(db,run,"watching","strategy_hold")
    try:
        run["risk"] = _risk(result,quote,desk.get(key),idea["symbol"])
    except ValueError:
        return _end(db,run,"watching","risk_inputs_unavailable")
    run["expires_at"] = (_now()+timedelta(hours=result["valid_hours"])).isoformat()
    _save(db,run,"delivery")
    if current_evidence() is None:
        return _end(db,run,"watching","evidence_updated_or_expired")
    return _deliver(db,run)


def tick(account_id, news_db):
    """Run at most one new review per hour per activation, or advance the pending review."""
    record = desk.get(account_id)
    if record.get("strategy_kind")!="macro" or record["state"]!="active" or record.get("mode")!="forward_paper":
        return dict(state="paused",reason="inactive_account")
    path = _path()
    path.parent.mkdir(parents=True,exist_ok=True)
    with _machine_lock(path) as acquired:
        if not acquired:
            return status(account_id)
        with closing(sqlite3.connect(path,timeout=15)) as db:
            db.executescript(_SCHEMA)
            if record.get("entry_paused") and not record["account"]["positions"]:
                return _set_status(db,account_id,"watching","entries_paused")
            run, waiting = _batch(db,record,news_db,_now())
            return waiting or _advance(db,record,run,news_db)
