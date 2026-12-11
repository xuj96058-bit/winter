"""Resume the user's disclosure comparison and keep its branch in the job ledger."""
import json
import math
import re
from decimal import Decimal

from . import department_queries
from .output_language import wording


INTENT = "disclosure_comparison"
_RETRY = re.compile(r"^(?:請|请)?(?:[繼继][續续]|再查一次|重新查詢|重新查询|重試|重试|資料已[補补]|已[補补]|已新增|"
                    r"continue|retry|try again|sources? added)[。.!！\s]*$", re.I)
_SIGNAL = re.compile(r"指引|[營营]收|收入|成長|增[長长]|[上下]修|公告[後后]|交易日|[進进出]場|\d+\s*天|均[線线]|"
                     r"回[購购]|[訂订]單|订单|股息|每股|毛利|利潤|利润|資本[開支]|资本[开支]|[產产]能|季[度報报]|第[一二三四1-4]季|"
                     r"\b(?:q[1-4]|quarter|buybacks?|repurchases?|orders?|dividends?|capex|capacity|growth|guidance|"
                     r"revenue|eps|sales|margins?|sessions?)\b|holding period", re.I)
_OTHER_TASK = re.compile(r"^(?:另外|換個話題|换个话题|先不|不用了|忽略|取消|改問|改问|instead|cancel|never mind|forget that)|"
                         r"(?:執行|执行|確認|确认|立即跑|直接跑|run|confirm)\s*(?:回[測测]|backtest)|下單|下单", re.I)
_DRAFT = re.compile(r"草[稿案]|策略設計|策略设计|\bdraft\b", re.I)
_SOURCES = re.compile(r"(?:用[了的過过]?|引用|出自|來自|来自).{0,12}(?:[來来]源|[證证][據据]|公告)|"
                      r"(?:哪些|哪[兩两個个份]|列出|查看|給我|给我).{0,6}(?:[來来]源|官方[連链][結接])|"
                      r"^(?:[來来]源|[證证][據据])(?:呢|是什麼|是什么)?[？?。!！ ]*$|\bwhich sources?\b|\bshow (?:me )?(?:the )?sources?\b", re.I)
_VIEW = re.compile(r"(?:[結结]果|[結结][論论]|草[稿案]).{0,8}(?:怎[樣样麼么]|如何|什[麼么]|哪[版份]|呢)|"
                   r"(?:看看|看一下|顯示|显示|查看|列出|摘要).{0,10}(?:[結结]果|草[稿案]|比較|比较)|"
                   r"\b(?:show|view|summari[sz]e|what (?:was|were|is|are)).{0,24}(?:draft|result|comparison)\b", re.I)


def _comparison_view(db, cid, text, last, route):
    if not last or route != "auto" or _OTHER_TASK.search(text) or department_queries.announcement_urls(text):
        return None
    source = bool(_SOURCES.search(text))
    if not source and not _VIEW.search(text):
        return None
    routing = json.loads(last["routing"])
    origin = (routing.get("reference_job_id") if routing.get("comparison_view") else
              last["id"] if routing.get("intent") == INTENT else
              last["report_job_id"] if last["route"] == "strategy_draft" else None)
    if not origin:
        return None
    report = db.execute("""SELECT routing, result FROM jobs WHERE conversation_id=? AND id=?
                           AND json_extract(routing,'$.intent')=?""", (cid, origin, INTENT)).fetchone()
    if not report or not json.loads(report["result"]).get("news"):
        return None
    if set(department_queries.announcement_symbols(text)) - set(json.loads(report["routing"])["comparison_symbols"]):
        return None
    draft_id = routing.get("draft_job_id") if routing.get("comparison_view") else last["id"] if last["has_draft"] else None
    wants_draft = bool(_DRAFT.search(text) or ((last["route"] == "strategy_draft" or routing.get("comparison_view") == "draft")
                                              and not re.search(r"研報|研报|report", text, re.I)))
    decision = {"intent": "sources" if source else "result", "source": "rule", "reference_job_id": origin,
                "comparison_view": "sources" if source else "draft" if wants_draft else "report"}
    if draft_id:
        decision["draft_job_id"] = draft_id
    return decision


def read_view(coordinator, job):
    routing = job["routing"]
    t = wording(job["options"].get("output_language"))
    original = coordinator.get_job(routing["reference_job_id"])
    if not original or original["conversation_id"] != job["conversation_id"]:
        raise ValueError(t("找不到這段對話的公告比較。", "The comparison is unavailable in this conversation."))
    result = original["result"]
    news = result["news"]
    view = routing["comparison_view"]
    if view == "sources":
        lines = [f"- {s['symbol']} · {s['date']} · [{s['title']}]({s['url']}) · `{s['id']}`" for s in news["evidence"]]
        body = "\n\n".join([news["summary"], *lines])
    elif view == "draft":
        draft_job = coordinator.get_job(routing["draft_job_id"]) if routing.get("draft_job_id") else None
        draft = ((draft_job["result"] or {}).get("strategy_draft") if draft_job and draft_job["conversation_id"] == job["conversation_id"]
                 and draft_job["report_job_id"] == original["id"] else None)
        body = draft["markdown"] if draft else t("這次比較尚未產生策略草稿。", "This comparison has no strategy draft yet.")
        if not draft and result.get("clarification"):
            body += "\n\n" + result["clarification"]["summary"]
    else:
        artifact = result.get("a1") or result.get("clarification") or news
        body = artifact.get("markdown") or artifact["summary"]
    return {"type": "comparison_view", "summary": body, "markdown": body, "evidence_ids": news["evidence_ids"]}


def dispatch(db, cid, question, route, options, as_of):
    if route not in ("auto", "a1") or any(options.get(k) for k in ("report_id", "report_job_id", "week_end")):
        return None
    select = """SELECT id, route, report_job_id, as_of, routing, json_type(result,'$.strategy_draft') AS has_draft,
                       json_extract(result,'$.clarification') AS clarification, json_extract(result,'$.news.evidence') AS sources
                FROM jobs WHERE conversation_id=?"""
    last = db.execute(select + " ORDER BY rowid DESC LIMIT 1", (cid,)).fetchone()
    intent = department_queries.announcement_draft_intent(question)
    retrospective = re.search(r"剛才|刚才|剛剛|刚刚|上(?:一)?[輪轮次]|剛做|刚做|previous|you (?:compared|used)", question, re.I)
    view = _comparison_view(db, cid, question, last, route) if intent is None or retrospective else None
    if view:
        return view
    links = department_queries.announcement_urls(question)
    if intent is not None:
        return {"intent": INTENT, "source": "rule", "comparison_symbols": list(intent["symbols"]),
                "draft_requested": intent.get("draft_requested", True), "source_urls": list(links),
                "original_question": question, "historical_cutoff": bool(as_of)}
    if last and last["route"] == "chat":
        read = json.loads(last["routing"])
        if read.get("comparison_view"):
            last = db.execute(select + " AND id=?", (cid, read["reference_job_id"])).fetchone()
    if not last or not last["clarification"] or _OTHER_TASK.search(question):
        return None
    previous = json.loads(last["routing"])
    if previous.get("intent") != INTENT:
        return None
    prior_symbols = previous["comparison_symbols"]
    symbols = department_queries.announcement_symbols(question)
    gap = json.loads(last["clarification"])["gap"]
    if gap == "companies":
        if not symbols:
            return None
        # A new pair replaces a previous ambiguous list. One new name can complete a pair.
        resolved = symbols if len(symbols) >= 2 or len(prior_symbols) > 2 else [*prior_symbols, *symbols]
    elif gap == "sources":
        if not (links or _RETRY.fullmatch(question) or (symbols and set(symbols) <= set(prior_symbols))):
            return None
        resolved = prior_symbols
    else:
        if (not _SIGNAL.search(question) and not links) or (set(symbols) - set(prior_symbols)):
            return None
        resolved = prior_symbols
    old_links = previous.get("source_urls", [])
    if links:
        # Keep the other issuer's accepted choice. Drop previously rejected URLs so a correction can succeed.
        from .announcement_comparison import _identity
        old_links = [row["url"] for row in json.loads(last["sources"] or "[]")
                     if row["url"] in old_links and not any(_identity(link, row["symbol"]) for link in links)]
    return {"intent": INTENT, "source": "rule", "comparison_symbols": list(dict.fromkeys(resolved)),
            "draft_requested": previous.get("draft_requested", True),
            "source_urls": list(dict.fromkeys([*old_links, *links])),
            "original_question": previous["original_question"], "comparison_parent": last["id"],
            "signal_answer": question if gap == "hypothesis" else previous.get("signal_answer", ""),
            "reuse_news": gap == "hypothesis" and not links and not as_of,
            "as_of": as_of or last["as_of"], "historical_cutoff": bool(as_of) or previous.get("historical_cutoff", False)}


def continuation_options(db, cid, routing, options, requested_cap):
    """A clarification continues the same comparison and its original spending authorization."""
    from .equity import _cutoff

    chain = db.execute("""WITH RECURSIVE turns(n, parent) AS (
            SELECT rowid, json_extract(routing,'$.comparison_parent') FROM jobs
            WHERE id=? AND conversation_id=? AND route='a1' AND json_extract(routing,'$.intent')=?
            UNION ALL
            SELECT j.rowid, json_extract(j.routing,'$.comparison_parent') FROM turns JOIN jobs j ON j.id=turns.parent
            WHERE j.conversation_id=? AND j.route='a1' AND json_extract(j.routing,'$.intent')=? AND j.rowid<turns.n
        ) SELECT j.as_of, j.options, j.requested_options, json_extract(j.result,'$.a1.cost') AS cost,
                 json_extract(j.result,'$.a1.analysis_method') AS method FROM turns JOIN jobs j ON j.rowid=turns.n
          ORDER BY turns.n""", (routing["comparison_parent"], cid, INTENT, cid, INTENT)).fetchall()
    if not chain:
        raise ValueError("The original disclosure comparison is unavailable.")
    first = json.loads(chain[0]["options"])
    current = dict(options, research_model=first.get("research_model", "gpt-6.1-sol"))
    paid = current.get("allow_paid") is True
    limits = [n for n in (first.get("max_usd"), requested_cap) if n is not None]
    spent = Decimal(0)
    def valid_amount(value):
        return type(value) in (int, float) and math.isfinite(value) and value >= 0

    # Read actual charges from each original job once. requested_options holds
    # user ceilings, while options on later jobs holds their remaining balance.
    for turn in chain:
        prior = json.loads(turn["options"])
        if _cutoff(turn["as_of"]) < _cutoff(routing["as_of"]):
            routing["as_of"] = turn["as_of"]
        if prior.get("research_mode") != "investment_research":
            current["research_mode"] = prior.get("research_mode", "archive")
        paid = paid and prior.get("allow_paid") is True
        requested = json.loads(turn["requested_options"] or "{}")
        if requested.get("max_usd") is not None:
            limits.append(requested["max_usd"])
        if turn["cost"] is None:
            if turn["method"] in ("model", "local_fallback"):
                paid = False
            continue
        cost = json.loads(turn["cost"])
        charge = cost.get("estimated_upper_usd") if isinstance(cost, dict) else None
        if not valid_amount(charge):
            paid = False
            continue
        spent += Decimal(str(charge))
        if cost.get("unknown_requests") != 0:
            paid = False
    if limits:
        if not all(valid_amount(n) and n <= 15 and (n > 0 or current.get("autonomous_research")) for n in limits):
            raise ValueError("Invalid disclosure comparison spending limit.")
        limit = min(limits)
        remaining = Decimal(str(limit)) - spent
        routing.update(comparison_budget_limit=limit, comparison_budget_spent=float(spent))
        if remaining > 0:
            current["max_usd"] = float(remaining)
        else:
            current.pop("max_usd", None)
            paid = False
    else:
        current.pop("max_usd", None)
        paid = False
    current["allow_paid"] = paid and current.get("research_mode") == "investment_research"
    return current


def next_step(job, result):
    if "clarification" in result or "strategy_draft" in result:
        return None
    if "news" not in result:
        return "news"
    if not result["news"]["ready"]:
        return "clarification"
    if "a1" not in result:
        return "a1"
    report = result["a1"]
    if report.get("status") in ("incomplete", "failed", "insufficient_evidence"):
        return "clarification"
    if not job["routing"].get("draft_requested", True):
        return None
    return "strategy_draft" if report.get("hypothesis") or report.get("recommendations") else "clarification"


def question_for(job, result):
    t = wording(job["options"].get("output_language"))
    news = result["news"]
    if not news["ready"]:
        gap = "companies" if news.get("needs_companies") else "sources"
        question = news["clarification"]
    else:
        gap = "hypothesis"
        question = result["a1"].get("clarification") or t(
            "你想用哪個可觀察的公告指標作觸發條件，並觀察公告後多少個交易日？",
            "Which observable disclosure metric should trigger the study, and for how many sessions after publication?")
    return {"type": "comparison_question", "status": "clarify", "gap": gap, "summary": question,
            "markdown": question, "evidence_ids": news.get("evidence_ids", [])}
