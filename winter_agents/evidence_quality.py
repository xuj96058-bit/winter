"""Daily source coverage as known at an explicit cutoff, without opening any writer."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3


# The collector's 08:00 Hong Kong boundary is midnight UTC.
UTC = timezone.utc
NOTICES = frozenset(("title_only","announcement_metadata","filing_notice","notice_only","document_link"))
EXCERPTS = frozenset(("issuer_pdf_excerpt","issuer_ocr_excerpt","partial_text","sec_filing_financials"))


def clock(value):
    t = value if isinstance(value,datetime) else datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise ValueError("Explicit timezone required")
    return t.astimezone(UTC)


def snapshot(path=None, *, cutoff=None, sources=None, days=30):
    from . import daily_news_events, news_signal_channels
    now = datetime.now(UTC)
    until = min(now,clock(cutoff)) if cutoff else now
    if type(days) is not int or not 1 <= days <= 120:
        raise ValueError("Invalid observation window")
    start = until.replace(hour=0,minute=0,second=0,microsecond=0) - timedelta(days=days-1)
    store = Path(path or daily_news_events.DEFAULT_DB)
    unavailable = dict(as_of=until.isoformat(), status="no_receipts", sources=[], counts={},
                       latest_text=None, days=days)
    if not store.is_file():
        return unavailable
    try:
        with closing(sqlite3.connect(store.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "collection_runs" not in tables:
                return unavailable
            # Current settings describe monitoring only. Never apply today's switch to historical research.
            configured = None
            if sources is not None:
                configured = set(sources)
            elif not cutoff:
                enabled = dict(db.execute("SELECT source_id,enabled FROM collection_schedules")) if "collection_schedules" in tables else {}
                configured = {s.id for s in news_signal_channels.catalog() if enabled.get(s.id,s.enabled)}
            rows = db.execute("""SELECT source_id,run_at,status,selected,usable_text,gap,limited
                FROM collection_runs WHERE julianday(run_at)<=julianday(?) ORDER BY julianday(run_at),id""",
                (until.isoformat(),))
            by_source = {k:[] for k in (configured or ())}
            for row in rows:
                sid = row["source_id"]
                if configured is not None and sid not in configured:
                    continue
                when = clock(row["run_at"])
                if when <= until:
                    by_source.setdefault(sid,[]).append((when,row))
    except (OSError,ValueError,sqlite3.Error,TypeError):
        return dict(unavailable,status="unreadable")
    items = []
    due = observed = 0
    for sid, history in sorted(by_source.items()):
        checked, last = history[-1] if history else (None,None)
        usable = [t for t,r in history if r["status"] in ("ok","partial") and r["usable_text"]>0]
        successful = [t for t,r in history if r["status"] in ("ok","empty") and not r["gap"] and not r["limited"]]
        active_days = {t.date() for t,_ in history if t>=start}
        first = max(history[0][0].date(),start.date()) if history else None
        missing = [str(first+timedelta(days=i)) for i in range((until.date()-first).days)
                   if first+timedelta(days=i) not in active_days] if first else []
        finished = (until.date()-first).days if first else 0
        due += finished
        observed += finished-len(missing)
        if checked is None:
            state = "unseen"
        elif checked.date()!=until.date():
            state = "overdue"
        elif last["status"] not in ("ok","empty","partial"):
            state = "failed"
        elif last["gap"] or last["limited"] or last["status"]=="partial":
            state = "partial"
        elif last["selected"] and not last["usable_text"]:
            state = "notice_only"
        elif last["usable_text"] < last["selected"]:
            state = "mixed"
        elif not last["selected"]:
            state = "empty"
        else:
            state = "text"
        items.append(dict(id=sid,state=state,checked=checked.isoformat() if checked else None,
                      last_text=usable[-1].isoformat() if usable else None,
                      last_complete=successful[-1].isoformat() if successful else None,
                      selected=last["selected"] if last else 0, usable=last["usable_text"] if last else 0,
                      limited=last["limited"] if last else 0, unobserved_days=missing,
                      finished_windows=finished, checked_windows=finished-len(missing)))
    counts = Counter(i["state"] for i in items)
    last = max((i["last_text"] for i in items if i["last_text"]),default=None)
    status = ("no_receipts" if not items else "gaps" if set(counts)-{"text","empty"} or any(
              i["unobserved_days"] for i in items) else "checked")
    return dict(as_of=until.isoformat(),status=status,counts=dict(counts),sources=items,latest_text=last,days=days,
                finished_windows=due,checked_windows=observed,
                receipt_rate_pct=round(100*observed/due,2) if due else None)


def annotation(report, evidence, tr):
    notes = []
    gap = [r["id"] for r in report["sources"] if r["state"] not in {"text","empty"}]
    if report["status"] in ("no_receipts","unreadable"):
        notes.append(tr("缺乏可核對的收集紀錄。","Collection receipts unavailable."))
    elif gap:
        shown = ", ".join(gap[:6])
        notes.append(tr(f"截至該時點，新聞庫有 {len(gap)} 個來源未能確認完整收集，包括 {shown}。",
                        f"At the cutoff {len(gap)} feeds had incomplete coverage, including {shown}."))
    if any(r["unobserved_days"] for r in report["sources"]):
        notes.append(tr("部分日期缺少收集紀錄，不能據此推斷當日沒有事件。",
                        "Some days lack collection receipts. Silence is not evidence of no event."))
    scopes = [r.get("excerpt_kind") for r in evidence]
    n = sum(scope in NOTICES for scope in scopes)
    if n:
        notes.append(tr(f"{n} 份僅有通知或標題，不能推斷內文或財務影響。",
                        f"{n} notices lack body text. Do not infer terms or financial impact."))
    if any(scope in EXCERPTS for scope in scopes):
        notes.append(tr("節錄只覆蓋文件部分內容，重大條款需核對原文。","Excerpts are partial. Check material terms against the original."))
    if "issuer_ocr_excerpt" in scopes:
        notes.append(tr("OCR 數字需人工核對。","Verify OCR figures manually."))
    return " ".join(notes)
