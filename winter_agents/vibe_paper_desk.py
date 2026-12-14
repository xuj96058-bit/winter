"""Three-department, single-user local simulator. No brokerage API or live mode."""
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import sqlite3
import zlib
from uuid import uuid4
import math
import unicodedata
from . import a1, vibe_reports, vibe_paper_book as book, vibe_paper_risk as risk, vibe_paper_quotes as quotes

def _db():
    return a1.PRIVATE / "vibe_paper_desk.sqlite3"

def _now():
    return datetime.now(timezone.utc)

def _json(x):
    return json.dumps(x,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(",",":")).encode()

def _hash(x):
    return sha256(_json(x)).hexdigest()

def _pack(x):
    raw=_json(x)
    return zlib.compress(raw,3),sha256(raw).hexdigest()

def _unpack(row):
    if row is None:
        raise ValueError("找不到模擬紀錄。 / Paper record missing.")
    raw=zlib.decompress(row[0])
    if sha256(raw).hexdigest()!=row[1]:
        raise ValueError("模擬紀錄指紋不符。 / Paper record checksum mismatch.")
    return json.loads(raw)

@contextmanager
def _conn(write=False):
    p=_db(); p.parent.mkdir(parents=True,exist_ok=True)
    conn=sqlite3.connect(p,timeout=20)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS desks(id TEXT PRIMARY KEY, report TEXT, body BLOB NOT NULL, digest TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS plans(id TEXT PRIMARY KEY, body BLOB NOT NULL, digest TEXT NOT NULL)")
        if write: conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    finally:
        conn.close()

def _read(conn,key):
    r=_unpack(conn.execute("SELECT body,digest FROM desks WHERE id=?",(key,)).fetchone())
    if r["id"]!=key: raise ValueError("Account identity mismatch")
    _bind_agent(r)
    return r


def _bind_agent(record):
    """Each immutable strategy version has one executor across all of its ledgers."""
    version = record["candidate"]["id"]
    if not isinstance(version, str) or not version.startswith("PS-") or not version[3:]:
        raise ValueError("找不到策略版本。 / Missing strategy version.")
    expected = "EA-" + version[3:]
    if record.setdefault("agent_id", expected) != expected:
        raise ValueError("執行 Agent 與策略版本不符。 / Execution agent does not match the strategy version.")
    account = record.get("account") or {}
    if record.get("mode") == "forward_paper" and account.get("strategy_id") != version:
        raise ValueError("虛擬帳戶與策略版本不符。 / Virtual account does not match the strategy version.")
    return expected


def _agent_names(conn):
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_agent_names'").fetchone()
    return dict(conn.execute("SELECT agent_id,name FROM execution_agent_names")) if exists else {}


def _default_agent_name(record):
    return "#" + record["factor_id"] + " · " + record["candidate"]["id"][3:13]

def _realtime_claims(conn):
    table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='realtime_accounts'").fetchone()
    return dict(conn.execute("SELECT agent_id, desk_id FROM realtime_accounts")) if table else {}


def _removed_agents(conn):
    table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='removed_realtime_agents'").fetchone()
    return {row[0] for row in conn.execute("SELECT agent_id FROM removed_realtime_agents")} if table else set()


def _realtime_choices(rows, claims, removed, *, allow_proposals=False):
    """Existing claims are definitive. Legacy forward accounts predate the registry."""
    chosen = {}
    priority = {}
    for row in rows:  # Newest first when old versions contain several closed ledgers.
        agent = row["agent_id"]
        if row.get("deleted_at") or row["mode"] == "historical_replay":
            continue
        if agent in claims:
            if claims[agent] == row["id"]:
                chosen[agent] = row
            continue
        if agent in removed:
            continue
        if row["mode"] == "forward_paper":
            rank = 3 if row["state"] in ("active", "paused") else 2
        elif allow_proposals and row["mode"] is None and row["state"] in ("proposed", "passed", "blocked"):
            rank = 1
        else:
            continue
        if rank > priority.get(agent, 0):
            priority[agent] = rank
            chosen[agent] = row
    return chosen


def _realtime_for_strategy(conn, record, *, allow_proposals=False):
    agent = _bind_agent(record)
    claims = _realtime_claims(conn)
    if agent in claims:
        return claims[agent]
    rows = []
    for packed in conn.execute("SELECT body,digest FROM desks WHERE report=? ORDER BY rowid DESC",
                               (record["report_id"],)):
        candidate = _unpack(packed)
        _bind_agent(candidate)
        rows.append(candidate)
    chosen = _realtime_choices(rows, claims, _removed_agents(conn), allow_proposals=allow_proposals).get(agent)
    return chosen["id"] if chosen else None


def _is_realtime_account(record, conn):
    return record["id"] == _realtime_for_strategy(conn, record)


def _save_realtime_claim(conn, record):
    conn.execute("""CREATE TABLE IF NOT EXISTS realtime_accounts(
                    agent_id TEXT PRIMARY KEY, desk_id TEXT NOT NULL UNIQUE REFERENCES desks(id))""")
    conn.execute("INSERT OR IGNORE INTO realtime_accounts(agent_id,desk_id) VALUES(?,?)",
                 (record["agent_id"], record["id"]))
    if _realtime_claims(conn).get(record["agent_id"]) != record["id"]:
        raise ValueError("此策略已有專屬的實時測試帳戶。 / This strategy already has a dedicated real-time account.")


def _claim_execution_mode(record, conn, mode, *, opening=False):
    if mode == "forward_paper":
        if record["id"] != _realtime_for_strategy(conn, record, allow_proposals=opening):
            raise ValueError("請使用此策略已分配的虛擬帳戶。 / Use this strategy's existing virtual account.")
        _save_realtime_claim(conn, record)
    elif _realtime_claims(conn).get(record["agent_id"]) == record["id"]:
        raise ValueError("此虛擬帳戶已分配作實時測試。 / This virtual account is assigned to real-time testing.")


def _save_agent_name(record, conn, name):
    if not isinstance(name, str):
        raise ValueError("請輸入 Agent 名稱。 / Enter an agent name.")
    name = unicodedata.normalize("NFKC", name).strip()
    if not 1 <= len(name) <= 64 or name.startswith("#") or not name.isprintable():
        raise ValueError("請輸入 1 至 64 字元的名稱，開首請避用 #。 / Use 1 to 64 printable characters without a leading #.")

    conn.execute("""CREATE TABLE IF NOT EXISTS execution_agent_names(
        agent_id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE)""")
    agent_id = record["agent_id"]
    if conn.execute("SELECT 1 FROM execution_agent_names WHERE name_key=? AND agent_id<>?",
                    (name.casefold(), agent_id)).fetchone():
        raise ValueError("這個 Agent 名稱已對應另一個策略版本。 / That agent name belongs to another strategy version.")
    conn.execute("""INSERT INTO execution_agent_names VALUES(?,?,?)
                    ON CONFLICT(agent_id) DO UPDATE SET name=excluded.name,name_key=excluded.name_key""",
                 (agent_id, name, name.casefold()))
    _event(record, "agent_named", name)


def name_agent(key, revision, name):
    """Name the executor for this exact version. Renaming never transfers a ledger."""
    def update(record, conn):
        current = _realtime_for_strategy(conn, record)
        if (current and current != key) or (not current and record["agent_id"] in _removed_agents(conn)):
            raise ValueError("請選擇目前已分配的 Agent。 / Select the currently assigned agent.")
        _save_agent_name(record, conn, name)

    return _commit(key, revision, {"configured", "proposed", "blocked", "passed", "active", "paused", "completed", "stopped"}, update)

def records(*, include_deleted=False):
    if not _db().is_file(): return []
    with _conn() as c:
        # These ledgers are shown in the Vibe research / sign-off workflow.
        return [row for row in _record_summaries(c, include_deleted=include_deleted)
                if row["strategy_kind"] == "vibe_factor"]


def _record_summaries(c, *, include_deleted=False):
    names = _agent_names(c)
    summaries = []
    for row in c.execute("SELECT body,digest FROM desks ORDER BY rowid DESC"):
        record = _unpack(row)
        if record.get("deleted_at") and not include_deleted:
            continue
        agent = _bind_agent(record)
        summary = {k: record[k] for k in ("id", "report_id", "factor_id", "state", "start", "end", "mode", "revision")}
        summary.update(strategy_version=record["candidate"]["id"], agent_id=agent,
                       strategy_kind=record.get("strategy_kind", "vibe_factor"),
                       agent_name=record.get("deleted_agent_name") or names.get(agent, _default_agent_name(record)),
                       deleted_at=record.get("deleted_at"), settlement_pending=bool(record.get("settlement_pending")),
                       end_after_fill=record.get("end_after_fill"), safety_lock=bool(record.get("safety_lock")),
                       supervision_block_reason=record.get("supervision_block_reason"),
                       authorization_ready=record["state"] == "passed" and has_recorded_approval(record),
                       risk_supervision=record.get("risk_supervision", True),
                       has_review=bool(record.get("review")))
        summaries.append(summary)
    return summaries


def realtime_records(*, include_settlements=False):
    if not _db().is_file():
        return []
    with _conn() as conn:
        rows = _record_summaries(conn, include_deleted=include_settlements)
        roster = list(_realtime_choices(rows, _realtime_claims(conn), _removed_agents(conn)).values())
        if include_settlements:
            roster.extend(row for row in rows if row["deleted_at"] and row["settlement_pending"])
        return roster

def historical_demo():
    """Rebuild a named, immutable example in memory. No account or authorization is created."""
    rid="VF-ab9af83fced00e6a4185a73d2b9ad2cef59507979d9c3b230abce86db2485af0"
    report=vibe_reports.load(rid); spec=risk.candidate(rid); verdict=risk.assess(spec, risk.DEFAULT_LIMITS)
    if verdict["status"]!="passed": raise ValueError("示範未通過風控核對。 / Demo evidence failed review.")
    prep=risk.prepare(spec)
    if prep["signal_sha256"]!=verdict["signal_sha256"]: raise ValueError("Demo signal mismatch")
    plan=book.prepare(report,prep); acc=book.initial(plan); entries=[]
    for d,ref in zip(plan["days"],report["factor"]["nav"],strict=True):
        if d in plan["decisions"] and _opening_breach({"review":verdict},acc,plan["bars"][d]):
            raise ValueError("歷史示範觸及開市回撤上限。")
        acc,j=book.step(plan,acc)
        if (_breach({"review":verdict},j,plan["bars"][d]) or ref["date"]!=d
                or not math.isclose(ref["nav"],j["nav"],abs_tol=1e-7,rel_tol=1e-11)):
            raise ValueError("示範帳本與封存證據不符。 / Demo ledger failed verification.")
        entries.append(j)
    return dict(id="DEMO-"+rid,report_id=rid,factor_id=spec["factor_id"],mode="historical_replay",
                start=spec["start"],end=spec["end"],state="completed",demo=True,revision=0,
                candidate=spec,review=verdict,account=acc,journal=entries,next_day=None,pending=None,activity=[])

def get(key):
    with _conn() as c: return _read(c,key)

def _event(r,action,detail):
    r["activity"].append(dict(at=_now().isoformat(timespec="seconds"),action=action,detail=detail,agent_id=_bind_agent(r)))
    r["message"]=detail

def propose(report_id):
    spec=risk.candidate(report_id)
    with _conn(True) as c:
        for row in c.execute("SELECT body,digest FROM desks WHERE report=? ORDER BY rowid DESC",(report_id,)):
            old=_unpack(row)
            if not old.get("deleted_at") and old["state"] not in ("completed","stopped"):
                _bind_agent(old)
                return old
        r = _new_proposal(c, spec)
    return r


def _new_proposal(conn, spec, *, risk_supervision=True):
    from .strategy_library import is_available
    report_id = spec["report_id"]
    if not is_available("strategy", report_id):
        raise ValueError("此策略已從策略庫移除，請先在策略開發部恢復。 / Restore the strategy in the library first.")
    record = dict(id="PA-"+uuid4().hex, report_id=report_id, candidate=spec, state="proposed", review=None,
                  mode=None, account=None, journal=[], activity=[], revision=1, next_day=None, pending=None,
                  end_after_fill=None, safety_lock=False, message="", risk_supervision=risk_supervision,
                  **{k:spec[k] for k in ("factor_id","start","end")})
    _event(record, "proposed", "策略開發部已提交固定版本，等待獨立風控審核。" if risk_supervision else
           "已分配實時測試策略，這個虛擬帳戶已關閉風控監管。")
    conn.execute("INSERT INTO desks VALUES (?,?,?,?)", (record["id"], report_id, *_pack(record)))
    return record


def _propose_realtime(report_id, *, risk_supervision=True, name=None):
    if type(risk_supervision) is not bool:
        raise ValueError("請選擇是否啟用風控監管。 / Choose a risk supervision setting.")
    spec = risk.candidate(report_id)
    with _conn(True) as conn:
        version = dict(report_id=report_id, candidate=spec)
        key = _realtime_for_strategy(conn, version, allow_proposals=True)
        already_registered = version["agent_id"] in _realtime_claims(conn)
        if key:
            record = _read(conn, key)
            if record["mode"] is None and record["agent_id"] not in _realtime_claims(conn):
                if record.get("risk_supervision", True) != risk_supervision:
                    record["risk_supervision"] = risk_supervision
                    record["revision"] += 1
                    _event(record, "risk_supervision", "此實時測試帳戶已選用風控監管。" if risk_supervision else
                           "此實時測試帳戶已關閉風控監管。")
                    conn.execute("UPDATE desks SET body=?,digest=? WHERE id=?", (*_pack(record), key))
        else:
            record = _new_proposal(conn, spec, risk_supervision=risk_supervision)
        _save_realtime_claim(conn, record)
        if name is not None and not already_registered:
            _save_agent_name(record, conn, name)
            record["revision"] += 1
            conn.execute("UPDATE desks SET body=?,digest=? WHERE id=?", (*_pack(record), record["id"]))
        return record

class StaleRevisionError(ValueError):
    """The ledger changed since the caller read it."""


def _check(r,rev,states,*,allow_settlement=False):
    if type(rev) is not int or r["revision"]!=rev: raise StaleRevisionError("紀錄已更新，請重新整理。 / Stale revision.")
    if r.get("deleted_at") and not (allow_settlement and r.get("settlement_pending")):
        raise ValueError("這個 Agent 已刪除，帳本只供查閱。 / This agent was deleted. Its ledger is read-only.")
    if r["state"] not in states: raise ValueError("目前狀態不接受這個操作。 / Invalid state transition.")

def _commit(key,rev,states,change,*,allow_settlement=False):
    with _conn(True) as c:
        r=_read(c,key); _check(r,rev,states,allow_settlement=allow_settlement)
        if change(r,c) is False: return r
        r["revision"]+=1
        c.execute("UPDATE desks SET body=?,digest=? WHERE id=?",(*_pack(r),key))
        return r

def review(key,limits,revision):
    r=get(key); states={"proposed","blocked","passed"}; _check(r,revision,states)
    if r.get("risk_supervision", True) is False:
        raise ValueError("請先啟用風控部監管。 / Enable risk supervision first.")
    verdict=risk.assess(r["candidate"],limits)
    def update(x,_):
        x.update(review=verdict,state=verdict["status"])
        _event(x,"risk_"+x["state"],"風控檢查完成。通過後仍須另行授權。" if x["state"]=="passed" else "風控未通過，執行部無法啟用。")
    return _commit(key,revision,states,update)

def prepare_proposal(report_id):
    """Freeze the named research and run the existing risk policy before asking to open."""
    record = propose(report_id)
    if record["state"] == "proposed" and record.get("risk_supervision", True):
        return review(record["id"], None, record["revision"])
    return record


def prepare_realtime(report_id, *, risk_supervision=True, name=None):
    record = _propose_realtime(report_id, risk_supervision=risk_supervision, name=name)
    while record["state"] == "proposed" and record.get("risk_supervision", True):
        try:
            return review(record["id"], None, record["revision"])
        except StaleRevisionError:
            record = get(record["id"])
    return record


def create_ndxbots_agent(name="趨勢交易員eren"):
    """Register the native strategy in the local execution roster, without funding an account."""
    config_path = a1.ENGINE / "vendor" / "ndxbots" / "config.yaml"
    spec = dict(strategy_kind="ndxbots", engine="ndxbots", version="native-t1-v1",
                config_sha256=sha256(config_path.read_bytes()).hexdigest(),
                universe_id="nasdaq100_sp500", execution="next_intraday", execution_timing="T+1")
    spec["id"] = "PS-" + _hash(spec)
    with _conn(True) as conn:
        version = dict(report_id=None, candidate=spec)
        agent_id = _bind_agent(version)
        existing = _realtime_claims(conn).get(agent_id)
        if existing:
            return _read(conn, existing)
        record = dict(id="PA-" + uuid4().hex, agent_id=agent_id, candidate=spec, strategy_kind="ndxbots",
                      factor_id="NDXBots", state="configured", mode=None, account=None, report_id=None,
                      start=None, end=None, review=None, risk_supervision=True, revision=1,
                      journal=[], activity=[], next_day=None, pending=None, end_after_fill=None, safety_lock=False)
        _save_agent_name(record, conn, name)
        _event(record, "configured", "已綁定 NDXBots 策略及 Nasdaq-100 與 S&P 500 成分股聯集。")
        conn.execute("INSERT INTO desks VALUES (?,?,?,?)", (record["id"], None, *_pack(record)))
        _save_realtime_claim(conn, record)
        return record


def has_recorded_approval(r):
    """Check the archived verdict against the exact frozen candidate, without rerunning risk."""
    v=r.get("review") or {}
    candidate = r.get("candidate") or {}
    if not isinstance(v, dict) or not isinstance(candidate, dict):
        return False
    identifier = candidate.get("id")
    return bool(identifier and v.get("status")=="passed" and v.get("candidate_id")==identifier
                and v.get("evidence_sha256")==a1._digest({k:x for k,x in v.items() if k!="evidence_sha256"}))


def _verified(r):
    if not has_recorded_approval(r) or risk.candidate(r["report_id"])!=r["candidate"]:
        raise ValueError("風控證據或版本不符。 / Paper sign-off invalid.")

def _verify_strategy(record):
    if risk.candidate(record["report_id"]) != record["candidate"]:
        raise ValueError("策略與已保存的版本不符。 / Saved strategy version mismatch.")


def _verify_forward(record):
    if not record.get("risk_supervision", True):
        _verify_strategy(record)
    elif reason := record.get("supervision_block_reason"):
        if not record.get("end_after_fill") or not _effective_orders(record):
            raise ValueError(reason)
        _verify_strategy(record)
    else:
        _verified(record)


def _department_lock(record):
    if not record.get("safety_lock"):
        return False
    if "lock_kind" in record:
        return record["lock_kind"] == "risk_policy"
    # Older ledgers used the same lock for policy breaches and revised prices.
    for event in reversed(record["activity"]):
        if event["action"] in ("risk_halt", "paused", "stopped"):
            return any(reason in event["detail"] for reason in
                       ("回撤超限", "回撤超過核准上限", "比重超過核准上限"))
    return False


def _effective_orders(record):
    signal = record.get("pending")
    return bool(signal and any(o.get("approved_at") for o in signal.get("orders", ()))
                and _now() >= quotes.opens(signal["trade_date"]))


def delete_realtime_agent(key, revision):
    """Retire this assignment, retaining an opened ledger and any effective orders."""
    with _conn(True) as conn:
        record = _read(conn, key)
        _check(record, revision, {"configured", "proposed", "blocked", "passed", "active", "paused", "stopped"})
        if record.get("strategy_kind") == "ndxbots" and record.get("account"):
            pending = record.get("pending") or {}
            if record["account"]["positions"] or any(o["status"] == "approved" for o in pending.get("orders", [])):
                raise ValueError("此 NDXBots 帳戶仍有持倉或待結算委託，無法移除。 / This account has positions or approved orders.")
        if record.get("strategy_kind") == "macro" and (record.get("account") or {}).get("positions"):
            raise ValueError("宏觀模擬帳戶仍有持倉，空倉後才可移除。 / Remove the macro paper account when flat.")
        for plan in record.get("macro_plans", ()):
            if plan["status"] == "pending":
                plan.update(status="cancelled", outcome="agent_deleted")
        if record["mode"] not in (None, "forward_paper"):
            raise ValueError("只可刪除實時測試 Agent。 / Only a real-time agent can be deleted.")
        agent = record["agent_id"]
        current = _realtime_for_strategy(conn, record)
        if record["mode"] == "forward_paper" and current != key:
            raise ValueError("這個帳本屬於舊紀錄。 / This ledger is already historical.")
        names = _agent_names(conn)
        record["deleted_agent_name"] = names.get(agent, _default_agent_name(record))
        if not current or current == key:
            # A retired version must never rediscover another legacy ledger as its executor.
            conn.execute("CREATE TABLE IF NOT EXISTS removed_realtime_agents(agent_id TEXT PRIMARY KEY)")
            conn.execute("INSERT OR IGNORE INTO removed_realtime_agents VALUES(?)", (agent,))
            if agent in _realtime_claims(conn):
                conn.execute("DELETE FROM realtime_accounts WHERE agent_id=? AND desk_id=?", (agent, key))
            if agent in names:
                conn.execute("DELETE FROM execution_agent_names WHERE agent_id=?", (agent,))
        effective = record.get("strategy_kind") != "ndxbots" and _effective_orders(record)
        record.update(deleted_at=_now().isoformat(), settlement_pending=effective,
                      revision=record["revision"] + 1)
        record.pop("supervision_pause_after_fill", None)
        if effective:
            record["end_after_fill"] = "stopped"
        else:
            record.update(state="stopped", pending=None, end_after_fill=None, next_day=None)
        _event(record, "agent_deleted", "Agent 已刪除，已生效的模擬委託待收市結算。" if effective else "Agent 已刪除。")
        if record["account"] is None and not record["journal"]:
            conn.execute("DELETE FROM desks WHERE id=?", (key,))
        else:
            conn.execute("UPDATE desks SET body=?,digest=? WHERE id=?", (*_pack(record), key))
        return record


def _supervision_reason(record, verdict):
    if verdict["status"] != "passed":
        return "這個策略版本未通過風控審查。 / This strategy version failed its risk review."
    try:
        reason = forward_risk_notice(record["candidate"])
    except ValueError as exc:
        reason = str(exc)
    if reason:
        return reason
    if record["account"]["drawdown_pct"] > verdict["limits"]["max_drawdown_pct"] + 1e-7:
        return "帳戶目前的回撤超過核准上限。 / The current account drawdown exceeds the approved limit."
    if record.get("max_close_weight_pct", 0.) > verdict["limits"]["max_position_pct"] + 1e-7:
        return "帳戶目前的單一 ETF 比重超過核准上限。 / A current holding exceeds the approved concentration limit."
    return ""


def _apply_supervision_hold(record, reason):
    record["supervision_block_reason"] = reason
    if not record.get("safety_lock"):
        record.update(safety_lock=True, lock_kind="risk_policy")
    if record["state"] == "active":
        if _effective_orders(record):
            if not record.get("end_after_fill"):
                record.update(end_after_fill="paused", supervision_pause_after_fill=True)
        else:
            record.update(state="paused", pending=None, end_after_fill=None)


def _clear_supervision_hold(record):
    record.pop("supervision_block_reason", None)
    if record.pop("supervision_pause_after_fill", False):
        record["end_after_fill"] = None
    if _department_lock(record):
        record.update(safety_lock=False, lock_kind=None)


def set_risk_supervision(key, revision, enabled):
    if type(enabled) is not bool:
        raise ValueError("請選擇風控部監管設定。 / Select a risk supervision setting.")
    record = get(key)
    if record.get("strategy_kind") == "macro":
        raise ValueError("宏觀策略的風控由宏觀交易帳戶管理。 / Risk controls belong to the macro paper account.")
    if record.get("strategy_kind") == "ndxbots":
        raise ValueError("請使用 NDXBots 的原生帳戶控制。 / Use the native NDXBots controls.")
    states = {"proposed", "blocked", "passed", "active", "paused", "stopped"}
    _check(record, revision, states)
    if record["mode"] not in (None, "forward_paper"):
        raise ValueError("這個設定只適用於實時測試。 / This setting applies only to real-time tests.")
    if record.get("risk_supervision", True) == enabled and not (enabled and record.get("supervision_block_reason")):
        return record
    verdict = None
    if enabled:
        verdict = risk.assess(record["candidate"], (record.get("review") or {}).get("limits"))

    def update(current, conn):
        _claim_execution_mode(current, conn, "forward_paper")
        from . import paper_mandates
        paper_mandates.invalidate(current, _now())
        if verdict:
            current["review"] = verdict
            if not current["account"]:
                current["state"] = verdict["status"]
            elif reason := _supervision_reason(current, verdict):
                _apply_supervision_hold(current, reason)
            else:
                _clear_supervision_hold(current)
        else:
            _clear_supervision_hold(current)
        current["risk_supervision"] = enabled
        message = "已啟用風控部監管。" if enabled else "已關閉這個實時測試的風控部監管。"
        _event(current, "risk_supervision", message + current.get("supervision_block_reason", ""))

    return _commit(key, revision, states, update)


def forward_risk_notice(candidate):
    """Read the separate long-history research decision. Never change a desk or a sign-off."""
    from . import long_risk_review
    try:
        return long_risk_review.forward_block_reason(candidate)
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, sqlite3.Error, zlib.error) as exc:
        raise ValueError("無法核實長期風控紀錄，不能開立前向模擬帳本。 / Cannot verify long-history risk evidence for forward authorization.") from exc

def authorize(key,mode,revision,confirmed=False):
    if confirmed is not True or mode not in ("historical_replay","forward_paper"):
        raise ValueError("只可明確授權本機模擬。 / Explicit local-only authorization required.")
    r = get(key)
    supervised = mode == "historical_replay" or r.get("risk_supervision", True)
    states = {"passed"} if supervised else {"proposed", "blocked", "passed"}
    _check(r, revision, states)
    if supervised:
        _verified(r)
        if mode == "forward_paper" and (reason := forward_risk_notice(r["candidate"])):
            raise ValueError(reason)
        fresh = risk.assess(r["candidate"], r["review"]["limits"])
        if fresh != r["review"]:
            raise ValueError("證據已改變，請重新審批。 / Review evidence changed.")
    else:
        _verify_forward(r)
    plan=None
    if mode=="historical_replay":
        data=risk.prepare(r["candidate"])
        if data["signal_sha256"]!=fresh["signal_sha256"]: raise ValueError("Historical signal mismatch")
        plan=book.prepare(vibe_reports.load(r["report_id"]),data)
    def update(x,c):
        if mode == "forward_paper" and supervised and (reason := forward_risk_notice(x["candidate"])):
            raise ValueError(reason)
        _claim_execution_mode(x, c, mode, opening=True)
        if plan:
            c.execute("INSERT INTO plans VALUES (?,?,?)",(key,*_pack(plan)))
            acc=book.initial(plan); nxt=plan["days"][0]
        else:
            day=quotes.latest(_now()); acc=book.initial_forward(x["candidate"]["capital"],strategy_id=x["candidate"]["id"],previous_day=day)
            nxt=quotes.following(day)
        x.update(account=acc,state="active",mode=mode,next_day=nxt,authorized_at=_now().isoformat())
        _event(x,"authorized","已授權歷史回放，只重算封存日期。" if plan else "已授權前向模擬，初始全數為虛擬現金。")
    return _commit(key,revision,states,update)

def _breach(r,j,bars):
    lim=r["review"]["limits"]
    if j["drawdown_pct"]>lim["max_drawdown_pct"]+1e-7:
        return "收市回撤超過核准上限。"
    if _max_close_weight_pct(j,bars)>lim["max_position_pct"]+1e-7:
        return "收市單一 ETF 比重超過核准上限。"
    return ""

def _max_close_weight_pct(account, bars):
    return max((shares * bars[s]["close"] / account["nav"] * 100
                for s, shares in account["holdings"].items()), default=0.)

def _hold(r,why,*,kind="data_integrity"):
    if r.get("settlement_pending"):
        # Preserve the sealed orders while their market data awaits reconciliation.
        raise ValueError(why)
    r.update(state="paused",safety_lock=True,lock_kind=kind,pending=None,end_after_fill=None)
    _event(r,"risk_halt",why+" 已暫停，不能直接恢復或自動平倉。")

def _opening_breach(r,account,bars):
    a=account
    nav=a["cash"]+a["dividend_receivable"]+sum(n*(bars[s]["open"]+bars[s]["dividend"]) for s,n in a["holdings"].items())
    return 100*(1-nav/a["peak"])>r["review"]["limits"]["max_drawdown_pct"]+1e-7

def advance(key,revision,*,sessions=1):
    if type(sessions) is not int or sessions not in (1,5): raise ValueError("每次可推進一或五個交易日。")
    def update(r,c):
        if r["mode"]!="historical_replay": raise ValueError("只有歷史回放可推進封存交易日。")
        plan=_unpack(c.execute("SELECT body,digest FROM plans WHERE id=?",(key,)).fetchone())
        count=0
        for _ in range(sessions):
            n=r["account"]["cursor"]; day=plan["days"][n]
            skip=day in plan["decisions"] and _opening_breach(r,r["account"],plan["bars"][day])
            acc,j=book.step(plan,r["account"],skip_rebalance=skip); r["account"]=acc; r["journal"].append(j); count+=1
            end=acc["cursor"]==len(plan["days"]); r["next_day"]=None if end else plan["days"][acc["cursor"]]
            why="開市時回撤已超限，當日只為原有持倉估值。" if skip else _breach(r,j,plan["bars"][day])
            if why: _hold(r,why,kind="risk_policy"); break
            if end: r["state"]="completed"; break
        if r["state"]!="paused": _event(r,"replay","已核算 "+str(count)+" 個封存交易日。")
    return _commit(key,revision,{"active"},update)

def _control(key,rev,action):
    states={"active"} if action=="paused" else {"active","paused"}
    def update(r,_):
        if r.get("strategy_kind") == "macro":
            raise ValueError("請使用宏觀執行開關。 / Use the macro execution switch.")
        if r.get("strategy_kind") == "ndxbots":
            raise ValueError("請使用 NDXBots 的原生帳戶控制。 / Use the native NDXBots controls.")
        if _effective_orders(r):
            policy_pause = r.pop("supervision_pause_after_fill", False)
            if (r.get("end_after_fill")=="stopped" or r.get("end_after_fill")==action) and not policy_pause: return False
            r["end_after_fill"]=action
            _event(r,"request_"+action,"已禁止新訊號。已過開市的模擬指令須在收市更新後結算。")
        else:
            r.update(state=action,pending=None,end_after_fill=None)
            _event(r,action,"已取消未開市的模擬指令，保留帳本與持倉。")
    return _commit(key,rev,states,update)

def pause(key,revision):
    return _control(key,revision,"paused")

def stop(key,revision,confirmed=False):
    if confirmed is not True: raise ValueError("終止前需明確確認。")
    return _control(key,revision,"stopped")

def resume(key,revision,confirmed=False):
    if confirmed is not True: raise ValueError("恢復前需明確確認。")
    def update(r,conn):
        if r["state"] == "stopped" and (r["mode"] != "forward_paper" or not _is_realtime_account(r, conn)):
            raise ValueError("只可重新開始本策略的實時測試帳戶。 / Restart the strategy's real-time account.")
        if r.get("supervision_block_reason"):
            raise ValueError(r["supervision_block_reason"])
        if r["safety_lock"]: raise ValueError("帳戶已暫停，請核對鎖定原因。 / Resolve the account hold first.")
        if r["mode"] == "forward_paper":
            _claim_execution_mode(r, conn, "forward_paper")
            _verify_forward(r)
            if r.get("risk_supervision", True) and (reason := forward_risk_notice(r["candidate"])):
                raise ValueError(reason)
        else:
            _verified(r)
        r.update(state="active",resume_at=_now().isoformat())
        _event(r,"resumed","已恢復。暫停期間沒有建立模擬指令。")
    return _commit(key,revision,{"paused","stopped"},update)

def _signal_digest(snap,days):
    return _hash([[d,snap["bars"][d]] for d in days])

def _order_previews(record, account, signal, closing_bars):
    # The previous close is known before the open. Freeze size and limit at this price.
    reference = {symbol: dict(open=bar["close"], close=bar["close"], dividend=0.)
                 for symbol, bar in closing_bars.items()}
    spec = record["candidate"]
    _, estimate = book.apply_bar(account, signal["trade_date"], reference, signal,
                                 previous_day=signal["signal_date"], commission_bps=spec["commission_bps"],
                                 slippage_bps=spec["slippage_bps"])
    previews = []
    for fill in estimate["fills"]:
        terms = dict(account=record["id"], agent_id=_bind_agent(record), version=spec["id"], trade_date=signal["trade_date"],
                     mode="forward_paper", symbol=fill["symbol"], side=fill["side"],
                     shares=fill["shares"], order_type="limit_at_open", limit_price=fill["price"],
                     estimated_notional=fill["notional"], signal=signal["source_sha256"])
        previews.append(dict(terms, id=_hash(terms), approved_at=None))
    return previews


def _check_pending_orders(record, signal):
    """Accept the original sealed terms, including pre-agent previews, only on their own ledger."""
    version = record["candidate"]["id"]
    if (signal.get("strategy_id") != version or record["account"].get("strategy_id") != version
            or record["mode"] != "forward_paper"):
        raise ValueError("訊號與帳本的策略版本不符。 / Signal and ledger strategy versions differ.")
    expected = dict(account=record["id"], version=version, mode="forward_paper", order_type="limit_at_open",
                    trade_date=signal["trade_date"], signal=signal["source_sha256"])
    for order in signal.get("orders", ()):
        # Older records are hashed without an agent_id. The account and immutable version already bind them.
        terms = {k: v for k, v in order.items() if k not in ("id", "approved_at")}
        if (any(terms.get(k) != v for k, v in expected.items())
                or terms.get("agent_id", record["agent_id"]) != record["agent_id"]
                or _hash(terms) != order["id"]):
            raise ValueError("模擬委託與原帳本、策略或預覽條件不符。 / Paper order does not match its ledger, strategy or preview.")

def confirm_order(key, revision, order_id, confirmed=False):
    """Record consent to one immutable local paper order, before its session opens."""
    if confirmed is not True:
        raise ValueError("請確認這一筆模擬委託。 / Confirm the specific paper order.")
    def update(record, _):
        signal = record.get("pending") or {}
        order = next((o for o in signal.get("orders", ()) if o["id"] == order_id), None)
        if record["mode"] != "forward_paper" or not order or order.get("approved_at"):
            raise ValueError("找不到待確認的委託。 / No matching pending order.")
        _check_pending_orders(record, signal)
        now = _now()
        if now >= quotes.opens(signal["trade_date"]) or record.get("end_after_fill"):
            raise ValueError("這筆委託的確認期限已過。 / This order preview has expired.")
        order["approved_at"] = now.isoformat()
        _event(record, "order_confirmed", order_id)
    return _commit(key, revision, {"active"}, update)

def forward_update(key,revision):
    r=get(key); _check(r,revision,{"active"},allow_settlement=True)
    if r["mode"]!="forward_paper": raise ValueError("此操作只接受前向模擬帳戶。")
    _verify_forward(r)
    spec=r["candidate"]; at=_now(); last=quotes.latest(at); nxt=quotes.following(last)
    if r.get("settlement_pending") and r["pending"]["trade_date"] > last:
        return r
    if r["account"]["last_day"]>last: raise ValueError("時鐘早於帳戶最後結算日。")
    snap=quotes.fetch(spec,last)
    if not snap["days"] or snap["days"][-1]!=last: raise ValueError("行情未到最近完整交易日，沒有成交。")
    prospective=None
    if (not r["pending"] or r["pending"]["trade_date"]<=last) and not r.get("end_after_fill") and quotes.rebalance(spec["rebalance"],last,nxt) and at<quotes.opens(nxt):
        days=quotes.window(spec,snap,last)
        rank=risk.rank_forward(spec,quotes.panel(spec,snap,last),last)
        if rank["signal_date"]!=last or len(rank["selected"])!=spec["top_k"]: raise ValueError("Signal mismatch")
        prospective=dict(rank,trade_date=nxt,history_dates=days,source_sha256=_signal_digest(snap,days),strategy_id=spec["id"])
    def update(x,_):
        now=_now()
        if quotes.latest(now)!=last: raise ValueError("更新期間交易日已變更，請重新整理。")
        acc=x["account"]; p=x["pending"]
        if acc["last_day"] not in snap["days"]: raise ValueError("缺少上次結算日行情，不能跳日。")
        if x.get("last_bar_sha256") and _hash(snap["bars"][acc["last_day"]])!=x["last_bar_sha256"]:
            _hold(x,"上次結算行情已被修訂。"); return
        if p:
            if (p["strategy_id"]!=spec["id"] or datetime.fromisoformat(p["sealed_at"])>=quotes.opens(p["trade_date"])
                    or any(d not in snap["bars"] for d in p["history_dates"])
                    or _signal_digest(snap,p["history_dates"])!=p["source_sha256"]):
                _hold(x,"已封存的訊號行情有修訂或無法核對。"); return
            _check_pending_orders(x, p)
        count=0
        while acc["last_day"]<last:
            day=quotes.following(acc["last_day"])
            if day not in snap["bars"]: raise ValueError("行情有缺日，不能模擬成交。")
            if snap["splits"].get(day):
                _hold(x,"發現拆股，需要先核對價格及股數。"); return
            bars=snap["bars"][day]; decision=p if p and p["trade_date"]==day else None
            # Orders already effective at their open retain the terms authorized before supervision changed.
            winding_down = bool(x.get("supervision_block_reason") and x.get("end_after_fill"))
            supervised = x.get("risk_supervision", True) and not winding_down
            preblocked=bool(supervised and decision and _opening_breach(x,acc,bars))
            prev=acc["last_day"]
            from . import paper_mandates
            approved = {}
            for order in (decision or {}).get("orders", ()):
                if not order.get("approved_at"):
                    continue
                # Apply exactly the same opening slippage as the accounting engine.
                side = 1 if order["side"] == "buy" else -1
                price = bars[order["symbol"]]["open"] * (1 + side * spec["slippage_bps"] / 10000)
                if paper_mandates.fill_allowed(x, order, price, quotes.opens(day)):
                    approved[order["symbol"]] = order
                else:
                    order["outcome"] = "paper_limit_exceeded"
            acc,j=book.apply_bar(acc,day,bars,decision if approved and not preblocked else None,previous_day=prev,
                                 commission_bps=spec["commission_bps"],slippage_bps=spec["slippage_bps"],
                                 approved_orders=approved)
            if decision:
                j.update(sealed_at=decision["sealed_at"],signal_source_sha256=decision["source_sha256"])
                filled = {f["symbol"]: f for f in j["fills"]}
                for order in decision.get("orders", ()):
                    if order["symbol"] in filled:
                        filled[order["symbol"]]["order_id"] = order["id"]
                    order.setdefault("outcome", "filled" if order["symbol"] in filled else
                                     "not_executed" if order.get("approved_at") else "unconfirmed")
                j["order_previews"] = decision.get("orders", [])
                x["pending"]=p=None
            x["account"]=acc; x["journal"].append(j); count+=1
            x.update(next_day=quotes.following(day),last_bar_sha256=_hash(bars),
                     max_close_weight_pct=_max_close_weight_pct(acc,bars))
            why = "開市回撤超限，當日沒有模擬調倉。" if preblocked else (_breach(x,j,bars) if supervised else "")
            requested=x.get("end_after_fill")
            if requested and decision:
                reason = x.get("supervision_block_reason") or why
                x.update(state=requested,end_after_fill=None,safety_lock=bool(reason),
                         lock_kind="risk_policy" if reason else None)
                if x.get("settlement_pending"):
                    x.update(settlement_pending=False, next_day=None)
                x.pop("supervision_pause_after_fill", None)
                _event(x,requested,"已核算開市時已生效的指令，並依要求停止新增交易。"+why); return
            if why: _hold(x,why,kind="risk_policy"); return
        if prospective and not x["pending"] and now<quotes.opens(nxt):
            prospective["sealed_at"]=now.isoformat()
            prospective["orders"] = _order_previews(x, acc, prospective, snap["bars"][last])
            from . import paper_mandates
            for order in prospective["orders"]:
                paper_mandates.apply(x, order, now)
            x["pending"]=prospective
            approved_count = sum(bool(o.get("approved_at")) for o in prospective["orders"])
            _event(x, "signal_sealed", f"{nxt} 已授權 {approved_count} 筆本機模擬委託，其他委託須逐筆確認。")
            return
        msg="已核算 "+str(count)+" 個新交易日。" if count else "行情已核對，帳本沒有新增交易日。"
        if x["pending"]: msg+=" 等待已封存指令的交易日收市。"
        else: msg+=" 沒有待執行指令；錯過開市的訊號不會補單。"
        if not count and x.get("last_checked_session")==last and x.get("message")==msg: return False
        x["last_checked_session"]=last
        _event(x,"forward_update",msg)
    return _commit(key,revision,{"active"},update,allow_settlement=True)
