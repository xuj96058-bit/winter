"""Local GPU tool dispatch for the trading desks, using the existing A5 message bus."""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from . import vibe_local_model as model
from . import news_model_context
from .coordinator import Coordinator


_ACTIVE = ContextVar("winter_trading_desk", default=None)
_PREFIX = {"News": "news.", "A1": "research.", "A3": "strategy.", "Risk": "risk.", "Execution": "execution."}
_TOOLS = {
    "News": ("collect_archived_news", "refresh_public_news"),
    "A1": ("analyze_asof_evidence", "request_missing_input"),
    "A3": ("run_news_strategy", "run_native_ndxbots"),
    "Risk": ("size_news_and_set_stop", "decline_unassigned_strategy"),
    "Execution": ("match_historical_prices", "save_proposal_only"),
}
_EVIDENCE_FIELDS = ("id", "event_id", "evidence_id", "run_id", "order_id", "symbol", "as_of", "status",
                    "action", "reason", "quantity", "stop_loss", "take_profit", "count", "counts")


def _receipt(value):
    if isinstance(value, dict):
        summary = {k: value[k] for k in _EVIDENCE_FIELDS if k in value
                   and isinstance(value[k], (str, int, float, bool, type(None)))}
        if isinstance(value.get("counts"), dict):
            summary["counts"] = {k: n for k, n in value["counts"].items() if type(n) is int}
        return dict(summary, result_fields=list(value)[:30])
    if isinstance(value, (list, tuple)):
        return {"items": len(value), "examples": [_receipt(v) for v in value[:2]] if value else []}
    if hasattr(value, "shape"):
        return {"dimensions": list(value.shape)}
    return {"value": value} if isinstance(value, (bool, int, float, type(None))) else {"type": type(value).__name__}


class LocalTradingDesk:
    """One strategy/account per trace. Risk is assigned only to the news strategy."""

    def __init__(self, strategy, *, mode, coordinator=None, trace_id=None, chooser=None):
        if strategy not in ("news", "ndxbots") or mode not in ("historical", "proposals"):
            raise ValueError("Unknown local strategy or execution mode")
        if strategy == "ndxbots" and mode != "historical":
            raise ValueError("The local NDXBots desk currently accepts historical runs")
        self.strategy, self.mode = strategy, mode
        self.trace_id = trace_id or "trading-" + uuid4().hex
        self.coordinator = coordinator or Coordinator(
            Path(__file__).resolve().parents[1] / "data" / "commander", start_worker=False)
        self.backend = news_model_context.current() if strategy == "news" else model
        self.chooser = chooser or self.backend.choose_fields
        self.routes = {}

    @contextmanager
    def activate(self):
        token = _ACTIVE.set(self)
        try:
            yield self
        finally:
            _ACTIVE.reset(token)

    def _message(self, **fields):
        with self.coordinator._db(write=True) as db:
            return self.coordinator._envelope(db, trace_id=self.trace_id, **fields)

    def _select(self, agent):
        if agent in self.routes:
            return self.routes[agent]
        expected = {"News": "collect_archived_news" if self.mode == "historical" else "refresh_public_news",
                    "A1": "analyze_asof_evidence",
                    "A3": "run_news_strategy" if self.strategy == "news" else "run_native_ndxbots",
                    "Risk": "size_news_and_set_stop",
                    "Execution": "match_historical_prices" if self.mode == "historical" else "save_proposal_only"}[agent]
        options = list(_TOOLS[agent])
        instruction = ("You are the indicated Winter department manager. Choose the tool for the assigned "
                       "strategy and clock. The historical clock replays archived inputs and matches historical "
                       "prices locally. Proposal mode refreshes public news and saves proposals. Research has "
                       "access to its evidence reader. News risk sizes orders and sets stops. NDXBots uses its "
                       "native policy. Never change the assigned strategy or venue. Return the tool name.")
        request = [{"ref": "tool", "department": agent, "assigned_strategy": self.strategy,
                    "clock": self.mode, "available_tools": options}]
        deadline = monotonic() + 180
        while True:
            response = self.chooser(request, instruction, {"tool": options})
            if response.get("reason") not in ("busy", "model_busy") or monotonic() >= deadline:
                break
            sleep(1)
        decision = (response.get("choices") or {}).get("tool")
        if response.get("status") != "completed" or decision != expected:
            raise ValueError(f"{agent} tool selection failed for {self.strategy}/{self.mode}: "
                             f"{response.get('reason', 'unknown')}, selected={decision!r}, expected={expected!r}")
        self.routes[agent] = dict(tool=decision, model=self.backend.MODEL_NAME,
                                  weights_sha256=self.backend.MODEL_SHA, elapsed_ms=response.get("elapsed_ms"))
        if self.backend is not model:
            self.routes[agent]["provider_receipt"] = response["provider_receipt"]
        return self.routes[agent]

    def call(self, agent, method, payload, operation):
        if agent not in _PREFIX or not method.startswith(_PREFIX[agent]) or not callable(operation):
            raise ValueError("Invalid department tool dispatch")
        if self.strategy == "ndxbots" and agent not in ("A3", "Execution"):
            raise ValueError("NDXBots uses only native strategy and execution")
        if not isinstance(payload, dict):
            raise TypeError("Department tool input must be a dictionary")
        arguments = dict(payload, strategy_id=self.strategy, execution_mode=self.mode)
        req = self._message(sender="A5", recipient=agent, kind="request", status="pending",
                            method=method, payload=arguments)
        start = monotonic()
        details, error = {}, "Interrupted"
        try:
            selection = self._select(agent)
            result = operation()
            details, error = {"selected_tool": selection, "result": _receipt(result)}, ""
        except Exception as exc:
            details, error = {"strategy_id": self.strategy}, f"{type(exc).__name__}: {exc}"[:500]
            raise
        finally:
            self._message(sender=agent, recipient="A5", kind="error" if error else "response",
                          status="failed" if error else "ok", payload=details, method=method, error=error,
                          correlation_id=req["msg_id"], latency_ms=round((monotonic()-start)*1000))
        return result


def dispatch(agent, method, details, operation):
    desk = _ACTIVE.get()
    return operation() if desk is None else desk.call(agent, method, details, operation)


def current_trace():
    desk = _ACTIVE.get()
    return desk.trace_id if desk is not None else None
