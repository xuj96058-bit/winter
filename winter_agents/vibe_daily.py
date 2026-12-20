"""Free local daily news research. The scheduler never requests a cloud model or places orders."""
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from threading import Event, Thread
from uuid import uuid4
import json
import re

from . import a1, model_tools, news_model_context, vibe_daily_store as store
from .vibe_daily_store import history, load, linked, review_topic, reviewed


HK = timezone(timedelta(hours=8))
WINDOW = 7
MODEL_LIMIT = model_tools.MAX_ITEMS


def _now():
    return datetime.now(timezone.utc)


def _date(day):
    if not isinstance(day,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",day):
        raise ValueError("請用 YYYY-MM-DD 日期。 / Use a YYYY-MM-DD date.")
    return date.fromisoformat(day)


def _cutoff(d):
    return datetime.combine(d, time(8), HK).astimezone(timezone.utc)


def _last_due(now):
    d = now.astimezone(HK).date()
    return d if _cutoff(d) <= now else d-timedelta(days=1)


def settings():
    cfg = store.config()
    return {k:cfg.get(k,default) for k,default in
            (("enabled",False),("feed_enabled",False),("model_enabled",False),("last_day",None),("last_error",None),
             ("last_result",None),("skipped_days",0),("last_feed",None))}


def set_settings(enabled, *, feed_enabled=False, model_enabled=False):
    if any(type(flag) is not bool for flag in (enabled,feed_enabled,model_enabled)):
        raise ValueError("Invalid daily settings")
    with store.db(write=True) as c:
        row = c.execute("SELECT v FROM config WHERE k='enabled'").fetchone()
        activate = enabled and not (row and json.loads(row[0]))
        updates = dict(enabled=enabled,feed_enabled=enabled and feed_enabled,model_enabled=enabled and model_enabled)
        if activate:
            updates.update(last_day=(_last_due(_now())-timedelta(days=1)).isoformat(),last_error=None)
        store.set_keys(c,**updates)
    return settings()


def status():
    from . import vibe_news, news_signal_auto
    cfg = settings()
    master = news_signal_auto.status()
    if master["enabled"]:
        cfg.update(enabled=True, feed_enabled=True, model_enabled=True, auto_managed=True,
                   last_result=(master.get("last_cycle") or {}).get("brief_id"))
    latest = vibe_news.catalog().get("latest_available_at")
    now = _now()
    with news_model_context.using(model_tools):
        classifier = model_tools.status()
    return dict(cfg, today=now.astimezone(HK).date().isoformat(), latest_due=_last_due(now).isoformat(),
                next_day=(_last_due(now)+timedelta(days=1)).isoformat(),cutoff_hour=8,
                model=classifier, cloud_budget_usd=0, latest_available_at=latest)


def _model(rows, want):
    if not want or not rows:
        return dict(status="no_evidence" if want else "not_requested", model="", labels=[])
    # Old model_enabled preferences only opt into free topic labels. Never inherit a paid research context.
    items = [{k: str(r.get(k) or "") for k in ("id","title","publisher","excerpt")} for r in rows]
    labels, offered = [], 0
    for i in range(0,len(items),MODEL_LIMIT):
        batch = items[i:i+MODEL_LIMIT]
        offered += len(batch)
        with news_model_context.using(model_tools):
            outcome = model_tools.annotate(batch)
        if outcome.get("status") not in {"completed","unavailable","failed"}:
            outcome=dict(status="failed",model="",reason="Invalid model response")
        if outcome["status"]!="completed":
            break
        current=outcome.get("labels",[])
        if ([l.get("evidence_id") for l in current]!=[r["id"] for r in batch]
                or any(l.get("topic") not in model_tools.TOPICS for l in current)):
            outcome=dict(status="failed",model="",reason="Invalid model labels")
            break
        labels.extend(current)
    return dict(outcome,labels=labels,offered_count=offered,classified_count=len(labels),eligible_count=len(rows))


def _build(moment, mode, use_model, kind):
    from . import vibe_news, vibe_news_market
    if mode not in ("point_in_time","retrospective") or type(use_model) is not bool:
        raise ValueError("研究模式無效。 / Invalid research mode.")
    if moment > _now():
        raise ValueError("所選日尚未到香港時間 08:00。 / The selected 08:00 HK cutoff is in the future.")
    utc = moment.astimezone(timezone.utc).isoformat(timespec="seconds")
    packet = vibe_news.scan(utc,days=WINDOW,limit=30,mode=mode)
    rows, candidates = packet["evidence"],packet["candidates"]
    ids = {r["id"] for r in rows}
    analysis = []
    grouped = defaultdict(set)
    for candidate in candidates:
        symbol = candidate["symbol"]
        sector = candidate.get("sector_etf")
        refs = sorted(set(candidate["evidence_ids"]))
        if not refs or not set(refs) <= ids:
            raise ValueError("候選公司缺少原文依據。 / Unlinked company mention.")
        analysis.append(dict(symbol=symbol,sector_etf=sector,evidence_ids=refs,
            question=f"原文對 {symbol} 實際披露了甚麼？哪些說法還需要另一份公司公告核對？",
            question_en=f"What does the source disclose about {symbol}, and which claims need another company filing?"))
        if sector in a1.SECTORS:
            grouped[sector].update(refs)
    strategy = [dict(sector_etf=s,evidence_ids=sorted(refs),factor_id="academic_high52w",
        question=f"在獨立的 11 隻 ETF 價格回測中，{s} 的 52 週高點排名如何？新聞只用來提出問題。",
        question_en=f"How does {s} rank by 52-week high in a separate 11-ETF price study? The news only motivates the question.")
        for s,refs in sorted(grouped.items())]
    tasks = [dict(symbol=r["symbol"], evidence_ids=r["evidence_ids"],
                  question=f"核對 {r['symbol']} 不同原文是否支持同一判斷，找出矛盾、共同來源和仍缺的獨立證據。",
                  question_en=f"Compare the evidence for {r['symbol']}, flag contradictions, repeated attribution and missing independent sources.",
                  state="needs_second_source" if len({x["publisher"] for x in rows if x["id"] in r["evidence_ids"]})<2
                        else "blocked_budget") for r in analysis]
    return store.save(dict(packet, as_of=utc, day=moment.astimezone(HK).date().isoformat(),
        status="ready" if rows else "no_evidence", cutoff_kind=kind, mode=mode,
        window_days=WINDOW,analysis=analysis,strategy=strategy,model=_model(rows,use_model),
        market_context=[vibe_news_market.snapshot(s,moment) for s in sorted(grouped)],
        cloud=dict(status="blocked_budget",spent_usd=0,reason="zero_budget",automatic=False,tasks=tasks),
        manual_notes=[],research_only=True,version=1))


def run(day, *, mode="point_in_time", use_model=False):
    return _build(_cutoff(_date(day)),mode,use_model,"daily_0800")


def run_now(*,use_model=False):
    return _build(_now(),"point_in_time",use_model,"now")


def refresh_feeds():
    from . import vibe_feed_refresh
    return vibe_feed_refresh.refresh()


def bind_comparison(origin, factor_report):
    from . import vibe_reports
    brief = load(origin["brief_id"])
    report = vibe_reports.load(factor_report["id"])
    if (not any(s["sector_etf"]==origin.get("sector_etf") and s["factor_id"]==origin.get("factor_id")
                for s in brief["strategy"]) or report["factor_id"] != origin.get("factor_id")):
        raise ValueError("研究與因子不相符。 / Factor research handoff mismatch.")
    with store.db(write=True) as c:
        c.execute("INSERT OR IGNORE INTO links VALUES (?,?,?,?)",
                  (brief["id"],report["id"],origin["sector_etf"],_now().isoformat()))
    return report["id"]


def tick():
    """One bounded catch-up while Winter is running. Lease prevents concurrent desktop instances fetching twice."""
    cfg = settings()
    if not cfg["enabled"]:
        return []
    now, token = _now(),uuid4().hex
    latest = _last_due(now)
    with store.db(write=True) as c:
        state={r[0]:json.loads(r[1]) for r in c.execute("SELECT k,v FROM config")}
        if not state.get("enabled") or float(state.get("lease_until",0))>now.timestamp():
            return []
        completed=_date(state["last_day"])
        feed_due=state.get("feed_enabled") and state.get("last_feed_date")!=now.astimezone(HK).date().isoformat()
        if completed>=latest and not feed_due:
            return []
        store.set_keys(c,lease_token=token,lease_until=now.timestamp()+300)
    reports=[]
    try:
        if feed_due and settings()["feed_enabled"]:
            fetched=refresh_feeds()
            with store.db(write=True) as c:
                store.set_keys(c,last_feed_date=now.astimezone(HK).date().isoformat(),last_feed=fetched)
        first=max(completed+timedelta(days=1),latest-timedelta(days=6))
        skipped=max(0,(first-completed).days-1)
        for i in range(max(0,(latest-first).days+1)):
            if not settings()["enabled"]:
                break
            day=(first+timedelta(days=i)).isoformat()
            with store.db() as c:
                old=c.execute("SELECT brief_id FROM scheduled WHERE day=?",(day,)).fetchone()
            with store.db(write=True) as c:
                owner=c.execute("SELECT v FROM config WHERE k='lease_token'").fetchone()
                if not owner or json.loads(owner[0])!=token:
                    break
                store.set_keys(c,lease_until=_now().timestamp()+900)
            report=load(old[0]) if old else run(day,use_model=settings()["model_enabled"])
            with store.db(write=True) as c:
                c.execute("INSERT OR IGNORE INTO scheduled VALUES (?,?)",(day,report["id"]))
                store.set_keys(c,last_day=day,last_result=report["id"],last_error=None)
                if i==0 and skipped:
                    store.set_keys(c,skipped_days=state.get("skipped_days",0)+skipped)
            reports.append(report["id"])
    except Exception as exc:
        with store.db(write=True) as c:
            store.set_keys(c,last_error=type(exc).__name__)
    finally:
        with store.db(write=True) as c:
            row=c.execute("SELECT v FROM config WHERE k='lease_token'").fetchone()
            if row and json.loads(row[0])==token:
                store.set_keys(c,lease_token=None,lease_until=0)
    return reports


def _tick_once():
    reports = tick()
    # A restart can retry the last committed RSS batch without fetching it a second time.
    cfg = settings()
    feed = cfg.get("last_feed") or {}
    if cfg["enabled"] and cfg["feed_enabled"] and any(s.get("status") == "ok" for s in feed.get("sources", [])):
        from .news_signal_replay import after_collection
        with news_model_context.using(model_tools):
            after_collection(feed.get("checked_at"), use_model=cfg["model_enabled"])
    return reports


def start_monitor(*, coordinator=None):
    """In-process desktop monitor. No OS schedule and no work when disabled."""
    stop=Event()
    def watch():
        from . import news_signal_auto as auto
        from .local_trading_desk import LocalTradingDesk
        while not stop.is_set():
            try:
                auto.WAKE.clear()
                if auto.status()["enabled"]:
                    auto.tick(desk_factory=lambda: LocalTradingDesk("news", mode="proposals",
                                                                    coordinator=coordinator))
                else:
                    _tick_once()
            except Exception:
                import logging
                logging.exception("Vibe daily monitor could not check its schedule")
            auto.WAKE.wait(30)
    thread=Thread(target=watch,name="winter-vibe-daily",daemon=True)
    thread.start()
    return stop
