"""Two public Costco disclosures, replayed with the installed news and analyst workflow."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from uuid import uuid4


REPORT_DIR = Path(__file__).resolve().parents[3] / ".local" / "analyst_acceptance"
BASELINE_COMMIT = "dd982fc5aa340e736c609e54d88d665fc615e727"

ARTICLES = (
    {"id": "cost-2024-07-10-8k", "published_at": "2024-07-10T20:19:12Z",
     "title": "Costco 公布美國及加拿大會員年費調整", "publisher": "Costco Wholesale Corporation，SEC 8-K 附件 99.1",
     "url": "https://www.sec.gov/Archives/edgar/data/909832/000090983224000036/costex9918-k71024.htm",
     "content": "Costco Wholesale Corporation (NASDAQ: COST) 宣布調整會員費。自 2024 年 9 月 1 日起，"
                "美國及加拿大 Gold Star、Business 和額外商業會員的年費由 60 美元調至 65 美元，"
                "Executive 會員年費由 120 美元調至 130 美元，年度 2% 回贈上限亦由 1,000 美元增至 1,250 美元。"
                "公司估計調整涉及約 5,200 萬個會籍，其中略多於一半為 Executive。"},
    {"id": "cost-2024-12-18-10q", "published_at": "2024-12-18T23:09:53Z",
     "title": "Costco 首季會員費收入及續約率", "publisher": "Costco Wholesale Corporation，SEC 10-Q",
     "url": "https://www.sec.gov/Archives/edgar/data/909832/000090983224000079/cost-20241124.htm",
     "content": "Costco Wholesale Corporation (NASDAQ: COST) 向 SEC 提交截至 2024 年 11 月 24 日的季度報告。"
                "會員費收入為 11.66 億美元，上年同期為 10.82 億美元，按年升 8%。公司稱主要原因為新增會員及升級至 "
                "Executive 會員。會員費按一年會員期平均確認，9 月調高會費對本季影響不重大。期末美加續約率 92.8%，"
                "全球 90.4%；這是滯後指標，統計申報期結束前 7 至 18 個月期間的續約，並排除商業會員的附屬會員。"},
)
QUESTIONS = (
    "根據當時的收費公告，Costco Wholesale Corporation (NASDAQ: COST) 的定價能力有多強？"
    "哪些已獲證實？哪些會員續約、盈利或現金流假設仍需證據？",
    "Costco Wholesale Corporation (NASDAQ: COST) 的首份加價後季報如何改變你對其定價能力的判斷？"
    "解釋會員費收入增長的來源、會計確認與續約率的時間範圍，回顧第一輪判斷。",
)
_STAGES = {
    "planning": ("擬定新聞研究問題", "Planning the research question"),
    "buffett_review": ("上游人物分析", "Analysing the persona's view"),
    "writing": ("撰寫新聞報告", "Writing the news report"),
    "reviewing": ("覆核新聞報告", "Reviewing the news report"),
    "legacy_skill": ("舊 Skill 獨立作答", "Running the original skill"),
}
_PERSONA_OUTCOMES = {
    "reviewed": ("已提出有來源的判斷", "Provided a sourced assessment"),
    "supported_abstention": ("有來源地棄權", "Abstained with supporting sources"),
    "abstained": ("棄權，未保留有引用的理由", "Abstained without a recorded source-backed explanation"),
    "not_called": ("未調用", "Not called"),
    "failed": ("人物調用失敗", "Persona request failed"),
    "unrecorded": ("人物回覆尚未獲流程確認", "Persona response unconfirmed"),
}


def _persona_outcome(case):
    from ..hedge_analyst import supported_abstention

    receipt = case.get("news", {}).get("metadata", {}).get("persona_review") or {}
    status = receipt.get("status")
    if supported_abstention(receipt):
        return "supported_abstention"
    calls = [call for call in case.get("calls", []) if call.get("stage") == "buffett_review"]
    if status == "failed" or any(call.get("status") == "failed" for call in calls):
        return "failed"
    if status == "reviewed":
        return "reviewed"
    if status == "abstained" and (calls or receipt.get("reason") == "analyst_abstained"):
        return "abstained"
    return "unrecorded" if calls else "not_called"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _error(exc):
    result = {"type": type(exc).__name__}
    for key in ("reason", "status_code"):
        value = getattr(exc, key, None)
        if isinstance(value, int) or isinstance(value, str) and re.fullmatch(r"[a-z_]{1,60}", value):
            result[key] = value
    return result


def run_costco_acceptance(*, provider, model, api_key, output_dir=None, completion=None, on_progress=None, output_language="zh-Hant"):
    """Return (local JSON path, report). Inject only the transport for an offline test."""
    from early_winter_news.analysis_errors import ModelResponseError
    from early_winter_news.event_analysis import analyze_event
    from early_winter_news.event_store import EventStore
    from early_winter_news.workbench import _complete
    from ..investment_skills import load_buffett_benchmark
    from .providers import validate_provider_model

    from ..weekly_language import language_text
    localize = language_text(output_language)
    model = validate_provider_model(provider, model)
    if not isinstance(api_key, str) or not api_key.strip():
        raise ValueError("missing_key")
    benchmark = load_buffett_benchmark()
    run_id = str(uuid4())
    path = (Path(output_dir) if output_dir else REPORT_DIR) / f"{run_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    report = {"output_language": output_language, "run_id": run_id, "started_at": _now(), "status": "running", "provider": provider,
              "model": model, "transport": "injected" if completion else "configured_provider",
              "call_limit": 10, "call_count": 0, "baseline_skill_commit": BASELINE_COMMIT,
              "baseline_skill_sha256": benchmark["instructions_sha256"],
              "comparison": localize("舊巴菲特 Skill 獨立作答，對照新聞規劃、人物分析、撰稿、覆核的完整流程。"
                            "輸入同一組公開資料，流程差異也可能影響答案。",
                            "The original Buffett skill and the news workflow answer from the same public evidence. "
                            "The news workflow also plans, consults a specialist, writes and reviews its answer."),
              "questions": []}

    def save():
        serialized = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
        if api_key and api_key in serialized:
            serialized = serialized.replace(api_key, "[redacted]")
        temporary = path.with_suffix(".tmp")
        temporary.write_text(serialized, encoding="utf-8")
        temporary.replace(path)

    save()
    with EventStore(":memory:") as store:
        event_id = store.create_event(localize("Costco 會員費與定價能力", "Costco membership fees and pricing power"))["id"]
        previous_baseline = None
        for number, question in enumerate(QUESTIONS, 1):
            articles = [dict(item, content_scope="provided_text", retrieved_at=item["published_at"])
                        for item in ARTICLES[:number]]
            cutoff = articles[-1]["published_at"]
            case = {"number": number, "question": question, "as_of": cutoff, "sources": articles,
                    "news": {"status": "pending"}, "baseline": {"status": "pending"}, "calls": []}
            report["questions"].append(case)
            save()
            if "transport_error" in report:
                skipped = {"status": "skipped", "reason": "provider_unavailable"}
                case.update(news=skipped, baseline=skipped)
                save()
                continue

            def request(system, user, *, stage):
                if "transport_error" in report:
                    raise RuntimeError("provider_unavailable")
                if report["call_count"] >= report["call_limit"]:
                    raise RuntimeError("model_call_limit")
                report["call_count"] += 1
                call = {"index": report["call_count"], "stage": stage, "status": "started", "at": _now()}
                case["calls"].append(call)
                save()
                if on_progress:
                    step = localize(*_STAGES.get(stage, (stage, stage)))
                    on_progress(localize(f"第 {number} 題 · {step} · 第 {call['index']} 次模型請求",
                                   f"Question {number} · {step} · Model request {call['index']}"))
                try:
                    answer = (completion(system, user, stage=stage) if completion else
                              _complete(system, user, provider=provider, model=model, api_key=api_key))
                except Exception as exc:
                    error = _error(exc)
                    call.update(status="failed", error=error, finished_at=_now())
                    if not isinstance(exc, ModelResponseError):
                        report["transport_error"] = error
                    save()
                    raise
                call.update(status="returned", finished_at=_now())
                save()
                return answer

            try:
                revision = analyze_event(articles, topic=question, event_id=event_id, store=store, provider=provider,
                                         model=model, api_key=api_key, as_of=cutoff, persona_enabled=True,
                                         search_enabled=False, completion=request,
                                         **({"output_language": output_language} if output_language == "en" else {}))
                meta = {key: revision["metadata"][key] for key in
                        ("api_call_count", "review_status", "review_findings", "validation_warnings", "persona_review")
                        if key in revision["metadata"]}
                case["news"] = {"status": "completed", "event_id": revision["event_id"], "version": revision["version"],
                                "brief": revision["brief"], "metadata": meta,
                                "sources": [{k: source.get(k) for k in ("id", "article_id", "url", "snapshot_hash")}
                                            for source in revision["sources"]]}
            except Exception as exc:
                case["news"] = {"status": "failed", "error": report.get("transport_error", _error(exc))}
            save()
            if "transport_error" in report:
                case["baseline"] = {"status": "skipped", "reason": "provider_unavailable"}
                save()
                continue
            try:
                system = benchmark["instructions"] + localize(
                    "\n用繁體中文回答同一題。只能參考封存資料，引用 S 編號。輸出 JSON object，包含 answer 及 evidence_ids。",
                    "\nAnswer in English using only the archived evidence. Cite S identifiers and return a JSON "
                    "object containing answer and evidence_ids.")
                supplied = [{"id": f"S{i}", "title": row["title"], "url": row["url"], "content": row["content"],
                             "published_at": row["published_at"]} for i, row in enumerate(articles, 1)]
                user = json.dumps({"question": question, "as_of": cutoff, "sources": supplied,
                                   "prior_answer": previous_baseline}, ensure_ascii=False)
                raw = request(system, user, stage="legacy_skill")
                reply = json.loads(raw) if isinstance(raw, str) else raw
                if not isinstance(reply, dict) or not isinstance(reply.get("answer"), str) or not reply["answer"].strip():
                    raise ValueError("invalid_baseline")
                ids = reply.get("evidence_ids")
                if not isinstance(ids, list) or not ids or any(i not in [r["id"] for r in supplied] for i in ids):
                    raise ValueError("invalid_baseline_evidence")
                previous_baseline = {"answer": reply["answer"], "evidence_ids": ids}
                case["baseline"] = {"status": "completed", **previous_baseline}
            except Exception as exc:
                case["baseline"] = {"status": "failed", "error": _error(exc)}
            save()
    for case in report["questions"]:
        case["persona_outcome"] = _persona_outcome(case)
    complete = all(q["baseline"]["status"] == "completed" and q["news"]["status"] == "completed"
                   and q["news"]["metadata"].get("review_status") not in {"failed", "pending"}
                   for q in report["questions"])
    report.update(finished_at=_now(), status="completed" if complete else "partial")
    save()
    return path, report


def render_costco_acceptance(provider, model, key, valid, *, context="settings"):
    import streamlit as st
    from .i18n import output_language, tr

    with st.expander(tr("Costco 公告 · 公司研究融合驗收", "Costco disclosures · Research workflow evaluation"), expanded=False):
        st.caption(tr("用兩次 Costco 公開披露比較舊 Skill 的獨立答案與融合後的新聞流程。使用目前連線，最多 10 次模型請求。", "Compare the original research skill with the integrated news workflow on two Costco disclosures. This uses the current connection for up to 10 model requests."))
        if st.button(tr("用 Costco 公告測試融合", "Test the workflow on Costco disclosures"), key=f"winter_costco_{context}_start", disabled=not (valid and key)):
            progress = st.empty()
            try:
                path, _ = run_costco_acceptance(provider=provider, model=model, api_key=key, on_progress=progress.info,
                                                output_language=output_language())
            except OSError:
                st.error(tr("無法儲存驗收檔案。請檢查本機資料目錄的寫入權限。", "Could not save the evaluation. Check write access to the local data directory."))
            else:
                st.session_state[f"winter_costco_{context}_record"] = path
            finally:
                progress.empty()
        files = sorted(REPORT_DIR.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)
        if not files:
            return
        selected = st.selectbox(tr("本機驗收紀錄", "Local evaluation records"), files, format_func=lambda path: path.stem,
                                key=f"winter_costco_{context}_record")
        try:
            report = json.loads(selected.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            st.warning(tr("無法讀取這次驗收紀錄。", "Could not read this evaluation record."))
            return
        state = {"completed": tr("已完成", "completed"), "partial": tr("部分完成", "partially completed"), "running": tr("進行中", "in progress")}.get(report.get("status"), tr("未知", "unknown"))
        st.write(tr(f"作答流程{state} · {report.get('model', '')} · {report.get('call_count', 0)} 次模型請求", f"Evaluation {state} · {report.get('model', '')} · {report.get('call_count', 0)} model requests"))
        st.caption(str(selected))
        for case in report.get("questions", []):
            st.markdown(tr(f"**第 {case['number']} 題**　{case['question']}", f"**Question {case['number']}**　{case['question']}"))
            baseline, news = case["baseline"], case["news"]
            st.write(tr("舊 Skill", "Original skill"), baseline.get("answer") or baseline.get("error") or baseline["status"])
            summary = news.get("brief", {}).get("summary", {})
            st.write(tr("融合後新聞結論", "Integrated news conclusion"), summary.get("text") or news.get("error") or news["status"])
            receipt = news.get("metadata", {}).get("persona_review") or {}
            st.write(tr("人物評閱", "Persona review"), tr(*_PERSONA_OUTCOMES[_persona_outcome(case)]))
            if receipt.get("reasoning"):
                st.write(receipt["reasoning"])
                st.caption(tr("引用　", "Citations: ") + "、".join(receipt.get("evidence_ids", [])))
        st.download_button(tr("下載完整驗收 JSON", "Download complete evaluation JSON"), json.dumps(report, ensure_ascii=False, indent=2),
                           file_name=selected.name, mime="application/json", key=f"winter_costco_{context}_download")
