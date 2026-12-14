"""Select source-linked daily events locally before dispatching a research request."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from itertools import zip_longest
import json
from pathlib import Path
import re
import sqlite3

from early_winter_news.entities import normalize_ticker
from .equity import _cutoff, equity_candidates

_DB = Path(__file__).resolve().parents[1] / "engine/modules/news/data/news.sqlite3"
_HK = timezone(timedelta(hours=8))
_PORTFOLIO = re.compile(r"持[倉仓]|(?:我|我的|這個|这个)(?:投[資资])?[組组]合|\b(?:my|our) (?:portfolio|holdings|positions)\b", re.I)
_WATCH = re.compile(r"自[選选]股?|我(?:在|所)?(?:[關关]注|追[蹤踪]|留意)的|\b(?:my|our) watch\s?list\b|companies I (?:follow|track)", re.I)
_FOLLOWED = re.compile(r"我(?:在|所)?(?:[關关]注|追[蹤踪]|留意)的|companies I (?:follow|track)", re.I)
_DISCOVER = re.compile(r"(?:名[單单]|持[倉仓]|自[選选]).{0,4}(?:以外|之外)|新(?:的)?(?:公司|[機机][會会])|(?:尚未|[還还][沒没])留意|outside (?:my |the )?(?:list|watchlist|portfolio)|new opportunities", re.I)
_DAILY = re.compile(r"(?:今天|今日|最近|近期).{0,12}(?:值得留意|值得[關关]注|重大事件)|(?:today.s|latest) (?:major events|market movers)", re.I)
_REVISION = re.compile(r"(?:[過过]去|最近|前).{0,5}次|修[訂订正]|歷次|历次|previous (?:revisions|guidance)|last (?:\d+|three|two) (?:times|revisions|guidance)", re.I)
_IMPACT = re.compile(r"影[響响]|[佔占]比|比重|敞口|曝[險险]|exposure|impact|affect|weight|allocation at risk", re.I)
_REFER = re.compile(r"[這这那](?:件事|[條条則则篇宗個个些](?:公告|新[聞闻]|事件|消息)?)|上述|剛才|刚才|\b(?:this|these|that|those) (?:news|event|release|filing|announcement)s?", re.I)
_TOPICS = {
    "guidance": r"指引|財測|财测|guidance|outlook revision",
    "profit_warning": r"盈[警利].{0,2}[警預预]|盈警|profit warning",
    "earnings": r"業績|业绩|財報|财报|earnings",
    "sales": r"銷售|销售|sales",
    "merger": r"收[購购]|[併并][購购]|acquisition|merger",
    "regulatory": r"監管|监管|regulatory",
    "capital_action": r"回[購购]|增發|增发|buyback|repurchase",
}
_MATERIAL = {"profit_warning", "earnings", "sales", "guidance", "merger", "regulatory", "capital_action"}
_NOTICE_TOPICS = {"analyst_target": r"目[標标][價价]|price targets?",
                  "filing_notice": r"申[報报]|備案|备案|filing(?:s| notice)?\b|\b(?:10-[KQ]|8-K)\b"}
_HEADLINE = re.compile("|".join(_TOPICS.values()), re.I)
_JOIN_SCOPES = re.compile(r"也|同時|同时|兼顧|兼顾|以及|和名[單单]以外|加上|as well|both|and outside", re.I)
_MARKETS = {"US": r"美股|美[國国]股票|U\.?S\.? (?:stocks?|equities)",
            "HK": r"港股|香港股票|(?:HK|Hong Kong) (?:stocks?|equities)",
            "CN": r"A股|滬股|沪股|深股|mainland (?:stocks?|equities)",
            "TW": r"[臺台]股|Taiwan(?:ese)? (?:stocks?|equities)",
            "JP": r"日股|Japanese (?:stocks?|equities)"}


def _listing_market(symbol):
    suffix = symbol.rsplit(".", 1)[-1]
    if suffix in ("HK", "SZ", "SH", "BJ", "TW", "TWO", "T"):
        return {"SZ":"CN", "SH":"CN", "BJ":"CN", "TWO":"TW", "T":"JP"}.get(suffix, suffix)
    if re.fullmatch(r"[A-Z]{1,6}(?:[.-][AB])?", symbol):
        return "US"
    return ""


def _codes(value):
    items = re.split(r"[,，、;；\s]+", value.strip()) if isinstance(value, str) else value
    result = set()
    for item in items:
        if not item:
            continue
        symbol = normalize_ticker(item)
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,18}", symbol) or symbol.isdigit():
            raise ValueError("請使用含市場的股票代號，例如 AAPL、0700.HK。 / Use a qualified ticker.")
        result.add(symbol)
    if len(result) > 500:
        raise ValueError("每份名單最多 500 個代號。 / Each list supports 500 tickers.")
    return result


def _stored(db, cutoff=None):
    row = None
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_news_personal_lists'").fetchone():
        sql = "SELECT holdings,watchlist FROM daily_news_personal_lists"
        args = ()
        if cutoff:
            sql += " WHERE julianday(saved_at)<=julianday(?)"
            args = (cutoff,)
        row = db.execute(sql + " ORDER BY id DESC LIMIT 1", args).fetchone()
    return dict(holdings=set(json.loads(row[0])) if row else set(), watchlist=set(json.loads(row[1])) if row else set())


def settings_symbols(*, db_path=None):
    path = Path(db_path or _DB)
    if not path.is_file():
        return {"holdings": set(), "watchlist": set()}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return _stored(db)


def save_symbols(holdings, watchlist, *, db_path=None, expected=None):
    lists = dict(holdings=_codes(holdings), watchlist=_codes(watchlist))
    path = Path(db_path or _DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS daily_news_personal_lists
            (id INTEGER PRIMARY KEY, saved_at TEXT NOT NULL, holdings TEXT NOT NULL, watchlist TEXT NOT NULL)""")
        current = _stored(db)
        if expected is not None and current != expected:
            raise ValueError("名單已變更，請重新載入。 / Reload the changed lists.")
        if current != lists:
            db.execute("INSERT INTO daily_news_personal_lists(saved_at,holdings,watchlist) VALUES(?,?,?)",
                       (datetime.now(timezone.utc).isoformat(), json.dumps(sorted(lists["holdings"])),
                        json.dumps(sorted(lists["watchlist"]))))
    return lists


def tracked_symbols(*, db_path=None, as_of=None):
    path = Path(db_path or _DB)
    if not path.is_file():
        return {"holdings": set(), "watchlist": set()}
    cutoff = _cutoff(as_of).isoformat() if as_of else None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        groups = _stored(db, cutoff)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='saved_searches'").fetchone():
            rows = db.execute("""SELECT json_extract(filters_json,'$.ticker') FROM saved_searches
                WHERE (? IS NULL OR julianday(updated_at)<=julianday(?))""", (cutoff, cutoff))
            groups["watchlist"].update(symbol for (raw,) in rows if (symbol := normalize_ticker(raw)))
    return groups


def scoped_question(question):
    return bool(_PORTFOLIO.search(question) or _WATCH.search(question) or _DISCOVER.search(question) or _DAILY.search(question))


def asks_portfolio_impact(question):
    return bool(_PORTFOLIO.search(question) and _IMPACT.search(question))


def follows_portfolio_event(question):
    return asks_portfolio_impact(question) and bool(_REFER.search(question))


def prior_event_exposure(news, cutoff, db_path):
    from .daily_news_exposure import aggregate_exposure
    affected = set()
    for row in news.get("evidence", []):
        affected.update(row.get("symbols") or ([row["symbol"]] if row.get("symbol") else []))
    return dict(news, portfolio_exposure=aggregate_exposure(affected, as_of=cutoff, db_path=db_path))


_FACT_TOPICS = {**_TOPICS, "revenue": r"收入|營收|营收|revenue", "margin": r"毛利|利潤率|利润率|margin",
                "earnings": r"盈利|每股盈|獲利|获利|earnings|profit|\bEPS\b",
                "cash_flow": r"現金流|现金流|cash flow", **_NOTICE_TOPICS}


def _selected_facts(row, question):
    wanted = {label for label, pattern in _FACT_TOPICS.items() if re.search(pattern, question, re.I)}
    ranked = []
    for fact in row.get("facts", []):
        quote = fact.get("quote")
        if not isinstance(quote, str) or not quote:
            continue
        matches = {label for label in wanted if fact.get("label") == label or re.search(_FACT_TOPICS[label], quote, re.I)}
        change = fact.get("guidance_change") or {}
        if change and "guidance" in wanted:
            matches.add("guidance")
        ranked.append((fact, matches, bool(change)))
    chosen, covered = [], set()
    while ranked and len(chosen) < 4:
        index = max(range(len(ranked)), key=lambda i: (
            len(ranked[i][1] - covered), bool(ranked[i][1]), ranked[i][2], len(ranked[i][1])))
        fact, matches, _ = ranked.pop(index)
        covered.update(matches)
        selected = {k: fact[k] for k in ("label", "offset", "field") if k in fact}
        selected["quote"] = fact["quote"][:360]
        if change := fact.get("guidance_change"):
            selected["guidance_change"] = {k: change[k] for k in ("previous", "new", "unit", "period") if k in change}
        chosen.append(selected)
    return chosen


def _source(row, subject, question):
    from .department_sources import _public_url
    from .evidence_quality import NOTICES
    url = _public_url(row["url"])
    if not url:
        return None
    return dict(id="daily:" + str(row["version_id"]), event_id=row["event_id"], title=row["title"],
                symbol=subject, publisher=row["publisher"], date=row.get("published_at") or row["available_at"],
                url=url, kind="primary" if row.get("source_kind") in ("company", "official", "regulator", "central_bank") else "report",
                origin="daily_news", symbols=sorted(row.get("symbols", ())), available_at=row["available_at"], processed_at=row["processed_at"],
                event_type=row["event_type"], period=row.get("period"), excerpt=row.get("excerpt", "")[:550],
                excerpt_kind=row["content_scope"], source_sha256=row["source_sha256"],
                facts=[] if row["content_scope"] in NOTICES else _selected_facts(row, question))


def daily_packet(question, cutoff, language, db_path):
    """Return None when the existing subject-specific lookup should handle the request."""
    from . import daily_news_events
    from .department_queries import _news_artifact
    from .market_research import is_stock_discovery
    from .output_language import wording
    from .a1 import _tokens

    explicit = equity_candidates(question)
    explicit.update(symbol for symbol in re.findall(r"\$([A-Z][A-Z0-9.-]{0,8})\b", question))
    if follows_portfolio_event(question) and not explicit:
        # A preceding news artifact is resolved by Coordinator before this lookup.
        t = wording(language)
        packet = _news_artifact(t("組合影響", "Portfolio impact"), "", [], t)
        note = t("請指定新聞標題、公司或上一則事件，才能核對這件事涉及的持倉。",
                 "Specify the headline, company, or previous event to identify the affected holdings.")
        return dict(packet, queries=[], origin="daily_news", as_of=cutoff, summary=note, markdown=note, local_scope_gap=True)
    interests = _PORTFOLIO.search(question) or _WATCH.search(question)
    outside = bool(_DISCOVER.search(question))
    broad = bool(is_stock_discovery(question) or _DAILY.search(question))
    topics = {name for name, pattern in _TOPICS.items() if re.search(pattern, question, re.I)}
    notice_topics = {name for name, pattern in _NOTICE_TOPICS.items() if re.search(pattern, question, re.I)}
    sectors, _ = _tokens(question)
    from .investment_research import SECTOR_BY_SYMBOL
    if re.search(r"科技股|半[導导][體体]|semiconductors?", question, re.I):
        sectors.add("XLK")
    markets = {name for name, pattern in _MARKETS.items() if re.search(pattern, question, re.I)}
    if not (explicit or interests or outside or broad or topics):
        return None
    deadline = min(_cutoff(cutoff), datetime.now(timezone.utc))
    groups = tracked_symbols(db_path=db_path, as_of=deadline.isoformat())
    tracked = set.union(*groups.values())
    priority = set()
    if _PORTFOLIO.search(question):
        priority.update(groups["holdings"])
    if _WATCH.search(question):
        priority.update(groups["watchlist"])
    if _FOLLOWED.search(question):
        priority.update(groups["holdings"])
    if not interests:
        priority = tracked
    only_tracked = bool(interests and not outside)
    symbols = explicit or (priority if only_tracked else set())
    history = bool(_REVISION.search(question))
    since = deadline - timedelta(days=7 if re.search(r"最近|近期|latest|recent", question, re.I) else 30)
    if re.search(r"今天|今日|\btoday\b", question, re.I):
        since = deadline.astimezone(_HK).replace(hour=0, minute=0, second=0, microsecond=0)
    if history:
        since = None
    skipped_notice = False
    def scan(symbol_filter):
        return daily_news_events.iter_event_versions(deadline.isoformat(), db_path=db_path,
            symbols=sorted(symbol_filter), since=since.isoformat() if since else None, latest_only=not history)

    def choose(rows, *, outside_only=False, unknown_ok=False, limit=12):
        nonlocal skipped_notice
        selected, events, subjects = [], set(), {}
        for row in rows:
            codes = set(row.get("symbols", []))
            matched = codes & symbols if symbols else codes
            if not explicit and (markets or sectors):
                matched = {s for s in matched if (not markets or _listing_market(s) in markets)
                           and (not sectors or SECTOR_BY_SYMBOL.get(s) in sectors)}
                if not matched:
                    continue
            if (symbols and not matched) or (outside_only and codes & tracked):
                continue
            if outside_only and not codes and not (unknown_ok and row["source_kind"] in ("company", "official")
                                                   and row["event_type"] in _MATERIAL - {"regulatory"}):
                continue
            if not history and since and _cutoff(row.get("published_at") or row["available_at"]) < since:
                continue
            category = row["event_type"]
            if category in _NOTICE_TOPICS and category not in notice_topics and (topics or outside_only or broad or notice_topics):
                skipped_notice = True
                continue
            if notice_topics and not topics and category not in notice_topics:
                continue
            if category not in notice_topics and topics and category not in topics and not any(
                re.search(_TOPICS[name], row["title"] + " " + row.get("excerpt", ""), re.I) for name in topics
            ):
                continue
            if outside_only and row["event_type"] not in _MATERIAL and not _HEADLINE.search(row["title"]):
                continue
            key = row["version_id"] if history else row["event_id"]
            symbol = next(iter(sorted(matched & (explicit or priority) or matched)), "")
            if key in events or (not explicit and not history and subjects.get(symbol, 0) >= (2 if symbol else 1)):
                continue
            source = _source(row, symbol, question)
            if source:
                selected.append(source)
                events.add(key)
                subjects[symbol] = subjects.get(symbol, 0) + 1
            if len(selected) >= limit:
                break
        return selected

    if explicit:
        # Round-robin across named companies so one busy issuer cannot crowd out its peers.
        per_company = [choose(scan([symbol]), limit=12) for symbol in sorted(explicit)]
        evidence = [row for chunk in zip_longest(*per_company) for row in chunk if row]
    elif only_tracked:
        evidence = choose(scan(priority)) if priority else []
    elif outside and not (interests and _JOIN_SCOPES.search(question)):
        evidence = choose(scan(()), outside_only=True)
    elif broad or outside:
        followed = choose(scan(priority), limit=6) if priority else []
        evidence = followed + choose(scan(()), outside_only=True, unknown_ok=not outside, limit=12 - len(followed))
    else:
        evidence = choose(scan(()))
    evidence = list({row["id"]: row for row in evidence}.values())[:12]
    if not evidence and not (interests or outside or _DAILY.search(question) or skipped_notice):
        return None
    t = wording(language)
    artifact = _news_artifact(t("每日新聞庫的相關事件", "Related events from the daily news archive"), "", evidence, t)
    summary = (t(f"按問題範圍選出 {len(evidence)} 份已整理的來源。", f"Selected {len(evidence)} processed sources in the requested scope.")
        if evidence else t("截至研究時間，這個範圍內尚無已整理的相符事件。", "No processed events match this scope at the cutoff."))
    if evidence:
        latest = max(evidence, key=lambda row: _cutoff(row["available_at"]))["available_at"]
        summary += t(f" 所選來源最近一次收錄於 {latest}。", f" The newest selected source observation was at {latest}.")
    if any(not r["symbol"] for r in evidence):
        summary += t(" 部分公告的上市代號待核實。", " Some issuer tickers still need verification.")
    missing = explicit.difference(set().union(*(r["symbols"] for r in evidence)))
    if missing:
        names = ", ".join(sorted(missing))
        summary += t(f" 本機尚缺 {names} 的相符事件。", f" Local matching events are missing for {names}.")
    summary += t(" 當期完整性仍須核對，近期進展可再查公開來源。",
                 " Coverage is partial. Check public sources for subsequent developments.")
    if only_tracked and not priority and not explicit:
        summary = t("新聞部尚未保存本題所需的追蹤代號。請在新聞部填寫持倉或自選股名單。",
                    "No tickers are saved for this scope. Add holdings or watchlist tickers in News.")
    from .evidence_quality import annotation, snapshot
    health = snapshot(db_path, cutoff=deadline)
    warning = annotation(health, evidence, t)
    if warning:
        summary += " " + warning
    artifact["source_coverage"] = {"as_of":health["as_of"],"status":health["status"],"counts":health["counts"]}
    if asks_portfolio_impact(question):
        from .daily_news_exposure import aggregate_exposure
        affected = set().union(*(r["symbols"] for r in evidence))
        artifact["portfolio_exposure"] = aggregate_exposure(affected, as_of=deadline.isoformat(), db_path=db_path)
    lines = [f"- {row['date'][:10]} · [{row['title']}]({row['url']}) · {row['publisher']}" for row in evidence]
    artifact.update(query="", queries=[], as_of=cutoff, origin="daily_news", summary=summary,
                    local_scope_gap=bool(only_tracked and not evidence and not explicit),
                    markdown="\n\n".join([summary, *lines]))
    return artifact


def local_brief(handoff, question, language):
    from .a1 import _digest
    from .output_language import wording
    t = wording(language)
    lines = [handoff["coverage"]]
    exposure = handoff.get("portfolio_exposure")
    if exposure:
        if exposure["status"] == "available":
            weight, stamp = exposure["affected_weight_pct"], exposure["weights_as_of"]
            lines.append(t(f"這些來源涉及的直接持倉合計佔組合 {weight:g}%（配置記錄於 {stamp}）。此比例是曝險比重。",
                           f"Direct holdings affected by these sources total {weight:g}% of the portfolio (allocation recorded {stamp}). This is an exposure weight."))
        else:
            lines.append(t("現有持倉比重或相符事件不足以核實組合曝險比例。", "Available weights or matching events are insufficient to establish portfolio exposure."))
    for row in handoff["sources"]:
        quote = next((fact["quote"] for fact in row.get("facts", []) if fact.get("quote")), row.get("excerpt", ""))
        lines.append(f"**{row['symbol'] or row['publisher']} · {row['date'][:10]}**  \n[{row['title']}]({row['url']})\n\n{quote}")
    report = dict(type="report", source_mode="daily_news", title=t("本機新聞事件摘要", "Local news event brief"),
                  question=question, as_of=handoff["as_of"], summary=handoff["coverage"], markdown="\n\n".join(lines),
                  status="partial_evidence" if handoff["sources"] else "insufficient_evidence", hypothesis=None,
                  evidence=handoff["sources"], evidence_ids=[s["id"] for s in handoff["sources"]], output_language=language)
    revision = _digest(report)
    return dict(report, id="A1-" + revision[:20], revision_id=revision)
