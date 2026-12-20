"""Winter's A5 conversation, jobs, and Agent message ledger.

The AgentMessage model is ported from PrismQuant Commander. Winter extends it
with an independent job ledger, long-running task states, and local A1/A3 dispatch:
https://github.com/user139930/prismquant-a5-commander/blob/1690d111e1ba672ed023b6d3083be72f1d88dfd3/app/bus.py#L59-L73
"""
from __future__ import annotations

import inspect
import json
import math
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from importlib import import_module
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, Field
from . import announcement_workflow, assistant_research, coordinator_routing, coordinator_store, department_queries, department_tools, gs_quant_dialog, portfolio_draft, report_strategy, research_budget, scenario_chat_rules, scenario_dialog, strategy_drafts
from . import assistant_conversation
from .intent import MODEL as DEFAULT_RESEARCH_MODEL, ROUTER_RESERVE_USD, IntentIdentityMismatch, IntentUnavailable, classify_intent
from .output_language import source_quote, wording


_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY, title TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, trace_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    request_id TEXT, question TEXT NOT NULL,
    requested_route TEXT NOT NULL, route TEXT NOT NULL,
    options TEXT NOT NULL, requested_options TEXT, as_of TEXT NOT NULL,
    report_job_id TEXT REFERENCES jobs(id), routing TEXT,
    status TEXT NOT NULL, result TEXT NOT NULL DEFAULT '{}', error TEXT,
    created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
    lease_owner TEXT, lease_until REAL,
    UNIQUE(conversation_id, request_id)
);
CREATE INDEX IF NOT EXISTS jobs_conversation ON jobs(conversation_id);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, lease_until);
CREATE TABLE IF NOT EXISTS strategy_confirmations (
    draft_job_id TEXT PRIMARY KEY REFERENCES jobs(id),
    run_job_id TEXT UNIQUE NOT NULL REFERENCES jobs(id)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id),
    job_id TEXT NOT NULL REFERENCES jobs(id), role TEXT NOT NULL, agent TEXT NOT NULL,
    content TEXT NOT NULL, artifact TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_conversation ON messages(conversation_id, id);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id),
    agent TEXT NOT NULL, stage TEXT NOT NULL, message TEXT NOT NULL,
    details TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_job ON events(job_id, id);
CREATE TABLE IF NOT EXISTS stage_notes (
    job_id TEXT NOT NULL REFERENCES jobs(id), stage TEXT NOT NULL, notes TEXT NOT NULL,
    PRIMARY KEY(job_id, stage)
);
CREATE TABLE IF NOT EXISTS envelopes (
    id INTEGER PRIMARY KEY, msg_id TEXT NOT NULL UNIQUE,
    trace_id TEXT NOT NULL, body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS envelopes_trace ON envelopes(trace_id, id);
CREATE TABLE IF NOT EXISTS local_replay_results (
    trace_id TEXT PRIMARY KEY, summary TEXT NOT NULL
);
"""

_HK = timezone(timedelta(hours=8))
_STEPS = {"chat": ("chat",), "news": ("news",), "a1": ("a1",), "a3": ("a3",), "a1_a3": ("a1", "a3"),
          "risk": ("risk",), "execution": ("execution",), "strategy_draft": ("strategy_draft",)}
_ROUTES = {"auto", "chat", "news", "a1", "a3", "a1_a3", "risk", "execution"}
_AGENTS = {"chat": "A5", "clarification": "A5", "news": "News", "a1": "A1", "a3": "A3", "risk": "Risk", "execution": "Execution", "strategy_draft": "A3"}
_DEPARTMENTS = {"News": "news", "A1": "research", "A3": "strategy", "Risk": "risk", "Execution": "execution"}
_DEPARTMENT_NAMES = {"News": ("新聞收集部", "News Collection"), "A1": ("投資分析部", "Investment Analysis"),
                     "A3": ("策略開發部", "Strategy Development"), "Risk": ("風控部", "Risk Control"),
                     "Execution": ("模擬交易執行部", "Simulated Trading Execution")}
_ACTOR_NAMES = {"A5": ("助手", "Assistant"), "News": ("新聞收集經理", "News Collection Manager"),
                "A1": ("投資分析經理", "Investment Analysis Manager"), "A3": ("策略開發經理", "Strategy Development Manager"),
                "Risk": ("風控經理", "Risk Manager"), "Execution": ("執行經理", "Execution Manager")}
_JOBS_WITH_DISPATCH = """SELECT j.*, (SELECT json_group_object(n.stage,json(n.notes)) FROM stage_notes n WHERE n.job_id=j.id) AS supplements,
    (SELECT json_group_array(json_object('stage',b.stage,'ceiling',b.ceiling,'charged',b.charged))
    FROM research_stage_budget b WHERE b.job_id=j.id) AS stage_costs, (SELECT json_group_array(agent) FROM
    (SELECT e.agent FROM events e WHERE e.job_id=j.id AND e.stage='dispatched' ORDER BY e.id))
    AS dispatched FROM jobs j"""
_METHODS = {"chat": "chat.reply", "clarification": "chat.clarify", "news": "news.sources", "a1": "research.report", "a3": "strategy.backtest",
            "risk": "risk.handoff", "execution": "execution.handoff", "strategy_draft": "strategy.review"}
_INBOX = {
    "agent.ping": "檢查助手連線",
    "research.submit": "排入已知對話的研究或回測工作",
    "task.get": "按工作 ID 查詢結果",
}
_AGENT_NAME = re.compile(
    r"(?P<a1>(?:A1\s*)?(?:新[聞闻]|研究|news|research)\s*(?:agent|助手|智能[體体]|代理)|\bA1(?:\s+agent)?\b)|"
    r"(?P<a3>(?:A3\s*)?(?:回[測测]|策略|backtest(?:ing)?|strategy)\s*(?:agent|助手|智能[體体]|代理)|\bA3(?:\s+agent)?\b)",
    re.IGNORECASE | re.ASCII,
)
_CONTACT_VERB = r"(?:[聯联][繫系係絡络]|接通|[連连]接|呼叫|[調调]用)"
_CONTACT_FORM = re.compile(
    r"(?:請問|请问|請|请|麻煩|麻烦)?\s*(?:你|我|A5)?\s*(?:能不能|能否|可不可以|可以|能|可否|有沒有|有没有)?\s*"
    rf"(?:幫我|帮我)?\s*{_CONTACT_VERB}(?:得到|到|一下)?\s*@\s*(?:了)?(?:嗎|吗|麼|么|呢)?|"
    rf"@\s*(?:現在|现在|目前)?(?:可以|能|是否可以|是否能)?(?:{_CONTACT_VERB}(?:到)?|在線|在线|可用)(?:嗎|吗|呢)?|"
    r"@\s*(?:可以|能|會|会)做(?:些)?(?:什麼|什么|甚麼)|"
    r"(?:can\s+(?:you|i)\s+|please\s+)?(?:contact|reach|call|connect\s+to|talk\s+to)\s+(?:the\s+)?@|"
    r"is\s+(?:the\s+)?@\s+(?:available|connected|online)",
    re.IGNORECASE,
)
_CONTACT_REPLIES = {
    "a1": "可以。查新聞來源由新聞收集經理負責。要分析投資影響，可以直接給我公司或問題，我會交給投資分析經理。",
    "a3": "可以。你可以用自己的話說明何時買入、何時賣出。策略開發經理會把想法整理成規則，追問欠缺的條件，等你確認後做本機回測。你也可以回測這段對話中研報提出的價格假設。",
}
_CHAT_CONTROL = re.compile(
    r"(?:你好|您好|嗨|謝謝|谢谢|多謝|多谢|好[的啊]?|算了|(?:先)?(?:不用|取消|停止)(?:分析|研究|回[測测])?了?|再見|再见|"
    r"你是誰|你是谁|hi|hello|hey|thanks|thank you|no thanks|ok(?:ay)?|cancel|stop|never mind)[。.!！?？\s]*",
    re.IGNORECASE,
)
_ORDER_REQUEST = re.compile(
    r"(?:(?:幫我|帮我|替我|請|请|立即|馬上|马上|直接)\s*(?:買入|买入|賣出|卖出)|"
    r"(?:下[單单]|落[單单]|提交委[託托]|place (?:a|an|the) (?:buy |sell )?order)|"
    r"^(?:買入|买入|賣出|卖出)[^？?。]{0,45}\d+\s*(?:股|手)[。.!！\s]*$|"
    r"(?:^|\s)(?:buy|sell)\s+\d+\s+(?:shares?\b|of\b))", re.IGNORECASE,
)
_SUBJECTLESS_INVESTMENT_WORDS = re.compile(
    r"(?:那[麼么]?|所以|這[樣样]|[它佢]|這[隻只家股]|这[只家股]|公司|現在|现在|還|还|呢|的|"
    r"值不值得|值得|應不應該|应不应该|[應应][該该]|[適适]合|可以|能|估值|股價|股价|前景|風險|风险|"
    r"買[入進进]?|买[入进]?|賣出?|卖出?|持有|加[倉仓]|減倉|减仓|偏高|便宜|貴|贵|"
    r"怎[麼么麽][樣样看]|如何|[嗎吗呢]|should|i|we|is|it|still|worth|buying|buy|sell|hold|now|"
    r"[\s,，。.!！?？])", re.IGNORECASE,
)
_RESEARCH = re.compile(
    r"新聞|新闻|研報|研报|週報|周报|板塊|板块|財報|财报|投資|投资|分析|研判|研究|"
    r"市場|市场|股市|港股|美股|股票|哪[隻只]股|選股|选股|資產配置|资产配置|"
    r"毛利率|市盈率|定投(?!票|影|入|放|[標标])|定期定[額额]|定期(?:[買买]入|投入)|"
    r"[納纳]斯[達达]克|[納纳]指|[標标]普\s*500|[恒恆]生指[數数]|日[經经]\s*225|指[數数]基金|"
    r"(?a:\b(?:etfs?|nasdaq|s\s*&\s*p\s*500|index funds?|"
    r"dollar[-\s]+cost[-\s]+averag(?:e|ing)|dca\s+(?:into|in))\b)|"
    r"(?a-i:\b(?:QQQM?|SPY|VOO|VTI|IVV)\b)|"
    r"\b(news|report|earnings|research|outlook|analyze|analyse|stocks?|portfolio)\b",
    re.IGNORECASE,
)
_RESEARCH_FOLLOWUP = re.compile(
    r"^(?:那|所以|還有|还有|假[設设]|如果|[為为]什[麼么麽]|有何|再(?:說|说|解釋|解释)|"
    r"它|佢|這(?:個|家|間|項|隻)|这(?:个|家|间|项|只)|其(?:中|他)|第[一二三四五六七八九十\d]+)|"
    r"剛才|刚才|先前提到|\b(?:why|what if|how about|what about|tell me more|the (?:first|second|third) one)\b",
    re.IGNORECASE,
)
_ARCHIVE_QUERY = re.compile(r"週報|周报|封存|weekly\s+report", re.IGNORECASE)
_QUANT = re.compile(
    r"回測|回测|因子|策略開發|策略开发|"
    r"(開發|开发|設計|设计|做成|構建|构建|驗證|验证).{0,8}策略|"
    r"策略.{0,8}(驗證|验证)|\b(backtest|factor|strategy development)\b",
    re.IGNORECASE,
)
_FOLLOW_UP = re.compile(
    r"剛才|刚才|剛剛|刚刚|上一份|上一輪|上一轮|上面|此前|上述|"
    r"這(?:一)?(?:份|版).{0,12}(報告|研報|假設|觀點|建議)|這個.{0,10}(假設|觀點|建議)|"
    r"\b(that|the previous|the above|your) (report|idea|hypothesis|recommendation)\b",
    re.IGNORECASE,
)
_SEQUENCE = re.compile(
    r"(再|並|并|然後|然后|接著|接着|\bthen\b|\band\b).{0,24}(回測|回测|因子|策略|backtest|factor)",
    re.IGNORECASE,
)
_DESCRIPTIVE_BACKTEST = re.compile(
    r"(?:可(?:以)?(?:被)?|能(?:夠|够)?|適合|适合)回[測测]的|"
    r"可回[測测](?=\s*(?:價格|价格)?(?:假設|假设|規則|规则))"
)
_SHORT_BACKTEST = re.compile(
    r"^(?:請|请|請你|请你|幫我|帮我|麻煩|麻烦|可以|能否|please\s+)?\s*"
    r"(?:做(?:個|个)?|跑(?:個|个)?)?\s*(?:回測|回测|backtest)"
    r"(?:一下|看看|吧|試試|试试)?(?:嗎|吗)?[\s。！!？?]*$",
    re.IGNORECASE,
)
_SOURCE_QUESTION = re.compile(
    r"哪(?:一)?份.{0,8}(週報|周报|研報|研报|報告|报告)|"
    r"哪(?:一)?(?:版|個|个).{0,8}(週報|周报|研報|研报|來源|来源|版本)|"
    r"(用了|用的|引用的|引用了).{0,12}(哪些|哪個|哪个|什麼|什么).{0,8}(來源|来源|證據|证据)|"
    r"資料截止.{0,8}(哪天|何時|何时|什麼|什么|多少)|"
    r"\bwhich (weekly )?(report|edition|version|source)\b",
    re.IGNORECASE,
)
_RESULT_QUESTION = re.compile(
    r"^(?:(?:請|请|再|重新|幫我|帮我)\s*)*(?:列出|顯示|显示|重述|查看)\s*(?:這個|这个|這則|这则|該|该|上次的|剛才的|刚才的)?(?:結果|结果|答覆|答复|答案)[？！?。!\s]*$|"
    r"(結果|结果|成效|表現|表现|結論|结论).{0,12}(怎麼|怎么|怎樣|怎样|如何|什麼|什么|呢)|"
    r"(摘要|概括|總結|总结).{0,15}(結果|结果|結論|结论)|"
    r"\b(how did|what (was|were)).{0,60}(go|results?)\b",
    re.IGNORECASE,
)


class _LeaseLost(RuntimeError):
    pass


def _now():
    return datetime.now(_HK).isoformat(timespec="milliseconds")


def _identifier(prefix):
    return f"{prefix}-{uuid4().hex}"


class AgentMessage(BaseModel):
    """Commander message fields for transport and request/response tracing."""

    msg_id: str = Field(default_factory=lambda: _identifier("msg"))
    trace_id: str = ""
    correlation_id: str = ""
    sender: str = "A5"
    recipient: str = ""
    method: str = ""
    type: str = "request"
    status: str = "pending"
    payload: dict = Field(default_factory=dict)
    evidence: list = Field(default_factory=list)
    error: str = ""
    latency_ms: int = 0
    created_at: str = Field(default_factory=_now)


def _dump(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _actor(agent, language):
    return wording(language)(*_ACTOR_NAMES[agent]) if agent in _ACTOR_NAMES else agent


def _artifact_query(question):
    return bool(_SOURCE_QUESTION.search(question) or _RESULT_QUESTION.search(question))


def _contact_role(question):
    """A bare contact question stays with A5. A request with a research topic still dispatches."""
    name = _AGENT_NAME.search(question)
    if name:
        form = (question[:name.start()] + "@" + question[name.end():]).strip().rstrip("。？！.!?").strip()
        if _CONTACT_FORM.fullmatch(form):
            return name.lastgroup
    return None


def _resolved_route(question, pending_role=None):
    if _contact_role(question) or _CHAT_CONTROL.fullmatch(question) or assistant_conversation.capability(question):
        return "chat"
    if department_queries.asks_about_departments(question):
        return "chat"
    action_text = _DESCRIPTIVE_BACKTEST.sub("", question)
    quant = bool(_QUANT.search(action_text))
    if not quant and _ORDER_REQUEST.search(question):
        return "chat"
    handoff = department_queries.handoff_department(question)
    if handoff:
        return handoff
    if department_queries.record_intent(question):
        return "chat"
    if department_queries.is_news_lookup(question):
        return "news"
    if assistant_conversation.asks_definition(question):
        return "chat"
    from .equity import is_investment_question
    from .market_research import is_market_outlook, is_stock_discovery
    from .daily_news_retrieval import scoped_question
    research = (bool(_RESEARCH.search(action_text)) or is_investment_question(action_text)
                or is_market_outlook(action_text) or is_stock_discovery(action_text) or scoped_question(action_text))
    if quant and research and _SEQUENCE.search(action_text):
        return "a1_a3"
    if _artifact_query(question):
        return "chat"
    if quant:
        return "a3"
    if research or pending_role:
        return "a1" if research else pending_role
    from .equity import equity_candidates
    return "a1" if equity_candidates(action_text) else "chat"


def _chat_reply(question, output_language="zh-Hant"):
    t = wording(output_language)
    if department_queries.asks_about_departments(question):
        return t("我是 Winter 助手，按任務聯絡五個部門。新聞收集經理整理原文和時間線。投資分析經理按問題邀請 13 位人物分析師中的合適成員。策略開發部可用相同的長期行情比較 ETF 因子。風控部可對 52 週高位與 20 日動能策略作長期複核，舊審查會保留。新研究不會開立帳戶，模擬交易另需本人授權。",
                 "The assistant coordinates five departments. News Collection gathers original sources and timelines. Investment Analysis invites relevant members from 13 analyst personas. Strategy Development compares ETF factors on matched long histories. Risk Control can recheck the 52-week high and 20-day momentum strategies while preserving their earlier reviews. Research does not open an account. Simulation Execution requires separate personal authorization.")
    if _ORDER_REQUEST.search(question) or re.search(r"實盤|实盘|委託|委托", question):
        return t("可以請策略開發經理在本機回測交易規則。", "The strategy development manager can backtest a trading rule locally.")
    if _CHAT_CONTROL.fullmatch(question) and re.search(r"取消|停止|算了|不用|cancel|stop|never mind|no thanks", question, re.I):
        return t("好的，這次沒有建立研究或回測任務。", "Okay. No research or backtest job was created.")
    if re.match(r"^(你好[！!。 ]*|hi[!. ]*|hello[!. ]*|嗨[！!。 ]*)$", question, re.I):
        return t("你好，我是 Winter 助手。你可以請我找新聞原文、分析投資問題、做本機回測，或查閱風控和模擬執行紀錄。", "Hello, I’m your Winter assistant. I can find news sources, route investment questions, run local backtests, or check risk and simulation records.")
    if _CHAT_CONTROL.fullmatch(question):
        if re.search(r"謝|谢|thanks|thank you", question, re.I):
            return t("不用客氣。", "You’re welcome.")
        if re.search(r"再[見见]", question):
            return t("再見。", "Goodbye.")
        if re.search(r"你是[誰谁]", question):
            return t("我是 Winter 助手，負責回答問題，並聯絡新聞、投資分析、策略開發、風控和模擬執行部門。",
                     "I’m the Winter assistant. I answer questions and coordinate the news, investment analysis, strategy, risk and simulation departments.")
        return t("好的。", "Okay.")
    return None


_INTENT_ROUTE = {"news_sources": "news", "research": "a1", "backtest": "a3", "research_then_backtest": "a1_a3",
                 "risk_handoff": "risk", "execution_handoff": "execution",
                 **dict.fromkeys(("sources", "result", "chat", "order", "clarify", "risk_status", "execution_status", "backtest_metrics"), "chat")}
_ROUTE_INTENT = {"news": "news_sources", "a1": "research", "a3": "backtest", "a1_a3": "research_then_backtest", "chat": "chat",
                 "risk": "risk_handoff", "execution": "execution_handoff"}
_ASK = "你想找新聞原文、分析投資影響、回測策略，還是查看已保存的紀錄？"
_ASK_EN = "Would you like to find a news source, analyze an investment idea, backtest a strategy, or look up a saved record?"
_DIRECT_AGENT = re.compile(r"^(?:請|请|麻煩|麻烦|叫|交給|交给|讓|让)\s*(A[13])(?=\s|幫|帮|分析|研究|回[測测]|驗證|验证|$)", re.I)
_SIMPLE_RESEARCH = re.compile(r"(?:你)?(?:最近|近期)?有什[麼么麽]投[資资]方向[?？。]?", re.I)


def _rule_decision(question, route, manual, output_language="zh-Hant"):
    t = wording(output_language)
    intent = _ROUTE_INTENT[route]
    if route == "chat":
        if _ORDER_REQUEST.search(question):
            intent = "order"
        elif department_queries.record_intent(question):
            intent = department_queries.record_intent(question)
        elif _artifact_query(question):
            intent = "sources" if _SOURCE_QUESTION.search(question) else "result"
    return {"intent": intent, "source": "rule", "reason": t("已按指定的派工設定處理。", "Used the selected agent.") if manual else t("按提問中的明確指示派工。", "Routed according to the request.")}


def _needs_interpretation(question, options, requested_route, route):
    if route in ("news", "risk", "execution") or department_queries.record_intent(question) or department_queries.asks_about_departments(question):
        return False
    if requested_route != "auto" or any(options.get(k) for k in ("research_mode", "report_id", "report_job_id", "week_end")):
        return False
    if (_contact_role(question) or _CHAT_CONTROL.fullmatch(question) or _ORDER_REQUEST.search(question)
            or assistant_conversation.capability(question)):
        return False
    if _DIRECT_AGENT.match(question) or _SIMPLE_RESEARCH.fullmatch(question) or _SHORT_BACKTEST.fullmatch(question):
        return False
    if route == "a1":
        from .market_research import is_stock_discovery
        from .daily_news_retrieval import scoped_question
        if is_stock_discovery(question) or scoped_question(question):
            return False
    # Only an unqualified source lookup is unambiguously about the latest result.
    return not _SOURCE_QUESTION.fullmatch(question.strip(" ?？。！!"))


def _research_options(options, question, as_of, today, route):
    if route not in ("a1", "a1_a3"):
        return dict(options)
    archive = options.get("report_id") or options.get("week_end") or _ARCHIVE_QUERY.search(question) or (as_of and as_of != today)
    options = dict(options)
    paid_allowed = research_budget.is_paid_allowed(options)
    options.setdefault("allow_paid", paid_allowed)
    default_mode = "archive" if (archive or not paid_allowed) else "investment_research"
    if options.setdefault("research_mode", default_mode) == "investment_research":
        options.setdefault("max_usd", 3.0)
    return options


def _environment_connection():
    if not os.environ.get("OPENAI_API_KEY"):
        return None
    from early_winter.workbench.providers import provider_environment_key
    return provider_environment_key("openai")


def _artifact_text(agent, artifact, output_language="zh-Hant"):
    for key in ("summary", "headline", "conclusion", "title"):
        value = artifact.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    t = wording(output_language)
    return t("研報已完成，可以查看正文和來源。", "The research report and its sources are ready.") if agent == "A1" else t("回測已完成，可以查看結果。", "The backtest results are ready.")


def _project_artifact(artifact, visibility=None):
    # Per-read reuse only. A later UI refresh must recheck source access.
    def read_native(reference):
        from .native_research import project_native_artifact
        report = project_native_artifact(reference)
        if visibility is not None and reference.get("native_run_id") and reference.get("revision_id"):
            visibility[(reference["native_run_id"], reference["revision_id"])] = (report["status"], report["summary"])
        return report

    source = (artifact or {}).get("report_context") or {}
    if source.get("native_run_id"):
        cached = (visibility or {}).get((source["native_run_id"], source["revision_id"]))
        if cached is None:
            public = read_native({"source_mode": "investment_research", "native_run_id": source["native_run_id"],
                                  "revision_id": source["revision_id"], "as_of": source["as_of"],
                                  "output_language": artifact.get("output_language", "zh-Hant")})
            cached = (public["status"], public["summary"])
        if cached[0] != "completed":
            return {"type": "source_unavailable", "status": "incomplete",
                    "summary": cached[1], "markdown": cached[1]}
    if artifact and artifact.get("source_mode") == "investment_research":
        return read_native(artifact)
    if artifact and artifact.get("source_mode") == "investment_followup":
        report = read_native(artifact["reference"])
        sources = report.get("evidence", [])
        text = report["summary"]
        language = artifact.get("output_language", "zh-Hant")
        t = wording(language)
        if artifact["query"] == "sources" and sources:
            text = t("上一輪完整投資研判引用了以下來源。\n\n", "The previous investment report cited these sources.\n\n") + "\n".join(
                f"- {s['title']}" + (f"（{s['date']}）" if s.get("date") else "") for s in sources)
        elif language != report.get("output_language", "zh-Hant"):
            text = t("先前研報的原文摘要如下。", "The previous report gave this summary in its original language.") + "\n\n" + source_quote(text)
        return dict(artifact, summary=text, markdown=text, evidence=sources)
    return artifact


def _job_dict(row, *, for_display=False, visibility=None):
    if row is None:
        return None
    job = dict(row)
    notes = json.loads(job.pop("supplements", "{}") or "{}")
    job["result"] = json.loads(job["result"]) or None
    if for_display and job["result"]:
        for step, artifact in job["result"].items():
            if isinstance(artifact, dict):
                projected = _project_artifact(artifact, visibility)
                job["result"][step] = (dict(projected, **notes.get(step, {}))
                                       if projected.get("type") != "source_unavailable" else projected)
    job["options"] = json.loads(job["options"])
    job["routing"] = json.loads(job["routing"] or "{}")
    stage_costs = json.loads(job.pop("stage_costs", "[]") or "[]")
    if "task_budget_usd" in job["options"]:
        job["research_budget"] = research_budget.summary(job["options"]["task_budget_usd"], job["routing"], stage_costs)
    if job["options"].get("autonomous_research") and job["result"]:
        states = {stage.get("status") for stage in job["result"].values() if isinstance(stage, dict)}
        if states & {"partial", "incomplete", "insufficient_evidence", "clarify", "needs_clarification"}:
            job["research_state"] = "partial"
    steps = () if job["routing"].get("source") in ("pending", "classifying") else _STEPS.get(job["route"], ())
    job["departments"] = [_DEPARTMENTS[_AGENTS[step]] for step in steps if step != "chat"]
    if "dispatched" in job:
        job["departments"] = list(dict.fromkeys(_DEPARTMENTS[a] for a in json.loads(job.pop("dispatched")) if a in _DEPARTMENTS))
    elif job["status"] == "queued":
        job["departments"] = []
    job.pop("requested_options", None)
    del job["lease_owner"], job["lease_until"]
    return job


class Coordinator:
    """Run local A1/A3 jobs while preserving a durable conversation and trace."""

    def __init__(self, data_root, *, a1_runner=None, a3_runner=None, start_worker=True,
                 lease_seconds=60, intent_classifier=None, news_journal=None, workflow=None, workbench_sources=None,
                 strategy_assistant=None, worker_count=1, daily_limit_usd=research_budget.DAILY_LIMIT_USD):
        self.data_root = Path(data_root).resolve()
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_root / "winter_a5.sqlite3"
        self._daily_limit_usd = float(daily_limit_usd)
        self._runners = {"a1": a1_runner, "a3": a3_runner}
        from .department_workflow import DepartmentWorkflow
        self.workflow = workflow if workflow is not None else DepartmentWorkflow(self.data_root)
        self.news_journal = news_journal
        self.workbench_sources = workbench_sources
        self._research_keys = {}
        self._strategy_keys = {}
        self._strategy_assistant = strategy_assistant
        self._intent_classifier = intent_classifier or classify_intent
        self._lease_seconds = max(1.0, float(lease_seconds))
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._workers = []
        self._worker = None
        with self._db() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(_SCHEMA)
            db.execute(research_budget.SETTINGS_SCHEMA)
            db.execute(research_budget.STAGE_SCHEMA)
            research_budget.ensure_daily_schema(db)
            coordinator_store.ensure_timing_schema(db)
        # Legacy jobs stored their caller's options verbatim. Keep that snapshot for replay.
        with self._db(write=True) as db:
            if not any(row["name"] == "requested_options" for row in db.execute("PRAGMA table_info(jobs)")):
                db.execute("ALTER TABLE jobs ADD COLUMN requested_options TEXT")
            if not any(row["name"] == "routing" for row in db.execute("PRAGMA table_info(jobs)")):
                db.execute("ALTER TABLE jobs ADD COLUMN routing TEXT")
        if start_worker:
            for idx in range(max(1, int(worker_count))):
                worker = threading.Thread(target=self._work, name=f"winter-a5-{idx + 1}", daemon=True)
                worker.start()
                self._workers.append(worker)
            self._worker = self._workers[0]

    @contextmanager
    def _db(self, *, write=False):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    def close(self):
        self._stop.set()
        self._ready.set()
        for worker in self._workers:
            worker.join(timeout=2)

    def create_conversation(self, title=None):
        title = (title or "").strip()[:100] or "新對話"
        conversation = {"id": _identifier("chat"), "title": title,
                        "created_at": _now(), "updated_at": _now()}
        with self._db(write=True) as db:
            db.execute(
                "INSERT INTO conversations VALUES (:id, :title, :created_at, :updated_at)",
                conversation,
            )
        return conversation

    def list_conversations(self):
        with self._db() as db:
            return [
                dict(row) for row in db.execute(
                    "SELECT * FROM conversations ORDER BY updated_at DESC, rowid DESC"
                )
            ]

    def recent_analysis_tasks(self):
        with self._db() as db:
            rows = db.execute("""SELECT j.id, j.question, j.status, j.conversation_id, j.created_at
                FROM jobs j WHERE j.route IN ('a1','a1_a3') OR EXISTS
                (SELECT 1 FROM events e WHERE e.job_id=j.id AND e.agent='A1' AND e.stage='dispatched')
                ORDER BY j.rowid DESC LIMIT 30""")
            return [dict(row) for row in rows]

    def department_results(self, department):
        from .department_results import list_department_results
        with self._db() as db:
            return list_department_results(db, department)

    def _replay_submission(self, db, row, language, *, research_api_key=None):
        # A failed confirmed run can be retried under its original identity. A
        # successful, queued, running or subsequently superseded run is read-only.
        routing = json.loads(row["routing"] or "{}")
        if (research_api_key and row["status"] == "queued" and routing.get("intent") == announcement_workflow.INTENT
                and "A1" not in json.loads(row["dispatched"] or "[]") and "a1" not in json.loads(row["result"])):
            approved = json.loads(row["options"])
            if approved.get("allow_paid") is True and approved.get("research_mode") == "investment_research":
                # Restore a lost session-only connection without changing the job or dispatching a request.
                self._research_keys.setdefault(row["id"], research_api_key)
        if (row["status"] == "failed" and routing.get("intent") == "strategy_confirm" and
                strategy_drafts.confirmable_id(db, row["conversation_id"]) == routing["draft_job_id"]):
            db.execute("UPDATE jobs SET status='queued', error=NULL, finished_at=NULL WHERE id=?", (row["id"],))
            self._event(db, row["id"], "A5", "retry_queued",
                        wording(language)("已按原確認版本重新排入回測", "The confirmed version was queued for retry."))
            row = db.execute(_JOBS_WITH_DISPATCH + " WHERE j.id=?", (row["id"],)).fetchone()
            self._ready.set()
        return _job_dict(row, for_display=True)

    def submit(self, conversation_id, question, *, route="auto", options=None, as_of=None,
               request_id=None, trace_id=None, research_api_key=None, strategy_api_key=None):
        question = question.strip() if isinstance(question, str) else ""
        if not question:
            raise ValueError("請先輸入問題。")
        if not isinstance(route, str) or route not in _ROUTES:
            raise ValueError(f"未知的任務類型 {route}")
        if options is not None and not isinstance(options, dict):
            raise ValueError("options 必須是 JSON 物件。")
        if request_id is not None and (not isinstance(request_id, str) or not request_id):
            raise ValueError("request_id 必須是非空字串。")
        options = options or {}
        visual = "visual_files" in options
        visual_cloud = options.get("visual_cloud") is True
        if "visual_cloud" in options and not visual:
            raise ValueError("請選擇本題要研究的圖文附件。")
        if visual:
            from . import visual_chat
            if as_of is not None:
                raise ValueError("本機讀圖不支援歷史時間設定。")
            visual_chat.validate(options, route, getattr(self.workbench_sources, "knowledge_db", None),
                                 conversation_id)
            strategy_api_key = None
            if not visual_cloud:
                research_api_key = None
            elif not isinstance(research_api_key, str) or not research_api_key.strip():
                raise ValueError("請連接 OpenAI 後再使用雲端圖文研究。")
        if type(options.get("lab_cloud",False)) is not bool:
            raise ValueError("雲端研究授權須由助手的單題選項提供。")
        if "strategy_pdf" in options and (route not in ("auto", "a3") or not isinstance(options["strategy_pdf"], str)
                or not re.fullmatch("[a-f0-9]{64}", options["strategy_pdf"])):
            raise ValueError("請在助手對話中選取已上傳的 PDF。")
        provider = options.get("research_provider", "openai")
        if provider != "openai":
            raise ValueError("Unsupported research_provider. Only OpenAI API is supported.")
        if "research_model" in options:
            from early_winter.workbench.research_api import RATES
            if not isinstance(options["research_model"], str) or options["research_model"] not in RATES:
                raise ValueError("Unsupported research_model.")
        language = options.get("output_language", "zh-Hant")
        if language not in ("en", "zh-Hant"):
            raise ValueError("Unsupported output_language. Use en or zh-Hant.")
        t = wording(language)
        if "target_pct" in options:
            weight = options["target_pct"]
            if type(weight) not in (int, float) or not math.isfinite(weight) or not 0 < weight <= 100:
                raise ValueError(t("回測目標倉位須大於 0 且不超過 100%。", "Backtest target allocation must be greater than 0 and at most 100%."))
        if any(k in options for k in ("api_key", "research_api_key", "strategy_api_key")):
            raise ValueError("研究連線不能寫入任務選項。")
        if set(options) & {"report_context", "source_report", "report_revision_id",
                           "visual_source_job_id", "visual_revision_cloud", "recovered_edit_id"}:
            raise ValueError(t("請選擇這段對話內的研報，助手會讀取已保存的版本。",
                               "Select a report in this conversation. The assistant reads its saved revision."))
        requested_options = _dump(options)
        if set(options) & {"task_budget_usd", "collect_weekly_baseline"} or type(options.get("autonomous_research", False)) is not bool:
            raise ValueError("Invalid task controls.")
        pinned_id = options.get("report_job_id")
        if pinned_id is not None and (not isinstance(pinned_id, str) or not pinned_id):
            raise ValueError("report_job_id 必須是非空字串。")
        if pinned_id and route not in ("auto", "a3"):
            raise ValueError("指定研報僅適用於 A3 回測。")
        requested_date = str(as_of) if as_of is not None else None
        now = _now()
        job_id = _identifier("job")
        trace_id = trace_id or _identifier("trace")
        with self._db(write=True) as db:
            conversation = db.execute(
                "SELECT title FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
            if conversation is None:
                raise ValueError("找不到對話。")
            existing = db.execute(
                _JOBS_WITH_DISPATCH + " WHERE j.conversation_id = ? AND j.request_id = ?",
                (conversation_id, request_id),
            ).fetchone()
            if existing is not None:
                if (existing["question"] != question or existing["requested_route"] != route
                        or (existing["requested_options"] or existing["options"]) != requested_options
                        or (requested_date is not None and existing["as_of"] != requested_date)):
                    raise ValueError("此 request_id 已用於內容不同的請求。")
                return self._replay_submission(db, existing, language, research_api_key=research_api_key)
            if not visual and "research_provider" not in options and "research_model" not in options:
                reference = options.get("continue_result_id") or options.get("report_job_id")
                if reference is not None and not isinstance(reference, str):
                    raise ValueError("Invalid result reference.")
                previous = db.execute("""SELECT options FROM jobs WHERE conversation_id=? AND (? IS NULL OR id=?)
                        AND (json_extract(options,'$.research_provider') IS NOT NULL OR
                             json_extract(options,'$.research_model') IS NOT NULL) ORDER BY rowid DESC LIMIT 1""",
                        (conversation_id, reference, reference)).fetchone()
                if previous:
                    previous_options = json.loads(previous["options"])
                    # An archived offline job is readable, but never confers a model or a paid grant.
                    if (reference and previous_options.get("research_provider", "openai") == "openai"
                            and previous_options.get("research_model")):
                        options = dict(options, research_model=previous_options["research_model"])
            governed = visual_cloud or options.get("autonomous_research") is True or db.execute("SELECT 1 FROM research_settings WHERE id=1").fetchone()
            if governed:
                limit = research_budget.current_limit(db)
                if "max_usd" in options:
                    limit = min(limit, research_budget.checked(options["max_usd"]))
                if visual_cloud or options.get("autonomous_research"):
                    spoken = research_budget.requested_limit(question)
                    if spoken is not None:
                        limit = min(limit, spoken)
                options = dict(options, max_usd=limit, task_budget_usd=limit)
                if limit == 0:
                    if visual_cloud:
                        raise ValueError("本題的研究預算是零，未送出雲端圖文研究。")
                    options["allow_paid"] = False
            continuation = options.get("continue_result_id")
            archive_id = options.get("continue_archive_id")
            archive = None
            if (route == "auto" and options.get("autonomous_research") and not (continuation or archive_id or pinned_id)):
                from . import department_research_tools
                options = department_research_tools.editorial_week_options(question, options, as_of=requested_date)
            if archive_id is not None:
                from .research_archives import read_archive
                if not options.get("autonomous_research") or continuation or not isinstance(archive_id, str):
                    raise ValueError("Invalid archive reference.")
                archive = read_archive(Path(__file__).resolve().parents[1], archive_id, cutoff=requested_date, conversation_id=conversation_id)
                if not archive:
                    raise ValueError("指定封存成果在此日期不可用。 / The selected archive is unavailable at this cutoff.")
            continuation_row = None
            if continuation is not None:
                if not isinstance(continuation, str) or not options.get("autonomous_research"):
                    raise ValueError("Invalid result reference.")
                continuation_row = db.execute("SELECT id,question,route,status,as_of,result FROM jobs WHERE id=? AND conversation_id=? AND status='completed'",
                                              (continuation, conversation_id)).fetchone()
                if (not continuation_row or not json.loads(continuation_row["result"]) or
                        (requested_date and continuation_row["as_of"][:10] > requested_date[:10])):
                    raise ValueError("此對話內找不到已完成的指定成果。 / This result is unavailable in the conversation.")
            selected_route = "a3" if pinned_id else route
            if selected_route == "auto":
                last = continuation_row or db.execute(
                    "SELECT question, route, status FROM jobs WHERE conversation_id = ? ORDER BY rowid DESC LIMIT 1",
                    (conversation_id,),
                ).fetchone()
                # Only the immediately preceding completed invitation can claim a bare answer.
                pending_role = (_contact_role(last["question"])
                                if last and last["route"] == "chat" and last["status"] == "completed" else None)
                if (last and last["status"] == "completed" and _RESEARCH_FOLLOWUP.search(question)
                        and (last["route"] in ("a1", "a1_a3") or _artifact_query(last["question"]))):
                    pending_role = "a1"
                if options.get("research_mode") == "investment_research" and pending_role is None:
                    pending_role = "a1"
                if last and last["route"] == "news" and department_queries.follows_news(question):
                    pending_role = "a1"
                selected_route = _resolved_route(question, pending_role)
                explicit_agent = _DIRECT_AGENT.match(question)
                if explicit_agent and not _ORDER_REQUEST.search(question) and not _contact_role(question) and selected_route != "a1_a3":
                    selected_route = explicit_agent[1].lower()
                elif selected_route == "chat" and options.get("report_id") and not _artifact_query(question) and not _ORDER_REQUEST.search(question) and not _CHAT_CONTROL.fullmatch(question) and not _contact_role(question):
                    selected_route = "a1"
            conversion = route in ("auto", "a3") and report_strategy.conversion(question)
            control = bool(_contact_role(question) or _CHAT_CONTROL.fullmatch(question) or assistant_conversation.capability(question)
                           or assistant_conversation.asks_definition(question)
                           or department_queries.asks_about_departments(question)
                           or selected_route in ("news", "risk", "execution")
                           or (_ORDER_REQUEST.search(question) and not _QUANT.search(question)))
            from . import factor_idea_dialog, vibe_daily_dialog, vibe_paper_dialog
            from . import qqq_cash_research
            from . import costco_research
            inputs = {k: v for k, v in options.items() if k not in (
                "task_budget_usd", "autonomous_research", "continue_result_id", "continue_archive_id", "research_provider")}
            from . import strategy_intake, lab_request, visual_strategy
            if visual:
                intake = dict(source="rule", intent="visual_reading")
            else:
                intake = (visual_strategy.dispatch(db, conversation_id, question, route, options, requested_date)
                          or lab_request.dispatch(question, route, options)
                          or strategy_intake.dispatch(db, conversation_id, question, route, options, requested_date,
                                                     blocked=bool(_ORDER_REQUEST.search(question) and not _QUANT.search(question))))
                if intake and intake.get("visual_source_job_id"):
                    options = visual_strategy.authorize(intake, options, question, research_api_key)
                    strategy_api_key = None
            if options.get("lab_cloud") is True:
                if (not intake or intake["intent"]!="lab_research" or not lab_request.requested(question)
                        or options.get("autonomous_research") is not True
                        or options.get("allow_paid") is not True or not options.get("research_model")
                        or not research_api_key or options.get("task_budget_usd",0)<=0
                        or (options.get("strategy_pdf") and not re.search(lab_request.LAB,question,re.I))):
                    raise ValueError("雲端研究需要本題明確授權、設定頁的 OpenAI 連線及可用預算。PDF 請寫「自主研究」。")
                options = dict(options,research_provider="openai")
                strategy_api_key = None
            if options.get("strategy_pdf") and not intake:
                raise ValueError("PDF 策略只支援歷史研究，請取消其他派工或下單要求。")
            disclosure = None if intake or continuation or archive else announcement_workflow.dispatch(db, conversation_id, question, route, inputs, requested_date)
            comparison = intake or disclosure or (None if pinned_id else factor_idea_dialog.dispatch(db, conversation_id, question, route, inputs, as_of=requested_date))
            if intake and not (options.get("lab_cloud") or visual_cloud or options.get("visual_revision_cloud")):
                options = dict(options, allow_paid=False)
                research_api_key = strategy_api_key = None
            if (comparison is None and continuation_row and continuation_row["route"] == "chat"
                    and selected_route == "chat" and _artifact_query(question)
                    and not re.search(r"\b(?:QC|VF|FL|FD|BR|job)-[a-z0-9-]+", question, re.I)):
                comparison = dict(source="rule", intent="sources" if _SOURCE_QUESTION.search(question) else "result",
                                  reference_job_id=continuation)
            if comparison is None and not options.get("report_id"):
                comparison = vibe_paper_dialog.dispatch(question, route, options)
            if (not intake and coordinator_routing.allow_legacy_special_route(options, "costco_acceptance")
                    and route == "auto" and options.get("autonomous_research") and not pinned_id and not _ORDER_REQUEST.search(question)
                    and costco_research.dispatch(question)):
                comparison = dict(source="rule", intent="costco_acceptance", costco_mode="view" if costco_research.viewing(question) else "run")
                disclosure = None
            if (coordinator_routing.allow_legacy_special_route(options, "qqq_cash")
                    and route == "auto" and options.get("autonomous_research") and not pinned_id and not _ORDER_REQUEST.search(question)
                    and (comparison is None or comparison.get("blend_idea"))):
                prior_qqq = False
                if qqq_cash_research.followup(question):
                    from . import qqq_study
                    previous = db.execute("""SELECT routing FROM jobs WHERE conversation_id=? AND (? IS NULL OR id=?)
                        ORDER BY rowid DESC LIMIT 1""", (conversation_id, continuation, continuation)).fetchone()
                    prior_qqq = (previous and json.loads(previous["routing"]).get("intent") == "qqq_cash") or (
                        archive and archive.get("detail", {}).get("confirmation_id") == qqq_study.CONFIRMATION)
                if qqq_cash_research.matches(question) or (prior_qqq and not (set(department_queries.requested_symbols(question)) - {"QQQ"})):
                    comparison = dict(source="rule", intent="qqq_cash")
            explicit_tool_route = coordinator_routing.resolve_explicit_tool(options)
            if comparison is None and explicit_tool_route is not None:
                comparison = explicit_tool_route
            if (comparison and comparison.get("vibe_paper_view") == "authorization" and archive
                    and re.fullmatch(r"VF-[0-9a-f]{64}", str(archive.get("revision", "")))):
                comparison.setdefault("paper_report_id", archive["revision"])
            if comparison is None and route == "auto" and options.get("autonomous_research") and not _ORDER_REQUEST.search(question):
                from . import assistant_report_edits
                command = assistant_report_edits.dispatch(question, options)
                if command:
                    comparison = dict(source="rule", intent="report_command", command=command)
            if comparison is None and route == "auto" and not pinned_id and not _ORDER_REQUEST.search(question):
                tool = department_tools.dispatch(question, options={k: v for k, v in options.items() if k != "continue_result_id"})
                if tool:
                    comparison = dict(source="rule", intent="department_tool", tool=tool)
            if archive and not comparison and not _ORDER_REQUEST.search(question) and (_artifact_query(question) or
                    not re.search(r"重新|重跑|調整|调整|修改|改為|改为|比較|比较|另查|新研究|rerun|change|retest|research", question, re.I)):
                comparison = dict(source="rule", intent="archive_lookup")
            if (comparison and comparison.get("blend_idea") and not comparison.get("open_draft_id")
                    and assistant_research.wants_validation(dict(question=question, options=options))):
                comparison = dict(comparison, intent="blend_research")
            if comparison is None and not (_ORDER_REQUEST.search(question) or options.get("report_id")):
                comparison = vibe_daily_dialog.dispatch(question, route, options)
            if comparison and comparison.get("vibe_daily_news") and requested_date:
                comparison["brief_date"] = requested_date
            if not control and comparison is None:
                from . import vibe_dialog
                comparison = vibe_dialog.dispatch(question, route, options)
                if comparison is None:
                    comparison = gs_quant_dialog.dispatch(db, self.workflow, conversation_id, question, route, options)
                if comparison is None:
                    comparison = scenario_dialog.dispatch(
                        db, self.workflow, conversation_id, question, route, inputs, requested_date,
                        report_conversion=conversion)
            continued_draft = None
            if continuation_row:
                origin_result = json.loads(continuation_row["result"])
                continued_draft = ((origin_result.get("strategy_draft") or {}).get("draft_job_id") or
                                   (origin_result.get("a3") or {}).get("draft_job_id") or continuation)
            custom = comparison or strategy_drafts.dispatch(
                db, conversation_id, question, route, selected_route, inputs, as_of=requested_date,
                report_conversion=conversion, continued_draft_id=continued_draft,
                report_reference=bool(pinned_id or (selected_route == "a3" and _FOLLOW_UP.search(question))),
                is_control=control or (selected_route == "chat" and (_artifact_query(question) or
                    (department_queries.record_intent(question) and not strategy_drafts.describes_triggers(question)))),
            )
            if custom:
                if custom["intent"] == "department_tool":
                    selected_route = {"research":"a1", "strategy":"a3", "risk":"risk", "execution":"execution", "news":"news"}[custom["tool"]["department"]]
                else:
                    selected_route = {"lab_research":"a3","strategy_confirm": "a3", "scenario_lookup": "chat", "strategy_draft": "strategy_draft",
                                      announcement_workflow.INTENT: "a1", "blend_research": "strategy_draft", "archive_lookup":"chat", "qqq_cash":"a3",
                                      "costco_acceptance":"a1", "report_command":"a1",
                                      "visual_reading": "chat", "sources": "chat", "result": "chat"}[custom["intent"]]
                routing = custom
                if custom["intent"] == "strategy_confirm":
                    automated = db.execute(_JOBS_WITH_DISPATCH + """ WHERE j.id=? AND json_extract(j.options,'$.autonomous_research')=1
                        AND j.conversation_id=? AND json_type(j.result,'$.a3')='object' AND j.status='completed'""",
                        (custom["draft_job_id"], conversation_id)).fetchone()
                    if automated:
                        return self._replay_submission(db, automated, language)
                    confirmed = db.execute(_JOBS_WITH_DISPATCH + """ JOIN strategy_confirmations c ON c.run_job_id=j.id
                        WHERE c.draft_job_id=?""", (custom["draft_job_id"],)).fetchone()
                    if confirmed:
                        return self._replay_submission(db, confirmed, language)
            else:
                routing = _rule_decision(question, selected_route, route != "auto" or bool(pinned_id), language)
            if (continuation or archive) and not custom and selected_route == "chat" and routing["intent"] == "chat" and not control:
                selected_route, routing = "a1", _rule_decision(question, "a1", False, language)
            if not custom and not (continuation or archive) and _needs_interpretation(question, options, route, selected_route):
                key = (research_api_key or _environment_connection()) if research_budget.is_paid_allowed(options) else None
                cap = options.get("max_usd", 3.0)
                valid_cap = type(cap) in (int, float) and math.isfinite(cap) and 0.1 <= cap <= 15
                if key and research_budget.is_paid_allowed(options) and valid_cap and not (requested_date and requested_date != now[:10]):
                    routing = {"source": "pending", "cap_usd": cap}
                elif selected_route == "chat" and not _artifact_query(question):
                    routing = {"source": "fallback", "intent": "chat", "reason": t("本輪由助手在本機回覆。", "The assistant will answer locally for this turn.")}
            requested_cap = options.get("max_usd")
            options = _research_options(options, question, requested_date or (continuation_row["as_of"] if continuation_row else None), now[:10], selected_route)
            if disclosure and disclosure.get("comparison_parent"):
                options = announcement_workflow.continuation_options(db, conversation_id, disclosure, options, requested_cap)
            if continuation_row and routing.get("source") != "pending":
                routing["reference_job_id"] = continuation
            if archive:
                routing["archive_revision"] = archive["revision"]
            pinned = None
            strategy_source = None
            if custom and not intake and not disclosure and not custom.get("scenario_comparison") and custom["intent"] in ("strategy_draft", "strategy_confirm"):
                selected_report = continuation if continuation_row and json.loads(continuation_row["result"]).get("a1") and conversion else pinned_id
                strategy_source = report_strategy.bind(db, conversation_id, custom, selected_report, conversion, language,
                                                       _project_artifact)
            short_backtest = _SHORT_BACKTEST.fullmatch(question) and not any(
                options.get(key) for key in ("symbol", "ticker", "strategy")
            )
            run_saved_report = (not custom and routing.get("source") != "pending" and selected_route == "a3"
                                and (short_backtest or _FOLLOW_UP.search(question)))
            if not strategy_source and (pinned_id or run_saved_report):
                pinned = db.execute(
                    """SELECT id, as_of FROM jobs WHERE conversation_id = ?
                       AND route IN ('a1', 'a1_a3') AND (? IS NULL OR id = ?)
                       AND (status <> 'failed' OR json_type(result,'$.a1') IS NOT NULL)
                       ORDER BY rowid DESC LIMIT 1""",
                    (conversation_id, pinned_id or continuation, pinned_id or continuation),
                ).fetchone()
                if pinned_id and pinned is None:
                    raise ValueError("找不到這段對話所指定的 A1 研報。")
            task_date = routing.get("as_of") or requested_date or (pinned["as_of"] if pinned else
                        continuation_row["as_of"] if continuation_row else now[:10])
            db.execute(
                """INSERT INTO jobs
                    (id, trace_id, conversation_id, request_id, question, requested_route, route,
                     options, requested_options, as_of, report_job_id, routing, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?)""",
                (job_id, trace_id, conversation_id, request_id, question, route, selected_route,
                 _dump(options), requested_options, task_date, strategy_source or (pinned["id"] if pinned else None), _dump(routing), now),
            )
            if routing.get("intent") == "strategy_confirm":
                db.execute("INSERT INTO strategy_confirmations (draft_job_id, run_job_id) VALUES (?, ?)",
                           (routing["draft_job_id"], job_id))
            self._message(db, conversation_id, job_id, "user", "user", question)
            self._event(db, job_id, "A5", "queued", t("已排入任務", "Job queued"), route=selected_route)
            title = " ".join(question.split())[:56] if conversation["title"] == "新對話" else conversation["title"]
            db.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (title, now, conversation_id),
            )
            job = _job_dict(db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())
            if research_api_key and (routing.get("source") == "pending" or
                    options.get("visual_revision_cloud") is True or
                    (routing.get("intent") == "visual_reading" and visual_cloud) or
                    (routing.get("intent")=="lab_research" and options.get("lab_cloud") is True) or
                    (selected_route in ("a1", "a1_a3") and options.get("allow_paid") is True
                     and options.get("research_mode") in ("investment_research", "weekly_research"))):
                # The worker sees this only after the SQLite transaction commits.
                self._research_keys[job_id] = research_api_key
            if strategy_api_key and selected_route == "strategy_draft" and research_budget.is_paid_allowed(options):
                self._strategy_keys[job_id] = strategy_api_key
        self._ready.set()
        return job

    def _present_references(self, artifact, conversation_id):
        if isinstance(artifact, dict) and artifact.get("type") == "assistant_answer_lookup":
            return self._present_chat_lookup(artifact, conversation_id)
        if isinstance(artifact, dict) and artifact.get("type") == "department_source_lookup":
            with self._db() as db:
                row = db.execute(_JOBS_WITH_DISPATCH + " WHERE j.id=? AND j.conversation_id=? AND j.route<>'chat'",
                                 (artifact["source_job_id"], conversation_id)).fetchone()
            origin = self._present_job(row)
            used = {}
            for stage in ((origin or {}).get("result") or {}).values():
                if isinstance(stage, dict):
                    for ref in stage.get("department_references", []):
                        if ref["usage"] == "cited":
                            used[(ref["id"], ref["version"], ref["department"])] = ref
            t = wording(artifact.get("output_language"))
            text = t(f"該成果目前可核對 {len(used)} 項部門引用。", f"{len(used)} department citations are currently verifiable for this result.")
            return dict(artifact, summary=text, markdown="\n\n".join([text, *(source_quote(r["title"]) for r in used.values())]),
                        department_references=list(used.values()))
        if isinstance(artifact, dict) and artifact.get("archive_context"):
            from .research_archives import read_archive
            ref = artifact["archive_context"]
            archive = read_archive(Path(__file__).resolve().parents[1], ref["id"], cutoff=ref["cutoff"], conversation_id=conversation_id)
            if archive and archive["revision"] == ref["revision"]:
                passage = assistant_research.archived_passage(archive, ref["question"], ref["language"])
                if artifact.get("type") == "archive_followup":
                    artifact = dict(artifact, summary=passage, markdown=passage, title=archive["title"], evidence=archive.get("evidence", []))
                else:
                    artifact = dict(artifact, markdown=(artifact.get("markdown") or artifact.get("summary") or "") + "\n\n" +
                                    wording(ref["language"])("### 選定版本的紀錄", "### Evidence from the selected version") + "\n\n" + source_quote(passage))
        if not isinstance(artifact, dict) or not artifact.get("department_references"):
            return artifact
        read = getattr(self.workbench_sources, "read_department_reference", None)
        public = []
        for ref in artifact["department_references"]:
            if ref.get("origin") == "department_calculation" and ref in artifact.get("evidence", []):
                public.append(dict(ref, purpose="calculation_input"))
                continue
            current = read(ref, conversation_id=conversation_id) if callable(read) else None
            if isinstance(current, dict):
                purpose, usage = ref.get("purpose"), ref["usage"]
                # Older reports labeled unrelated library matches as cited excerpts.
                if (purpose == "local_source_excerpt" and ref["department"] in ("news", "research")
                        and ref.get("origin") != "task_document"):
                    purpose, usage = None, "context"
                public.append(dict(current, department=ref["department"], usage=usage, purpose=purpose))
        if required := artifact.get("required_task_sources"):
            if not set(required) <= {r["id"] for r in public}:
                message = wording(artifact.get("output_language"))("目前無法讀取產生此成果所需的附件。", "The source attachment for this result is unavailable.")
                return dict(type="source_unavailable", status="unavailable", summary=message, markdown=message)
        visible = dict(artifact, department_references=public)
        excerpts = [s for s in public if s["purpose"] == "local_source_excerpt" and s.get("excerpt")]
        if excerpts:
            t = wording(artifact.get("output_language"))
            addendum = [t("### 本題的本機資料摘錄", "### Local source excerpts for this question")]
            for item in excerpts:
                addendum.extend([source_quote(item["excerpt"]), source_quote(item["title"])])
            visible["markdown"] = "\n\n".join([artifact.get("markdown") or artifact.get("summary") or "", *addendum])
        if visible.get("source_analysis"):
            from . import department_research_tools
            visible = department_research_tools.project(visible, public)
        return visible

    def _present_chat_lookup(self, lookup, conversation_id):
        """Resolve only the selected earlier chat and reapply its current source visibility."""
        t = wording(lookup.get("output_language"))
        with self._db() as db:
            row = db.execute(_JOBS_WITH_DISPATCH + """
                WHERE j.id=? AND j.conversation_id=? AND j.status='completed' AND j.route='chat'
                AND j.rowid < (SELECT rowid FROM jobs WHERE id=? AND conversation_id=j.conversation_id)
                AND coalesce(json_extract(j.result,'$.chat.type'),'') <> 'assistant_answer_lookup'""",
                (lookup.get("answer_job_id"), conversation_id, lookup.get("lookup_job_id"))).fetchone()
        job = _job_dict(row, for_display=True)
        answer = ((job or {}).get("result") or {}).get("chat")
        if answer is None:
            text = t("找不到本對話內選定的助手答覆。", "The selected answer is unavailable in this conversation.")
            return dict(lookup, status="unavailable", summary=text, markdown=text)
        if isinstance(answer, str):
            answer = {"summary":answer, "markdown":answer}
        answer = self._present_references(answer, conversation_id)
        if answer.get("type") == "source_unavailable":
            return answer
        if not lookup["sources_only"]:
            return {**answer, "markdown":answer.get("markdown") or answer.get("summary", "")}
        refs = [r for r in answer.get("department_references", []) if r.get("usage") == "cited"]
        evidence = [r for r in answer.get("evidence", []) if isinstance(r, dict)]
        titles = list(dict.fromkeys(str(r.get("title") or r.get("id")) for r in [*refs,*evidence] if r.get("title") or r.get("id")))
        text = ("\n\n".join(source_quote(title) for title in titles) if titles else
                t("這則答覆沒有列出可核對的引用來源。", "This answer has no listed, verifiable sources."))
        return dict(lookup, markdown=text, summary=text, department_references=refs, evidence=evidence)

    def _present_job(self, row, visibility=None):
        job = _job_dict(row, for_display=True, visibility=visibility)
        if job and job["result"]:
            job["result"] = {step: self._present_references(artifact, job["conversation_id"])
                             for step, artifact in job["result"].items()}
        return job

    def list_messages(self, conversation_id):
        with self._db() as db:
            db.execute("BEGIN")  # Read messages and their confirmation state from one snapshot.
            confirmable = strategy_drafts.confirmable_id(db, conversation_id)
            rows = db.execute(
                """SELECT m.*, json_extract(j.options,'$.output_language') AS language FROM messages m
                   JOIN jobs j ON j.id=m.job_id WHERE m.conversation_id = ? ORDER BY m.id""", (conversation_id,)
            ).fetchall()
        messages = []
        visibility = {}
        for row in rows:
            raw = json.loads(row["artifact"]) if row["artifact"] else None
            notes = raw.pop("_stage_notes", {}) if isinstance(raw, dict) else {}
            artifact = _project_artifact(raw, visibility)
            if artifact and artifact.get("type") != "source_unavailable":
                artifact = dict(artifact, **notes)
            artifact = self._present_references(artifact, conversation_id)
            item = dict(row, artifact=artifact)
            if artifact and artifact.get("type") == "strategy_draft":
                item["can_confirm"] = row["job_id"] == confirmable and not artifact.get("autonomous_backtest")
            item["agent_label"] = _actor(row["agent"], item.pop("language"))
            item["department"] = _DEPARTMENTS.get(row["agent"])
            if artifact and ((raw or {}).get("type") == "assistant_answer_lookup" or artifact.get("type") == "source_unavailable" or
                    artifact.get("source_mode") in ("investment_research", "investment_followup")):
                item["content"] = _artifact_text("A1", artifact)
            messages.append(item)
        return messages

    def list_jobs(self, conversation_id=None):
        with self._db() as db:
            if conversation_id is None:
                rows = db.execute(_JOBS_WITH_DISPATCH + " ORDER BY j.rowid DESC").fetchall()
            else:
                rows = db.execute(
                    _JOBS_WITH_DISPATCH + " WHERE j.conversation_id = ? ORDER BY j.rowid DESC",
                    (conversation_id,),
                ).fetchall()
        visibility = {}
        # Read source reports before their dependent strategy versions.
        jobs = [self._present_job(row, visibility) for row in reversed(rows)]
        return list(reversed(jobs))

    def get_job(self, job_id):
        with self._db() as db:
            row = db.execute(_JOBS_WITH_DISPATCH + " WHERE j.id = ?", (job_id,)).fetchone()
        return self._present_job(row)

    def list_events(self, job_id):
        with self._db() as db:
            rows = db.execute(
                """SELECT e.*, json_extract(j.options,'$.output_language') AS language FROM events e
                   JOIN jobs j ON j.id=e.job_id WHERE e.job_id=? ORDER BY e.id""", (job_id,)
            ).fetchall()
        events = []
        for row in rows:
            details = json.loads(row["details"])
            item = dict(row, details=details, department=_DEPARTMENTS.get(row["agent"]))
            language = item.pop("language")
            item["agent_label"] = _actor(row["agent"], language)
            if row["stage"] == "analyst_dispatched" and details.get("analyst_name"):
                item["agent_label"] = details["analyst_name"]
            events.append(item)
        return events

    def save_local_replay_result(self, trace_id, strategy, summary):
        """Publish a historical account result only against its own completed tool receipts."""
        if strategy not in ("news", "ndxbots") or not isinstance(summary, dict):
            raise ValueError("Invalid historical trading result")
        encoded = _dump(summary)
        with self._db(write=True) as db:
            latest = {}
            ok = set()
            for row in db.execute("SELECT body FROM envelopes WHERE trace_id=? ORDER BY id", (trace_id,)):
                event = json.loads(row["body"])
                if event["type"] == "request":
                    payload = event["payload"]
                    if payload.get("strategy_id") != strategy or payload.get("execution_mode") != "historical":
                        raise ValueError("Historical account identity mismatch")
                    latest[(event["recipient"], event["method"], _dump(payload))] = event["msg_id"]
                elif event["type"] == "response" and event["status"] == "ok":
                    ok.add(event["correlation_id"])
            if not latest or any(msg_id not in ok for msg_id in latest.values()):
                raise ValueError("Historical department receipts do not match this account")
            old = db.execute("SELECT summary FROM local_replay_results WHERE trace_id=?", (trace_id,)).fetchone()
            if old and old["summary"] != encoded:
                raise ValueError("A different account result was already recorded for this run")
            db.execute("INSERT OR IGNORE INTO local_replay_results VALUES(?,?)", (trace_id, encoded))

    def local_trading_traces(self):
        """Last trading runs and the actual tool receipts behind each department."""
        with self._db() as db:
            ids = db.execute("SELECT trace_id FROM envelopes WHERE trace_id GLOB 'trading-*' "
                             "GROUP BY trace_id ORDER BY MAX(id) DESC LIMIT 8").fetchall()
            traces = []
            for row in ids:
                trace_id = row["trace_id"]
                rows = db.execute(
                    "SELECT json_extract(body,'$.type') kind, json_extract(body,'$.status') status, "
                    "json_extract(body,'$.sender') sender, json_extract(body,'$.method') method, "
                    "json_extract(body,'$.created_at') stamp, json_extract(body,'$.payload.strategy_id') strategy, "
                    "json_extract(body,'$.payload.execution_mode') mode, "
                    "json_extract(body,'$.payload.selected_tool.tool') tool, "
                    "json_extract(body,'$.payload.selected_tool.model') model "
                    "FROM envelopes WHERE trace_id=? ORDER BY id", (trace_id,))
                trace = {"trace_id": trace_id, "tools": {}, "requests": 0, "responses": 0, "errors": 0}
                for event in rows:
                    trace["last_at"] = event["stamp"]
                    if event["kind"] == "request":
                        trace.setdefault("strategy", event["strategy"])
                        trace.setdefault("mode", event["mode"])
                        trace["requests"] += 1
                        continue
                    trace["responses"] += 1
                    trace["errors"] += int(event["status"] == "failed")
                    tool = trace["tools"].setdefault(event["method"], {
                        "department": event["sender"], "method": event["method"], "calls": 0, "failed": 0})
                    tool["calls"] += 1
                    tool["failed"] += int(event["status"] == "failed")
                    if event["tool"]:
                        tool.update(selected=event["tool"], model=event["model"])
                trace["tools"] = list(trace["tools"].values())
                result = db.execute("SELECT summary FROM local_replay_results WHERE trace_id=?", (trace_id,)).fetchone()
                if result:
                    trace["account"] = json.loads(result["summary"])
                traces.append(trace)
        return traces

    def get_trace(self, trace_id):
        with self._db() as db:
            rows = db.execute(
                "SELECT body FROM envelopes WHERE trace_id = ? ORDER BY id", (trace_id,)
            ).fetchall()
        messages = [json.loads(row["body"]) for row in rows]
        for item in messages:
            language = item["payload"].get("output_language", "zh-Hant")
            item.setdefault("sender_label", _actor(item["sender"], language))
            item.setdefault("recipient_label", _actor(item["recipient"], language))
        return {"trace_id": trace_id, "count": len(messages), "messages": messages,
                "failed": sum(item["status"] == "failed" for item in messages)}

    def agent_card(self):
        return {
            "name": "Winter Assistant",
            "id": "A5",
            "protocol": "Winter JSON envelope + JSON-RPC 2.0",
            "endpoints": {"inbox": "/api/v1/a2a/inbox", "card": "/.well-known/agent-card.json"},
            "capabilities": [{"method": name, "description": label} for name, label in _INBOX.items()],
        }

    def handle_incoming(self, body):
        if not isinstance(body, dict):
            raise ValueError("信封必須是 JSON 物件。")
        rpc = body.get("jsonrpc") == "2.0"
        payload = body.get("params" if rpc else "payload", {})
        sender = body.get("from" if rpc else "sender") or "external"
        trace_id = body.get("trace_id") or _identifier("trace")
        msg_id = body.get("msg_id")
        rpc_id = body.get("id")
        method = body.get("method") or ""
        start = time.monotonic()
        code = -32602
        try:
            if not isinstance(payload, dict):
                raise ValueError("信封內容必須是 JSON 物件。")
            if method == "agent.ping":
                result = {"status": "ok", "agent": "A5"}
            elif method == "research.submit":
                job = self.submit(
                    payload.get("conversation_id"), payload.get("question"),
                    route=payload.get("route", "auto"), options=payload.get("options"),
                    as_of=payload.get("as_of"),
                    request_id=payload.get("request_id") or msg_id,
                    trace_id=trace_id,
                )
                trace_id = job["trace_id"]
                result = job
            elif method == "task.get":
                result = self.get_job(payload.get("job_id"))
                if result is None:
                    raise ValueError("找不到工作。")
            else:
                code = -32601
                raise ValueError("未知的 Agent 方法。")
            error = ""
        except (TypeError, ValueError) as exc:
            result, error = None, str(exc)
        with self._db(write=True) as db:
            reply = self._envelope(
                db, trace_id=trace_id, correlation_id=msg_id or "", sender="A5", recipient=sender,
                method=method, kind="error" if error else "response", status="failed" if error else "ok",
                payload={"result": result}, error=error, latency_ms=int((time.monotonic() - start) * 1000),
            )
        if rpc:
            if error:
                return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": error}}
            return {"jsonrpc": "2.0", "id": rpc_id, "result": result}
        return reply

    @staticmethod
    def _message(db, conversation_id, job_id, role, agent, content, artifact=None):
        db.execute(
            """INSERT INTO messages (conversation_id, job_id, role, agent, content, artifact, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (conversation_id, job_id, role, agent, content,
             _dump(artifact) if artifact is not None else None, _now()),
        )

    @staticmethod
    def _event(db, job_id, agent, stage, message, **details):
        db.execute(
            "INSERT INTO events (job_id, agent, stage, message, details, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (job_id, agent, stage, message, _dump(details), _now()),
        )

    @staticmethod
    def _envelope(db, *, trace_id, sender, recipient, method, kind, status,
                  payload, correlation_id="", evidence=None, error="", latency_ms=0):
        envelope = AgentMessage(
            trace_id=trace_id, correlation_id=correlation_id, sender=sender, recipient=recipient,
            method=method, type=kind, status=status, payload=payload,
            evidence=evidence if isinstance(evidence, list) else [], error=error, latency_ms=latency_ms,
        ).model_dump()
        language = payload.get("output_language", "zh-Hant")
        envelope.update(sender_label=_actor(sender, language), recipient_label=_actor(recipient, language),
                        department=_DEPARTMENTS.get(recipient) or _DEPARTMENTS.get(sender))
        db.execute(
            "INSERT INTO envelopes (msg_id, trace_id, body) VALUES (?, ?, ?)",
            (envelope["msg_id"], trace_id, _dump(envelope)),
        )
        return envelope

    def _claim(self):
        token = _identifier("worker")
        with self._db(write=True) as db:
            # Waiting for the SQLite writer must not consume the new lease.
            now = time.time()
            now_iso = _now()
            row = coordinator_store.claim_next_job(
                db, now_epoch=now, now_iso=now_iso, lease_seconds=self._lease_seconds, token=token
            )
            if row is None:
                return None, None
            created_dt = datetime.fromisoformat(row["created_at"].replace("Z", "+00:00"))
            queue_ms = max(0.0, round((datetime.now(timezone.utc) - created_dt).total_seconds() * 1000.0, 2))
            coordinator_store.record_timings(db, row["id"], queue_ms=queue_ms)
            t = wording(json.loads(row["options"]).get("output_language"))
            if row["status"] == "running":
                self._event(db, row["id"], "A5", "resumed", t("服務重新接手未完成的任務", "The service resumed the unfinished job."))
            else:
                self._event(db, row["id"], "A5", "started", t("助手收到任務", "The assistant received the task."))
            return _job_dict(row), token

    def _renew(self, job_id, token, done):
        while not done.wait(self._lease_seconds / 3):
            with self._db(write=True) as db:
                if not coordinator_store.renew_lease(db, job_id, token, lease_seconds=self._lease_seconds):
                    return

    @staticmethod
    def _ensure_owner(db, job_id, token):
        if not coordinator_store.owns_lease(db, job_id, token):
            raise _LeaseLost

    def _reply_to_chat(self, job):
        language = job["options"].get("output_language", "zh-Hant")
        t = wording(language)
        question = job["question"]
        routing = job.get("routing") or {}
        intent = routing.get("intent")
        if intent in ("result", "sources") and routing.get("reference_job_id") and not routing.get("comparison_view"):
            # A department answer may only exist as a chat artifact (e.g. a
            # saved scenario comparison). Store a pointer, never projected content.
            with self._db() as db:
                prior = db.execute("""SELECT id, json_extract(result,'$.chat.type') kind,
                        json_extract(result,'$.chat.answer_job_id') answer_id,
                        json_extract(result,'$.chat.sources_only') sources_only FROM jobs
                    WHERE id=? AND conversation_id=? AND status='completed' AND route='chat'
                    AND json_type(result,'$.chat') IN ('text','object')
                    AND rowid < (SELECT rowid FROM jobs WHERE id=?)""",
                    (routing["reference_job_id"], job["conversation_id"], job["id"])).fetchone()
            if prior:
                repeated = prior["kind"] == "assistant_answer_lookup"
                return dict(type="assistant_answer_lookup", lookup_job_id=job["id"],
                            answer_job_id=prior["answer_id"] if repeated else prior["id"],
                            sources_only=bool(intent == "sources" or (repeated and prior["sources_only"])),
                            output_language=language, summary=t("讀取所選的助手答覆。", "View the selected assistant answer."))
        if intent == "archive_lookup":
            return dict(type="archive_followup", summary=t("已選定的封存紀錄。", "Selected archived result."),
                        output_language=language)
        if routing.get("comparison_view"):
            return announcement_workflow.read_view(self, job)
        if intent == "scenario_lookup":
            if routing.get("blend_idea"):
                from . import factor_idea_dialog
                return factor_idea_dialog.reply(question, language, routing.get("open_draft_id"))
            if routing.get("vibe_paper_view"):
                from . import vibe_paper_dialog
                return vibe_paper_dialog.reply(routing["vibe_paper_view"], language, routing.get("paper_report_id"))
            if routing.get("vibe_daily_news"):
                from . import vibe_daily_dialog
                return vibe_daily_dialog.reply(question, language, routing.get("brief_date"))
            if routing.get("vibe_factor"):
                from . import vibe_dialog
                return vibe_dialog.reply(question, language)
            if routing.get("message"):
                return routing["message"]
            if routing.get("gs_quant"):
                return gs_quant_dialog.reply(self, job, language)
            if routing.get("comparison_ids"):
                records = [self.workflow.get_scenario_comparison(i) for i in routing["comparison_ids"]]
                if any(record is None for record in records):
                    return t("找不到指定的比較。", "The specified comparison is unavailable.")
                return scenario_dialog.pair_artifact(records, language)
            record = self.workflow.get_scenario_comparison(routing["comparison_id"])
            if record is None:
                return t("找不到指定的比較。", "The specified comparison is unavailable.")
            return scenario_dialog.artifact(record, question, language)
        if intent in ("risk_status", "execution_status"):
            return department_queries.workflow_status(self.workflow, question, intent, language)
        if intent == "sources" and routing.get("reference_job_id"):
            with self._db() as db:
                has_notes = db.execute("""SELECT 1 FROM stage_notes n JOIN jobs j ON n.job_id=j.id
                    WHERE j.conversation_id=? AND j.id=? AND j.route<>'chat' AND
                    EXISTS(SELECT 1 FROM json_each(n.notes,'$.department_references') r
                           WHERE json_extract(r.value,'$.usage')='cited')""", (job["conversation_id"], routing["reference_job_id"])).fetchone()
            if has_notes:
                return dict(type="department_source_lookup", source_job_id=routing["reference_job_id"], output_language=language,
                            summary=t("所選成果的部門引用。", "Department citations for the selected result."))
        if intent == "backtest_metrics":
            return self._saved_metrics(job)
        if intent == "clarify":
            return routing.get("question") or t(_ASK, _ASK_EN)
        if intent == "order":
            return t("模擬執行由模擬交易執行部接手。你可以在該部門查閱已獲風控批准的版本及其授權狀態。", "Simulation is handled by the Simulated Execution department. Open the department to check a risk-approved version and its authorization status.")
        role = _contact_role(question)
        if role:
            return t(_CONTACT_REPLIES[role], {
                "a1": "Yes. The News Collection Manager looks up news sources. For investment implications, give me a question or ticker and I’ll send it to the Investment Analysis Manager.",
                "a3": "Yes. Describe when you would buy and sell. The Strategy Development Manager drafts the rules, asks about missing conditions, and waits for your confirmation to run a local backtest. You can also refer to a report in this conversation.",
            }[role])
        if intent not in ("sources", "result") and (intent or not _artifact_query(question)):
            direct = _chat_reply(question, language)
            if direct:
                return direct
            with self._db() as db:
                history = assistant_conversation.recent_chat(db, job)
            kind = assistant_conversation.capability(question)
            known = assistant_conversation.known_answer(kind, job, history, language)
            if known:
                return assistant_conversation.artifact(known, "assistant_rules")
            if routing.get("source") == "model" and intent == "chat" and routing.get("answer"):
                reply = assistant_conversation.artifact(routing["answer"], "model_chat", routing.get("response_model"))
                if routing.get("model"):
                    reply["requested_model"] = routing["model"]
                return reply
            if job["options"].get("allow_paid") is True:
                unavailable = t("本次未取得雲端回答。請核對連線、預算及本題用量，系統未自動重送。",
                                "The cloud API could not return an answer. Check the connection, budget and usage. There was no automatic retry.")
            else:
                unavailable = t("這個問題需要雲端模型。請在「設定 → 模型與預算」確認 OpenAI 連線，並勾選本題使用付費模型。文件 OCR、查詢已存結果和回測仍可使用。",
                                "This question requires cloud generation. Connect OpenAI in Settings → Models and budget and enable paid use for this question. OCR, saved results and backtests remain available.")
            return dict(assistant_conversation.artifact(unavailable, "assistant_rules"), status="incomplete")
        wants_source = intent == "sources" if intent else bool(_SOURCE_QUESTION.search(question))
        wants_backtest = bool(_QUANT.search(question)) and not wants_source
        with self._db() as db:
            rows = db.execute(
                """SELECT route, status, result FROM jobs
                   WHERE conversation_id = ? AND rowid < (SELECT rowid FROM jobs WHERE id = ?)
                   AND route <> 'chat' AND result <> '{}' AND (? IS NULL OR id = ?)
                   ORDER BY rowid DESC""",
                (job["conversation_id"], job["id"], routing.get("reference_job_id") or None,
                 routing.get("reference_job_id") or None),
            ).fetchall()
        steps = ("a1", "news", "a3") if wants_source else ("a3",) if wants_backtest else ("a3", "a1", "news")
        for row in rows:
            artifacts = json.loads(row["result"])
            for step in steps:
                artifact = artifacts.get(step)
                if not artifact:
                    continue
                agent = _AGENTS[step]
                title = artifact.get("title") or t(f"{agent} 的結果", f"{agent} result")
                if step == "news":
                    return artifact
                if artifact.get("source_mode") == "investment_research":
                    return {"type": "research_followup", "source_mode": "investment_followup",
                            "reference": artifact, "query": "sources" if wants_source else "result",
                            "output_language": language, "summary": t("上一輪完整投資研判的研究紀錄。", "Results of the previous investment research task.")}
                version = artifact.get("source_report_id")
                cutoff = artifact.get("as_of")
                citation = ""
                if version:
                    citation += t(f" 封存週報版本是 `{version}`。", f" Archived weekly report: `{version}`.")
                if cutoff:
                    citation += t(f" 資料截止 {cutoff}。", f" Data through {cutoff}.")
                if wants_source:
                    if step == "a3" and not version:
                        continue
                    if artifact.get("source_mode") in ("company_research", "market_outlook"):
                        titles = [row["title"] for row in artifact.get("evidence", []) if row.get("title")]
                        sources = t("；", "; ").join(titles) if titles else t("本次尚未取得能核對該公司的來源", "No verified company sources were available")
                        return t(f"「{title}」的資料截至 {cutoff}。{sources}。", f"Sources for “{title}” as of {cutoff}: {sources}.")
                    return t(f"這段對話最近使用的是「{title}」（{agent}）。{citation}", f"This conversation last used “{title}” ({agent}).{citation}")
                summary = _artifact_text(agent, artifact, language)
                if artifact.get("output_language", "zh-Hant") != language:
                    summary = "\n\n" + t("原文摘要：", "Original summary:") + "\n\n" + source_quote(summary) + "\n\n"
                incomplete = t("上一次任務只完成了 A1。 ", "Only the A1 stage of the previous task completed. ") if row["status"] == "failed" and row["route"] == "a1_a3" else ""
                return t(f"{incomplete}「{title}」（{agent}）。 {summary}{citation}", f"{incomplete}“{title}” ({agent}). {summary}{citation}")
        return t("這段對話暫時沒有已完成的研究結果。你可以先請 A1 產出研報，或請 A3 做回測。", "There are no completed research results in this conversation yet. Ask A1 for a report or A3 for a backtest.")

    def _saved_metrics(self, job):
        language = job["options"].get("output_language")
        t = wording(language)
        question = job["question"]
        explicit_job = re.search(r"job-[a-f0-9]{32}", question, re.I)
        version = re.search(r"[A-Za-z0-9_.-]+-v\d+\b", question, re.I)
        job_id = explicit_job.group() if explicit_job else job["options"].get("continue_result_id")
        if version:
            versions = self.workflow.snapshot()["versions"]
            job_id = next((v["job_id"] for v in versions if v["id"].casefold() == version.group().casefold()), "")
        symbols = department_queries.requested_symbols(question)
        with self._db() as db:
            rows = db.execute("""SELECT id, json_extract(result, '$.a3') AS artifact FROM jobs
                WHERE conversation_id=? AND rowid<(SELECT rowid FROM jobs WHERE id=?) AND
                json_type(result,'$.a3')='object' AND (? IS NULL OR id=?) ORDER BY rowid DESC""",
                (job["conversation_id"], job["id"], job_id, job_id))
            for row in rows:
                artifact = json.loads(row["artifact"])
                if symbols and artifact.get("symbol", "").upper() not in symbols:
                    continue
                if artifact.get("strategy_version") == portfolio_draft.METHOD:
                    return artifact["markdown"]
                period = t("後段留出區間", "Holdout period")
                metrics = artifact.get("metrics") or {}
                if re.search(r"全期|全程|full period", question, re.I):
                    metrics, period = artifact.get("full", {}).get("metrics", {}), t("全期", "Full period")
                elif re.search(r"前段|訓練|训练|train", question, re.I):
                    metrics, period = artifact.get("train", {}).get("metrics", {}), t("前段區間", "Training period")
                parts = []
                if 'max_drawdown_pct' in metrics:
                    parts.append(f"{t('最大回撤','maximum drawdown')} {metrics['max_drawdown_pct']:g}%")
                if 'return_pct' in metrics:
                    parts.append(f"{t('扣成本回報','net return')} {metrics['return_pct']:g}%")
                if 'trade_count' in metrics:
                    parts.append(f"{t('成交數','fills')} {metrics['trade_count']}")
                return " · ".join([artifact.get("id") or row["id"], period, *parts]) if parts else t("該回測未保存數值指標。", "The selected backtest has no saved numerical metrics.")
        return t("這段對話內沒有符合的已完成回測。", "This conversation has no matching saved backtest.")

    @staticmethod
    def _routing_history(db, job):
        rows = db.execute(
            """SELECT j.id AS job_id, j.question, j.route, j.status, json_extract(j.routing,'$.intent') AS intent,
                      json_extract(j.routing,'$.question') AS clarification,
                      CASE WHEN j.status='completed' AND json_extract(j.result,'$.chat.source_mode')='model_chat'
                           THEN substr(json_extract(j.result,'$.chat.summary'),1,640) END AS chat_answer,
                      json_type(COALESCE(r.result,j.result),'$.a1') IS NOT NULL AS has_report,
                      json_type(COALESCE(r.result,j.result),'$.a3') IS NOT NULL AS has_backtest, j.as_of
               FROM jobs j LEFT JOIN jobs r ON r.id=json_extract(j.routing,'$.reference_job_id')
                    AND json_extract(j.routing,'$.intent') IN ('sources','result')
                    AND r.conversation_id=j.conversation_id AND r.rowid<j.rowid
               WHERE j.conversation_id=? AND j.rowid<(SELECT rowid FROM jobs WHERE id=?)
                    AND NOT (j.status='failed' AND j.question=?)
               ORDER BY j.rowid DESC LIMIT 2""", (job["conversation_id"], job["id"], job["question"])).fetchall()
        return [dict(row, has_report=bool(row["has_report"]), has_backtest=bool(row["has_backtest"]))
                for row in reversed(rows)]

    def _complete_routing(self, job, token):
        routing = job.get("routing") or {}
        if routing.get("source") == "provider_mismatch":
            raise ValueError("The routing provider reported a different model or service tier.")
        if routing.get("source") not in ("pending", "classifying"):
            return job
        with self._db(write=True) as db:
            self._ensure_owner(db, job["id"], token)
            history = self._routing_history(db, job)
            requested = json.loads(db.execute("SELECT requested_options FROM jobs WHERE id=?", (job["id"],)).fetchone()[0])
            language = requested.get("output_language", "zh-Hant")
            t = wording(language)
            # Durable reservation precedes the external call. A recovered job never sends it twice.
            if routing["source"] == "pending":
                reserved = dict(routing, source="classifying", cost_usd=ROUTER_RESERVE_USD)
                db.execute("UPDATE jobs SET routing=? WHERE id=?", (_dump(reserved), job["id"]))
                self._event(db, job["id"], "A5", "classifying", t("助手正在判斷提問目的及對話引用", "The assistant is identifying the task and its conversation references."))
        cap = routing["cap_usd"]
        cost = ROUTER_RESERVE_USD
        classify_started = time.monotonic()
        routing_res = None
        job_limit_usd = float(job["options"].get("task_budget_usd", cap))
        try:
            if routing["source"] == "classifying":
                raise ValueError("interrupted classification")
            key = self._research_keys.get(job["id"]) or _environment_connection()
            if not key:
                cost = 0.0
                raise ValueError("connection unavailable")
            kwargs = {"output_language": language} if language == "en" else {}
            if "research_model" in requested:
                model = requested["research_model"]
                try:
                    inspect.signature(self._intent_classifier).bind_partial(model=model)
                except (TypeError, ValueError):
                    if model != DEFAULT_RESEARCH_MODEL:
                        raise IntentUnavailable("The custom classifier cannot select the requested model.") from None
                else:
                    kwargs["model"] = model
            if self._intent_classifier is classify_intent:
                kwargs.update(
                    budget_db=self.db_path,
                    job_id=job["id"],
                    job_limit_usd=job_limit_usd,
                    daily_limit_usd=self._daily_limit_usd,
                )
            else:
                routing_res = research_budget.reserve_paid_call(
                    self.db_path,
                    job_id=job["id"],
                    stage="routing",
                    requested_usd=ROUTER_RESERVE_USD,
                    job_limit_usd=job_limit_usd,
                    daily_limit_usd=self._daily_limit_usd,
                )
                if routing_res is None:
                    cost = 0.0
                    raise IntentUnavailable("今日付費預算上限已達，改用本機派工規則。", 0.0)
                research_budget.mark_call_in_flight(self.db_path, routing_res["reservation_id"])
            decision = self._intent_classifier(job["question"], history, key, max_usd=ROUTER_RESERVE_USD, **kwargs)
            cost = float(decision["cost_usd"])
            if not math.isfinite(cost) or cost < 0:
                cost = ROUTER_RESERVE_USD
                raise ValueError("invalid cost")
            if routing_res is not None:
                research_budget.settle_paid_call(self.db_path, routing_res["reservation_id"], actual_usd=cost)
                routing_res = None
            decision = dict(decision, source="model")
            selected = _INTENT_ROUTE[decision["intent"]]
            ref = decision.get("reference_job_id")
            prior = next((row for row in history if row["job_id"] == ref), None)
            if ref and (not prior or not decision.get("followup")):
                raise ValueError("invalid reference")
            if not prior and decision.get("followup") and history:
                prior = history[-1]
            if prior and prior["status"] == "completed" and prior["intent"] in ("sources", "result"):
                with self._db() as db:
                    lookup = db.execute("""SELECT r.id AS job_id, r.status, r.as_of,
                            json_type(r.result,'$.a1') IS NOT NULL AS has_report,
                            json_type(r.result,'$.a3') IS NOT NULL AS has_backtest
                        FROM jobs q JOIN jobs r ON r.id=json_extract(q.routing,'$.reference_job_id')
                        WHERE q.id=? AND r.conversation_id=? AND r.rowid<q.rowid""",
                        (prior["job_id"], job["conversation_id"])).fetchone()
                if lookup:
                    prior = dict(lookup, intent="research")
            if prior and prior["status"] == "completed":
                if prior["has_report"] or prior["has_backtest"]:
                    decision["reference_job_id"] = prior["job_id"]
                elif prior["intent"] == "clarify":
                    decision["clarification_job_id"] = prior["job_id"]
                    decision["reference_job_id"] = ""
            if selected == "a3" and prior and (prior["status"] != "completed" or not prior["has_report"]):
                decision["reference_job_id"] = ""
                if prior["intent"] != "clarify":
                    selected = "chat"
                    decision.update(intent="clarify", question=t("這次要驗證哪一版 A1 研報，或要用哪個標的和交易規則？", "Which A1 report should I test, or which instrument and trading rule should I use?"))
        except IntentIdentityMismatch as exc:
            if routing_res is not None:
                est_cost = exc.cost_usd if type(exc.cost_usd) in (int, float) and math.isfinite(exc.cost_usd) and exc.cost_usd >= 0 else None
                research_budget.settle_paid_call(
                    self.db_path, routing_res["reservation_id"], actual_usd=est_cost, conservative_estimate=True
                )
                routing_res = None
            decision = dict(exc.record, source="provider_mismatch", cap_usd=cap, cost_usd=exc.cost_usd)
            with self._db(write=True) as db:
                self._ensure_owner(db, job["id"], token)
                db.execute("UPDATE jobs SET routing=? WHERE id=?", (_dump(decision), job["id"]))
                coordinator_store.record_timings(
                    db, job["id"], classify_ms=round((time.monotonic() - classify_started) * 1000.0, 2)
                )
            raise ValueError(t("派工回應的模型或服務層與請求不符，已停止本輪研究。",
                               "The routing provider reported a different model or service tier. Research stopped.")) from None
        except Exception as exc:
            reported_cost = getattr(exc, "cost_usd", cost)
            cost = reported_cost if type(reported_cost) in (int, float) and math.isfinite(reported_cost) and reported_cost >= 0 else ROUTER_RESERVE_USD
            if routing_res is not None:
                if cost == 0.0:
                    research_budget.settle_paid_call(
                        self.db_path, routing_res["reservation_id"], actual_usd=0.0, released=True
                    )
                else:
                    research_budget.settle_paid_call(
                        self.db_path, routing_res["reservation_id"], actual_usd=cost, conservative_estimate=True
                    )
                routing_res = None
            # No confident semantic answer. Use a known specialist or ask for the missing intent.
            selected = job["route"]
            decision = _rule_decision(job["question"], selected, False, language)
            decision.update(source="fallback", reason=t("本次未取得有效語意判斷，已採用本機派工規則。", "Used local rules because semantic routing was unavailable."))
        decision.update(cap_usd=cap, cost_usd=cost)
        pin = (decision.get("reference_job_id") or None) if selected == "a3" else None
        if selected == "a3" and decision["source"] == "fallback" and _FOLLOW_UP.search(job["question"]):
            pin = next((row["job_id"] for row in reversed(history) if row["has_report"]), None)
        cutoff = prior["as_of"] if pin and decision["source"] == "model" and prior else next(
            (row["as_of"] for row in history if row["job_id"] == pin), job["as_of"])
        if "task_budget_usd" in job["options"]:
            requested.update(task_budget_usd=job["options"]["task_budget_usd"], max_usd=cap)
        if requested.get("continue_result_id"):
            decision["reference_job_id"] = requested["continue_result_id"]
        options = _research_options(requested, job["question"], job["as_of"], job["created_at"][:10], selected)
        if options.get("research_mode") == "investment_research":
            options["max_usd"] = round(cap - cost, 8)
        with self._db(write=True) as db:
            self._ensure_owner(db, job["id"], token)
            db.execute("UPDATE jobs SET route=?,routing=?,options=?,report_job_id=?,as_of=? WHERE id=?",
                       (selected, _dump(decision), _dump(options), pin, cutoff, job["id"]))
            coordinator_store.record_timings(
                db, job["id"], classify_ms=round((time.monotonic() - classify_started) * 1000.0, 2)
            )
            self._event(db, job["id"], "A5", "routed", decision["reason"], intent=decision["intent"], route=selected)
        if not options.get("autonomous_research") and options.get("research_mode") == "investment_research" and options["max_usd"] < 0.1:
            raise ValueError(t("派工後剩餘預算不足以啟動完整投資研判。", "The budget remaining after routing is too small to start investment research."))
        return dict(job, route=selected, options=options, routing=decision, report_job_id=pin, as_of=cutoff)

    def _pin_lookup(self, job, token):
        routing = job.get("routing") or {}
        if routing.get("intent") not in ("sources", "result") or routing.get("reference_job_id"):
            return
        with self._db(write=True) as db:
            self._ensure_owner(db, job["id"], token)
            sources = routing["intent"] == "sources"
            backtest = not sources and bool(_QUANT.search(job["question"]))
            prior = db.execute("""SELECT id FROM jobs WHERE conversation_id=?
                AND rowid<(SELECT rowid FROM jobs WHERE id=?) AND route<>'chat' AND result<>'{}'
                AND (NOT ? OR json_type(result,'$.a1') IS NOT NULL OR json_type(result,'$.news') IS NOT NULL OR json_extract(result,'$.a3.source_report_id') IS NOT NULL)
                AND (NOT ? OR json_type(result,'$.a3') IS NOT NULL)
                ORDER BY rowid DESC LIMIT 1""", (job["conversation_id"], job["id"], sources, backtest)).fetchone()
            if prior:
                job["routing"] = dict(routing, reference_job_id=prior["id"])
                db.execute("UPDATE jobs SET routing=? WHERE id=?", (_dump(job["routing"]), job["id"]))

    def _run_stage(self, job, step, result, token, request, references=()):
        t = wording(job["options"].get("output_language"))
        agent = _AGENTS[step]

        def progress(stage, message=None, details=None, **extra):
            if isinstance(stage, dict):
                event = dict(stage)
                stage = event.pop("stage", "progress")
                message = event.pop("message", message)
                extra = {**event, **extra}
            detail_fields = {**(details or {}), **extra}
            with self._db(write=True) as db:
                self._ensure_owner(db, job["id"], token)
                if stage == "lab_handoff" and (job["routing"].get("intent") == "lab_research" or lab_doc):
                    self._envelope(db,trace_id=job["trace_id"],sender=detail_fields["sender"],
                                   recipient=detail_fields["receiver"],method="research.handoff",kind="event",
                                   status="ok",correlation_id=request["msg_id"],
                                   payload=dict(job_id=job["id"],note=detail_fields["note"],
                                                output_language=job["options"].get("output_language","zh-Hant")))
                db.execute(
                    "INSERT INTO events (job_id, agent, stage, message, details, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (job["id"], agent, str(stage), str(message or stage), _dump(detail_fields), _now()),
                )

        lab_doc = (result.get("strategy_draft") or {}).get("lab_document")
        if job["routing"].get("intent") == "visual_reading":
            from . import visual_chat
            if step == "chat" and job["options"].get("visual_cloud") is True:
                from . import visual_research
                return visual_research.read(job, getattr(self.workbench_sources, "knowledge_db", None),
                                            progress, self._research_keys.get(job["id"]), self.db_path,
                                            self._daily_limit_usd)
            if step != "chat" or job["options"].get("allow_paid") is not False:
                raise ValueError("本機讀圖不會派工或呼叫付費模型。")
            return visual_chat.read(job, getattr(self.workbench_sources, "knowledge_db", None), progress)
        if job["routing"].get("intent") == "lab_research" or lab_doc:
            from . import lab_research
            if step == "risk":
                return lab_research.review(result["a3"])
            if step in ("a1","a3"):
                if lab_doc and result["strategy_draft"].get("lab_question"):
                    job = dict(job, question=result["strategy_draft"]["lab_question"])
                def cloud_connection():
                    from .lab_cloud import Cloud
                    if job["routing"].get("intent")!="lab_research" or job["options"].get("lab_cloud") is not True:
                        raise ValueError("尚未授權本題雲端研究。")
                    return Cloud(job,self._research_keys.get(job["id"]),self.db_path,self._daily_limit_usd)
                return lab_research.run(job, getattr(self.workbench_sources,"knowledge_db",None),
                                        self.data_root,progress,lab_doc,plan=result.get("a1"),stage=step,
                                        cloud_factory=cloud_connection)
            raise ValueError("歷史研究不可派往其他交易流程。")
        if job["routing"].get("intent") == "department_tool":
            stage_job = dict(job, department_input_references=references, department_state_root=self.data_root,
                             attachment_store=getattr(self.workbench_sources, "knowledge_db", None))
            return department_tools.run(job["routing"]["tool"], stage_job, progress)
        if job["routing"].get("intent") == "report_command":
            from . import assistant_report_edits
            return assistant_report_edits.run(Path(__file__).resolve().parents[1], job, job["routing"]["command"])
        if job["routing"].get("intent") == "costco_acceptance":
            from . import costco_research
            key = None
            if job["routing"]["costco_mode"] == "run" and job["options"].get("allow_paid") is True and job["options"].get("max_usd", 0) > 0:
                key = self._research_keys.pop(job["id"], None) or _environment_connection()
            return costco_research.run(job, self.data_root, key, progress)
        if job["routing"].get("intent") == "qqq_cash" and step == "a3":
            from . import qqq_cash_research
            return qqq_cash_research.run(job["question"], job["as_of"], job["options"].get("output_language"))
        if job["routing"].get("intent") == "blend_research":
            return assistant_research.blend_stage(job, step, result)
        if step == "chat":
            return self._reply_to_chat(job)
        if step == "clarification":
            return announcement_workflow.question_for(job, result)
        if step == "strategy_draft":
            if job["routing"].get("visual_source_job_id"):
                from . import visual_strategy
                return visual_strategy.prepare(job, self.db_path, self._research_keys.pop(job["id"], None),
                                               self._daily_limit_usd)
            parent = job["routing"].get("previous_draft_id")
            with self._db() as db:
                previous = strategy_drafts.read_draft(db, job["conversation_id"], parent, with_sources=True) if parent else None
                if job["routing"].get("report_revision_id"):
                    job["report_context"] = report_strategy.context(db, job, _project_artifact)
            if job["routing"].get("intent") == announcement_workflow.INTENT:
                job = dict(job, as_of=report_strategy._market_day(job["report_context"]["as_of"]))
            if job["routing"].get("local_strategy"):
                from . import strategy_intake
                return strategy_intake.prepare(job, previous, getattr(self.workbench_sources, "knowledge_db", None))
            return strategy_drafts.prepare(job, previous, workflow=self.workflow, api_key=self._strategy_keys.pop(job["id"], None),
                                           strategy_assistant=self._strategy_assistant)
        research_draft = (result.get("strategy_draft") if assistant_research.wants_validation(job) else None)
        if step == "a3" and ((research_draft and research_draft.get("status") == "ready")
                             or job["routing"].get("intent") == "strategy_confirm"):
            from .custom_backtest import run_custom_backtest
            provenance = {}
            with self._db() as db:
                approval = db.execute("SELECT draft_job_id FROM strategy_confirmations WHERE run_job_id=?",
                                      (job["id"],)).fetchone()
                if research_draft:
                    draft = research_draft
                elif not approval or approval["draft_job_id"] != job["routing"]["draft_job_id"]:
                    raise ValueError(t("找不到本版策略的確認紀錄。", "No confirmation exists for this strategy version."))
                else:
                    draft = strategy_drafts.read_draft(db, job["conversation_id"], approval["draft_job_id"])
                if job["routing"].get("report_revision_id"):
                    source = report_strategy.context(db, job, _project_artifact)
                    if source != draft.get("report_context"):
                        raise ValueError(t("草案的來源研報與此版本不相符。", "The source report differs from the reviewed draft."))
                    provenance["source_report"] = source
                    provenance["report_basis"] = draft.get("report_basis")
                    if draft.get("report_idea"):
                        provenance["report_idea"] = draft["report_idea"]
            if draft["status"] != "ready" or draft["revision"] != job["routing"]["revision"] or draft["as_of"] != job["as_of"]:
                if (not research_draft or job["routing"]["intent"] != announcement_workflow.INTENT or
                        draft["status"] != "ready" or draft["revision"] != job["routing"]["revision"] or
                        draft["as_of"] != report_strategy._market_day(source["as_of"])):
                    raise ValueError(t("策略草案與已固定的版本不相符。", "The strategy draft differs from the frozen version."))
                job = dict(job, as_of=draft["as_of"])
            if draft.get("rotation"):
                from . import strategy_rotation
                return strategy_rotation.run(draft, job["options"].get("output_language", "zh-Hant"))
            if draft.get("draft_source") == "qlib_scenarios":
                if draft["spec"].get("kind") != scenario_chat_rules.METHOD:
                    raise ValueError(t("組合草案格式無效。", "Invalid comparison draft."))
                progress(t("正在用已確認的策略、時段與成本執行 Qlib。", "Running Qlib with the reviewed strategy, dates and costs."))
                stored = self.workflow.compare_scenarios(draft["spec"]["scenarios"], as_of=draft["as_of"])
                return scenario_dialog.artifact(stored, "", job["options"].get("output_language", "zh-Hant"), draft_id=draft["draft_job_id"])
            if draft["spec"].get("kind") == portfolio_draft.METHOD:
                from .qlib_portfolio import run_portfolio_backtest
                return run_portfolio_backtest(portfolio_draft.validate_spec(draft["spec"]), as_of=job["as_of"],
                                              draft_job_id=draft["draft_job_id"], progress=progress,
                                              output_language=job["options"].get("output_language", "zh-Hant"),
                                              **({"autonomous": True} if research_draft else {}))
            report = run_custom_backtest(draft["spec"], as_of=job["as_of"], draft_job_id=draft["draft_job_id"],
                                         output_language=job["options"].get("output_language", "zh-Hant"), progress=progress,
                                         **provenance, **({"autonomous": True} if research_draft else {}))
            if draft.get("document"):
                from . import a1
                report["document"] = draft["document"]
                report["revision_id"] = a1._digest({k: v for k,v in report.items() if k not in ("revision_id", "id")})
                report["id"] = "A3-" + report["revision_id"][:20]
            return report
        if step == "risk" and result.get("a3") and assistant_research.wants_validation(job):
            if result["a3"].get("type") == "qlib_comparison":
                stored = self.workflow.get_scenario_comparison(result["a3"]["comparison_id"])
                if stored:
                    return assistant_research.scenario_risk(stored, job["options"].get("output_language"))
            return assistant_research.risk_review(result["a3"], job["options"].get("output_language"))
        if step in ("risk", "execution"):
            return department_queries.handoff(self.workflow, job["question"], step, job["options"].get("output_language"))
        input_snapshot = request["payload"]
        if step == "news":
            if job["routing"].get("intent") == announcement_workflow.INTENT:
                routing = job["routing"]
                if routing.get("reuse_news"):
                    parent = self.get_job(routing["comparison_parent"])
                    return parent["result"]["news"]
                return department_queries.announcement_comparison(
                    self.news_journal, routing["comparison_symbols"], job["as_of"], self.workbench_sources,
                    language=job["options"].get("output_language", "zh-Hant"), historical=routing["historical_cutoff"],
                    question=routing["original_question"], source_urls=routing["source_urls"])
            if job["route"] != "news":
                return department_queries.research_news(self.news_journal, input_snapshot.get("clarified_request") or job["question"],
                                                        job["options"], job["as_of"], self.workbench_sources)
            from .daily_news_retrieval import daily_packet, scoped_question
            if (scoped_question(job["question"]) and not input_snapshot.get("previous_news")
                    and job["options"].get("news_query") is None and getattr(self.workbench_sources, "articles_path", None)):
                packet = daily_packet(job["question"], job["as_of"], job["options"].get("output_language", "zh-Hant"),
                                      self.workbench_sources.articles_path)
                if packet is not None:
                    return packet
            return department_queries.news_sources(self.news_journal, job["question"], job["options"],
                                                   job["as_of"], input_snapshot.get("previous_news"), self.workbench_sources)
        report = result.get("a1")
        pinned_id = input_snapshot["report_job_id"]
        if step == "a3" and pinned_id and pinned_id != job["id"]:
            with self._db() as db:
                previous = db.execute("SELECT result FROM jobs WHERE id=? AND conversation_id=?", (pinned_id, job["conversation_id"])).fetchone()
            report = _project_artifact(json.loads(previous["result"]).get("a1")) if previous else None
        if step == "a3" and (pinned_id or _FOLLOW_UP.search(job["question"])) and not report:
            raise ValueError(t("這段對話尚無可使用的 A1 研報。請先完成 A1 研究，或直接提供策略。", "No A1 report is available in this conversation. Complete an A1 study or specify a strategy."))
        task = {
            **input_snapshot, "trace_id": request["trace_id"], "report": report,
            "options": job["options"], "data_root": self.data_root, "request": request,
        }
        if step == "a1" and job.get("archive_record") and job["options"].get("research_mode") == "archive":
            archive = job["archive_record"]
            task["prior_research_question"] = str(archive.get("detail", {}).get("symbol") or archive["title"])[:250]
        if references:
            task["department_references"] = references
        if step == "a3" and task.get("clarified_request"):
            task["question"] = task["clarified_request"] + "\n" + task["question"]
        if step == "a1":
            key = self._research_keys.pop(job["id"], None)
            disclosure = job["routing"].get("intent") == announcement_workflow.INTENT
            if disclosure:
                routing = job["routing"]
                task["comparison_symbols"] = routing["comparison_symbols"]
                task["question"] = routing["original_question"]
                if routing.get("signal_answer"):
                    task["signal_answer"] = routing["signal_answer"]
                    task["question"] += "\n" + routing["signal_answer"]
                if job["options"].get("allow_paid") is True and job["options"].get("research_mode") == "investment_research":
                    key = key or _environment_connection()
                else:
                    key = None
            elif (job["options"].get("research_mode") == "investment_research"
                    and job["options"].get("research_provider", "openai") == "openai"
                    and job["options"].get("allow_paid") is not True):
                raise ValueError(t("本輪已停用模型費用，Earlywinter 完整投資研判尚未執行。", "Model spending is disabled for this turn. Investment research was not run."))
            if key and research_budget.is_paid_allowed(job["options"]):
                task["research_api_key"] = key
        runner = self._runners[step]
        if runner is None:
            module_name = "announcement_analysis" if step == "a1" and disclosure else step
            module = import_module(f"{__package__}.{module_name}")
            runner = getattr(module, {"a1": "run_report", "a3": "run_backtest"}[step])
        artifact = runner(task, progress)
        if not isinstance(artifact, dict) or not artifact:
            raise ValueError(t(f"{agent} 沒有回傳可保存的結果。", f"{agent} did not return a result that could be saved."))
        return artifact

    def _stage_references(self, job, payload, step):
        if (job["routing"].get("use_document") or job["routing"].get("visual_source_job_id")
                or job["routing"].get("intent") == "lab_research"):
            return []  # The strategy cites only the exact document and pages that supplied rules.
        search = getattr(self.workbench_sources, "department_references", None)
        if not callable(search) or step in ("clarification", "chat"):
            return []
        question = payload.get("clarified_request") or job["routing"].get("original_question") or job["question"]
        prior = payload.get("prior_research_question") or payload.get("continued_question")
        if prior and prior != question:
            question = question + "\n" + prior
        if job.get("archive_record"):
            question += "\n" + job["archive_record"]["title"][:200]
        references = search(question, job["as_of"], historical=(bool(job["routing"].get("historical_cutoff"))
                     or job["options"].get("research_mode") == "archive" or job["as_of"][:10] < job["created_at"][:10]),
                      conversation_id=job["conversation_id"])
        return references if isinstance(references, list) else []

    @staticmethod
    def _budget_stage(job, step):
        opts = job["options"]
        if job["routing"].get("visual_source_job_id"):
            return False  # The revision makes its own single, scoped ledger reservation.
        if "task_budget_usd" not in opts or job["routing"].get("intent") in ("department_tool", "blend_research", "report_command","lab_research"):
            return False
        if job["routing"].get("intent") == "costco_acceptance":
            return step == "a1" and job["routing"]["costco_mode"] == "run" and opts.get("allow_paid") is True
        if step == "a1":
            return opts.get("research_mode") in ("investment_research", "weekly_research") and opts.get("allow_paid") is True
        return step == "strategy_draft" and research_budget.is_paid_allowed(opts)

    @staticmethod
    def _daily_budget_stage(job, step):
        """Every paid coordinator stage must pass through the shared HK daily US$5 ledger."""
        opts = job["options"]
        if job["routing"].get("visual_source_job_id"):
            return False
        if not research_budget.is_paid_allowed(opts):
            return False
        if job["routing"].get("intent") in ("department_tool", "blend_research", "report_command","lab_research"):
            return False
        if job["routing"].get("intent") == "costco_acceptance":
            return step == "a1" and job["routing"].get("costco_mode") == "run"
        if step == "a1":
            return opts.get("research_provider", "openai") == "openai" and opts.get("research_mode") in (
                "investment_research", "weekly_research"
            )
        return step == "strategy_draft"

    def _previous_news(self, job):
        from .equity import _cutoff
        from .daily_news_retrieval import follows_portfolio_event, prior_event_exposure, scoped_question
        related_impact = follows_portfolio_event(job["question"])
        if scoped_question(job["question"]) and not related_impact:
            return None
        if job["route"] != "news" and not related_impact and not department_queries.follows_news(job["question"]):
            return None
        with self._db() as db:
            row = db.execute("""SELECT id, route, status, as_of, json_extract(result,'$.news') AS news FROM jobs
                WHERE conversation_id=? AND rowid<(SELECT rowid FROM jobs WHERE id=?)
                ORDER BY rowid DESC LIMIT 1""", (job["conversation_id"], job["id"])).fetchone()
        if (row and (row["route"] == "news" or related_impact and row["route"] in ("a1","a1_a3"))
                and row["status"] == "completed" and row["news"]
                and _cutoff(row["as_of"]) <= _cutoff(job["as_of"])):
            news = json.loads(row["news"])
            if job["route"] != "news" and not department_queries.refers_to_news(job["question"], news):
                return None
            if related_impact and getattr(self.workbench_sources, "articles_path", None):
                news = prior_event_exposure(news, job["as_of"], self.workbench_sources.articles_path)
            elif "portfolio_exposure" in news:
                news.pop("portfolio_exposure")
            return row["id"], row["as_of"], news
        return None

    def _execute(self, job, token, *, exec_started=None):
        language = job["options"].get("output_language", "zh-Hant")
        t = wording(language)
        result = job["result"] or {}
        agent, step, request = "A5", "chat", None
        exec_started = time.monotonic() if exec_started is None else exec_started
        started = exec_started
        try:
            job = self._complete_routing(job, token)
            self._pin_lookup(job, token)
            if job["options"].get("continue_archive_id"):
                from .research_archives import read_archive
                archive = read_archive(Path(__file__).resolve().parents[1], job["options"]["continue_archive_id"],
                                       cutoff=job["as_of"], conversation_id=job["conversation_id"])
                if not archive or archive["revision"] != job["routing"]["archive_revision"]:
                    raise ValueError(t("所選成果的版本或可讀範圍已變更。", "The selected archive version or access has changed."))
                job = dict(job, archive_record=archive)
            disclosure = job["routing"].get("intent") == announcement_workflow.INTENT
            steps = ("news", "a1", "strategy_draft", "clarification") if disclosure else _STEPS[job["route"]]
            lab_job = job["routing"].get("intent") == "lab_research"
            if lab_job:
                steps = ("a1","a3")
            tool_job = lab_job or job["routing"].get("intent") in ("department_tool", "costco_acceptance", "report_command")
            autonomous = (assistant_research.wants_validation(job) and not tool_job
                          and not job["routing"].get("visual_source_job_id")) or lab_job
            if autonomous and disclosure:
                steps = (*steps, "a3", "risk")
            if autonomous and not disclosure:
                if steps == ("a1",) or steps == ("strategy_draft",):
                    steps = (*steps, "a3")
                if "a3" in steps:
                    steps = (*steps, "risk")
            prior_news = self._previous_news(job) if not disclosure and not lab_job and ("news" in steps or "a1" in steps) else None
            if (not disclosure and not tool_job and "a1" in steps and department_queries.research_uses_news(job["question"], job["options"])
                    and (self.news_journal is not None or self.workbench_sources is not None)
                    and not prior_news and "a1" not in result):
                steps = ("news", *steps)
            for step in steps:
                if disclosure and step not in ("a3", "risk") and step != announcement_workflow.next_step(job, result):
                    continue
                prior_a1 = result.get("a1") or {}
                if lab_job and prior_a1.get("type") == "historical_data_gap":
                    break
                if step == "a3" and autonomous:
                    if disclosure and not result.get("strategy_draft"):
                        continue
                    if "strategy_draft" in result and result["strategy_draft"].get("status") != "ready":
                        continue
                    if job["route"] == "a1" and not disclosure and not assistant_research.validate_report(prior_a1):
                        continue
                if step == "risk" and autonomous and job["route"] != "risk" and (
                        "a3" not in result or result["a3"].get("type") == "historical_data_gap"):
                    continue
                if not disclosure and prior_a1.get("source_mode") == "investment_research" and prior_a1.get("status") == "incomplete":
                    break
                if step in result:
                    if step == "a3" and job["routing"].get("intent") == "strategy_confirm" and result[step].get("type") != "qlib_comparison":
                        self.workflow.record_backtest(job["id"], result[step])
                    continue
                agent = _AGENTS[step]
                started = time.monotonic()
                request = None
                with self._db(write=True) as db:
                    self._ensure_owner(db, job["id"], token)
                    if disclosure and step == "strategy_draft" and not job["report_job_id"]:
                        # Only this job's committed report may be converted. Recovery reads the same revision.
                        prior = db.execute("""SELECT MAX(CAST(json_extract(routing,'$.revision') AS INTEGER)) FROM jobs
                            WHERE conversation_id=? AND rowid < (SELECT rowid FROM jobs WHERE id=?)
                            AND (route='strategy_draft' OR json_type(result,'$.strategy_draft')='object')""",
                            (job["conversation_id"], job["id"])).fetchone()[0]
                        job["report_job_id"] = job["id"]
                        job["routing"].update(report_revision_id=result["a1"]["revision_id"], previous_draft_id=None,
                                              revision=1 + (prior or 0))
                        db.execute("UPDATE jobs SET report_job_id=?, routing=? WHERE id=?",
                                   (job["id"], _dump(job["routing"]), job["id"]))
                    pinned_id = job["report_job_id"] or (job["id"] if step == "a3" and "a1" in result else None)
                    payload = {"job_id": job["id"], "conversation_id": job["conversation_id"],
                               "question": job["question"], "as_of": job["as_of"], "report_job_id": pinned_id}
                    if "output_language" in job["options"]:
                        payload["output_language"] = language
                    routing = job.get("routing") or {}
                    if job["options"].get("continue_result_id"):
                        parent = db.execute("SELECT question FROM jobs WHERE id=? AND conversation_id=?",
                                            (job["options"]["continue_result_id"], job["conversation_id"])).fetchone()
                        if parent:
                            payload["continued_job_id"] = job["options"]["continue_result_id"]
                            payload["continued_question"] = parent["question"]
                            if step == "a1":
                                payload.update(prior_research_job_id=payload["continued_job_id"], prior_research_question=parent["question"])
                    if routing.get("report_revision_id"):
                        payload["report_revision_id"] = routing["report_revision_id"]
                    if routing.get("intent") == "strategy_confirm":
                        payload.update(draft_job_id=routing["draft_job_id"], revision=routing["revision"])
                    elif step == "strategy_draft" and "revision" in routing:
                        payload.update(previous_draft_id=routing["previous_draft_id"], revision=routing["revision"])
                    if routing.get("clarification_job_id"):
                        original = db.execute("SELECT question FROM jobs WHERE id=? AND conversation_id=?",
                                              (routing["clarification_job_id"], job["conversation_id"])).fetchone()
                        if original:
                            payload["clarified_request"] = original["question"]
                    if step == "news" and prior_news:
                        payload["previous_news"] = prior_news[2]
                    if step == "a1":
                        source = (job["id"], job["as_of"], result["news"]) if "news" in result else prior_news
                        if source:
                            source_job, cutoff, news = source
                            handoff = department_queries.research_handoff(news, source_job, cutoff, disclosure)
                            sources = handoff["sources"]
                            payload.update(news_job_id=source_job, news_evidence_ids=[row["id"] for row in sources],
                                           news_handoff=handoff)
                            if prior_news and sources:
                                payload["prior_research_question"] = department_queries.news_context(news)
                        if job["options"].get("research_mode"):
                            payload["research_mode"] = job["options"]["research_mode"]
                        if "research_model" in job["options"]:
                            payload["research_model"] = job["options"]["research_model"]
                        if "research_provider" in job["options"]:
                            payload["research_provider"] = job["options"]["research_provider"]
                        if job["options"].get("max_usd") is not None:
                            payload["max_usd"] = job["options"]["max_usd"]
                        previous = db.execute(
                            """SELECT id, question, route, status, result FROM jobs WHERE conversation_id = ?
                               AND rowid < (SELECT rowid FROM jobs WHERE id = ?) ORDER BY rowid DESC LIMIT 1""",
                            (job["conversation_id"], job["id"]),
                        ).fetchone()
                        if previous and previous["status"] == "completed":
                            if previous["route"] == "chat" and _contact_role(previous["question"]) == "a1":
                                payload["invited_role"] = "a1"
                            elif routing.get("source") != "model" and (_RESEARCH_FOLLOWUP.search(job["question"])
                                  or not _SUBJECTLESS_INVESTMENT_WORDS.sub("", job["question"])):
                                previous_report = previous
                                if previous["route"] == "chat" and _artifact_query(previous["question"]):
                                    previous_report = db.execute(
                                        """SELECT id, question, result FROM jobs WHERE conversation_id = ?
                                           AND rowid < (SELECT rowid FROM jobs WHERE id = ?)
                                           AND route IN ('a1','a1_a3') AND status='completed'
                                           ORDER BY rowid DESC LIMIT 1""", (job["conversation_id"], previous["id"]),
                                    ).fetchone()
                                prior_a1 = json.loads(previous_report["result"]).get("a1") if previous_report else None
                                if prior_a1:
                                    payload["prior_research_job_id"] = previous_report["id"]
                                    payload["prior_research_question"] = prior_a1.get("symbol") or previous_report["question"]
                        if routing.get("source") == "model" and routing.get("reference_job_id"):
                            prior = db.execute("""SELECT id,question FROM jobs WHERE id=? AND conversation_id=?
                                AND status='completed' AND json_type(result,'$.a1') IS NOT NULL""",
                                (routing["reference_job_id"], job["conversation_id"])).fetchone()
                            if prior:
                                payload["prior_research_job_id"] = prior["id"]
                                payload["prior_research_question"] = prior["question"]
                        if payload.get("continued_question"):
                            payload.update(prior_research_question=payload["continued_question"], prior_research_job_id=payload["continued_job_id"])
                        elif payload.get("clarified_request"):
                            payload["prior_research_question"] = payload["clarified_request"]
                    request = self._envelope(
                        db, trace_id=job["trace_id"], sender="A5", recipient=agent,
                        method=_METHODS[step], kind="request", status="pending",
                        payload=payload,
                    )
                    dispatch_message = (t("助手請你補充資料", "The assistant is asking for missing information.") if step == "clarification" else
                                        t("助手直接回覆", "Assistant replied directly") if step == "chat" else
                                        " → ".join([_actor("A5", language), t(*_DEPARTMENT_NAMES[agent]), _actor(agent, language)]))
                    details = {"method": _METHODS[step]}
                    if "news_handoff" in payload:
                        details.update(news_job_id=payload["news_job_id"], news_source_count=len(payload["news_evidence_ids"]))
                    self._event(db, job["id"], agent, "dispatched", dispatch_message, **details)
                stage_job = job
                funds = self._budget_stage(job, step)
                daily_funds = funds or self._daily_budget_stage(job, step)
                references = self._stage_references(job, payload, step)
                ceiling = 0.0
                daily_res = None
                if funds:
                    with self._db(write=True) as db:
                        self._ensure_owner(db, job["id"], token)
                        ceiling = research_budget.reserve(db, job, step)
                    if ceiling is not None:
                        stage_job = dict(job, options=dict(job["options"], max_usd=ceiling))
                elif daily_funds:
                    ceiling = float(job["options"].get("max_usd", research_budget.DEFAULT_LIMIT))
                if funds and ceiling is None:
                    raise ValueError(t("此階段已有費用保留，先前請求的結果待核對。", "An earlier request has a pending budget reservation."))
                minimum = 0.05 if job["options"].get("research_mode") == "weekly_research" else 0.10
                offline = (not tool_job and step == "a1" and job["options"].get("autonomous_research")
                           and job["options"].get("research_provider", "openai") == "openai"
                           and job["options"].get("research_mode") in ("investment_research", "weekly_research")
                           and (job["options"].get("allow_paid") is False or (daily_funds and ceiling < minimum)
                                or (self._runners["a1"] is None and not self._research_keys.get(job["id"]) and not _environment_connection())))
                if daily_funds and ceiling > 0 and not offline:
                    min_req = (
                        minimum
                        if (step == "a1" and job["routing"].get("intent") != "costco_acceptance")
                        else min(ceiling, 1e-6)
                    )
                    # On legacy routes max_usd already excludes classification.
                    # The ledger deducts that cost from the original cap itself.
                    original_cap = job["routing"].get("cap_usd", job["options"].get("max_usd", ceiling))
                    job_cap = float(job["options"].get("task_budget_usd", original_cap))
                    daily_res = research_budget.reserve_paid_call(
                        self.db_path,
                        job_id=job["id"],
                        stage=step,
                        requested_usd=ceiling,
                        job_limit_usd=job_cap,
                        daily_limit_usd=self._daily_limit_usd,
                        min_usd=min_req,
                    )
                    if daily_res is None:
                        ceiling = 0.0
                        if (not tool_job and step == "a1" and job["options"].get("autonomous_research")
                                and job["options"].get("research_provider", "openai") == "openai"
                                and job["options"].get("research_mode") in ("investment_research", "weekly_research")):
                            offline = True
                        elif step == "strategy_draft" or job["routing"].get("intent") == "costco_acceptance":
                            stage_job = dict(job, options=dict(job["options"], max_usd=0.0))
                        else:
                            if funds:
                                with self._db(write=True) as db:
                                    self._ensure_owner(db, job["id"], token)
                                    db.execute("UPDATE research_stage_budget SET charged=0.0 WHERE job_id=? AND stage=?",
                                               (job["id"], step))
                            raise ValueError(t(
                                "今日付費研究預算上限（US$5）已用盡，請明天再試或改用本機資料。",
                                "Daily paid research budget limit (US$5) reached. Try again tomorrow or use local records.",
                            ))
                    else:
                        ceiling = daily_res["reserved_usd"]
                        stage_job = dict(job, options=dict(job["options"], max_usd=ceiling))
                if offline:
                    stage_job = dict(job, options=dict(job["options"], research_mode="archive", allow_paid=False))
                if step == "strategy_draft" and (job["options"].get("allow_paid") is False or (funds and not ceiling)):
                    self._strategy_keys.pop(job["id"], None)
                if daily_res is not None:
                    research_budget.mark_call_in_flight(self.db_path, daily_res["reservation_id"])
                try:
                    from .paid_calls import covered_stage
                    with covered_stage(daily_res["reservation_id"] if daily_res else None):
                        artifact = self._run_stage(stage_job, step, result, token, request, references)
                except ValueError as exc:
                    if step == "a3" and job["routing"].get("local_strategy"):
                        message = t("**回測未執行**\n\n", "**Backtest not run**\n\n") + str(exc) + t(
                            "\n\n可在這段對話修改回測期間、基準或策略條件後重試。",
                            "\n\nAdjust dates, benchmark or rules in this conversation to retry.")
                        artifact = dict(type="historical_data_gap", status="incomplete", markdown=message, summary=message,
                                        execution_authorized=False)
                    elif not offline or step != "a1":
                        if daily_res is not None:
                            research_budget.settle_paid_call(
                                self.db_path, daily_res["reservation_id"], actual_usd=None, conservative_estimate=True
                            )
                            daily_res = None
                        raise
                    else:
                        title = t("本機研究資料", "Local research coverage")
                        note = t("現有資料不足以完成這項分析。", "The available records are insufficient for the analysis.")
                        artifact = dict(type="report", title=title, summary=note, markdown=note, status="insufficient_evidence",
                                        source_mode="archive", as_of=job["as_of"], evidence=[], evidence_ids=[], limitation=str(exc))
                except Exception:
                    if daily_res is not None:
                        research_budget.settle_paid_call(
                            self.db_path, daily_res["reservation_id"], actual_usd=None, conservative_estimate=True
                        )
                        daily_res = None
                    raise
                if daily_res is not None:
                    stage_charged = research_budget.charge(artifact, ceiling, stage=step, offline=offline)
                    has_receipt = any(
                        isinstance(artifact.get(k), dict)
                        and any(
                            type(artifact[k].get(f)) in (float, int) and math.isfinite(artifact[k][f]) and artifact[k][f] >= 0
                            for f in ("estimated_upper_usd", "cost_usd", "estimate_ceiling_usd")
                        )
                        for k in ("costs", "cost", "model_usage")
                    ) if isinstance(artifact, dict) else False
                    if stage_charged == 0.0 and (offline or (isinstance(artifact, dict) and artifact.get("budget_gap")) or not has_receipt):
                        research_budget.settle_paid_call(
                            self.db_path, daily_res["reservation_id"], actual_usd=0.0, released=True
                        )
                    else:
                        research_budget.settle_paid_call(
                            self.db_path,
                            daily_res["reservation_id"],
                            actual_usd=stage_charged,
                            conservative_estimate=not has_receipt,
                        )
                    daily_res = None
                notes = {}
                if job["options"].get("continue_archive_id") and isinstance(artifact, dict):
                    notes["archive_context"] = dict(id=job["options"]["continue_archive_id"], revision=job["routing"]["archive_revision"],
                                                     question=job["question"], cutoff=job["as_of"], language=language)
                if offline and isinstance(artifact, dict):
                    notes["research_limit_note"] = t("已採用可用的本機資料。付費研究未啟動。",
                                                     "Used local records. Paid research was unavailable.")
                if references and isinstance(artifact, dict):
                    notes["department_references"] = [*artifact.get("department_references", []),
                                                      *assistant_research.evidence_notes(references, _DEPARTMENTS[agent], artifact)]
                if autonomous and step == "strategy_draft" and artifact.get("status") == "ready":
                    notes["autonomous_backtest"] = True
                if autonomous and step == "a3" and "strategy_draft" in result and isinstance(artifact, dict):
                    notes["research_authority"] = "assistant_historical_only"
                with self._db(write=True) as db:
                    self._ensure_owner(db, job["id"], token)
                    if funds:
                        db.execute("UPDATE research_stage_budget SET charged=? WHERE job_id=? AND stage=?",
                                   (research_budget.charge(artifact, ceiling, stage=step, offline=offline), job["id"], step))
                    next_result = {**result, step: artifact}
                    if notes:
                        db.execute("INSERT OR REPLACE INTO stage_notes VALUES (?,?,?)", (job["id"], step, _dump(notes)))
                    db.execute("UPDATE jobs SET result = ? WHERE id = ?", (_dump(next_result), job["id"]))
                    content = _artifact_text(agent, artifact, job["options"].get("output_language")) if isinstance(artifact, dict) else artifact
                    self._message(db, job["conversation_id"], job["id"], "assistant", agent, content,
                                  dict(artifact, _stage_notes=notes) if isinstance(artifact, dict) and notes else
                                  artifact if isinstance(artifact, dict) else None)
                    partial = (isinstance(artifact, dict) and artifact.get("source_mode") == "investment_research"
                               and artifact.get("status") == "incomplete")
                    self._event(db, job["id"], agent, "incomplete" if partial else "step_completed",
                                t("研究未完成，已保存本輪費用及進度", "Research incomplete. The cost and progress have been saved.") if partial else t(f"{_actor(agent, language)}已回傳結果", f"{_actor(agent, language)} returned a result."))
                    evidence = artifact.get("evidence_ids") if isinstance(artifact, dict) else None
                    self._envelope(
                        db, trace_id=job["trace_id"], sender=agent, recipient="A5",
                        method=_METHODS[step], kind="response", status="incomplete" if partial else "ok", evidence=evidence,
                        correlation_id=request["msg_id"], payload={"job_id": job["id"], "result_key": step, "output_language": language},
                        latency_ms=int((time.monotonic() - started) * 1000),
                    )
                result = next_result
                if (step == "a3" and artifact.get("type") == "backtest" and artifact.get("revision_id")
                        and (artifact.get("holdout") or artifact.get("strategy_version") == portfolio_draft.METHOD)):
                    # Persist the result before exposing it to other departments. A recovered
                    # completed job can also be adopted idempotently by the workflow ledger.
                    self.workflow.record_backtest(job["id"], artifact)
            a1_result = result.get("a1") or {}
            partial = not disclosure and a1_result.get("source_mode") == "investment_research" and a1_result.get("status") == "incomplete"
            self._finish(
                job,
                token,
                incomplete=partial and not job["options"].get("autonomous_research"),
                waiting=bool(result.get("clarification")) or partial,
                exec_started=exec_started,
            )
        except _LeaseLost:
            return
        except Exception as exc:
            # Preserve operational context without including arbitrary raw provider/request data in the trace.
            reason = str(exc)[:400] if isinstance(exc, ValueError) else type(exc).__name__
            try:
                self._finish(
                    job,
                    token,
                    error=reason or type(exc).__name__,
                    agent=agent,
                    step=step,
                    request=request,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    exec_started=exec_started,
                )
            except _LeaseLost:
                return

    def _finish(self, job, token, *, error=None, agent="A5", step="chat", request=None, latency_ms=0, incomplete=False, waiting=False, exec_started=None):
        t = wording(job["options"].get("output_language"))
        with self._db(write=True) as db:
            self._ensure_owner(db, job["id"], token)
            status = "failed" if error or incomplete else "completed"
            now = _now()
            if exec_started is not None:
                timing = coordinator_store.get_timings(db, job["id"])
                exec_ms = max(0.0, round((time.monotonic() - exec_started) * 1000.0
                                         - (timing.get("classify_ms") or 0.0), 2))
                coordinator_store.record_timings(db, job["id"], execution_ms=exec_ms)
            db.execute(
                """UPDATE jobs SET status = ?, error = ?, finished_at = ?, lease_owner = NULL,
                       lease_until = NULL WHERE id = ?""",
                (status, error or (t("本輪投資研判未完成", "The investment research did not finish.") if incomplete else None), now, job["id"]),
            )
            db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, job["conversation_id"]))
            if error:
                actor = _actor(agent, job["options"].get("output_language"))
                message = t(f"{actor}任務未完成。{error}", f"{actor} could not complete this task. {error}")
                self._event(db, job["id"], agent, "failed", message)
                self._message(db, job["conversation_id"], job["id"], "assistant", "A5", message)
                self._envelope(
                    db, trace_id=job["trace_id"], sender=agent, recipient="A5", method=_METHODS[step],
                    kind="error", status="failed", payload={"job_id": job["id"], "output_language": job["options"].get("output_language", "zh-Hant")},
                    correlation_id=request["msg_id"] if request else "", error=error, latency_ms=latency_ms,
                )
            elif incomplete:
                self._event(db, job["id"], "A5", "failed", t("完整投資研判未完成，請查看 A1 的研究紀錄。", "Investment research did not finish. See A1’s research record."))
            elif waiting:
                self._event(db, job["id"], "A5", "completed", t("已保存目前結果，等候補充資料。", "Progress saved. Waiting for more information."))
            else:
                self._event(db, job["id"], "A5", "completed", t("任務已完成", "Job completed."))

    def run_once(self):
        """Process one eligible job, including jobs abandoned by an expired worker."""
        job, token = self._claim()
        if job is None:
            return False
        done = threading.Event()
        heartbeat = threading.Thread(
            target=self._renew, args=(job["id"], token, done), name="winter-a5-lease", daemon=True,
        )
        heartbeat.start()
        try:
            exec_started = time.monotonic()
            self._execute(job, token, exec_started=exec_started)
        finally:
            self._research_keys.pop(job["id"], None)
            self._strategy_keys.pop(job["id"], None)
            done.set()
            heartbeat.join()
        return True

    def _work(self):
        while not self._stop.is_set():
            try:
                if self.run_once():
                    continue
            except sqlite3.OperationalError:
                if self._stop.wait(0.5):
                    return
            self._ready.wait(0.25)
            self._ready.clear()
