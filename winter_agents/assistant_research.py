"""Local decisions and evidence for one autonomous historical research task."""
import math
import re

from .output_language import wording


_DRAFT_ONLY = re.compile(r"(?:只(?:要|需|做)?|僅|仅).{0,6}(?:草[稿案]|研[報报]|比較公告)|(?:不要|不用|不必|別|别|暫不|暂不).{0,4}(?:回[測测]|驗證|验证)|draft only|only (?:a )?draft|no backtest|do not backtest", re.I)


def wants_validation(job):
    return (job["options"].get("autonomous_research") is True and not _DRAFT_ONLY.search(job["question"])
            and not job.get("routing",{}).get("ocr_draft_only"))


def validate_report(report):
    return (isinstance(report, dict) and report.get("revision_id")
            and (report.get("hypothesis") or {}).get("method") == "sector_relative_strength_v1")


def archived_passage(record, question, language):
    """Select facts from the exact visible archive version, without sending its content to a provider."""
    t = wording(language)
    detail = record.get("detail") or {}
    terms = []
    for pattern, keys in (
        (r"回撤|風險|风险|drawdown|risk", ("drawdown", "risk", "limit", "incomplete")),
        (r"收益|回報|回报|績效|表现|表現|return|performance", ("return", "profit", "nav")),
        (r"成本|佣金|滑[價点點]|cost|slippage|fee", ("cost", "commission", "slippage")),
        (r"期間|日期|時段|date|window", ("start", "end", "sessions", "as_of")),
    ):
        if re.search(pattern, question, re.I):
            terms.extend(keys)
    facts = []

    def visit(value, path):
        if len(facts) >= 12:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                visit(child, [*path, str(key)])
        elif isinstance(value, list):
            for i, child in enumerate(value[:20]):
                visit(child, [*path, str(i + 1)])
        elif path and terms and any(k in path[-1].lower() for k in terms) and isinstance(value, (float, int, str)):
            if not isinstance(value, str) or len(value) < 100:
                facts.append(" · ".join(path) + " = " + str(value))

    visit(detail, [])
    body = [str(record.get("summary") or detail.get("summary") or record["title"])[:1600], *facts]
    if terms and not facts:
        body.append(t("所選版本未提供這項指標的結構化數值。", "The selected version has no structured value for that measure."))
    return "\n\n".join(body)


def evidence_notes(references, department, artifact):
    """Bind primary citations and select local excerpts for a separately sourced addendum."""
    material = artifact.get("evidence") or []
    ids = set(artifact.get("evidence_ids") or [])
    cited_urls = {s["url"] for s in material if isinstance(s, dict) and s.get("url") and s.get("id") in ids}
    result = []
    quotes = 0
    focus = {"strategy": r"策略|訊號|因子|回測|returns?|backtest|strategy|factor|signal",
             "risk": r"風險|风险|回撤|敞口|風控|drawdown|risk|exposure|concentration",
             "execution": r"委託|委托|成交|滑[點点價价]|模擬|模拟|fills?|slippage|execution|paper trading"}
    for source in references:
        same_source = source["id"] in ids or (source.get("origin") in ("article_store", "research_archive")
                                               and source.get("url") in cited_urls)
        # Context belongs to the local reader. Never send private extracts to a provider
        # or copy them into a quantitative claim, public-issuer packet or archived run.
        row = {k: source[k] for k in ("id", "title", "origin", "locator", "version", "date", "url", "page",
               "offset", "length", "excerpt_sha256", "source_id", "note_id", "doc_id", "report_id", "file_id") if k in source}
        row.update(department=department, usage="cited" if same_source else "context")
        applicable = (department in ("research", "news") and source.get("origin") == "task_document") or (
            department in focus and re.search(focus[department], str(source.get("excerpt") or ""), re.I))
        if (not same_source and applicable and artifact.get("status") not in ("failed", "incomplete")
                and isinstance(source.get("excerpt"), str) and source["excerpt"].strip() and quotes < 3):
            row.update(usage="cited", purpose="local_source_excerpt")
            quotes += 1
        result.append(row)
    return result


def risk_review(backtest, language):
    """Recompute path risk in a different department from the original dated NAV."""
    t = wording(language)
    windows = [(name, backtest[name], backtest[name].get("metrics", {}).get("initial_cash", 100000.0))
               for name in ("train", "holdout", "full") if backtest.get(name)]
    windows.extend((name, book, float(backtest.get("initial_cash", 100000.0))) for name, book in
                   (backtest.get("strategies") or {}).items())
    checks = []
    for name, window, capital in windows:
        nav = window.get("nav") or []
        stored = window.get("metrics", {}).get("max_drawdown_pct")
        if not nav or type(stored) not in (int, float):
            continue
        peak = capital
        worst = 0.0
        previous = ""
        for point in nav:
            value = point.get("strategy", point.get("nav"))
            day = point.get("date")
            if (not isinstance(day, str) or day <= previous or type(value) not in (float, int)
                    or not math.isfinite(value) or value < 0):
                break
            peak = max(peak, value)
            worst = max(worst, (1 - value / peak) * 100)
            previous = day
        else:
            checks.append(dict(window=name, sessions=len(nav), recorded_pct=stored, independently_calculated_pct=worst,
                               matches=math.isclose(worst, stored, abs_tol=1e-6)))
    if not checks:
        status = "insufficient_evidence"
        summary = t("此歷史結果缺少可獨立重算的逐日淨值或回撤指標，已保留研究缺口。",
                    "The historical result lacks a dated NAV curve or drawdown metric for independent verification.")
    else:
        matches = all(check["matches"] for check in checks)
        status = "consistent" if matches else "discrepancy"
        summary = t("風控已按逐日淨值獨立重算最大回撤。", "Risk independently recalculated drawdown from dated NAV.") + " " + (
            t("與原回測相符。", "The figures agree.") if matches else t("與原回測有差異。", "The figures differ."))
    revision = backtest.get("revision_id") or backtest.get("id")
    evidence = [dict(id=backtest["id"], version=revision, title=backtest.get("title") or t("來源回測", "Source backtest"),
                     locator=backtest["id"], origin="department_calculation", department="risk", usage="cited")] if revision and backtest.get("id") else []
    return dict(type="historical_risk_review", title=t("歷史回撤獨立複核", "Independent historical drawdown review"),
                summary=summary, markdown=summary, status=status, checks=checks,
                evidence=evidence, department_references=evidence,
                source_backtest_id=backtest.get("id"), source_revision_id=backtest.get("revision_id"),
                as_of=backtest.get("as_of"), execution_authorized=False)


def scenario_risk(comparison, language):
    checks = []
    for row in comparison["scenarios"]:
        review = risk_review(dict(strategies=row["strategies"], initial_cash=comparison.get("initial_cash", 100000)), language)
        checks.extend(dict(item, scenario=row["name"]) for item in review["checks"])
    t = wording(language)
    text = t(f"風控從各情境的淨值序列獨立核對了 {len(checks)} 組回撤。", f"Risk independently checked {len(checks)} drawdowns from the scenario NAV paths.")
    return dict(type="historical_risk_review", source_backtest_id=comparison["id"], checks=checks, summary=text, markdown=text,
                execution_authorized=False, status=("consistent" if all(r["matches"] for r in checks) else "discrepancy") if checks else "insufficient_evidence")


def blend_stage(job, step, result):
    from . import blend_backtest, blend_risk_review, factor_idea_dialog, factor_idea_drafts
    language = job["options"].get("output_language", "zh-Hant")
    t = wording(language)
    if step == "strategy_draft":
        draft = factor_idea_dialog.reply(job["question"], language, autonomous=True)
        return dict(draft, status="ready") if draft.get("status") == "draft" else draft
    if step == "a3":
        draft_id = result["strategy_draft"]["draft_id"]
        receipt = factor_idea_drafts.authorize_research(draft_id, job["id"])
        stored = blend_backtest.run(draft_id)
        report = blend_backtest.load(stored["id"])
        windows = []
        lines = []
        for window in report["periods"]:
            for case, scenario in window["scenarios"].items():
                metrics = scenario["books"]["blend"]["metrics"]
                windows.append(dict(start=window["start"], end=window["end"], cost_case=case,
                                    return_pct=metrics["return_pct"], max_drawdown_pct=metrics["max_drawdown_pct"]))
                lines.append(f"{window['start']} – {window['end']} · {case} · " +
                             t("扣成本回報", "Net return") + f" {metrics['return_pct']:+.2f}% · " +
                             t("最大回撤", "Maximum drawdown") + f" {metrics['max_drawdown_pct']:.2f}%")
        title = t("多因子歷史回測", "Historical factor blend backtest")
        return dict(stored, type="blend_history", title=title, summary=title, markdown="\n\n".join([title, *lines]),
                    windows=windows, revision_id=stored["id"], historical_receipt_id=receipt["id"], research_only=True)
    review = blend_risk_review.review(result["a3"]["id"])
    worst = review.get("worst_drawdown_pct")
    summary = t("風控已核對多因子同版回測及成本情境。", "Risk verified the factor study and its cost scenarios.")
    if worst is not None:
        summary += " " + t("最差回撤", "Worst drawdown") + f" {worst:.2f}%."
    return dict(review, type="historical_risk_review", title=t("多因子風控複核", "Factor risk review"),
                summary=summary, markdown=summary, execution_authorized=False)
