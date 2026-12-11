"""Opt-in A1 acceptance case: the same dated public evidence for every reviewer."""
from datetime import datetime, timezone

from .output_language import wording


ACCEPTANCE_REQUEST = "請 A1 研究：逐位驗收 Winter 的 13 位人物分析師（英特爾 INTC）"
CASE_CUTOFF = "2026-11-01T00:00:00+00:00"
_QUESTION = (
    "英特爾晶圓代工的製程進展和最近一季業績，是否足以支持外部代工已形成可持續的盈利優勢？"
    "按你的分析方法用繁體中文回答，分開公司披露、你的推論和仍欠的證據。"
    "請在理由中以如 [E1] 的形式標注證據，寫出哪項後續觀察會改變判斷。"
)
_PANEL = (
    "buffett", "munger", "graham", "lynch", "druckenmiller", "damodaran", "ackman",
    "wood", "burry", "pabrai", "taleb", "fisher", "jhunjhunwala",
)
_SOURCES = (
    {
        "id": "E1", "title": "Intel Q3 2026 Form 10-Q · Intel Foundry 分部業績",
        "published_at": "2026-10-30",
        "url": "https://www.intc.com/filings-reports/all-sec-filings/content/0000050863-26-000191/intc-20260926.htm",
        "content": (
            "Intel 披露，2026 年第三季晶圓代工分部總收入約 67 億美元，集團內部分部間收入約 "
            "63 億美元。外部收入為 4.11 億美元，較去年同期增加 3.79 億美元，增量主要來自一份"
            "非經常性代工合約。分部營業虧損由上年同期 23.21 億收窄至 18.53 億美元。"
        ),
    },
    {
        "id": "E2", "title": "ASML · High NA EUV on Intel 18A",
        "published_at": "2026-07-15",
        "url": "https://www.investor.asml.com/news-releases/news-release-details/high-na-euv-reaches-new-readiness-milestone",
        "content": (
            "ASML 表示，在俄勒岡的 Intel 18A 製程上，部分晶片層完成 High NA EUV 雙重資格認證。"
            "英特爾已用這項技術量產自身 Core Ultra Series 3 的部分處理器。"
            "ASML 報告該部分出貨的良率與其 NXE 平台相當。"
        ),
    },
)


def run_analyst_acceptance(model, run, progress, *, output_language="zh-Hant", on_analyst_dispatch=None):
    """Submit each distinct authored persona at most once under the caller's job claim."""
    from early_winter.analyst_roster import ANALYST_PROFILES, review_with_analyst
    from early_winter.hedge_analyst import supported_abstention
    from early_winter.investment_agent_model import InvestmentAgentModelError
    from early_winter.workbench.research_api import BudgetExceeded, write_json

    t = wording(output_language)
    question = t(_QUESTION, "Do Intel Foundry’s process milestones and latest quarterly results support a sustainable external foundry profit advantage? Apply your own method. Distinguish company disclosures from inference and missing evidence. Cite evidence IDs such as [E1] and identify what would change your assessment.")
    sources = [dict(source, available_at=source["published_at"]) for source in _SOURCES]
    for source in sources:
        write_json(run / "evidence" / (source["id"] + ".json"), source)
    packet = {"ticker": "INTC", "question": question, "as_of": CASE_CUTOFF, "sources": sources}
    reviews, receipts = [], []
    for analyst in _PANEL:
        before = model.budget.summary()
        if before["unknown_requests"]:
            break
        record = {"analyst": analyst}

        def complete(system, user, *, stage):
            record["stage"] = stage
            request = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                       "tools": [], "tool_choice": "none"}
            if not model.request_budget(**request)["affordable"]:
                record["transport_error"] = "budget_limit"
                raise BudgetExceeded("panel_budget")
            try:
                if not record.get("dispatched"):
                    if on_analyst_dispatch is not None:
                        on_analyst_dispatch(analyst)
                    else:
                        name = ANALYST_PROFILES[analyst]["name"]
                        progress(t(f"投資分析經理 → {name} 風格分析師，評閱英特爾。",
                                   f"Investment analysis manager → {name}-style analyst to review Intel."))
                    record["dispatched"] = True
                response = model(**request)
            except InvestmentAgentModelError as exc:
                record["transport_error"] = exc.code
                raise
            record["request_id"] = response["request_id"]
            return response["text"]

        kwargs = {"output_language": "en"} if output_language == "en" else {}
        review = review_with_analyst(analyst, packet, completion=complete, model=model.model, **kwargs)
        after = model.budget.summary()
        submitted = after["requests"] - before["requests"]
        valid = bool(submitted and not after["unknown_requests"]
                     and (review["status"] == "reviewed" or supported_abstention(review)))
        review.update(ticker="INTC", subject="INTC", scope="company", question=question)
        record.update(submitted=submitted, accepted=valid, status=review["status"],
                      reason=record.get("transport_error", review["reason"]),
                      input_tokens=after["input_tokens"] - before["input_tokens"],
                      output_tokens=after["output_tokens"] - before["output_tokens"],
                      unknown=bool(after["unknown_requests"]),
                      estimated_upper_usd=after["estimated_upper_usd"] - before["estimated_upper_usd"])
        if review.get("validation_error"):
            record["validation_error"] = review["validation_error"]
        reviews.append(review)
        receipts.append(record)
        write_json(run / "analysts" / (analyst + ".json"), {"review": review, "request": record})
        if not submitted or after["unknown_requests"]:
            break

    for analyst in _PANEL[len(receipts):]:
        receipts.append({"analyst": analyst, "submitted": 0, "accepted": False, "status": "not_submitted",
                         "reason": "previous_request_or_budget", "estimated_upper_usd": 0})
    accepted = sum(row["accepted"] for row in receipts)
    submitted = sum(row["submitted"] for row in receipts)
    summary = t(f"英特爾人物驗收已送出 {submitted}/13 次模型請求，{accepted}/13 位交付了有引用的研判或保留理由。",
                f"The Intel analyst panel submitted {submitted}/13 requests. {accepted}/13 reviewers delivered a cited assessment or a supported reason for abstaining.")
    lines = [t("| 人物 | 驗收結果 | 本機費用估算（美元） |", "| Analyst | Result | Estimated cost (USD) |"), "|---|---|---:|"]
    for row in receipts:
        if row.get("unknown"):
            outcome = t("用量待確認", "Usage pending")
        elif not row["submitted"]:
            outcome = t("尚未送出", "Not submitted")
        elif row["accepted"]:
            outcome = t("有據保留", "Supported abstention") if row["status"] == "abstained" else t("有據研判", "Supported assessment")
        else:
            outcome = t("未通過：", "Not accepted: ") + row.get("validation_error", row["reason"])
        lines.append(f"| {ANALYST_PROFILES[row['analyst']]['name']} | {outcome} | {row['estimated_upper_usd']:.4f} |")
    table = "\n".join(lines)
    result = {
        "status": "completed" if accepted == len(_PANEL) else "incomplete",
        "as_of": CASE_CUTOFF, "completed_at": datetime.now(timezone.utc).isoformat(),
        "question": ACCEPTANCE_REQUEST, "output_language": output_language, "sources": sources, "knowledge_receipts": [],
        "company_reviews": reviews, "analyst_requests": receipts,
        "answer": {"summary": summary, "scope": t("英特爾晶圓代工 · 固定公開資料", "Intel Foundry · fixed public evidence"),
                   "horizon": t("截至 2026-11-01 UTC", "As of 2026-11-01 UTC"), "recommendations": [], "no_opportunity_reason": table},
    }
    if result["status"] == "incomplete":
        # The normal A1 incomplete projection publishes only its public reason.
        findings = [f"**{ANALYST_PROFILES[review['analyst']]['name']}**　{review['reasoning']}"
                    for review, row in zip(reviews, receipts) if row["accepted"]]
        refs = [f"[{s['id']} · {s['title']}]({s['url']})" for s in sources]
        result["reason"] = "\n\n".join([summary, table, *findings, *refs])
    write_json(run / "result.json", result)
