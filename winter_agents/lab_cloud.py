"""Explicit, per-request cloud gate for historical research. No automatic retries."""
from __future__ import annotations

from contextlib import closing
import json
import math
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from . import research_budget as ledger

_ENDPOINT = "https://api.openai.com/v1/responses"
_PREFIX = "lab_"
WORKFLOW_PREFIX = True
_REJECTED = {400, 401, 402, 403, 404, 422, 429}
_SECRET = re.compile(r'(?i)(?<![a-z0-9])(?:sk-[a-z0-9_-]{8,}|bearer\s+\S{8,}|'
                     r'(?:api[_ -]?key|access[_ -]?token|authorization|password)["\s]*[:=])')


class CloudError(ValueError):
    """Messages are safe for the user-facing research log."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _schema_check(node):
    if isinstance(node, list):
        for item in node:
            _schema_check(item)
    elif isinstance(node, dict):
        # Only local, closed objects. In particular never let a validator fetch a URI.
        if set(node) & {"$ref", "$dynamicRef", "$recursiveRef", "$schema", "$id"}:
            raise ValueError
        if node.get("type") == "object" and (
            node.get("additionalProperties") is not False
            or set(node["required"]) != set(node["properties"])
        ):
            raise ValueError
        for item in node.values():
            _schema_check(item)


def _decode(response, validator, key):
    if response.get("status") != "completed" or response.get("error"):
        raise ValueError
    messages = []
    for item in response["output"]:
        if item.get("type") == "reasoning":
            continue
        if item.get("role") != "assistant" or item.get("type", "message") != "message":
            raise ValueError
        messages.append(item)
    message, = messages
    content, = message["content"]
    if content["type"] != "output_text":
        raise ValueError
    answer = json.loads(content["text"], object_pairs_hook=_pairs)
    if not isinstance(answer, dict) or key in _json(answer) or _SECRET.search(_json(answer)):
        raise ValueError
    validator.validate(answer)
    return answer


def _usage(response, model, key, quote):
    from early_winter.workbench.research_api import RATES, provider_response_identity

    identity, error = provider_response_identity(response, model, key)
    if error or not identity.get("response_model"):
        raise ValueError
    used = response["usage"]
    n, m = used["input_tokens"], used["output_tokens"]
    if (type(n) is not int or type(m) is not int or not 0 <= n <= quote["input_ceiling"]
            or not 0 <= m <= quote["output_ceiling"]):
        raise ValueError
    inp, out = RATES[model]
    return math.ceil(n * inp + m * out) / 1_000_000


class _CloudGate:
    """One confirmed Commander job with a workflow-specific authorization and ledger."""

    _authorization: str
    _prefix: str

    def _same_scope(self, options):
        return True

    def __init__(self, job: dict, key: str, db_path: Path, daily_limit_usd: float):
        from early_winter.workbench.research_api import RATES

        opts = job.get("options") if isinstance(job, dict) else None
        if (not ledger.is_paid_allowed(opts) or opts.get(self._authorization) is not True
                or opts.get("research_provider") != "openai"):
            raise CloudError("本題未明確授權雲端研究，已停止，未改用其他模型。")
        model = opts.get("research_model")
        if not isinstance(model, str) or model not in RATES:
            raise CloudError("設定的雲端模型沒有核准的預算費率，請檢查設定。")
        if not isinstance(key, str) or not re.fullmatch(r"[!-~]+", key):
            raise CloudError("本題缺少有效的雲端連線，請確認設定。")
        try:
            self._job = job["id"]
            if not isinstance(self._job, str) or not self._job:
                raise ValueError
            self._limit = min(ledger.checked(opts["task_budget_usd"]), ledger.checked(opts["max_usd"]))
            if (type(daily_limit_usd) not in (float, int) or not math.isfinite(daily_limit_usd)
                    or daily_limit_usd <= 0 or self._limit <= 0):
                raise ValueError
            self._daily = float(daily_limit_usd)
            self._path = Path(db_path)
            if not self._path.is_file():
                raise ValueError
            self._routing = dict(job.get("routing") or {})
        except (KeyError, ValueError, TypeError, OverflowError, OSError):
            raise CloudError("本題預算、每日額度或任務紀錄無效，未發送研究請求。") from None
        self._model = model
        self._key = key

    @property
    def model(self):
        return self._model

    def _claim(self, name, ceiling):
        """The unique stage row survives worker crashes and prevents a second send."""
        with closing(sqlite3.connect(self._path, timeout=30)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM jobs WHERE id=?", (self._job,)).fetchone() is None:
                raise CloudError("找不到已授權的研究任務，未發送請求。")
            # Re-check the coordinator's durable authorization on each attempt.
            approved = db.execute(
                """SELECT options FROM jobs WHERE id=? AND json_type(options,'$.allow_paid')='true'
                   AND json_type(options,?)='true'
                   AND json_extract(options,'$.research_provider')='openai'
                   AND json_extract(options,'$.research_model')=?
                   AND json_type(options,'$.task_budget_usd') IN ('integer','real')
                   AND json_type(options,'$.max_usd') IN ('integer','real')
                   AND json_extract(options,'$.task_budget_usd')>=?
                   AND json_extract(options,'$.max_usd')>=?""",
                (self._job, '$.' + self._authorization, self.model, self._limit, self._limit)).fetchone()
            if approved is None or not self._same_scope(json.loads(approved[0])):
                raise CloudError("任務授權、模型或預算與已保存的設定不同，未發送請求。")
            db.execute(ledger.STAGE_SCHEMA)
            db.execute(ledger.SETTINGS_SCHEMA)
            limit = min(self._limit, ledger.checked(ledger.current_limit(db)))
            rows = [dict(stage=s, ceiling=c, charged=k) for s, c, k in db.execute(
                "SELECT stage,ceiling,charged FROM research_stage_budget WHERE job_id=?", (self._job,))]
            if any(row["stage"] == name for row in rows):
                raise CloudError("此研究步驟已有費用紀錄，為避免重複付費，未重新發送。")
            if ledger.summary(limit, self._routing, rows)["remaining_usd"] < ceiling:
                raise CloudError("本題研究預算不足，未發送請求。")
            db.execute("INSERT INTO research_stage_budget(job_id,stage,ceiling) VALUES (?,?,?)",
                       (self._job, name, ceiling))
            return limit

    def _record(self, name, amount):
        with closing(sqlite3.connect(self._path, timeout=30)) as db, db:
            changed = db.execute("UPDATE research_stage_budget SET charged=? "
                                 "WHERE job_id=? AND stage=? AND charged IS NULL", (amount, self._job, name))
            if changed.rowcount != 1:
                raise CloudError("無法核對研究費用紀錄，請檢查本機預算。")

    def _reserve(self, name, ceiling):
        """Stage cost is for UI and idempotency. The daily ledger authorizes the send."""
        try:
            limit = self._claim(name, ceiling)
            reservation = ledger.reserve_paid_call(
                self._path, job_id=self._job, stage=name, requested_usd=ceiling,
                job_limit_usd=limit, daily_limit_usd=self._daily)
            if not reservation:
                self._record(name, 0.)
                raise CloudError("本題或今日雲端研究預算不足，未發送請求。")
            rid = reservation["reservation_id"]
            try:
                self._before_flight()
                ledger.mark_call_in_flight(self._path, rid)
            except Exception:
                ledger.settle_paid_call(self._path, rid, actual_usd=0., released=True)
                self._record(name, 0.)
                raise
            return rid
        except CloudError:
            raise
        except Exception:
            raise CloudError("無法保留雲端研究額度，未發送請求。") from None

    def _before_flight(self):
        """Optional narrower authority for revocable, unattended tasks."""

    def _send(self, name, payload, quote, decode):
        from early_winter.workbench import chat

        ceiling = math.ceil(quote["reservation_usd"] * 1_000_000) / 1_000_000
        headers = {"Authorization": "Bearer " + self._key, "X-Client-Request-Id": str(uuid4())}
        rid = self._reserve(name, ceiling)
        answer, cost, released = None, None, False
        try:
            reply = chat._send_json(_ENDPOINT, payload, headers)
        except Exception as exc:
            # Only definite client-side rejections release funds. Timeouts and
            # uncertain transport outcomes retain the full prepaid ceiling.
            status = getattr(exc, "http_status", None)
            released = type(status) is int and status in _REJECTED
            limited = released and status==429 and getattr(exc,"provider_error_code",None)!="insufficient_quota"
        else:
            try:
                cost = _usage(reply, self.model, self._key, quote)
                answer = decode(reply, self._key)
            except Exception:
                # A malformed answer can still have verified billable usage.
                pass
        try:
            ledger.settle_paid_call(self._path, rid, actual_usd=0. if released else cost, released=released,
                                    conservative_estimate=cost is None and not released)
            self._record(name, 0. if released else ceiling if cost is None else cost)
        except Exception:
            raise CloudError("雲端研究費用尚待核對，已停止，請勿重複送出。") from None
        if answer is None:
            if released:
                error = CloudError("雲端服務拒絕本次請求，已釋放預留額度，未重試。")
                error.temporary_limit = limited
                raise error
            if cost is None:
                raise CloudError("未能確認雲端回覆或用量，已按預留上限保守計費，未重試。")
            raise CloudError("雲端研究結果未通過結構驗證，已按可核對用量記帳，未重試。")
        return answer

    def receipt(self) -> dict:
        """Aggregate this job across workers and stages without storing request content."""
        try:
            with closing(sqlite3.connect(self._path, timeout=30)) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_budget_ledger'").fetchone():
                    calls = []
                else:
                    rows = db.execute(
                        "SELECT stage,state,reserved_usd,charged_usd,conservative_estimate "
                        "FROM daily_budget_ledger WHERE job_id=? AND substr(stage,1,?)=? ORDER BY attempt",
                        (self._job, len(self._prefix), self._prefix))
                    calls = [dict(stage=name[len(self._prefix):], model=self.model, status=state, reserved_usd=reserved,
                                  cost_usd=reserved if charged is None else charged,
                                  conservative_estimate=bool(estimated or charged is None))
                             for name, state, reserved, charged, estimated in rows]
            total = round(sum(c["cost_usd"] for c in calls), 6)
            return dict(provider="openai", model=self.model, cost_usd=total, estimated_upper_usd=total, calls=calls)
        except Exception:
            raise CloudError("無法讀取本機雲端研究費用紀錄。") from None


class Cloud(_CloudGate):
    """The historical research lab accepts only validated, closed JSON schemas."""

    _authorization = "lab_cloud"
    _prefix = _PREFIX

    def ask(self, stage: str, instruction: str, packet: dict, schema: dict, *, max_tokens=1200) -> dict:
        from early_winter.workbench.research_api import Budget
        from jsonschema import Draft202012Validator

        if (not isinstance(stage, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,55}", stage)
                or not isinstance(instruction, str) or not instruction.strip()
                or not isinstance(packet, dict) or not isinstance(schema, dict)
                or schema.get("type") != "object" or type(max_tokens) is not int or max_tokens < 1):
            raise CloudError("研究步驟、輸入或輸出結構無效，未發送請求。")
        name = self._prefix + stage
        try:
            schema = json.loads(_json(schema))
            _schema_check(schema)
            Draft202012Validator.check_schema(schema)
            validator = Draft202012Validator(schema)
            payload = dict(model=self.model, service_tier="default", store=False, reasoning={"effort": "low"},
                           instructions=instruction, input=_json(packet), max_output_tokens=max_tokens,
                           text={"format": dict(type="json_schema", name=name, strict=True, schema=schema)})
            if self._key in _json(payload) or _SECRET.search(payload["input"]) or _SECRET.search(instruction):
                raise ValueError
            quote = Budget.estimate(payload)
        except Exception:
            raise CloudError("無法驗證研究請求的內容、結構或費用上限，未發送請求。") from None
        return self._send(name, payload, quote, lambda reply, key: _decode(reply, validator, key))
