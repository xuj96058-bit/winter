"""Access the installed two-disclosure Costco evaluation with a bounded, public-only transport."""
import json
import re
from pathlib import Path
from . import a1
from .output_language import wording


def dispatch(question):
    return (re.search(r"Costco|好市多|開市客|开市客", question, re.I)
            and re.search(r"驗收|验收|融合測試|融合测试|acceptance|workflow evaluation", question, re.I))


def viewing(question):
    return bool(re.search(r"查看|顯示|显示|已存|上次|紀錄|记录|讀取|show|last|saved|view", question, re.I))


def _completion(budget, model, key):
    from early_winter.workbench import chat, task_model
    from early_winter.workbench.research_api import provider_response_identity
    def complete(system, user, *, stage):
        payload = dict(model=model, instructions=system, input=user, store=False, service_tier="default", max_output_tokens=1800)
        if key in json.dumps(payload, ensure_ascii=False):
            raise ValueError("invalid_model_context")
        ident = budget.reserve(payload, stage)
        usage = None
        try:
            data = chat._post_json("https://api.openai.com/v1/responses", payload, {"Authorization":"Bearer "+key})
            _, mismatch = provider_response_identity(data, model, key)
            if mismatch:
                raise ValueError("provider_identity_mismatch")
            usage = chat._usage(data)
            answer = task_model._responses_result(data, set(), model)["text"]
        except Exception:
            budget.settle(ident, usage, failed=True)
            raise RuntimeError("evaluation_request_incomplete") from None
        budget.settle(ident, usage)
        return answer
    return complete


def _read_saved(directories, articles):
    paths = (path for directory in directories if directory.is_dir() for path in directory.glob("*.json"))
    for path in sorted(paths, key=lambda p:p.stat().st_mtime, reverse=True):
        try:
            if path.stat().st_size > 5_000_000:
                continue
            report = json.loads(path.read_text(encoding="utf-8"))
            if (report.get("status") in ("completed","partial") and report.get("run_id") == path.stem and
                len(report["questions"]) == 2 and all(
                    [(s["id"], s["url"], s["content"], s["published_at"]) for s in case["sources"]] ==
                    [(s["id"], s["url"], s["content"], s["published_at"]) for s in articles[:i+1]]
                    for i, case in enumerate(report["questions"]))):
                return report
        except (KeyError, TypeError, ValueError, OSError):
            continue
    return None


def run(job, data_root, key, progress):
    from early_winter.workbench import analyst_acceptance as native
    from early_winter.workbench.research_api import Budget
    from early_winter_news.event_analysis import _current_sources
    from .equity import _cutoff
    opts = job["options"]
    language = opts.get("output_language", "zh-Hant")
    t = wording(language)
    directory = Path(data_root)/"costco_acceptance"
    title = t("Costco 公告研究流程驗收", "Costco disclosure workflow evaluation")
    costs = dict(estimated_upper_usd=0, requests=0, unknown_requests=0)
    refs, rounds = [], []
    for i, (article, question) in enumerate(zip(native.ARTICLES, native.QUESTIONS, strict=True)):
        if _cutoff(article["published_at"]) > _cutoff(job["as_of"]):
            continue
        sources = _current_sources([dict(s, content_scope="provided_text", retrieved_at=s["published_at"]) for s in native.ARTICLES[:i+1]])
        source = next(s for s in sources if s["article_id"] == article["id"])
        refs.append(dict(id=article["id"], title=article["title"], date=article["published_at"], url=article["url"],
                         origin="department_calculation", department="research", usage="cited", locator=article["url"],
                         version=source["snapshot_hash"]))
        rounds.append(dict(number=i+1, question=question, as_of=article["published_at"], evidence_ids=[r["id"] for r in refs]))
    mode = job["routing"]["costco_mode"]
    status = "partial"
    report = None
    if len(rounds) == 2 and mode == "view":
        report = _read_saved((directory, native.REPORT_DIR), native.ARTICLES)
    elif len(rounds) == 2 and key and opts.get("allow_paid") and opts.get("max_usd", 0)>0 and mode == "run":
        model = opts.get("research_model", "gpt-6.1-sol")
        budget = Budget(directory/"budgets"/(job["id"]+".json"), max_usd=opts["max_usd"], max_requests=10)
        _, report = native.run_costco_acceptance(provider="openai", model=model, api_key=key, output_dir=directory,
            completion=_completion(budget, model, key), output_language=language,
            on_progress=lambda message:progress("costco_evaluation", message))
        costs = budget.summary()
    if report:
        status=report["status"]
        summary = t("已讀取兩輪同版公告驗收。", "The two-round evaluation used the exact saved disclosures.")
        for record, case in zip(rounds, report["questions"], strict=True):
            record.update(news=case["news"]["status"], baseline=case["baseline"]["status"], persona=case.get("persona_outcome"))
            record["baseline_answer"] = str(case["baseline"].get("answer",""))[:1600]
            brief = case["news"].get("brief") or {}
            record["news_summary"] = str(brief.get("summary") or brief.get("headline") or "")[:1600]
    elif len(rounds)<2:
        summary = t("此截止日尚未備齊兩次公告，已保留當時可核對的資料。", "Both disclosures were not available by the cutoff. The then-visible evidence is retained.")
    elif mode == "view":
        summary = t("尚未找到已保存的完整雙公告驗收紀錄。兩份公告的來源快照已核對。", "No saved evaluation against both disclosures was found. Both source snapshots were verified.")
    else:
        summary = t("已按公布時間重建兩輪輸入並核對原始公告快照。付費人物分析及新舊答案比較尚未完成。",
                    "Reconstructed the two dated inputs and verified their source snapshots. Paid persona analysis and the old/new answer comparison remain outstanding.")
    lines=[summary]
    for record in rounds:
        lines.append(f"{record['number']} · {record['as_of']} · {record['question']}")
        for label in ("news_summary","baseline_answer"):
            if record.get(label):
                lines.append(t("新聞流程", "News workflow") if label=="news_summary" else t("原始方法", "Original method"))
                lines.append(record[label])
    revision=a1._digest([rounds,refs,report.get("run_id") if report else None])
    return dict(type="costco_acceptance", id="COST-"+revision[:24], revision_id=revision, title=title, status=status,
                summary=summary, markdown="\n\n".join(lines), rounds=rounds, costs=costs, evidence=refs,
                evidence_ids=[r["id"] for r in refs], department_references=refs, output_language=language)
