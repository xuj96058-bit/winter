"""Run the original Earlywinter investment analyst from a durable Winter A1 job."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re
import sqlite3
from pathlib import Path

from .a1 import PRIVATE, _digest

RUNS = PRIVATE / "investment_agent_runs"
KNOWLEDGE = PRIVATE / "knowledge.db"
MODE = "investment_research"
MODEL = "gpt-6.1-sol"
_RUN_ID = re.compile(r"winter-[0-9a-f]{64}\Z")
_HK = timezone(timedelta(hours=8))


def _prior_research(task):
    """Resolve only the conversation's pinned result, with its full access dependencies."""
    prior_question = task.get("prior_research_question")
    prior_id = task.get("prior_research_job_id")
    if not prior_question and not prior_id:
        return None
    if not prior_id:
        return {"context": {"question": str(prior_question)[:1200]}, "receipts": []}
    if not task.get("data_root"):
        return None
    from early_winter.investment_agent import _receipts_valid
    from early_winter.workbench.sector_ui import _public_agent_result

    prior = None
    database = Path(task["data_root"]) / "winter_a5.sqlite3"
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute(
                """SELECT result, question FROM jobs WHERE id=? AND conversation_id=? AND status='completed'
                   AND rowid < (SELECT rowid FROM jobs WHERE id=? AND conversation_id=?)""",
                (prior_id, task["conversation_id"], task["job_id"], task["conversation_id"]),
            ).fetchone()
        if not row:
            return None
        context = {"question": row[1][:1200]}
        prior = {"context": context, "receipts": []}
        stored = json.loads(row[0])
        ref = stored.get("a1") if isinstance(stored, dict) else None
        name = "winter-" + sha256(str(prior_id).encode()).hexdigest()
        if not isinstance(ref, dict) or ref.get("source_mode") != MODE or ref.get("native_run_id") != name:
            return prior
        body = (RUNS / name / "result.json").read_bytes()
        if sha256(body).hexdigest() != ref.get("revision_id"):
            return prior
        raw = json.loads(body)
        receipts = raw["knowledge_receipts"]
        if raw["status"] != "completed" or not isinstance(receipts, list) or not _receipts_valid(receipts, KNOWLEDGE):
            return prior
        public = _public_agent_result(raw)
        answer = public["answer"]
        context.update(as_of=raw.get("as_of"), summary=answer["summary"][:1000],
                       no_opportunity_reason=answer["no_opportunity_reason"][:500],
                       recommendations=[{key: value[:350] if isinstance(value, str) else value
                                         for key, value in item.items()} for item in answer["recommendations"]],
                       sources=public["sources"])
        prior["receipts"] = receipts
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        pass  # The user-authored question remains available for fresh research.
    return prior


def _reference(run, cutoff, status, costs, revision):
    summary = "A1 已完成投資研判。" if status == "completed" else "本輪投資研判未完成。"
    return {"type": "report", "title": "A1 深度投資研判", "summary": summary,
            "status": status, "source_mode": MODE, "as_of": cutoff, "native_run_id": run.name,
            "revision_id": revision, "id": "A1-" + revision[:20], "costs": costs,
            "evidence": [], "evidence_ids": [], "hypothesis": None}


def run_native_research(task, progress):
    """Submit once. Retried jobs read the same result or report an interrupted run."""
    from early_winter.investment_agent import run_investment_research
    from early_winter.investment_agent_model import ResponsesInvestmentAgentModel
    from early_winter.workbench.providers import provider_environment_key
    from early_winter.workbench.research_api import Budget, BudgetExceeded, _safe_storage_path, write_json
    from early_winter.yahoo_mcp import get_yahoo_mcp_status

    options = task.get("options") or {}
    cap = options.get("max_usd")
    if (options.get("research_mode") != MODE or options.get("allow_paid") is not True
            or type(cap) not in (int, float) or not 0.1 <= cap <= 15):
        raise ValueError("請在本次派工啟用深度投資研判並設定 0.10 至 15 美元的費用上限。")
    if options.get("report_id") or options.get("week_end"):
        raise ValueError("深度投資研判使用當前可查證的資料；指定週報請選擇封存研報。")
    question = str(task.get("question") or "").strip()
    if not task.get("job_id") or not 1 <= len(question) <= 2000:
        raise ValueError("深度投資研判需要工作編號及 1 至 2,000 字的問題。")
    prior = task.get("prior_research_question")
    prompt = f"{question}\n本段對話前一輪的研究標的或問題為「{str(prior)[:1200]}」。" if prior else question
    today = datetime.now(_HK).date().isoformat()
    cutoff = task.get("as_of") or today
    fingerprint = _digest([task.get("conversation_id"), prompt, cutoff, cap, MODEL])
    run = _safe_storage_path(RUNS / ("winter-" + sha256(str(task["job_id"]).encode()).hexdigest()))
    marker = run / "winter_request.json"
    result_path = run / "result.json"
    limits = {"max_usd": float(cap), "max_requests": 40, "timeout_seconds": 1800}
    if not run.exists():
        if cutoff != today:
            raise ValueError("深度投資研判使用即時來源，歷史截止日期請選封存研究。")
        key = task.get("research_api_key") or provider_environment_key("openai")
        if not key:
            raise ValueError("請先在 Winter 設定 OpenAI 連線，再啟動深度投資研判。")
        yahoo_status = get_yahoo_mcp_status()
        if yahoo_status.get("reason") == "missing_yahoo_tls_ca_bundle":
            raise ValueError("Winter 行情服務缺少 Yahoo HTTPS 根憑證檔，請修復 Yahoo MCP 安裝後再啟動研究。")
        if not KNOWLEDGE.is_file() or not yahoo_status["available"]:
            raise ValueError("深度投資研判需要本機研究知識庫及已配置的 Yahoo Finance MCP。")
        run.parent.mkdir(exist_ok=True, parents=True)
        try:
            run.mkdir()
        except FileExistsError:
            pass  # Another worker owns this exact job.
        else:
            # The exclusive directory claim precedes any possible model submission.
            write_json(marker, {"fingerprint": fingerprint, "prior_job_id": task.get("prior_research_job_id")})
            budget = Budget(run / "budget.json", **limits)
            channel = ResponsesInvestmentAgentModel(key, budget, run / "requests", model=MODEL)
            progress("A1 已啟動 Earlywinter 投資研判，按問題選用研究方法、查證財經資料並比較候選。")
            try:
                run_investment_research(question, model=channel, knowledge_db=KNOWLEDGE,
                                        prior_research=_prior_research(task),
                                        records_dir=run, max_steps=40, max_tool_calls=60, timeout_seconds=1800)
            except Exception:
                # Keep the ledger even when a provider outcome or process state is unknown.
                # No exception text or private prompt belongs in the chat.
                progress("本輪研究中斷；已保存費用紀錄。")

    if marker.is_file():
        claim = json.loads(marker.read_text(encoding="utf-8"))
        if (claim.get("fingerprint") != fingerprint or
                "prior_job_id" in claim and claim["prior_job_id"] != task.get("prior_research_job_id")):
            raise ValueError("同一個深度研究工作不可更換問題、前一輪研究、資料日期或費用上限。")
    budget_file = run / "budget.json"
    try:
        costs = Budget(budget_file, **limits).summary() if budget_file.is_file() else {}
    except BudgetExceeded:
        costs = {"ledger_unavailable": True}
    costs["max_usd"] = float(cap)
    if not marker.is_file() or not result_path.is_file():
        return _reference(run, cutoff, "incomplete", costs, fingerprint)
    body = result_path.read_bytes()
    status = "completed" if json.loads(body).get("status") == "completed" else "incomplete"
    return _reference(run, cutoff, status, costs, sha256(body).hexdigest())


def project_native_artifact(artifact):
    """Materialize only the revocation-checked, public result for the current reader."""
    if not isinstance(artifact, dict) or artifact.get("source_mode") != MODE:
        return artifact
    from early_winter.investment_agent import load_public_result, _receipts_valid
    from early_winter.workbench.sector_ui import _ACTIONS, _public_agent_result

    name = artifact.get("native_run_id", "")
    reason = "本輪研究中斷，尚無可交付的判斷。可查看本輪費用後再決定是否建立新研究。"
    result = None
    if isinstance(name, str) and _RUN_ID.fullmatch(name):
        path = RUNS / name / "result.json"
        try:
            body = path.read_bytes()
            if sha256(body).hexdigest() != artifact.get("revision_id"):
                raise ValueError("result_revision_changed")
            raw = json.loads(body)
            if raw.get("status") == "completed":
                result = load_public_result(path, knowledge_db=KNOWLEDGE)
                if result is None:
                    reason = "這份研判所依據的記憶授權或版本已變更，請重新研究。"
            elif _receipts_valid(raw.get("knowledge_receipts", []), KNOWLEDGE):
                reason = _public_agent_result(raw).get("reason") or reason
        except (OSError, ValueError, TypeError, KeyError):
            pass
    view = dict(artifact, status="incomplete", summary=reason, markdown=reason,
                evidence=[], evidence_ids=[], hypothesis=None)
    if result:
        public = _public_agent_result(result)
        answer = public["answer"]
        sections = [answer["summary"], " · ".join(filter(None, [answer["scope"], answer["horizon"]]))]
        if answer["no_opportunity_reason"]:
            sections.append(answer["no_opportunity_reason"])
        for item in answer["recommendations"]:
            heading = " · ".join(str(item[k]) for k in ("direction", "instrument") if item.get(k))
            action = _ACTIONS.get(item.get("action"), item.get("action", ""))
            sections.append(f"### {item['rank']}. {heading}")
            sections.append(f"**{action}**")
            fields = (("主要依據", "reason"), ("比較", "comparison"), ("反方論點", "counterargument"),
                      ("參與條件", "entry_condition"), ("改判條件", "invalidation"), ("覆核時間", "review_at"))
            sections.extend(f"**{label}**　{item[k]}" for label, k in fields if item.get(k))
            if item.get("key_evidence"):
                sections.append("依據 " + "、".join(item["key_evidence"]))
        sources = [dict(s, date=s.get("published_at") or s.get("available_at")) for s in public["sources"]]
        view.update(status="completed", summary=answer["summary"], markdown="\n\n".join(filter(None, sections)),
                    evidence=sources, evidence_ids=[s["id"] for s in sources],
                    as_of=result.get("as_of") or artifact["as_of"])
    costs = view.get("costs", {})
    if "estimated_upper_usd" in costs:
        view["markdown"] += (f"\n\n模型費用保守估算 US${costs['estimated_upper_usd']:.4f}，"
                             f"本輪上限 US${costs['max_usd']:.2f}，共 {costs['requests']} 次請求。")
        if costs.get("unknown_requests"):
            view["markdown"] += f" 其中 {costs['unknown_requests']} 次仍待供應商確認用量。"
    elif costs.get("ledger_unavailable"):
        view["markdown"] += "\n\n費用紀錄使用中，本輪實際用量待核對。"
    return view
