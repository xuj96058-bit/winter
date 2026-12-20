"""Versioned, non-executing strategy drafts derived from a conversation's saved reading."""
from __future__ import annotations

INTRADAY_RESEARCH = True

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import unicodedata

from . import strategy_drafts
from .output_language import wording
from .visual_strategy_intent import is_strategy_request


_MARKETS = {
    "US": r"美股|美[國国](?:股[市票]|市[場场])|(?:nasdaq|nyse|納斯達克|纳斯达克|[納纳]指|[標标]普\s*500|s\s*&\s*p\s*500)|\b(?:u\.?s\.?|american)\s*(?:stocks?|equit(?:ies|y)|market|shares?)",
    "HK": r"港股|香港(?:股[市票]|市[場场])|\b(?:hk|hong kong)\s*(?:stock|equit|market)",
    "CN": r"A股|[滬沪]深|中[國国]股市|\bchina (?:stock|equities|market)",
    "TW": r"[台臺]股|[台臺][灣湾]股市|\btaiwan (?:stock|equities|market)",
    "crypto": r"加密(?:貨幣|货币|市[場场])|[幣币]圈|虛擬幣|虚拟币|比特[幣币]|(?<![a-z])(?:crypto|btc|eth|bitcoin)(?![a-z])",
}
_MARKET = re.compile("|".join(f"(?P<{k}>{v})" for k, v in _MARKETS.items()), re.I)
_NAMES = {"US": ("美股", "US equities"), "HK": ("港股", "Hong Kong equities"),
          "CN": ("A 股", "China A-shares"), "TW": ("台股", "Taiwan equities"),
          "crypto": ("加密貨幣", "Crypto")}
_EDIT = re.compile(
    r"改|換|换|套用|用[來来於于在到作]|[應应]用|移植|調整|调整|取消|去掉|刪除|删除|保留|加[入上]|增加|只[要做用看留]|"
    r"我要|我想|我[係是]要|我的意思|原[來来]的|做成|[適适]合|[適适]配|做美股|做港股|[轉转]成|沿用|重[寫写]|"
    r"\b(?:adapt|apply|use|switch|change|adjust|add|keep|drop|remove|only|instead|revise|rewrite|for the|make it)\b", re.I)
_RULE = re.compile(
    r"止[蝕损損蚀盈]|停[利損损]|[倉仓]位|[資资]金|本金|手[續续][費费]|滑[點点價价]|[標标]的|股票池|"
    r"[盤盘][前中後后]|日[線线]|[週周][線线]|\d+\s*(?:分[鐘钟]|小[時时]|分鐘線|min\b)|當沖|当冲|隔夜|"
    r"做多|做空|多空|沽空|[一二三][買买賣卖]|[進进入出][場场]|中[樞枢]|背[馳驰]|分型|[纏缠][論论]|"
    r"MACD|RSI|ETF|QQQ|標普|标普|納指|纳指|(?:交易|[買买][賣卖])(?:[條条]件|[規规][則则])|"
    r"\b(?:stop[- ]loss|take[- ]profit|allocation|long|short|intraday|overnight|position size|universe|entry|exit|daily)\b", re.I)
_ANCHOR = re.compile(r"策略|草[稿案]|[這这]套|[剛刚]才|上[面次]|[簡简][報报]|pptx?|附件|[纏缠][論论]|"
                     r"\b(?:that|this|it|the (?:same|previous)|draft|strategy|slides?|deck)\b", re.I)
_UNRELATED = re.compile(
    r"週報|周报|封存|新聞|新闻|[財财][報报]|[研年][報报]|[現现][價价]|[今明昨]天|行情|[走趨]勢如何|"
    r"大[盤盘]|估值|基本面|怎[麼么][樣样看]|如何看|[查搜]詢|搜索|查找|[預预][測测]|下[單单]|落[單单]|委[託托]|"
    r"交易[員员]|自主研究|新策略|新的策略|另[一個个]|[重再]新[讀读看]|重[讀读]|重新分析|"
    r"^\s*(?:請|请|[幫帮]我)?(?:分析|研究|查|解[釋释]|[總总][結结]|[翻譯译]|為什麼|为什么)|"
    r"(?:第?\s*[\d零一二三四五六七八九十百]+\s*[頁页張张]|(?:pages?|slides?)\s*\d+)|"
    r"^(?:A1|A3)\b|\b(?:news|weekly|report|earnings|outlook|today|price|order|explain|analy[sz]e|reread|new strategy)\b", re.I)
_BARE = re.compile(r"(?:[那就用做先是]|[換换改]成|[標标]的|[個个]股|股票|市場|市场|\s)*"
                   r"(?:[A-Z]{1,6}(?:\.[A-Z])?|[0-9]{4,5}(?:\.HK)?)(?:[。？！!?呢吧]|市場|市场|\s)*")
_LOCAL_ONLY = re.compile(r"只(?:限|用|在)?本[機机地]|[離离][線线]|(?:不|勿|禁止).{0,8}(?:[雲云]端|上[傳传雲云]|付[費费]|外[傳传])|"
                         r"\b(?:local only|offline|no cloud|do not (?:send|upload)|free only)\b", re.I)
_SAVE = ("把這份圖文策略存為草稿", "Save this document strategy as a draft")


def _normal(text):
    return " ".join(unicodedata.normalize("NFKC", text).split())


def _edit(question, *, ongoing=False):
    text = _normal(question)
    if not text or _UNRELATED.search(text) or strategy_drafts._FIXED.fullmatch(text):
        return False
    if text in _SAVE or strategy_drafts._RUN.fullmatch(text):
        return True
    if re.match(r"^(?:ENTRY|EXIT|進場|出場|进场|出场)\s*:",text,re.I):
        return True
    if strategy_drafts._CONFIRM.fullmatch(text):
        return False
    if text.rstrip("。！!?？. ").upper() in ("OK", "HI", "HELLO", "THANKS", "PPT", "PPTX", "PDF"):
        return False
    if _BARE.fullmatch(text):
        return True
    applying = _EDIT.search(text)
    anchored = _ANCHOR.search(text)
    if (not anchored and re.search(r"回[測测]|backtest", text, re.I)
            and re.search(r"[買买]入|[賣卖]出|[進进出]場|\b(?:buy|sell)\b", text, re.I)):
        return False
    symbols = _MARKET.sub("", text)
    if re.fullmatch(r"(?:標的|标的|市場|市场|成[份分]股|指[數数]|個股|股票池|股票|改[用成為为]|用|選|选|和|及|與|与|"
                    r"[A-Z0-9.,、/。\s])+", symbols) and (
            _MARKET.search(text) or re.search(r"(?<![A-Z])[A-Z]{1,6}(?![A-Z])|\d{4,5}", symbols)):
        return True
    if _MARKET.search(text):
        if _MARKET.sub("", text).strip("那做就用呢吧？?！!。,.的市場市场版 ") == "":
            return True
        return bool(applying or anchored or _RULE.search(text))
    if not applying and not anchored and re.search(r"回[測测]|backtest", text, re.I) and len(text) > 15:
        return False  # An independent, fully specified test is not an edit.
    if is_strategy_request(text):
        return bool(anchored and (applying or re.search(r"這|这|剛|刚|ppt|附件|簡報|简报|this|that|it|deck", text, re.I))
                    or re.fullmatch(r"(?:[請请]|[幫帮]我)?(?:生成|設計|设计|建立)策略[。!！]?", text))
    return bool((applying and (anchored or _RULE.search(text) or
                               (ongoing and re.search(r"改|保留|加入|取消|去掉|換|换|調整|调整|instead|change|replace", text, re.I))))
                or (_RULE.search(text) and not re.search(r"[?？]$|怎樣|什么|什麼|如何", text))
                or (anchored and re.search(r"回[測测]|backtest", text, re.I)))


def _miss(job):
    """Older gateways occasionally answered a market correction with an empty archive."""
    report = (job.get("result") or {}).get("a1") or {}
    opts = job.get("options") or {}
    return (job.get("status") == "completed" and job.get("requested_route") == "auto"
            and job.get("route") == "a1" and report.get("source_mode") == "archive"
            and report.get("status") == "insufficient_evidence" and not report.get("evidence")
            and not any(opts.get(k) for k in ("report_id", "week_end", "continue_result_id", "continue_archive_id"))
            and _MARKET.search(job["question"]) and _edit(job["question"]))


def _context(rows, question):
    """Read newest first. Never search past a topic switch or a user-selected result."""
    if not rows:
        return None
    top, correction = rows[0], None
    if len(rows) > 1 and _miss(top):
        correction, top = top, rows[1]
    if top.get("status") != "completed":
        return None
    result = top.get("result") or {}
    prior = result.get("strategy_draft") or {}
    reading = result.get("chat") or {}
    if prior.get("visual_source_job_id") and prior.get("draft_job_id") == top["id"]:
        source, parent = prior["visual_source_job_id"], top["id"]
    elif (isinstance(reading, dict) and reading.get("type") == "visual_reading" and reading.get("status") in ("complete", "partial")
          and (is_strategy_request(top["question"]) or is_strategy_request(question) or question in _SAVE)):
        source, parent = top["id"], None
    else:
        return None
    if not _edit(question, ongoing=bool(parent)):
        return None
    return dict(visual_source_job_id=source, previous_draft_id=parent,
                **({"recovered_edit_id": correction["id"]} if correction else {}))


def selection(jobs, question, selected=None):
    """The composer can avoid a second file read. The scheduler independently rechecks."""
    if selected:
        rows = [jobs[selected]] if selected in jobs else []
    else:
        rows = list(jobs.values())[:2]
    return _context(rows, question)


def dispatch(db, cid, question, route, options, cutoff=None):
    from .coordinator import _ORDER_REQUEST, _CHAT_CONTROL, _DIRECT_AGENT
    if (route not in ("auto", "a3") or _ORDER_REQUEST.search(question) or _CHAT_CONTROL.fullmatch(question)
            or _DIRECT_AGENT.match(question) or set(options) - {
                "output_language", "allow_paid", "max_usd", "task_budget_usd", "research_model",
                "research_provider", "autonomous_research", "continue_result_id"}):
        return None
    pinned = options.get("continue_result_id")
    rows = db.execute("""SELECT id,question,route,requested_route,status,as_of,options,
                json_extract(result,'$.chat.type') kind, json_extract(result,'$.chat.status') state,
                json_extract(result,'$.strategy_draft.visual_source_job_id') source,
                json_extract(result,'$.strategy_draft.draft_job_id') draft,
                json_extract(result,'$.a1.source_mode') mode, json_extract(result,'$.a1.status') report_status,
                json_array_length(result,'$.a1.evidence') evidence
            FROM jobs WHERE conversation_id=? AND (? IS NULL OR id=?) ORDER BY rowid DESC LIMIT 2""",
                      (cid, pinned, pinned)).fetchall()
    if not rows or (cutoff and rows[0]["as_of"][:10] > cutoff[:10]):
        return None
    history = [dict(r, options=json.loads(r["options"]), result=dict(
        chat=dict(type=r["kind"], status=r["state"]),
        strategy_draft=dict(visual_source_job_id=r["source"], draft_job_id=r["draft"]),
        a1=dict(source_mode=r["mode"], status=r["report_status"], evidence=r["evidence"]))) for r in rows]
    context = _context(history, question)
    if not context:
        return None
    source = db.execute("""SELECT as_of,json_extract(result,'$.chat.mode') mode,
                          json_extract(result,'$.chat.status') state FROM jobs
                       WHERE conversation_id=? AND id=? AND status='completed' AND route='chat'
                         AND json_extract(result,'$.chat.type')='visual_reading'""",
                        (cid, context["visual_source_job_id"])).fetchone()
    if not source or (cutoff and source["as_of"][:10] > cutoff[:10]):
        return None
    latest = strategy_drafts.latest(db, cid)
    return dict(context, intent="strategy_draft", source="rule",
                revision=int(latest["revision"] or 0) + 1 if latest else 1,
                visual_summary_available=source["mode"] == "cloud" and source["state"] == "complete")


def authorize(routing, options, question, key):
    """Only this submission's paid opt-in can authorize a text revision of a cloud answer."""
    allowed = (routing.get("visual_summary_available") and options.get("allow_paid") is True
               and options.get("autonomous_research") is True and options.get("task_budget_usd", 0) > 0
               and options.get("research_model") and key and not _LOCAL_ONLY.search(question))
    if allowed:
        return dict(options, research_provider="openai", visual_revision_cloud=True)
    return dict(options, allow_paid=False)


def prepare(job, path, key, daily_limit_usd):
    from . import visual_draft
    routing, cid = job["routing"], job["conversation_id"]
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("""SELECT question,json_extract(result,'$.chat') AS reading FROM jobs
            WHERE conversation_id=? AND id=? AND route='chat' AND status='completed'
            AND rowid < (SELECT rowid FROM jobs WHERE id=? AND conversation_id=?)""",
                         (cid, routing["visual_source_job_id"], job["id"], cid)).fetchone()
        if not row or not row["reading"]:
            raise ValueError("找不到這段對話的原始圖文分析。")
        reading = json.loads(row["reading"])
        turns, prior = [row["question"]], {}
        if parent := routing.get("previous_draft_id"):
            prior = strategy_drafts.read_draft(db, cid, parent, with_sources=True)
            if prior.get("visual_source_job_id") != routing["visual_source_job_id"]:
                raise ValueError("策略來源已變更，請重新選擇。")
            turns.extend(prior["source_turns"])
        if recovered := routing.get("recovered_edit_id") or prior.get("recovered_edit_id"):
            edit = db.execute("SELECT question FROM jobs WHERE id=? AND conversation_id=?",
                              (recovered, cid)).fetchone()
            if edit and edit["question"] != job["question"] and edit["question"] not in turns[1:]:
                turns.insert(len(turns) if routing.get("recovered_edit_id") else 1, edit["question"])
            elif not prior:
                recovered = None
        turns.append(job["question"])
    answer, receipt, error = "", None, ""
    if job["options"].get("visual_revision_cloud") and not any(_LOCAL_ONLY.search(s) for s in turns):
        from .visual_revision_cloud import rewrite
        from .lab_cloud import CloudError
        try:
            answer, receipt = rewrite(job, key, path, daily_limit_usd,
                                      summary=reading["summary"], instructions=turns)
        except CloudError as exc:
            error = str(exc)
    return visual_draft.build(job, reading, turns, rewritten=answer, receipt=receipt, error=error,
                              recovered=recovered, previous=prior)
