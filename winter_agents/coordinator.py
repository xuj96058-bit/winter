"""Winter's A5 conversation, jobs, and Agent message ledger.

The AgentMessage model is ported from PrismQuant Commander. Winter extends it
with an independent job ledger, long-running task states, and local A1/A3 dispatch:
https://github.com/user139930/prismquant-a5-commander/blob/1690d111e1ba672ed023b6d3083be72f1d88dfd3/app/bus.py#L59-L73
"""
from __future__ import annotations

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
from .intent import ROUTER_RESERVE_USD, classify_intent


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
CREATE TABLE IF NOT EXISTS envelopes (
    id INTEGER PRIMARY KEY, msg_id TEXT NOT NULL UNIQUE,
    trace_id TEXT NOT NULL, body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS envelopes_trace ON envelopes(trace_id, id);
"""

_HK = timezone(timedelta(hours=8))
_ROUTES = {"auto", "chat", "a1", "a3", "a1_a3"}
_STEPS = {"chat": ("chat",), "a1": ("a1",), "a3": ("a3",), "a1_a3": ("a1", "a3")}
_AGENTS = {"chat": "A5", "a1": "A1", "a3": "A3"}
_METHODS = {"chat": "chat.reply", "a1": "research.report", "a3": "strategy.backtest"}
_INBOX = {
    "agent.ping": "檢查 A5 連線",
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
    "a1": "可以。A1 負責新聞與投資研究。你可以直接問最近有哪些投資方向，也可以指定公司或股票代號。"
          "我會把問題交給 A1 做 Earlywinter 完整投資研判，答覆會出現在這裡。",
    "a3": "可以。我可以把回測任務交給 Winter 本機的 A3 策略與回測 Agent。"
          "你想驗證哪個價格假設？如果這段對話已有 A1 研報，可以說「回測剛才的價格假設」。",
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
    r"(用了|用的|引用的).{0,12}(哪些|哪個|哪个|什麼|什么).{0,8}(來源|来源|證據|证据)|"
    r"資料截止.{0,8}(哪天|何時|何时|什麼|什么|多少)|"
    r"\bwhich (weekly )?(report|edition|version|source)\b",
    re.IGNORECASE,
)
_RESULT_QUESTION = re.compile(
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
    if _contact_role(question) or _CHAT_CONTROL.fullmatch(question):
        return "chat"
    action_text = _DESCRIPTIVE_BACKTEST.sub("", question)
    quant = bool(_QUANT.search(action_text))
    if not quant and _ORDER_REQUEST.search(question):
        return "chat"
    from .equity import is_investment_question
    from .market_research import is_market_outlook
    research = bool(_RESEARCH.search(action_text)) or is_investment_question(action_text) or is_market_outlook(action_text)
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


def _chat_reply(question):
    if _ORDER_REQUEST.search(question) or re.search(r"實盤|实盘|委託|委托", question):
        return "Winter 目前提供策略與回測研究。你可以交給 A3 驗證交易規則。"
    if _CHAT_CONTROL.fullmatch(question) and re.search(r"取消|停止|算了|不用|cancel|stop|never mind|no thanks", question, re.I):
        return "好的，這次沒有建立研究或回測任務。"
    if re.match(r"^(你好[！!。 ]*|hi[!. ]*|hello[!. ]*|嗨[！!。 ]*)$", question, re.I):
        return "你好。我是 A5。你可以請 A1 寫研報，或請 A3 回測一個策略。"
    return (
        "我是 Winter 的本機協調 Agent。你可以問「分析這份研報」或「回測這個策略」。"
        "也可以先請 A1 研究，再在同一段對話請 A3 驗證剛才的假設。"
    )


_INTENT_ROUTE = {"research": "a1", "backtest": "a3", "research_then_backtest": "a1_a3",
                 **dict.fromkeys(("sources", "result", "chat", "order", "clarify"), "chat")}
_ROUTE_INTENT = {"a1": "research", "a3": "backtest", "a1_a3": "research_then_backtest", "chat": "chat"}
_ASK = "你想讓 A1 評估投資方向、讓 A3 用歷史資料驗證，還是查看先前的研究結果？"
_DIRECT_AGENT = re.compile(r"^(?:請|请|麻煩|麻烦|叫|交給|交给|讓|让)\s*(A[13])(?=\s|幫|帮|分析|研究|回[測测]|驗證|验证|$)", re.I)
_SIMPLE_RESEARCH = re.compile(r"(?:你)?(?:最近|近期)?有什[麼么麽]投[資资]方向[?？。]?", re.I)


def _rule_decision(question, route, manual):
    intent = _ROUTE_INTENT[route]
    if route == "chat":
        if _ORDER_REQUEST.search(question):
            intent = "order"
        elif _artifact_query(question):
            intent = "sources" if _SOURCE_QUESTION.search(question) else "result"
    return {"intent": intent, "source": "rule", "reason": "已按指定的派工設定處理。" if manual else "按提問中的明確指示派工。"}


def _needs_interpretation(question, options, requested_route, route):
    if requested_route != "auto" or any(options.get(k) for k in ("research_mode", "report_id", "report_job_id", "week_end")):
        return False
    if _contact_role(question) or _CHAT_CONTROL.fullmatch(question) or _ORDER_REQUEST.search(question):
        return False
    if _DIRECT_AGENT.match(question) or _SIMPLE_RESEARCH.fullmatch(question) or _SHORT_BACKTEST.fullmatch(question):
        return False
    # Only an unqualified source lookup is unambiguously about the latest result.
    return not _SOURCE_QUESTION.fullmatch(question.strip(" ?？。！!"))


def _research_options(options, question, as_of, today, route):
    if route not in ("a1", "a1_a3"):
        return dict(options)
    archive = options.get("report_id") or options.get("week_end") or _ARCHIVE_QUERY.search(question) or (as_of and as_of != today)
    options = dict(options)
    if options.setdefault("research_mode", "archive" if archive else "investment_research") == "investment_research":
        options.setdefault("max_usd", 3.0)
        options.setdefault("allow_paid", True)
    return options


def _environment_connection():
    if not os.environ.get("OPENAI_API_KEY"):
        return None
    from early_winter.workbench.providers import provider_environment_key
    return provider_environment_key("openai")


def _artifact_text(agent, artifact):
    for key in ("summary", "headline", "conclusion", "title"):
        value = artifact.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return {"A1": "研報已完成，可以查看正文和來源。", "A3": "回測已完成，可以查看結果。"}[agent]


def _project_artifact(artifact):
    if artifact and artifact.get("source_mode") == "investment_research":
        from .native_research import project_native_artifact
        return project_native_artifact(artifact)
    if artifact and artifact.get("source_mode") == "investment_followup":
        from .native_research import project_native_artifact
        report = project_native_artifact(artifact["reference"])
        sources = report.get("evidence", [])
        text = report["summary"]
        if artifact["query"] == "sources" and sources:
            text = "上一輪完整投資研判引用了以下來源。\n\n" + "\n".join(
                f"- {s['title']}" + (f"（{s['date']}）" if s.get("date") else "") for s in sources)
        return dict(artifact, summary=text, markdown=text, evidence=sources)
    return artifact


def _job_dict(row, *, for_display=False):
    if row is None:
        return None
    job = dict(row)
    job["result"] = json.loads(job["result"]) or None
    if for_display and job["result"] and "a1" in job["result"]:
        job["result"]["a1"] = _project_artifact(job["result"]["a1"])
    if for_display and job["result"] and isinstance(job["result"].get("chat"), dict):
        job["result"]["chat"] = _project_artifact(job["result"]["chat"])
    job["options"] = json.loads(job["options"])
    job["routing"] = json.loads(job["routing"] or "{}")
    job.pop("requested_options", None)
    del job["lease_owner"], job["lease_until"]
    return job


class Coordinator:
    """Run local A1/A3 jobs while preserving a durable conversation and trace."""

    def __init__(self, data_root, *, a1_runner=None, a3_runner=None, start_worker=True,
                 lease_seconds=60, intent_classifier=None):
        self.data_root = Path(data_root).resolve()
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_root / "winter_a5.sqlite3"
        self._runners = {"a1": a1_runner, "a3": a3_runner}
        self._research_keys = {}
        self._intent_classifier = intent_classifier or classify_intent
        self._lease_seconds = max(1.0, float(lease_seconds))
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._worker = None
        with self._db() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(_SCHEMA)
        # Legacy jobs stored their caller's options verbatim. Keep that snapshot for replay.
        with self._db(write=True) as db:
            if not any(row["name"] == "requested_options" for row in db.execute("PRAGMA table_info(jobs)")):
                db.execute("ALTER TABLE jobs ADD COLUMN requested_options TEXT")
            if not any(row["name"] == "routing" for row in db.execute("PRAGMA table_info(jobs)")):
                db.execute("ALTER TABLE jobs ADD COLUMN routing TEXT")
        if start_worker:
            self._worker = threading.Thread(target=self._work, name="winter-a5", daemon=True)
            self._worker.start()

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
        if self._worker is not None:
            self._worker.join(timeout=2)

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

    def submit(self, conversation_id, question, *, route="auto", options=None, as_of=None,
               request_id=None, trace_id=None, research_api_key=None):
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
        if any(k in options for k in ("api_key", "research_api_key")):
            raise ValueError("研究連線不能寫入任務選項。")
        requested_options = _dump(options)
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
                "SELECT * FROM jobs WHERE conversation_id = ? AND request_id = ?",
                (conversation_id, request_id),
            ).fetchone()
            if existing is not None:
                if (existing["question"] != question or existing["requested_route"] != route
                        or (existing["requested_options"] or existing["options"]) != requested_options
                        or (requested_date is not None and existing["as_of"] != requested_date)):
                    raise ValueError("此 request_id 已用於內容不同的請求。")
                return _job_dict(existing, for_display=True)
            selected_route = "a3" if pinned_id else route
            if selected_route == "auto":
                last = db.execute(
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
                selected_route = _resolved_route(question, pending_role)
                explicit_agent = _DIRECT_AGENT.match(question)
                if explicit_agent and not _ORDER_REQUEST.search(question) and not _contact_role(question) and selected_route != "a1_a3":
                    selected_route = explicit_agent[1].lower()
                elif selected_route == "chat" and options.get("report_id") and not _artifact_query(question) and not _ORDER_REQUEST.search(question) and not _CHAT_CONTROL.fullmatch(question) and not _contact_role(question):
                    selected_route = "a1"
            routing = _rule_decision(question, selected_route, route != "auto" or bool(pinned_id))
            key = research_api_key or _environment_connection()
            if _needs_interpretation(question, options, route, selected_route):
                cap = options.get("max_usd", 3.0)
                valid_cap = type(cap) in (int, float) and math.isfinite(cap) and 0.1 <= cap <= 15
                if key and options.get("allow_paid", True) is True and valid_cap and not (requested_date and requested_date != now[:10]):
                    routing = {"source": "pending", "cap_usd": cap}
                elif selected_route == "chat" and not _artifact_query(question):
                    routing = {"source": "fallback", "intent": "clarify", "reason": "本輪可用的本機規則未能確定任務。", "question": _ASK}
            options = _research_options(options, question, requested_date, now[:10], selected_route)
            pinned = None
            short_backtest = _SHORT_BACKTEST.fullmatch(question) and not any(
                options.get(key) for key in ("symbol", "ticker", "strategy")
            )
            if routing.get("source") != "pending" and selected_route == "a3" and (pinned_id or short_backtest or _FOLLOW_UP.search(question)):
                pinned = db.execute(
                    """SELECT id, as_of FROM jobs WHERE conversation_id = ?
                       AND route IN ('a1', 'a1_a3') AND (? IS NULL OR id = ?)
                       AND (status <> 'failed' OR result <> '{}')
                       ORDER BY rowid DESC LIMIT 1""",
                    (conversation_id, pinned_id, pinned_id),
                ).fetchone()
                if pinned_id and pinned is None:
                    raise ValueError("找不到這段對話所指定的 A1 研報。")
            task_date = requested_date or (pinned["as_of"] if pinned else now[:10])
            db.execute(
                """INSERT INTO jobs
                    (id, trace_id, conversation_id, request_id, question, requested_route, route,
                     options, requested_options, as_of, report_job_id, routing, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?)""",
                (job_id, trace_id, conversation_id, request_id, question, route, selected_route,
                 _dump(options), requested_options, task_date, pinned["id"] if pinned else None, _dump(routing), now),
            )
            self._message(db, conversation_id, job_id, "user", "user", question)
            self._event(db, job_id, "A5", "queued", "已排入任務", route=selected_route)
            title = " ".join(question.split())[:56] if conversation["title"] == "新對話" else conversation["title"]
            db.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (title, now, conversation_id),
            )
            job = _job_dict(db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())
            if research_api_key and (routing.get("source") == "pending" or
                    (selected_route in ("a1", "a1_a3") and options.get("allow_paid") is True
                     and options.get("research_mode") in ("investment_research", "weekly_research"))):
                # The worker sees this only after the SQLite transaction commits.
                self._research_keys[job_id] = research_api_key
        self._ready.set()
        return job

    def list_messages(self, conversation_id):
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id", (conversation_id,)
            ).fetchall()
        messages = []
        for row in rows:
            artifact = _project_artifact(json.loads(row["artifact"]) if row["artifact"] else None)
            item = dict(row, artifact=artifact)
            if artifact and artifact.get("source_mode") in ("investment_research", "investment_followup"):
                item["content"] = _artifact_text("A1", artifact)
            messages.append(item)
        return messages

    def list_jobs(self, conversation_id=None):
        with self._db() as db:
            if conversation_id is None:
                rows = db.execute("SELECT * FROM jobs ORDER BY rowid DESC").fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM jobs WHERE conversation_id = ? ORDER BY rowid DESC",
                    (conversation_id,),
                ).fetchall()
        return [_job_dict(row, for_display=True) for row in rows]

    def get_job(self, job_id):
        with self._db() as db:
            row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _job_dict(row, for_display=True)

    def list_events(self, job_id):
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM events WHERE job_id = ? ORDER BY id", (job_id,)
            ).fetchall()
        return [dict(row, details=json.loads(row["details"])) for row in rows]

    def get_trace(self, trace_id):
        with self._db() as db:
            rows = db.execute(
                "SELECT body FROM envelopes WHERE trace_id = ? ORDER BY id", (trace_id,)
            ).fetchall()
        messages = [json.loads(row["body"]) for row in rows]
        return {"trace_id": trace_id, "count": len(messages), "messages": messages,
                "failed": sum(item["status"] == "failed" for item in messages)}

    def agent_card(self):
        return {
            "name": "Winter A5 Commander",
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
        db.execute(
            "INSERT INTO envelopes (msg_id, trace_id, body) VALUES (?, ?, ?)",
            (envelope["msg_id"], trace_id, _dump(envelope)),
        )
        return envelope

    def _claim(self):
        now = time.time()
        with self._db(write=True) as db:
            row = db.execute(
                """SELECT j.* FROM jobs AS j LEFT JOIN jobs AS parent ON parent.id = j.report_job_id
                   WHERE (j.status = 'queued' OR (j.status = 'running' AND j.lease_until < ?))
                   AND (parent.id IS NULL OR parent.status IN ('completed', 'failed') OR parent.result <> '{}')
                   AND NOT EXISTS (SELECT 1 FROM jobs earlier WHERE earlier.conversation_id=j.conversation_id
                       AND earlier.rowid<j.rowid AND earlier.status IN ('queued','running'))
                   ORDER BY j.rowid LIMIT 1""",
                (now,),
            ).fetchone()
            if row is None:
                return None, None
            token = _identifier("worker")
            db.execute(
                """UPDATE jobs SET status = 'running', lease_owner = ?, lease_until = ?,
                       started_at = COALESCE(started_at, ?) WHERE id = ?""",
                (token, now + self._lease_seconds, _now(), row["id"]),
            )
            if row["status"] == "running":
                self._event(db, row["id"], "A5", "resumed", "服務重新接手未完成的任務")
            else:
                self._event(db, row["id"], "A5", "started", "A5 開始分派")
            return _job_dict(row), token

    def _renew(self, job_id, token, done):
        while not done.wait(self._lease_seconds / 3):
            with self._db(write=True) as db:
                changed = db.execute(
                    "UPDATE jobs SET lease_until = ? WHERE id = ? AND lease_owner = ? AND status = 'running'",
                    (time.time() + self._lease_seconds, job_id, token),
                ).rowcount
            if not changed:
                return

    @staticmethod
    def _ensure_owner(db, job_id, token):
        if db.execute(
            "SELECT 1 FROM jobs WHERE id = ? AND lease_owner = ? AND status = 'running'", (job_id, token)
        ).fetchone() is None:
            raise _LeaseLost

    def _reply_to_chat(self, job):
        question = job["question"]
        routing = job.get("routing") or {}
        intent = routing.get("intent")
        if intent == "clarify":
            return routing.get("question") or _ASK
        if intent == "order":
            return "這段對話可評估投資方向或回測交易規則。目前 A5 沒有提交委託的工具。"
        role = _contact_role(question)
        if role:
            return _CONTACT_REPLIES[role]
        if intent not in ("sources", "result") and (intent or not _artifact_query(question)):
            return _chat_reply(question)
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
        steps = ("a1", "a3") if wants_source else ("a3",) if wants_backtest else ("a3", "a1")
        for row in rows:
            artifacts = json.loads(row["result"])
            for step in steps:
                artifact = artifacts.get(step)
                if not artifact:
                    continue
                agent = _AGENTS[step]
                title = artifact.get("title") or f"{agent} 的結果"
                if artifact.get("source_mode") == "investment_research":
                    return {"type": "research_followup", "source_mode": "investment_followup",
                            "reference": artifact, "query": "sources" if wants_source else "result",
                            "summary": "上一輪完整投資研判的研究紀錄。"}
                version = artifact.get("source_report_id")
                cutoff = artifact.get("as_of")
                citation = ""
                if version:
                    citation += f" 封存週報版本是 `{version}`。"
                if cutoff:
                    citation += f" 資料截止 {cutoff}。"
                if wants_source:
                    if step == "a3" and not version:
                        continue
                    if artifact.get("source_mode") in ("company_research", "market_outlook"):
                        titles = [row["title"] for row in artifact.get("evidence", []) if row.get("title")]
                        sources = "；".join(titles) if titles else "本次尚未取得能核對該公司的來源"
                        return f"「{title}」的資料截至 {cutoff}。{sources}。"
                    return f"這段對話最近使用的是「{title}」（{agent}）。{citation}"
                summary = _artifact_text(agent, artifact)
                incomplete = "上一次任務只完成了 A1。 " if row["status"] == "failed" and row["route"] == "a1_a3" else ""
                return f"{incomplete}「{title}」（{agent}）。 {summary}{citation}"
        return "這段對話暫時沒有已完成的研究結果。你可以先請 A1 產出研報，或請 A3 做回測。"

    @staticmethod
    def _routing_history(db, job):
        rows = db.execute(
            """SELECT j.id AS job_id, j.question, j.route, j.status, json_extract(j.routing,'$.intent') AS intent,
                      json_extract(j.routing,'$.question') AS clarification,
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
        if routing.get("source") not in ("pending", "classifying"):
            return job
        with self._db(write=True) as db:
            self._ensure_owner(db, job["id"], token)
            history = self._routing_history(db, job)
            requested = json.loads(db.execute("SELECT requested_options FROM jobs WHERE id=?", (job["id"],)).fetchone()[0])
            # Durable reservation precedes the external call. A recovered job never sends it twice.
            if routing["source"] == "pending":
                reserved = dict(routing, source="classifying", cost_usd=ROUTER_RESERVE_USD)
                db.execute("UPDATE jobs SET routing=? WHERE id=?", (_dump(reserved), job["id"]))
                self._event(db, job["id"], "A5", "classifying", "A5 正在判斷提問目的及對話引用")
        cap = routing["cap_usd"]
        cost = ROUTER_RESERVE_USD
        try:
            if routing["source"] == "classifying":
                raise ValueError("interrupted classification")
            key = self._research_keys.get(job["id"]) or _environment_connection()
            if not key:
                cost = 0.0
                raise ValueError("connection unavailable")
            decision = self._intent_classifier(job["question"], history, key, max_usd=ROUTER_RESERVE_USD)
            cost = float(decision["cost_usd"])
            if not math.isfinite(cost) or cost < 0:
                cost = ROUTER_RESERVE_USD
                raise ValueError("invalid cost")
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
                    decision.update(intent="clarify", question="這次要驗證哪一版 A1 研報，或要用哪個標的和交易規則？")
        except Exception as exc:
            cost = getattr(exc, "cost_usd", cost)
            # No confident semantic answer. Use a known specialist or ask for the missing intent.
            selected = job["route"]
            decision = _rule_decision(job["question"], selected, False)
            decision.update(source="fallback", reason="本次未取得有效語意判斷，已採用本機派工規則。")
            if selected == "chat" and decision["intent"] == "chat":
                decision.update(intent="clarify", question=_ASK)
        decision.update(cap_usd=cap, cost_usd=cost)
        pin = (decision.get("reference_job_id") or None) if selected == "a3" else None
        if selected == "a3" and decision["source"] == "fallback" and _FOLLOW_UP.search(job["question"]):
            pin = next((row["job_id"] for row in reversed(history) if row["has_report"]), None)
        cutoff = prior["as_of"] if pin and decision["source"] == "model" and prior else next(
            (row["as_of"] for row in history if row["job_id"] == pin), job["as_of"])
        options = _research_options(requested, job["question"], job["as_of"], job["created_at"][:10], selected)
        if options.get("research_mode") == "investment_research":
            options["max_usd"] = round(cap - cost, 8)
        with self._db(write=True) as db:
            self._ensure_owner(db, job["id"], token)
            db.execute("UPDATE jobs SET route=?,routing=?,options=?,report_job_id=?,as_of=? WHERE id=?",
                       (selected, _dump(decision), _dump(options), pin, cutoff, job["id"]))
            self._event(db, job["id"], "A5", "routed", decision["reason"], intent=decision["intent"], route=selected)
        if options.get("research_mode") == "investment_research" and options["max_usd"] < 0.1:
            raise ValueError("派工後剩餘預算不足以啟動完整投資研判。")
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
                AND (NOT ? OR json_type(result,'$.a1') IS NOT NULL OR json_extract(result,'$.a3.source_report_id') IS NOT NULL)
                AND (NOT ? OR json_type(result,'$.a3') IS NOT NULL)
                ORDER BY rowid DESC LIMIT 1""", (job["conversation_id"], job["id"], sources, backtest)).fetchone()
            if prior:
                job["routing"] = dict(routing, reference_job_id=prior["id"])
                db.execute("UPDATE jobs SET routing=? WHERE id=?", (_dump(job["routing"]), job["id"]))

    def _run_stage(self, job, step, result, token, request):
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
                db.execute(
                    "INSERT INTO events (job_id, agent, stage, message, details, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (job["id"], agent, str(stage), str(message or stage), _dump(detail_fields), _now()),
                )

        if step == "chat":
            return self._reply_to_chat(job)
        input_snapshot = request["payload"]
        report = result.get("a1")
        pinned_id = input_snapshot["report_job_id"]
        if step == "a3" and pinned_id and pinned_id != job["id"]:
            previous = self.get_job(pinned_id)
            report = (previous["result"] or {}).get("a1") if previous else None
        if step == "a3" and (pinned_id or _FOLLOW_UP.search(job["question"])) and not report:
            raise ValueError("這段對話尚無可使用的 A1 研報。請先完成 A1 研究，或直接提供策略。")
        task = {
            **input_snapshot, "trace_id": request["trace_id"], "report": report,
            "options": job["options"], "data_root": self.data_root, "request": request,
        }
        if step == "a3" and task.get("clarified_request"):
            task["question"] = task["clarified_request"] + "\n" + task["question"]
        if step == "a1":
            key = self._research_keys.pop(job["id"], None)
            if (job["options"].get("research_mode") == "investment_research"
                    and job["options"].get("allow_paid") is not True):
                raise ValueError("本輪已停用模型費用，Earlywinter 完整投資研判尚未執行。")
            if key:
                task["research_api_key"] = key
        runner = self._runners[step]
        if runner is None:
            module = import_module(f"{__package__}.{step}")
            runner = getattr(module, {"a1": "run_report", "a3": "run_backtest"}[step])
        artifact = runner(task, progress)
        if not isinstance(artifact, dict) or not artifact:
            raise ValueError(f"{agent} 沒有回傳可保存的結果。")
        return artifact

    def _execute(self, job, token):
        result = job["result"] or {}
        agent, step, request = "A5", "chat", None
        started = time.monotonic()
        try:
            job = self._complete_routing(job, token)
            self._pin_lookup(job, token)
            for step in _STEPS[job["route"]]:
                prior_a1 = result.get("a1") or {}
                if prior_a1.get("source_mode") == "investment_research" and prior_a1.get("status") == "incomplete":
                    break
                if step in result:
                    continue
                agent = _AGENTS[step]
                started = time.monotonic()
                request = None
                with self._db(write=True) as db:
                    self._ensure_owner(db, job["id"], token)
                    pinned_id = job["report_job_id"] or (job["id"] if step == "a3" and "a1" in result else None)
                    payload = {"job_id": job["id"], "conversation_id": job["conversation_id"],
                               "question": job["question"], "as_of": job["as_of"], "report_job_id": pinned_id}
                    routing = job.get("routing") or {}
                    if routing.get("clarification_job_id"):
                        original = db.execute("SELECT question FROM jobs WHERE id=? AND conversation_id=?",
                                              (routing["clarification_job_id"], job["conversation_id"])).fetchone()
                        if original:
                            payload["clarified_request"] = original["question"]
                    if step == "a1":
                        if job["options"].get("research_mode"):
                            payload["research_mode"] = job["options"]["research_mode"]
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
                        if payload.get("clarified_request"):
                            payload["prior_research_question"] = payload["clarified_request"]
                    request = self._envelope(
                        db, trace_id=job["trace_id"], sender="A5", recipient=agent,
                        method=_METHODS[step], kind="request", status="pending",
                        payload=payload,
                    )
                    dispatch_message = "由 A5 直接回答" if step == "chat" else f"A5 已派工給 {agent}"
                    if payload.get("research_mode") == "investment_research":
                        dispatch_message = "A5 已將問題交給 A1 的 Earlywinter 完整投資研判"
                    self._event(db, job["id"], agent, "dispatched", dispatch_message, method=_METHODS[step])
                artifact = self._run_stage(job, step, result, token, request)
                with self._db(write=True) as db:
                    self._ensure_owner(db, job["id"], token)
                    next_result = {**result, step: artifact}
                    db.execute("UPDATE jobs SET result = ? WHERE id = ?", (_dump(next_result), job["id"]))
                    content = _artifact_text(agent, artifact) if isinstance(artifact, dict) else artifact
                    self._message(db, job["conversation_id"], job["id"], "assistant", agent, content,
                                  artifact if isinstance(artifact, dict) else None)
                    partial = (isinstance(artifact, dict) and artifact.get("source_mode") == "investment_research"
                               and artifact.get("status") == "incomplete")
                    self._event(db, job["id"], agent, "incomplete" if partial else "step_completed",
                                "研究未完成，已保存本輪費用及進度" if partial else f"{agent} 已回傳結果")
                    evidence = artifact.get("evidence_ids") if isinstance(artifact, dict) else None
                    self._envelope(
                        db, trace_id=job["trace_id"], sender=agent, recipient="A5",
                        method=_METHODS[step], kind="response", status="incomplete" if partial else "ok", evidence=evidence,
                        correlation_id=request["msg_id"], payload={"job_id": job["id"], "result_key": step},
                        latency_ms=int((time.monotonic() - started) * 1000),
                    )
                result = next_result
            a1_result = result.get("a1") or {}
            partial = a1_result.get("source_mode") == "investment_research" and a1_result.get("status") == "incomplete"
            self._finish(job, token, incomplete=partial)
        except _LeaseLost:
            return
        except Exception as exc:
            # Preserve operational context without including arbitrary raw provider/request data in the trace.
            reason = str(exc)[:400] if isinstance(exc, ValueError) else type(exc).__name__
            try:
                self._finish(job, token, error=reason or type(exc).__name__, agent=agent, step=step,
                             request=request, latency_ms=int((time.monotonic() - started) * 1000))
            except _LeaseLost:
                return

    def _finish(self, job, token, *, error=None, agent="A5", step="chat", request=None, latency_ms=0, incomplete=False):
        with self._db(write=True) as db:
            self._ensure_owner(db, job["id"], token)
            status = "failed" if error or incomplete else "completed"
            now = _now()
            db.execute(
                """UPDATE jobs SET status = ?, error = ?, finished_at = ?, lease_owner = NULL,
                       lease_until = NULL WHERE id = ?""",
                (status, error or ("本輪投資研判未完成" if incomplete else None), now, job["id"]),
            )
            db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, job["conversation_id"]))
            if error:
                message = f"{agent} 任務未完成。{error}"
                self._event(db, job["id"], agent, "failed", message)
                self._message(db, job["conversation_id"], job["id"], "assistant", "A5", message)
                self._envelope(
                    db, trace_id=job["trace_id"], sender=agent, recipient="A5", method=_METHODS[step],
                    kind="error", status="failed", payload={"job_id": job["id"]},
                    correlation_id=request["msg_id"] if request else "", error=error, latency_ms=latency_ms,
                )
            elif incomplete:
                self._event(db, job["id"], "A5", "failed", "完整投資研判未完成，請查看 A1 的研究紀錄。")
            else:
                self._event(db, job["id"], "A5", "completed", "任務已完成")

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
            self._execute(job, token)
        finally:
            self._research_keys.pop(job["id"], None)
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
