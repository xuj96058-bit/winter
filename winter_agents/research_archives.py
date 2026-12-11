"""Read-only, revision-pinned results from independently archived Winter workflows."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
import sqlite3
import zlib

from early_winter.department_access import blocked_dependencies
from early_winter_news.research_store import _safe_url
from . import a1
from .department_references import _accessible, contains_blocked
from .department_sources import _public_url
from .equity import _cutoff


_PRIVATE = Path("engine/memory_training/private")
_DEPTS = Path("data/commander/departments.sqlite3")
# The index reads summaries only. IDs are fixed database values passed as bound parameters.
# A revision is part of every public locator, including mutable simulation records.
_CATALOG = {
    "report": ("投資分析部","已保存研報",Path("engine/modules/news/data/research_reports.db"),"research_revisions",
               """SELECT r.id key,r.id rev,r.title,r.created_at created,s.as_of,
                  s.metadata_json metadata,s.sources_json sources FROM research_revisions r
                  JOIN research_reports s ON s.id=r.report_id"""),
    "case": ("投資分析部","研究假設卡",_PRIVATE/"research.sqlite3","research_cases",
             """SELECT id||':'||version key,winter_result_hash(body_json) rev,json_extract(body_json,'$.title') title,
                created_at created,json_extract(body_json,'$.as_of') as_of,body_json dependencies FROM research_cases"""),
    "casereview": ("投資分析部","假設驗證紀錄",_PRIVATE/"research.sqlite3","research_reviews",
                   """SELECT id key,winter_result_hash(body_json) rev,case_id||' · '||version title,created_at created,
                      json_extract(body_json,'$.observed_at') as_of,body_json dependencies FROM research_reviews"""),
    "sectorcase": ("投資分析部","板塊研究卡",_PRIVATE/"sector_opportunities.sqlite3","sector_revisions",
                   """SELECT case_id||':'||version key,winter_result_hash(body) rev,
                      coalesce(json_extract(body,'$.title'),json_extract(body,'$.sector'),case_id)||' · v'||version title,
                      json_extract(body,'$.registered_at') created,as_of,body dependencies FROM sector_revisions"""),
    "hypothesis": ("投資分析部","Vibe 假設版本",_PRIVATE/"vibe_research_hub.sqlite3","records",
                   """SELECT id key,id rev,json_extract(payload,'$.record.title') title,created,created as_of,
                      payload dependencies FROM records WHERE kind='hypothesis_revision'"""),
    "audit": ("投資分析部","研報數字抽查",_PRIVATE/"vibe_research_hub.sqlite3","records",
              """SELECT id key,id rev,json_extract(payload,'$.packet.title') title,created,created as_of,
                 payload dependencies,json_extract(payload,'$.packet.source_id') parent_report FROM records WHERE kind='audit'"""),
    "eventstudy": ("投資分析部","公告窗口研究",_PRIVATE/"vibe_research_hub.sqlite3","records",
                   """SELECT id key,id rev,json_extract(payload,'$.title') title,created,json_extract(payload,'$.cutoff') as_of,
                      payload dependencies FROM records WHERE kind='event'"""),
    "daily": ("新聞收集部","每日簡報",_PRIVATE/"vibe_daily.sqlite3","briefs",
              "SELECT id key,id rev,'每日簡報 · '||day title,created,cutoff as_of FROM briefs"),
    "weekly": ("投資分析部","每週研報",_PRIVATE/"weekly_market.sqlite3","weekly_reports",
               "SELECT id key,id rev,title,created_at created,week_end as_of FROM weekly_reports"),
    "factor": ("策略開發部","Vibe 因子研究",_PRIVATE/"vibe_research.sqlite3","reports",
               """SELECT id key,id rev,json_extract(summary,'$.factor_id') title,
                  json_extract(summary,'$.created_at') created,json_extract(summary,'$.end') as_of FROM reports"""),
    "configured": ("策略開發部","自訂條件回測",_PRIVATE/"department_backtests.sqlite3","backtests",
                   "SELECT id key,id rev,title,created_at created,end_date as_of,origin_job_id,source_jobs FROM backtests"),
    "blend": ("策略開發部","中文策略回測",_PRIVATE/"confirmed_factor_backtests.sqlite3","results",
              """SELECT id key,id rev,'因子組合 · '||json_extract(summary,'$.mode') title,
                 '' created,json_extract(summary,'$.end') as_of FROM results"""),
    "longfactor": ("策略開發部","長期因子比較",_PRIVATE/"long_factor_research.sqlite3","studies",
                   "SELECT id key,id rev,json_extract(summary,'$.factor_id') title,'' created,'' as_of FROM studies"),
    "comparison": ("策略開發部","板塊策略比較",_PRIVATE/"sector_strategy_comparisons.sqlite3","comparisons",
                   "SELECT id key,id rev,json_extract(summary,'$.label') title,'' created,json_extract(summary,'$.end') as_of FROM comparisons"),
    "qlib": ("策略開發部","Qlib 情境比較",_DEPTS,"qlib_comparisons",
             "SELECT id key,id rev,names title,created_at created,json_extract(result,'$.as_of') as_of FROM qlib_comparisons"),
    "version": ("策略開發部","策略版本",_DEPTS,"versions",
                """SELECT id key,fingerprint rev,coalesce(json_extract(summary,'$.symbol'),'')||' · v'||number title,
                   created_at created,json_extract(summary,'$.end') as_of,job_id origin_job_id FROM versions"""),
    "risk": ("風控部","長期風控複核",_PRIVATE/"sector_long_risk_reviews.sqlite3","reviews",
             "SELECT id key,id rev,json_extract(CAST(evidence AS TEXT),'$.factor_id') title,created,'' as_of FROM reviews"),
    "blendrisk": ("風控部","因子組合風控",_PRIVATE/"blend_risk_reviews.sqlite3","reviews",
                  "SELECT id key,id rev,json_extract(CAST(evidence AS TEXT),'$.status') title,created,'' as_of FROM reviews"),
    "ledger": ("模擬交易執行部","本機模擬提案與帳本",_PRIVATE/"vibe_paper_desk.sqlite3","desks",
               "SELECT id key,digest rev,'模擬提案 · '||substr(id,1,15) title,'' created,'' as_of FROM desks"),
    "futu": ("模擬交易執行部","Futu 模擬紀錄",_DEPTS,"paper_cycles",
             """SELECT id key,winter_result_hash(record) rev,version_id||' · '||status title,
                CASE WHEN json_extract(record,'$.position_verified') IS NOT NULL
                     THEN json_extract(record,'$.reconciled_at')
                     WHEN status <> 'prepared' THEN NULL
                     ELSE coalesce(json_extract(record,'$.order_preview.created_at'),
                                   json_extract(record,'$.prepared_at')) END created,
                signal_date as_of FROM paper_cycles"""),
}
_ARCHIVE_ID = re.compile(r"([a-z]+)-([a-f0-9]{2,800})")
_QQQ = "BR-59f9be44447fc030fec2d59e48d46d91c420ae476a2a1d43a2f9a86b4131cb6b"


def _identifier(kind, key, revision):
    # Most immutable keys already identify a content version.
    value = key if key == revision else key + "\0" + revision
    return kind + "-" + value.encode("utf-8").hex()


def archive_department(archive_id):
    entry = _CATALOG.get(archive_id.partition("-")[0])
    if entry:
        return {"投資分析部": "research", "新聞收集部": "news", "策略開發部": "strategy",
                "風控部": "risk", "模擬交易執行部": "execution"}.get(entry[0])


def _configured_sources_visible(root, source_jobs, blocked, conversation_id):
    if not source_jobs:
        return True
    from .department_sources import WorkbenchSources
    path = root / "data/commander/winter_a5.sqlite3"
    if not path.is_file():
        return False
    private = root / _PRIVATE
    sources = WorkbenchSources(root / "engine/modules/news/data/news.sqlite3", private / "research.sqlite3",
                               knowledge_db=private / "knowledge.db")
    pending, visited = list(source_jobs), set()
    with closing(_open(path)) as jobs:
        has_notes = jobs.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stage_notes'").fetchone()
        while pending:
            job = pending.pop()
            if job in visited:
                continue
            visited.add(job)
            origin = jobs.execute("SELECT result,report_job_id FROM jobs WHERE id=?", (job,)).fetchone()
            if not origin:
                return False
            results = json.loads(origin["result"])
            if origin["report_job_id"]:
                pending.append(origin["report_job_id"])
            for stage, artifact in results.items():
                if not isinstance(artifact, dict):
                    continue
                if has_notes:
                    notes = jobs.execute("SELECT notes FROM stage_notes WHERE job_id=? AND stage=?", (job, stage)).fetchone()
                    if notes:
                        artifact = dict(artifact, **json.loads(notes[0]))
                if contains_blocked(artifact, blocked):
                    return False
                required = set(artifact.get("required_task_sources", ()))
                if required:
                    readable = {r["id"] for r in artifact.get("department_references", ())
                                if r["id"] in required and sources.visible_department_reference(r, conversation_id=conversation_id)}
                    if required - readable:
                        return False
                if ((artifact.get("report_context") or {}).get("native_run_id") or
                    artifact.get("source_mode") in ("investment_research", "investment_followup")):
                    from .coordinator import _project_artifact
                    public = _project_artifact(artifact)
                    if public.get("type") == "source_unavailable" or public.get("status") == "incomplete":
                        return False
    return True


def _header(kind, row, path, blocked, cutoff, root, conversation_id=None):
    dept, label, _, _, _ = _CATALOG[kind]
    if kind == "configured" and not _configured_sources_visible(root, json.loads(row["source_jobs"]), blocked, conversation_id):
        return None
    if "metadata" in row.keys() and (contains_blocked(json.loads(row["metadata"]), blocked) or
                                     contains_blocked(json.loads(row["sources"]), blocked)):
        return None
    if "dependencies" in row.keys():
        dependencies = json.loads(row["dependencies"])
        if contains_blocked(dependencies,blocked):
            return None
        if kind=="casereview":
            with closing(_open(path)) as db:
                case = db.execute("SELECT body_json FROM research_cases WHERE id=? AND version=?",
                                  (dependencies.get("case_id"),dependencies.get("version"))).fetchone()
            if not case or contains_blocked(json.loads(case[0]),blocked):
                return None
    parent = row["parent_report"] if "parent_report" in row.keys() else None
    if isinstance(parent,str) and parent.startswith("research-report:"):
        key, _, revision = parent.removeprefix("research-report:").rpartition(":v")
        reports = root / _CATALOG["report"][2]
        if not reports.is_file() or not revision.isdigit():
            return None
        with closing(_open(reports)) as db:
            base = db.execute("""SELECT s.sources_json,s.metadata_json FROM research_reports s
                JOIN research_revisions r ON r.report_id=s.id WHERE s.id=? AND r.version=?""",(key,int(revision))).fetchone()
        if not base or contains_blocked([json.loads(base[0]),json.loads(base[1])],blocked):
            return None
    key, revision = row["key"], row["rev"]
    title = row["title"] or label
    if kind == "qlib":
        title = "Qlib · " + " / ".join(json.loads(title))
    if kind == "blend" and key == _QQQ:
        title = "QQQ 因子組合與封存驗證"
    stamp = row["created"] or ""
    # Some old immutable stores have no insertion timestamp. Their last write is an
    # upper bound on local availability, not a report creation date or market cutoff.
    available = stamp or datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
    as_of = row["as_of"] or ""
    if cutoff is not None:
        end = _cutoff(cutoff)
        if _cutoff(available) > end or (as_of and _cutoff(as_of) > end):
            return None
    out = dict(id=_identifier(kind,key,revision), title=title, department=dept, kind=label,
               as_of=as_of or stamp, revision=revision, created_at=stamp, available_by=available)
    if "origin_job_id" in row.keys():
        out["origin_job_id"] = row["origin_job_id"]
    return out


def _open(path):
    db = sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    db.create_function("winter_result_hash",1,lambda value:sha256(value.encode()).hexdigest(),deterministic=True)
    db.execute("BEGIN")
    return db


def list_archives(root, *, cutoff=None, conversation_id=None):
    root = Path(root)
    blocked = blocked_dependencies(root / _PRIVATE / "knowledge.db", conversation_id)
    results = []
    for kind, (_, _, relative, table, sql) in _CATALOG.items():
        path = root / relative
        if not path.is_file():
            continue
        try:
            with closing(_open(path)) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                    for row in db.execute(sql):
                        entry = _header(kind, row, path, blocked, cutoff, root, conversation_id)
                        if entry:
                            results.append(entry)
        except (sqlite3.Error, ValueError, OSError):
            logging.getLogger(__name__).warning("Unavailable saved research index: %s", kind, exc_info=True)
    return sorted(results,key=lambda item:(item["created_at"] or item["as_of"],item["id"]), reverse=True)


def _select(doc, *keys):
    return {key:doc[key] for key in keys if key in doc}


def _evidence(rows):
    if isinstance(rows, dict):
        if rows and all(isinstance(item,dict) for item in rows.values()):
            rows = [dict({"id":key},**item) for key,item in rows.items()]
        else:
            rows = [rows]
    output = []
    for row in rows or []:
        if not isinstance(row, dict) or not _accessible(row):
            continue
        item = _select(row, "id","title","publisher","source_name","symbol","published_at","date","captured_at",
                       "sha256","source_sha256","content_hash","source_id","doc_id","page","reference","origin","evidence_id")
        url = _public_url(row.get("url") or row.get("source_url"))
        if url:
            item["url"] = _safe_url(url)
        if item:
            output.append(item)
    return output


def _period(doc):
    cases = {}
    for name, scenario in doc.get("scenarios", {}).items():
        cases[name] = {book: data.get("metrics", {}) for book, data in scenario.get("books",{}).items()}
    return {**_select(doc,"start","end","sessions","label","control_comparison_id"), "scenarios":cases}


_ORDER_FIELDS = ("id","account","version","mode","trade_date","symbol","code","side","qty","shares",
                 "order_type","limit_price","estimated_notional","signal","approved_at","outcome",
                 "environment","strategy_version","price","quantity","opens_at","version_id","authorized_at")


def _ledger(doc):
    account = doc.get("account")
    out = _select(doc,"id","report_id","factor_id","state","start","end","mode","revision","next_day","authorized_at")
    out["account"] = (_select(account,"mode","strategy_id","state_sha256","last_day","capital","cash","holdings",
                             "nav","peak","drawdown_pct","max_drawdown_pct","dividend_receivable",
                             "total_commission","total_slippage","trade_count","total_notional") if account else None)
    out["activity"] = [_select(row,"action","at","detail") for row in doc.get("activity",())]
    out["pending_orders"] = [_select(order,*_ORDER_FIELDS) for order in (doc.get("pending") or {}).get("orders",())]
    out["journal"], out["nav_path"], out["fills"] = [], [], []
    for day in doc.get("journal",()):
        row = _select(day,"mode","date","signal_date","strategy_id","plan_sha256","signal_sha256","bars_sha256",
                      "holdings","nav","cash","drawdown_pct","dividend_receivable","opening_nav","opening_nav_after_cost",
                      "gross_notional","turnover_pct","dividends","sealed_at","signal_source_sha256","selected")
        row["order_previews"] = [_select(order,*_ORDER_FIELDS) for order in day.get("order_previews",())]
        row["fills"] = [_select(fill,"order_id","date","signal_date","symbol","side","shares","open","price",
                                "notional","commission","slippage") for fill in day.get("fills",())]
        out["fills"].extend(row["fills"])
        out["journal"].append(row)
        out["nav_path"].append(_select(row,"date","nav","cash","drawdown_pct"))
    out["entry_count"] = len(out["journal"])
    return out


def _quant(db, kind, key, root):
    table = _CATALOG[kind][3]
    row = db.execute("SELECT * FROM " + table + " WHERE id=?", (key,)).fetchone()
    if kind == "configured":
        raw = zlib.decompress(row["evidence"])
        if sha256(raw).hexdigest() != key:
            raise ValueError("Configured backtest identity mismatch")
        doc = json.loads(raw)
        return doc, _evidence(doc["source"])
    if kind == "factor":
        doc = json.loads(row["evidence"])
        if "VF-"+a1._digest(doc) != key:
            raise ValueError("Factor result identity mismatch")
        out = _select(doc,"factor_id","direction","strategy","start","end","sessions","scenario","source_sha256","comparison_id")
        out["metrics"] = {k:doc[k]["metrics"] for k in ("factor","original","equal_hold")}
        return out, _evidence(doc.get("source_details"))
    if kind == "risk":
        from .long_risk_review import _read
        return _read(tuple(row)), []
    if kind == "blendrisk":
        from .blend_risk_review import _read
        return _read(tuple(row)), []
    if kind == "ledger":
        from .vibe_paper_desk import _unpack
        doc = _unpack((row["body"],row["digest"]))
        if doc["id"] != key:
            raise ValueError("Ledger identity mismatch")
        return _ledger(doc), [{"id":doc["report_id"],"title":"來源因子報告"}]
    if kind == "futu":
        doc = json.loads(row["record"])
        if doc.get("id") != key:
            raise ValueError("Paper record identity mismatch")
        out = _select(doc,"id","strategy_id","version_id","account","environment","status","signal_date",
                      "authorized_at","prepared_at","submitted_at","opens_at","code","side","qty","limit_price",
                      "held_qty","held_before","nav","target_pct","target_dollars","filled_qty","average_fill",
                      "order_id","confirmed_preview","broker_position","expected_position","position_verified","reconciled_at")
        if preview := doc.get("order_preview"):
            out["order_preview"] = dict(_select(preview,"id","created_at"),terms=_select(preview["terms"],*_ORDER_FIELDS))
        out["mode"] = "SIMULATE"
        return out, [{"id":row["version_id"],"title":"策略版本"}]
    if kind == "qlib":
        doc = json.loads(row["result"])
        out = _select(doc,"qlib_version","strategy_version","initial_cash","as_of")
        out["scenarios"] = []
        for scenario in doc["scenarios"]:
            item = _select(scenario,"name","start","end","sessions","commission_bps","slippage_bps","spread_vs_hold_pp")
            item["strategies"] = {k:v.get("metrics",{}) for k,v in scenario.get("strategies",{}).items()}
            out["scenarios"].append(item)
        return out, _evidence(doc.get("history_sources"))
    if kind == "version":
        doc = json.loads(row["artifact"])
        return {**_select(doc,"title","summary","symbol","metrics","markdown","revision_id","report_id"),
                "version":row["number"], "strategy_id":row["strategy_id"]}, _evidence(doc.get("evidence") or doc.get("history_sources"))
    if kind == "blend":
        from .blend_backtest import _read
        doc = _read(tuple(row))
        out = _select(doc,"draft_id","spec","confirmation_id")
        if key == _QQQ and root.resolve() == Path(__file__).resolve().parents[1]:
            from . import qqq_study, qqq_proxy
            supplement = qqq_study.load_for(doc)
            out["qqq_supplement"] = _select(supplement,"id","version","incomplete","membership_basis","file_sha256","notes")
            out["qqq_supplement"]["periods"] = [_period(period) for period in supplement["windows"]]
            proxy = qqq_proxy.load_for(doc)
            out["qqq_historical_membership"] = _select(proxy,"coverage","summary","notes","proxy_risk")
    elif kind == "longfactor":
        from .long_factor_research import _unpack
        doc = _unpack(tuple(row))
        out = _select(doc,"factor_id","direction","version")
    else:
        raw = zlib.decompress(row["evidence"])
        if "SC-"+sha256(raw).hexdigest() != key:
            raise ValueError("Strategy comparison identity mismatch")
        doc = json.loads(raw)
        out = _select(doc,"label","start","end","sessions")
    out["periods"] = [_period(period) for period in doc.get("periods",[doc])]
    evidence = _evidence(doc.get("source",{}))
    if kind == "blend":
        evidence += [{"title":name,"sha256":value} for name,value in doc.get("source",{}).items()
                     if isinstance(value,str) and re.fullmatch("[a-f0-9]{64}",value)]
    return out, evidence


def _detail(db, kind, key, root):
    if kind in ("case","casereview","sectorcase","hypothesis","audit","eventstudy"):
        sql = _CATALOG[kind][4]
        stored = db.execute("SELECT dependencies FROM ("+sql+") WHERE key=?",(key,)).fetchone()[0]
        doc = json.loads(stored)
        if kind in ("hypothesis","audit","eventstudy") and key.rsplit("-",1)[-1] != sha256(stored.encode()).hexdigest():
            raise ValueError("Research receipt identity mismatch")
        if kind=="case":
            return _select(doc,"id","version","title","sector","as_of","deadline","mode","hypothesis","counterargument",
                           "invalidation","metrics","status","source_fingerprint","independent_source_count"), _evidence(doc.get("source_snapshots"))
        if kind=="casereview":
            return _select(doc,"id","case_id","version","observed_at","evaluation","observations","lesson","error_type",
                           "verdict","status","source_fingerprint"), _evidence(doc.get("source_snapshots"))
        if kind=="sectorcase":
            return _select(doc,"case_id","version","title","sector","as_of","review_at","mode","hypothesis","conditions",
                           "invalidation","investment_view","condition_results","action","action_reason","direction",
                           "comparison","origin","method_receipt"), _evidence(doc.get("source_snapshots") or doc.get("evidence"))
        if kind=="hypothesis":
            record = doc["record"]
            return _select(record,"hypothesis_id","title","thesis","invalidation_notes","universe","signal_definition",
                           "status","data_sources","run_cards"), _evidence(record.get("data_sources"))
        if kind=="eventstudy":
            return _select(doc,"title","asset","benchmark","published_at","cutoff","first_session","sessions","car_pct",
                           "abnormal_pct","estimation_sessions","return_basis","asset_sha256","benchmark_sha256"), _evidence([doc,doc.get("corroboration")])
        detail = _select(doc,"checked","sampled","status","checks","previous_audit","observation_entry")
        detail["report"] = _select(doc["packet"],"title","source_id","report_sha256")
        refs = []
        for check in detail.get("checks",()):
            for suffix in ("","2"):
                if check.get("fetched_source"+suffix):
                    check["fetched_source"+suffix] = _safe_url(check["fetched_source"+suffix])
                    refs.append({"title":check.get("label"),"url":check["fetched_source"+suffix],
                                 "date":check.get("reference_date"+suffix)})
        return detail, _evidence(refs)
    if kind == "report":
        row = db.execute("""SELECT r.body,r.version,s.sources_json FROM research_revisions r
            JOIN research_reports s ON s.id=r.report_id WHERE r.id=?""", (key,)).fetchone()
        return {"markdown":row["body"],"version":row["version"]}, _evidence(json.loads(row["sources_json"]))
    if kind == "daily":
        row = db.execute("SELECT evidence FROM briefs WHERE id=?", (key,)).fetchone()
        doc = json.loads(row[0])
        if "VN-"+a1._digest(doc) != key:
            raise ValueError("Daily brief identity mismatch")
        return _select(doc,"day","as_of","status","mode","coverage","analysis","strategy","candidates"), _evidence(doc.get("evidence"))
    if kind == "weekly":
        row = db.execute("SELECT body FROM weekly_reports WHERE id=?", (key,)).fetchone()
        doc = json.loads(row[0])
        return _select(doc,"title","summary","markdown","coverage","week_end","themes","opportunities"), _evidence(doc.get("evidence"))
    return _quant(db, kind, key, root)


def read_archive(root, archive_id, *, cutoff=None, conversation_id=None):
    """Resolve an exact saved result under the same scope for reading or follow-up."""
    match = _ARCHIVE_ID.fullmatch(archive_id) if isinstance(archive_id,str) else None
    if not match or match[1] not in _CATALOG:
        return None
    kind = match[1]
    try:
        encoded = bytes.fromhex(match[2]).decode()
    except (UnicodeDecodeError,ValueError):
        return None
    key, _, revision = encoded.partition("\0")
    revision = revision or key
    root = Path(root)
    _, _, relative, table, sql = _CATALOG[kind]
    path = root/relative
    if not path.is_file():
        return None
    with closing(_open(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            return None
        row = db.execute("SELECT * FROM (" + sql + ") WHERE key=? AND rev=?", (key,revision)).fetchone()
        if row is None:
            return None
        blocked = blocked_dependencies(root / _PRIVATE / "knowledge.db", conversation_id)
        header = _header(kind,row,path,blocked,cutoff,root,conversation_id)
        if header is None:
            return None
        detail, evidence = _detail(db,kind,key,root)
        if contains_blocked(detail,blocked) or contains_blocked(evidence,blocked):
            return None
    summary = detail.get("summary") or detail.get("markdown") or ""
    if not isinstance(summary, str):
        summary = json.dumps(summary,ensure_ascii=False)
    if not summary:
        summary = header["title"] + " · " + header["kind"]
        if detail.get("status") or detail.get("state"):
            summary += " · " + str(detail.get("status") or detail["state"])
    return {**header,"summary":summary[:1400],"detail":detail,"evidence":evidence}
