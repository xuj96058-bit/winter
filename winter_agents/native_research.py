"""Run the original Earlywinter investment analyst from a durable Winter A1 job."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import math
import re
import sqlite3
from pathlib import Path

from .a1 import PRIVATE, _digest
from .output_language import wording
from .vibe_local_model import MODEL_NAME as QWEN_MODEL

RUNS = PRIVATE / "investment_agent_runs"
KNOWLEDGE = PRIVATE / "knowledge.db"
MODE = "investment_research"
MODEL = "gpt-6.1-sol"
_RUN_ID = re.compile(r"winter-[0-9a-f]{64}\Z")
_HK = timezone(timedelta(hours=8))

_FILING_METRICS = {
    "revenue": ("營收", "Revenue"), "gross_profit": ("毛利", "Gross profit"),
    "operating_income": ("營業利潤", "Operating income"), "net_income": ("淨利", "Net income"),
    "diluted_eps": ("攤薄每股盈利", "Diluted EPS"), "operating_cash_flow": ("營運現金流", "Operating cash flow"),
    "receivables": ("應收款項", "Receivables"), "inventory": ("存貨", "Inventory"),
    "gross_margin": ("毛利率", "Gross margin"), "operating_margin": ("營業利潤率", "Operating margin"),
    "net_margin": ("淨利率", "Net margin"),
}
_FILING_PERIODS = {
    "quarter": ("單季", "Quarter"), "prior_year_quarter": ("去年同季", "Prior-year quarter"),
    "fiscal_ytd": ("本財年累計", "Fiscal year to date"), "prior_year_ytd": ("上財年同期累計", "Prior-year YTD"),
    "period_end": ("期末", "Period end"), "prior_year_end": ("去年同期末", "Prior-year period end"),
}
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SEC_FILING_URL = re.compile(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/[\w.-]+\.html?", re.I)


def _verified_evidence_data(run_dir, source):
    """Only project extra fields from the data snapshot cited by this exact result."""
    eid = source.get("id")
    if not isinstance(eid, str) or not re.fullmatch(r"E[1-9]\d*", eid) or not source.get("sha256"):
        return None
    try:
        receipt = json.loads((run_dir / "evidence" / (eid + ".json")).read_bytes())
        data = receipt["data"]
        if receipt["id"] == eid and isinstance(data, dict) and _digest(data) == source["sha256"]:
            return data
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return None


def _document_snapshot(run_dir, source):
    """Recover a full-document digest from an older, hash-checked excerpt receipt."""
    digest = source.get("document_sha256")
    if isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest):
        return digest
    digest = (_verified_evidence_data(run_dir, source) or {}).get("document_sha256")
    return digest if isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest) else None


def _filing_day(fact, url):
    """The filing day belongs to the linked filing, not the receipt's acquisition time."""
    periods = fact.get("periods") if isinstance(fact, dict) else None
    if not isinstance(periods, dict):
        return None
    dates = {s["filed_on"] for row in periods.values() if isinstance(row, dict) and isinstance(row.get("sources"), list)
             for s in row.get("sources", []) if isinstance(s, dict) and s.get("url") == url
             and _DATE.fullmatch(str(s.get("filed_on")))}
    return dates.pop() if len(dates) == 1 else None


def _source_figures(fact, t):
    """Project a cited filing into a short finding and verifiable original observations."""
    if not isinstance(fact, dict) or not isinstance(fact.get("metric"), str) or fact["metric"] not in _FILING_METRICS:
        return None
    symbol, unit, end = fact.get("symbol"), fact.get("unit"), fact.get("report_end")
    if (not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9.-]{1,20}", symbol)
            or unit not in ("USD", "USD/shares", "%") or not _DATE.fullmatch(str(end))):
        return None
    periods = fact.get("periods")
    if not isinstance(periods, dict):
        return None
    label = f"{symbol} · {t(*_FILING_METRICS[fact['metric']])} · {end}"
    highlights, details = [], []
    for key, names in _FILING_PERIODS.items():
        row = periods.get(key)
        if not isinstance(row, dict) or row.get("basis") not in ("filed", "derived"):
            continue
        value, start, stop = row.get("value"), row.get("start"), row.get("end")
        if (type(value) not in (int, float) or not math.isfinite(value)
                or not _DATE.fullmatch(str(stop)) or (start is not None and not _DATE.fullmatch(str(start)))):
            continue
        period_name = t(*names)
        amount = f"{value:,} {unit}"
        basis = t("申報值", "Filed") if row["basis"] == "filed" else t("推算值", "Derived")
        change = fact.get("yoy", {}).get(key) if isinstance(fact.get("yoy"), dict) else None
        if isinstance(change, dict) and type(change.get("value")) in (int, float) and change.get("unit") in ("%", "pp"):
            diff_unit = t(" 個百分點", " pp") if change["unit"] == "pp" else "%"
            amount += t("，按年 ", ", YoY ") + f"{change['value']:+g}{diff_unit}"
        if key in ("quarter", "fiscal_ytd", "period_end"):
            highlights.append(f"{period_name} {amount}")
        span = f"{start} – {stop}" if start else stop
        line = f"**{period_name}** · {span} · {amount} · {basis}"
        formula = row.get("formula")
        if isinstance(formula, str) and re.fullmatch(r"[0-9eE.()*/+\- ]{1,350}", formula):
            line += f" · `{formula}`"
        references = []
        for source in row.get("sources", []) if isinstance(row.get("sources"), list) else ():
            if not isinstance(source, dict) or not _SEC_FILING_URL.fullmatch(str(source.get("url"))):
                continue
            source_end, tag, amount_filed = source.get("end"), source.get("tag"), source.get("value")
            if (not _DATE.fullmatch(str(source_end)) or not isinstance(tag, str)
                    or not re.fullmatch(r"[A-Za-z0-9:_.-]{1,180}", tag)
                    or type(amount_filed) not in (int, float) or not math.isfinite(amount_filed)):
                continue
            source_start = source.get("start")
            dates = f"{source_start} – {source_end}" if _DATE.fullmatch(str(source_start)) else source_end
            filing_day = source.get("filed_on")
            filing_note = (t(" · 申報 ", " · filed ") + filing_day) if _DATE.fullmatch(str(filing_day)) else ""
            references.append(f"[{tag} · {dates} · {amount_filed:,}{filing_note}]({source['url']})")
        if references:
            line += "  \n" + " · ".join(dict.fromkeys(references))
        details.append(line)
    if not details:
        return None
    return {"label": label, "highlights": " · ".join(highlights), "detail": "\n\n".join(details)}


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


def _reference(run, cutoff, status, costs, revision, output_language="zh-Hant"):
    t = wording(output_language)
    summary = t("A1 已完成投資研判。", "A1 completed the investment research.") if status == "completed" else t("本輪投資研判未完成。", "The investment research did not finish.")
    return {"type": "report", "title": t("A1 深度投資研判", "A1 investment research"), "summary": summary, "output_language": output_language,
            "status": status, "source_mode": MODE, "research_model": costs["model"], "as_of": cutoff, "native_run_id": run.name,
            "research_provider": "local_qwen" if costs["model"] == QWEN_MODEL else "openai",
            "revision_id": revision, "id": "A1-" + revision[:20], "costs": costs,
            "evidence": [], "evidence_ids": [], "hypothesis": None}


def run_native_research(task, progress):
    """Submit once. Retried jobs read the same result or report an interrupted run."""
    from .analyst_acceptance import ACCEPTANCE_REQUEST, CASE_CUTOFF, run_analyst_acceptance
    from early_winter.investment_agent_model import ResponsesInvestmentAgentModel
    from early_winter.workbench.providers import provider_environment_key
    from early_winter.workbench.research_api import Budget, BudgetExceeded, RATES, _safe_storage_path, write_json
    from early_winter.yahoo_mcp import get_yahoo_mcp_status

    options = task.get("options") or {}
    provider = options.get("research_provider")
    model = options.get("research_model", QWEN_MODEL if provider == "local_qwen" else MODEL)
    is_local = model == QWEN_MODEL
    if (provider not in (None, "openai", "local_qwen") or
            provider is not None and is_local != (provider == "local_qwen") or
            not isinstance(model, str) or not is_local and model not in RATES):
        raise ValueError("Unsupported research model.")
    language = options.get("output_language", "zh-Hant")
    t = wording(language)
    cap = 0.0 if is_local else options.get("max_usd")
    if options.get("research_mode") != MODE:
        raise ValueError(t("請先啟用本輪深度投資研判。", "Enable investment research for this task."))
    if not is_local and (options.get("allow_paid") is not True
                         or type(cap) not in (int, float) or not 0.1 <= cap <= 15):
        raise ValueError(t("請在本次派工啟用深度投資研判並設定 0.10 至 15 美元的費用上限。", "Enable investment research and set a budget between US$0.10 and US$15."))
    if options.get("report_id") or options.get("week_end"):
        raise ValueError(t("深度投資研判使用當前可查證的資料；指定週報請選擇封存研報。", "Investment research uses currently verifiable evidence. Choose archived research for a specific weekly report."))
    question = str(task.get("question") or "").strip()
    if not task.get("job_id") or not 1 <= len(question) <= 2000:
        raise ValueError(t("深度投資研判需要工作編號及 1 至 2,000 字的問題。", "Investment research requires a job ID and a question of 1 to 2,000 characters."))
    acceptance = question == ACCEPTANCE_REQUEST
    prior = task.get("prior_research_question")
    prompt = f"{question}\n本段對話前一輪的研究標的或問題為「{str(prior)[:1200]}」。" if prior else question
    today = datetime.now(_HK).date().isoformat()
    cutoff = task.get("as_of") or today
    identity = [task.get("conversation_id"), prompt, cutoff, cap, model]
    if language == "en":  # Existing Chinese requests retain their original retry identity.
        identity.append(language)
    if task.get("news_handoff"):
        identity.append(task["news_handoff"])
    fingerprint = _digest(identity)
    run = _safe_storage_path(RUNS / ("winter-" + sha256(str(task["job_id"]).encode()).hexdigest()))
    marker = run / "winter_request.json"
    result_path = run / "result.json"
    local_path = run / "local_stock_report.json"
    limits = {"max_usd": min(float(cap), 1.0) if acceptance else float(cap),
              "max_requests": 13 if acceptance else 40, "timeout_seconds": 1800}
    if not run.exists():
        if cutoff != today:
            raise ValueError(t("深度投資研判使用即時來源，歷史截止日期請選封存研究。", "Choose archived research for historical cutoffs. Investment research uses current sources."))
        if not is_local:
            key = task.get("research_api_key") or provider_environment_key("openai")
            if not key:
                raise ValueError(t("請先在 Winter 設定 OpenAI 連線，再啟動深度投資研判。", "Configure your OpenAI connection in Winter before starting investment research."))
        if not acceptance:
            yahoo_status = get_yahoo_mcp_status()
            if yahoo_status.get("reason") == "missing_yahoo_tls_ca_bundle":
                raise ValueError(t("Winter 行情服務缺少 Yahoo HTTPS 根憑證檔，請修復 Yahoo MCP 安裝後再啟動研究。", "The market data service is missing its Yahoo HTTPS CA bundle. Repair the Yahoo MCP installation before restarting research."))
            if not KNOWLEDGE.is_file() or not yahoo_status["available"]:
                raise ValueError(t("深度投資研判需要本機研究知識庫及已配置的 Yahoo Finance MCP。", "Investment research requires the local research knowledge base and a configured Yahoo Finance MCP."))
        run.parent.mkdir(exist_ok=True, parents=True)
        try:
            run.mkdir()
        except FileExistsError:
            pass  # Another worker owns this exact job.
        else:
            # The exclusive directory claim precedes any possible model submission.
            write_json(marker, {"fingerprint": fingerprint, "research_model": model,
                                "prior_job_id": task.get("prior_research_job_id")})
            model_options = {"max_output_tokens": 1800} if acceptance else {}
            if not is_local:
                budget = Budget(run / "budget.json", **limits)
                channel = ResponsesInvestmentAgentModel(key, budget, run / "requests", model=model, **model_options)
            try:
                if is_local:
                    from .qwen_research_model import QwenResearchModel
                    channel = QwenResearchModel(records=run / "requests", max_requests=limits["max_requests"],
                                                timeout_seconds=limits["timeout_seconds"], **model_options)
                from early_winter.analyst_roster import ANALYST_PROFILES

                def analyst_dispatch(analyst_id, reassessment=False):
                    name = ANALYST_PROFILES[analyst_id]["name"]
                    purpose = t("根據新證據重新評閱", "reassess the new evidence") if reassessment else t("評閱研究證據", "review the evidence")
                    progress({"stage": "analyst_dispatched", "department": "research", "role": "analyst",
                              "analyst_id": analyst_id, "analyst_name": name, "reassessment": reassessment,
                              "message": t(f"投資分析經理 → {name} 風格分析師，{purpose}。",
                                           f"Investment analysis manager → {name}-style analyst to {purpose}.")})

                if acceptance:
                    run_analyst_acceptance(channel, run, progress, output_language=language, on_analyst_dispatch=analyst_dispatch)
                else:
                    from early_winter.investment_agent import run_investment_research
                    from .daily_news_events import read_source_version

                    progress(t("投資分析經理正在選擇研究方法、查證財經資料並比較候選。", "The investment analysis manager is selecting methods, verifying sources and comparing candidates."))
                    run_investment_research(question, model=channel, knowledge_db=KNOWLEDGE,
                                            prior_research=_prior_research(task), open_research_required=True, output_language=language,
                                            news_handoff=task.get("news_handoff"), daily_source_reader=read_source_version,
                                            records_dir=run, max_steps=40, max_tool_calls=60, timeout_seconds=1800,
                                            progress=progress, on_analyst_dispatch=analyst_dispatch)
                    if result_path.is_file():
                        _register_reviews(run,progress,t)
            except Exception:
                # Keep the ledger even when a provider outcome or process state is unknown.
                # No exception text or private prompt belongs in the chat.
                if is_local and not result_path.is_file():
                    reason = t("本機 Qwen 研究流程中斷，未形成可驗證的研判。", "Local Qwen research stopped before a verifiable conclusion was available.")
                    write_json(result_path, {"status": "incomplete", "reason": reason, "answer": None, "sources": [],
                                             "knowledge_receipts": [], "events": [],
                                             "completed_at": datetime.now(_HK).isoformat()})
                    progress(reason)
                else:
                    progress(t("本輪研究中斷；已保存費用紀錄。", "The research was interrupted. The cost ledger has been saved."))

            # Capture the independent issuer screen once, at the time of this job.
            if result_path.is_file() and json.loads(result_path.read_bytes()).get("status") == "incomplete":
                from .market_research import is_stock_discovery
                if is_stock_discovery(question):
                    from .stock_watchlist import local_stock_report
                    try:
                        local = local_stock_report(question, cutoff, language)
                        if local.get("evidence"):
                            write_json(local_path, local)
                    except (OSError, sqlite3.Error, ValueError):
                        pass  # The cloud outcome and budget remain available independently.

    if marker.is_file():
        claim = json.loads(marker.read_text(encoding="utf-8"))
        if (claim.get("fingerprint") != fingerprint or claim.get("research_model", MODEL) != model or
                "prior_job_id" in claim and claim["prior_job_id"] != task.get("prior_research_job_id")):
            raise ValueError(t("同一個深度研究工作不可更換問題、前一輪研究、資料日期或費用上限。", "The question, prior research, date, language and budget must match the original job."))
    if is_local:
        from .qwen_research_model import read_local_usage
        costs = read_local_usage(run / "requests")
    else:
        budget_file = run / "budget.json"
        try:
            costs = Budget(budget_file, **limits).summary() if budget_file.is_file() else {}
        except BudgetExceeded:
            costs = {"ledger_unavailable": True}
    costs["max_usd"] = limits["max_usd"]
    costs["model"] = model
    if acceptance:
        cutoff = CASE_CUTOFF
    if not marker.is_file() or not result_path.is_file():
        return _reference(run, cutoff, "incomplete", costs, fingerprint, language)
    body = result_path.read_bytes()
    status = "completed" if json.loads(body).get("status") == "completed" else "incomplete"
    ref = _reference(run, cutoff, status, costs, sha256(body).hexdigest(), language)
    if status == "incomplete" and _safe_storage_path(local_path).is_file():
        ref["local_stock_report"] = json.loads(local_path.read_bytes())
    return ref


def _register_reviews(run,progress,t):
    # Tracking is independent of the immutable research result and its paid-call ledger.
    try:
        data=json.loads((run/"result.json").read_bytes())
        if data.get("status")!="completed":
            return
        if data.get("company_reviews"):
            from early_winter.analyst_track import sync_analyst_track
            sync_analyst_track(RUNS.parents[2],run_dir=run)
    except Exception:
        progress(t("分析師績效登記未完成，可從研究部重新核對。","Analyst tracking needs a retry in Market research."))
    if RUNS.name!="investment_agent_runs" or RUNS.parents[2].name!="engine":
        return
    try:
        from .evidence_analyst_auto import register_completed, REASONS
        summary=register_completed(RUNS.parents[3],run)
        origins=summary.get("origins",{})
        note="、".join(REASONS[key]+" × "+str(n) for key,n in summary["reasons"].items())
        progress(t(f"財務預測已鎖定 {summary['locked']} 筆，其中明確預測 {origins.get('explicit',0)}、"
                   f"模型情境 {origins.get('scenario',0)}、機械趨勢 {origins.get('mechanical',0)}。"+note,
                   f"Locked {summary['locked']} financial forecasts. See analyst outcomes for eligibility."))
    except Exception:
        progress(t("財務預測登記未完成，研報已保留。","Financial forecast registration failed. The report was retained."))


def project_native_artifact(artifact):
    """Materialize only the revocation-checked, public result for the current reader."""
    if not isinstance(artifact, dict) or artifact.get("source_mode") != MODE:
        return artifact
    from early_winter.analyst_roster import ANALYST_PROFILES
    from early_winter.hedge_analyst import _cited_follow_up
    from early_winter.investment_agent import load_public_result, _receipts_valid
    from early_winter.workbench.sector_ui import _ACTIONS, _public_agent_result

    t = wording(artifact.get("output_language"))
    local_model = artifact.get("research_model") == QWEN_MODEL
    name = artifact.get("native_run_id", "")
    reason = t("本輪研究中斷，尚無可交付的判斷。可查看本輪費用後再決定是否建立新研究。", "The research was interrupted before a conclusion was available. Review the costs before starting a new research task.")
    result = None
    local = None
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
                    reason = t("這份研判所依據的記憶授權或版本已變更，請重新研究。", "Access to a source used by this report or its version has changed. Run a new study to review the evidence.")
            elif _receipts_valid(raw.get("knowledge_receipts", []), KNOWLEDGE):
                local = artifact.get("local_stock_report")
                reason = _public_agent_result(raw).get("reason") or reason
                events = raw.get("events") or []
                if (len(events) >= 2 and events[-1].get("error_type") == "BudgetExceeded"
                        and events[-2].get("tool") == "submit_conclusion"
                        and events[-2].get("error_code") in {"unknown_market_evidence", "recommendation_requires_declared_evidence"}):
                    reason = t("草稿的證據引用未通過核對，本輪剩餘額度不足以再次交稿。",
                               "The draft failed its citation checks. The remaining budget did not allow another submission.")
                try:
                    saved = json.loads(path.with_name("progress.json").read_bytes())
                    if (saved.get("status") == "incomplete" and saved.get("step") == len(events)
                            and isinstance(saved.get("evidence"), list)):
                        count = len(saved["evidence"])
                        reason += t(f" 已保存 {count} 筆證據。", f" Evidence records saved: {count}.")
                except (OSError, ValueError, AttributeError):
                    pass  # Earlier runs can have a result without a readable checkpoint.
        except (OSError, ValueError, TypeError, KeyError):
            pass
    view = dict(artifact, status="incomplete", summary=reason, markdown=reason,
                evidence=[], evidence_ids=[], hypothesis=None)
    view.pop("local_stock_report", None)
    if local and local.get("source_mode") == "stock_discovery" and local.get("evidence"):
        outcome = (t("本機 Qwen 未完成研判。", "Local Qwen did not complete its analysis.") if local_model else
                   t("OpenAI 未完成研判。", "OpenAI did not complete its analysis."))
        origin = t("Winter 另依本機保存的公司公告篩選觀察名單。", "Winter independently screened archived issuer disclosures for this watchlist.")
        view.update(summary=" ".join((outcome, origin, local["summary"])),
                    markdown=outcome + " " + reason + "\n\n" + origin + "\n\n" + local["markdown"],
                    evidence=local["evidence"], evidence_ids=local["evidence_ids"])
    if result:
        public = _public_agent_result(result)
        answer = public["answer"]
        sections = [answer["summary"], " · ".join(filter(None, [answer["scope"], answer["horizon"]]))]
        if answer["no_opportunity_reason"]:
            sections.append(answer["no_opportunity_reason"])
        progress = result.get("open_research_state", {}).get("history", [])
        if progress:
            sections.append(t("### 研究查證與改判條件", "### Evidence and conditions for revising the assessment"))
            stages = {"investigate": t("初步判斷", "Initial assessment"), "revise": t("根據證據修正", "Revised assessment"),
                      "supported": t("證據支持的結論", "Supported conclusion"), "limited": t("目前證據能支持的範圍", "Limits of the evidence")}
            for step in progress:
                citations = "（" + "、".join(step["evidence_ids"]) + "）" if step["evidence_ids"] else ""
                lines = [f"**{stages[step['disposition']]}**　{step.get('finding', '')}{citations}"]
                for field, label in (("next_question", t("接着查", "Next question")), ("boundary", t("判斷界限", "Limit")), ("reconsider_if", t("改判條件", "Reconsider if"))):
                    if step.get(field):
                        lines.append(f"**{label}**　{step[field]}")
                sections.append("  \n".join(lines))
        for item in answer["recommendations"]:
            heading = " · ".join(str(item[k]) for k in ("direction", "instrument") if item.get(k))
            code = item.get("action", "")
            actions_en = {"enter_probe": "Start a small position", "enter": "Initiate a position", "add": "Increase exposure", "hold": "Hold", "trim": "Reduce exposure", "exit": "Exit", "avoid": "Avoid", "wait": "Wait for conditions"}
            action = t(_ACTIONS.get(code, code), actions_en.get(code, code))
            sections.append(f"### {item['rank']}. {heading}")
            sections.append(f"**{action}**")
            fields = ((t("主要依據", "Rationale"), "reason"), (t("比較", "Comparison"), "comparison"), (t("反方論點", "Counterargument"), "counterargument"),
                      (t("參與條件", "Entry conditions"), "entry_condition"), (t("改判條件", "Invalidation"), "invalidation"))
            sections.extend(f"**{label}**　{item[k]}" for label, k in fields if item.get(k))
            review_date = item.get("review_at") or t("待確認", "To be confirmed")
            sections.append(f"**{t('覆核時間', 'Review date')}**　{review_date}")
            if item.get("key_evidence"):
                sections.append(t("依據 ", "Evidence: ") + t("、", ", ").join(item["key_evidence"]))
        sources = [dict(s, date=s.get("published_at") or s.get("available_at")) for s in public["sources"]]
        cited = {s["id"]: s for s in sources}
        figures = []
        for source in result.get("sources", []):
            eid = source.get("id")
            if eid not in cited:
                continue
            scope = source.get("content_scope")
            if scope in ("official_document_excerpt", "official_filing_financials", "user_document_excerpt"):
                cited[eid]["document_scope"] = scope
            if scope in ("official_document_excerpt", "user_document_excerpt") and source.get("pdf_pages"):
                data = _verified_evidence_data(path.parent, source) or {}
                digest = data.get("document_sha256")
                if isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest):
                    pages = [{"doc_id": digest, "page": row["page"], "excerpt": row["excerpt"][:1400],
                              "warnings": [w[:360] for w in row.get("warnings", [])[:3] if isinstance(w, str)]}
                             for row in data.get("pdf_pages", [])[:4] if isinstance(row, dict)
                             and row.get("doc_id") == digest and type(row.get("page")) is int and row["page"] > 0
                             and isinstance(row.get("excerpt"), str)]
                    if pages:
                        cited[eid]["pdf_pages"] = pages
            if scope == "official_filing_financials" and source.get("tool") == "research_filing_financials":
                channel = {"PtData MCP · SEC EDGAR": "PtData MCP", "SEC EDGAR · companyfacts": "SEC EDGAR"}.get(source.get("provider"))
                if channel:
                    cited[eid]["filing_provider"] = channel
                day = _filing_day(source.get("filing_fact"), source.get("url"))
                if day:
                    cited[eid]["filed_on"] = day
            if scope == "provider_filing_directory" and source.get("tool") == "get_sec_filings":
                from early_winter.yahoo_mcp import periodic_filing_leads
                cited[eid]["document_scope"] = scope
                data = _verified_evidence_data(path.parent, source)
                if data:
                    for lead in periodic_filing_leads(data.get("filings", [])):
                        url = lead.get("sec_reference_url")
                        if isinstance(url, str) and _SEC_FILING_URL.fullmatch(url):
                            cited[eid].setdefault("filing_links", []).append({
                                "form": lead["form"], "filed_on": lead["filed_on"], "url": url})
            if scope == "official_document_excerpt":
                digest = _document_snapshot(path.parent, source)
                if digest:
                    cited[eid]["document_sha256"] = digest
            rows = source.get("financial_table_rows")
            if source.get("content_scope") == "official_document_excerpt" and isinstance(rows, list):
                extracts = [row for row in rows[:6] if isinstance(row, str) and 0 < len(row) <= 1400]
                if extracts:
                    cited[eid]["financial_table_rows"] = extracts
            if source.get("tool") != "research_filing_financials":
                continue
            presentation = _source_figures(source.get("filing_fact"), t)
            if presentation:
                cited[eid]["filing_label"] = presentation["label"]
                cited[eid]["filing_detail"] = presentation["detail"]
                figures.append(f"- **{presentation['label']}** ({eid})　{presentation['highlights']}")
        if figures:
            sections.append(t("### 財報數字", "### Filing figures") + "\n\n" + "\n".join(figures))
        if result.get("finance_records"):
            from .analyst_finance_report import section
            sections.append(section(result["finance_records"],t))
        if result.get("quality_checks"):
            from .analyst_finance_report import quality_section
            sections.append(quality_section(result["quality_checks"],t))
        if result.get("disputes"):
            from early_winter.analyst_disputes import summary as summarize_disputes
            sections.append(summarize_disputes(result["disputes"],t))
        prior_reviews = set()
        for review in result.get("company_reviews", []):
            # Saved single-reviewer reports predate the public analyst field.
            analyst = ANALYST_PROFILES.get(review.get("analyst", "buffett"), {}).get("name", "研究員")
            subject = review.get("subject") or review.get("ticker", "")
            if review["status"] == "abstained":
                label = t("保留判斷的原因", "Reason for abstaining")
            elif review.get("scope") == "market":
                label = t("市場研究視角", "Market perspective")
            else:
                label = t("公司質素評閱", "Company quality review")
            direction = {"bullish": t("看好", "Bullish"), "bearish": t("看淡", "Bearish"), "neutral": t("中性", "Neutral")}.get(review.get("signal"))
            horizon = review.get("horizon_days")
            terms = [direction] if direction else []
            if horizon and direction:
                terms.append(t(f"研究期 {horizon} 個交易日", f"{horizon} trading days"))
            context = f"（{'，'.join(terms)}）" if terms else ""
            rid = review.get("review_id")
            rid_label = f" · {rid}" if isinstance(rid, str) and re.fullmatch(r"R[1-9]\d*", rid) else ""
            lines = [f"**{subject} {label} · {analyst}{rid_label}**{context}　{review['reasoning']} （{'、'.join(review['evidence_ids'])}）"]
            if isinstance(review.get("reassessment_of"), str) and review["reassessment_of"] in prior_reviews:
                prior_id = review["reassessment_of"]
                new = ", ".join(eid for eid in review["evidence_ids"] if eid in review.get("new_evidence_ids", []))
                if new:
                    lines.append(t(f"重評 {prior_id} · 新引用 {new}", f"Reassessment of {prior_id} · Newly cited: {new}"))
            if rid_label:
                prior_reviews.add(rid)
            follow_up = _cited_follow_up(review.get("follow_up"), review["evidence_ids"])
            if follow_up:
                references = ", ".join(follow_up["evidence_ids"])
                lines.append(f"**{t('人物請 A1 補查', 'Question for A1')}**　{follow_up['question']} ({references})")
                lines.append(f"**{t('甚麼會令人物改判', 'What would change the assessment')}**　{follow_up['reconsider_if']}")
            sections.append("  \n".join(lines))
        gap_labels = {"insufficient_review_budget": t("本輪預算不足，未送出人物評閱。", "The budget was insufficient for this review."),
                      "calculation_unavailable": t("計算條件或樣本不足，未採用數值判斷。", "The calculation could not be verified from the supplied inputs."),
                      "calculation_mismatch": t("文字中的指標、單位或解讀未通過核對。","The reported figures, units or interpretation failed verification."),
                      "no_eligible_evidence": t("缺少截止時間前可用的來源。", "No eligible source was available by the cutoff."),
                      "analyst_abstained": t("資料不足以提出有引用的評閱。", "The evidence was insufficient for a cited assessment.")}
        for gap in result.get("analyst_gaps", []):
            analyst = ANALYST_PROFILES[gap["analyst"]]["name"]
            label = gap_labels.get(gap["reason"], t("此輪未取得可核對的評閱。", "No verifiable review was available."))
            sections.append(f"**{gap['subject']} · {analyst}**　{label}")
        # Keep each instrument, stance and its own conditions together for a
        # reader who continues this published analysis in Strategy Development.
        recommendations = [{key: item.get(key, "") for key in
                            ("instrument", "direction", "action", "reason", "entry_condition", "invalidation")}
                           for item in answer["recommendations"]]
        view.update(status="completed", summary=answer["summary"], markdown="\n\n".join(filter(None, sections)),
                    recommendations=recommendations,
                    evidence=sources, evidence_ids=[s["id"] for s in sources],
                    as_of=result.get("as_of") or artifact["as_of"])
    costs = view.get("costs", {})
    if local_model:
        view["markdown"] += t(f"\n\n本輪選用本機 {QWEN_MODEL}。雲端模型費用 US$0.00，本機推論共 {costs.get('requests', 0)} 次。",
                             f"\n\nThis task used the local {QWEN_MODEL} configuration. Cloud model charges were US$0.00 across {costs.get('requests', 0)} local requests.")
    elif "estimated_upper_usd" in costs:
        view["markdown"] += t(f"\n\n模型費用保守估算 US${costs['estimated_upper_usd']:.4f}，"
                             f"本輪上限 US${costs['max_usd']:.2f}，共 {costs['requests']} 次請求。",
                             f"\n\nEstimated model cost: up to US${costs['estimated_upper_usd']:.4f}. Budget: US${costs['max_usd']:.2f}. Requests: {costs['requests']}.")
        if costs.get("unknown_requests"):
            view["markdown"] += t(f" 其中 {costs['unknown_requests']} 次仍待供應商確認用量。", f" Usage for {costs['unknown_requests']} request(s) is awaiting provider confirmation.")
    elif costs.get("ledger_unavailable"):
        view["markdown"] += t("\n\n費用紀錄使用中，本輪實際用量待核對。", "\n\nThe cost ledger is busy. Final usage is pending reconciliation.")
    return view
