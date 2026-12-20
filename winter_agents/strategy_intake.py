"""Local historical strategy intake. Neither PDF bytes nor extracted prose enter a model request."""
import json
import re
from datetime import date

from . import assistant_research, strategy_drafts
from .output_language import wording

_DOC = re.compile(r"附件|[論论]文|文件|[這这該该]份|PDF|[頁页]|attachment|\bpaper\b|\bdocument\b", re.I)
_INTENT = re.compile(r"回[測测]|[驗验][證证].{0,8}策略|(?:建立|生成|提取|設計|设计|擬定|拟定|轉成|转成|寫成|写成).{0,12}策略|策略草[稿案]|back[- ]?test|(?:derive|extract|generate|design|build|draft).{0,20}strateg", re.I)
_SETTING = re.compile(r"止[蝕蚀損损盈賺赚]|停[損损利]|[倉仓]位|本金|[資资]金|[樣样]本外|[基標标][準准]|佣金|[滑][價价點点]|費用|回[測测](?:期間|日期|區間)|最多持|slippage|benchmark|initial cash|stop.loss|take.profit|commission|holdout", re.I)
_EDIT = re.compile(r"^(?:請|请|幫我|帮我|再|另外|將|把|可否|改用|，|\s)*(?:改|增加|加入|加上|加|換|换|調|调|用|調整|调整|重跑|重測|update|change|add|use|rerun)", re.I)
_FRESH = re.compile(r"新策略|另一個|另一套|重新設計|新任務|new strategy", re.I)
_READ = re.compile(r"摘要|總結|总结|概括|翻譯|翻译|解釋|解释|summari[sz]e|translate|explain", re.I)
_RULE = re.compile(r"買入|买入|賣出|卖出|[進进出入]場|均[線线綫]|上穿|下穿|金叉|死叉|[突跌]破|RSI|MACD|\b(?:buy|sell|exit|crosses|entry|breakout|sma|ema)\b", re.I)
_FACTOR = re.compile(r"(?:動能|动能|动量|動量|低波|高波|[短期]反[轉转]|52\s*[週周]|qlib158_|alpha101_|academic_|gtja191_)", re.I)
_CHOICE = re.compile(r"(?:[選选取持]|前|top)\s*(?:前)?\s*[0-9一二三四五六七八九十]|因子|板[塊块]|行[業业]\s*ETF", re.I)
_DESIGN = re.compile(r"(?:設計|设计|生成|建立|提出|想要|幫我做|帮我做|幫我寫|帮我写|create|design|generate|build).{0,50}(?:策略|strategy)", re.I)
_STYLES = (
    (r"(?:rsi\s*)?(?:均值回[歸归]|超[賣卖]反[彈弹]|低買高賣|逢低買入|mean[- ]reversion)|rsi",
     "rsi(close, 14) < 30", "rsi(close, 14) > 70"),
    (r"(?:價格|高位|新高|區間)?突破|breakout",
     "close > lag(highest(high, 20), 1)", "close < lag(lowest(low, 10), 1)"),
    (r"(?:雙|移動平均|簡單移動平均)?均線(?:交叉)?|移動平均線|趨勢跟[隨踪]|順勢|趨勢|trend[- ]following|moving average(?: crossover)?",
     "cross_above(sma(close, 5), sma(close, 20))", "cross_below(sma(close, 5), sma(close, 20))"),
)


def _propose(question, language):
    """Generate a starting hypothesis only on explicit design requests with no omitted clauses."""
    from . import strategy_instructions, strategy_rules
    if not _DESIGN.search(question):
        return None
    rest, settings, issues = strategy_instructions.extract_settings(question)
    if issues:
        return None
    symbols = set(strategy_rules.available_symbols())
    found = {m[1].upper() for m in strategy_rules._SYMBOL.finditer(rest)
             if strategy_rules._traded_symbol(m, symbols)}
    if len(found) != 1:
        return None
    symbol, = found
    rest = strategy_rules._SYMBOL.sub(lambda m: " " if m[1].upper() == symbol else m[0], rest)
    rest = re.sub(r"(?:請|幫我|為我|給我|幫忙|設計|生成|建立|提出|想要|使用|一個|一套|一隻|一種|"
                  r"歷史|並|再|然後|進行|自動|回測|交易|策略|只做多|不加槓桿|用|做|寫|的|為|"
                  r"\b(?:please|create|generate|design|build|me|a|for|on|using|a strategy|strategy|and|backtest|long only)\b|"
                  r"[\s,、。;.!:])", " ", rest)
    style = " ".join(rest.split())
    for pattern, entry, exit_rule in _STYLES:
        if not re.fullmatch(pattern, style) and not re.fullmatch(pattern, style.replace(" ", "")):
            continue
        spec = dict(strategy_rules._DEFAULT, symbol=symbol, entry=dict(kind="expression", expr=entry),
                    exit=dict(kind="expression", expr=exit_rule))
        spec.update(settings)
        spec = strategy_rules.validate_spec(spec)
        return dict(status="ready", spec=spec, partial=spec, proposal=True, message=strategy_rules.describe_spec(spec, language))
    return None


def pdf_request(question, *, attached=False):
    if _READ.search(question) and not re.search(
            r"(?:再|並|并|然[後后]|且|and (?:then )?).{0,12}(?:回[測测]|backtest)", question, re.I):
        return False
    return bool(_INTENT.search(question) or re.search(r"只要草[稿案]|draft only|only a draft", question, re.I)
                or (attached and (_SETTING.search(question) or _RULE.search(question)
                                  or re.search(r"\d\s*[頁页]|\b(?:pages?\s|pp?\.)|20\d\d[-/年]", question, re.I))))


def dispatch(db, cid, question, route, options, cutoff, *, blocked=False):
    """Pin the immutable source and parent draft at submission, before resolving external tools."""
    from .strategy_document import _OCR_CHECK
    from .strategy_instructions import wants_compiler
    if route not in ("auto", "a3") or blocked or any(options.get(k) for k in (
            "report_id", "report_job_id", "confirm_draft_id", "continue_archive_id", "research_mode")):
        return None
    if not options.get("autonomous_research") and not options.get("strategy_pdf"):
        return None
    if any(k in options for k in ("rule_spec", "spec", "entry", "exit", "draft_job_id", "confirmed", "rule_hash")):
        return None
    doc_id = options.get("strategy_pdf")
    document = bool(doc_id or (_DOC.search(question) and pdf_request(question)))
    if not document and (_READ.search(question) or re.search(r"為什麼|為甚麼|为什么|[？?]\s*$|^(?:what|why|how)\b", question, re.I)):
        return None
    parent_id = options.get("continue_result_id")
    row = db.execute("""SELECT id,as_of,routing,json_extract(result,'$.strategy_draft.status') AS state,
                        json_extract(result,'$.strategy_draft.spec.symbol') AS ticker,
                        json_extract(result,'$.strategy_draft.ocr_pending') AS ocr_pending,
                        json_extract(result,'$.strategy_draft.ocr_draft_only') AS ocr_draft_only,
                        json_extract(result,'$.strategy_draft.document.doc_id') AS doc
                        FROM jobs WHERE conversation_id=? AND (? IS NULL OR id=?) ORDER BY rowid DESC LIMIT 1""",
                     (cid, parent_id, parent_id)).fetchone()
    prior = json.loads(row["routing"] or "{}") if row else {}
    active = row and prior.get("intent") == "strategy_draft" and not any(prior.get(k) for k in (
        "visual_source_job_id",
        "portfolio_preset", "scenario_comparison", "report_revision_id", "report_reference"))
    acknowledge = not doc_id and _OCR_CHECK.fullmatch(question.strip(" ,，。;；\t\n.!！"))
    if acknowledge and not (active and prior.get("use_document") and row["state"] == "clarify"
                            and row["ocr_pending"] and row["doc"]):
        raise ValueError("目前沒有待核對的 OCR 策略，請先指定 PDF 及回測條件。")
    edit = bool(active and not doc_id and not _FRESH.search(question) and (
        acknowledge or
        (_SETTING.search(question) and not _RULE.search(question)) or
        (prior.get("local_strategy") and (
            (_EDIT.search(question) and not (_RULE.search(question) and _INTENT.search(question))) or
            (row["state"] == "clarify" and re.fullmatch(r"(?:(?:標的|代號|交易標的|ticker|symbol)\s*)?[A-Za-z]{1,6}[。.!]?", question, re.I)) or
            (prior.get("use_document") and re.search(r"\d\s*[頁页]|\b(?:pages?\s|pp?\.)", question, re.I))))))
    if edit and prior.get("use_document"):
        doc_id = row["doc"] or prior.get("document_id")
        document = True
    factor = bool(_FACTOR.search(question) and _CHOICE.search(question))
    if not document and not edit:
        if factor:
            if not (_SETTING.search(question) or re.search(r"20\d\d[-年/至到]", question)):
                return None  # Preserve the native multi-period blend workflow.
        elif not (_DESIGN.search(question) and any(re.search(p, question, re.I) for p, *_ in _STYLES)
                  or wants_compiler(question) and (_INTENT.search(question) or _RULE.search(question))):
            return None
    if cutoff and date.fromisoformat(cutoff).isoformat() != cutoff:
        raise ValueError("回測截止日期請使用 YYYY-MM-DD。")
    latest = strategy_drafts.latest(db, cid)
    return dict(source="rule", intent="strategy_draft", local_strategy=True,
                use_document=document, document_id=doc_id, report_reference=False,
                revision=int(latest["revision"] or 0) + 1 if latest else 1,
                previous_draft_id=row["id"] if edit else None,
                **(dict(ocr_ack=True, ocr_draft_only=bool(row["ocr_draft_only"])) if acknowledge else {}),
                as_of=cutoff or (row["as_of"] if edit else None))


def _citation(doc, t):
    pages = ", ".join(map(str, doc["pages"]))
    title = re.sub(r"[^ \w.\-()一-鿿]", "_", doc["title"])[:120]
    return t(f"規則來源　{title} · 第 {pages} 頁 · {doc['doc_id'][:12]}",
             f"Rule source　{title} · pp. {pages} · {doc['doc_id'][:12]}")


def prepare(job, previous, store):
    from . import strategy_document, strategy_instructions
    language = job["options"].get("output_language", "zh-Hant")
    t = wording(language)
    routing, question = job["routing"], job["question"]
    version = routing["revision"]
    doc, source, pending = None, "", {}
    auto = assistant_research.wants_validation(job)
    try:
        if routing.get("use_document"):
            if not store:
                raise ValueError(t("無法存取本題附件，請在助手對話中重新上傳 PDF。", "Reattach this PDF in Assistant chat."))
            requested = question
            expected = None
            if routing.get("ocr_ack"):
                if not (previous and previous.get("ocr_pending") and previous.get("ocr_fingerprint")
                        and previous.get("document", {}).get("doc_id") == routing["document_id"]):
                    raise ValueError("找不到待確認的 OCR 版本，請重新指定文件。")
                # Reconstruct the user's original settings and selected pages.
                # No OCR content is interpreted as a user-supplied override.
                expected = previous["ocr_fingerprint"]
                question = previous["reader_text"]
                requested = question + " 已核對 OCR"
                previous = None
            elif previous and previous.get("document"):
                if re.search(r"\d\s*[頁页]|\b(?:pages?\s|pp?\.)", question, re.I):
                    previous = None
                else:
                    requested += " " + " ".join(f"第 {n} 頁" for n in previous["document"]["pages"])
            from .lab_document import analyze
            extracted = analyze(store, job["conversation_id"], routing.get("document_id"), requested)
            doc = {key: extracted[key] for key in ("doc_id", "pages", "title")}
            if expected and expected != extracted.get("ocr_fingerprint"):
                raise ValueError("OCR 辨識內容已變更，請重新送出原來的要求並核對新版本。")
            if extracted["requires_review"]:
                if extracted["ocr_pending"]:
                    pending = dict(ocr_pending=True, ocr_draft_only=not auto,
                                   ocr_fingerprint=extracted["ocr_fingerprint"])
                raise ValueError(extracted["markdown"])
            if auto and extracted["formulas"]:
                return dict(type="lab_draft",status="ready",lab_document=extracted,lab_question=question,
                            summary="已抽取文件公式，交由量化開發及風控核對。",
                            markdown=extracted["markdown"],execution_authorized=False)
            source = extracted["text"]
            question = re.sub(re.escape(doc["title"]), "PDF", strategy_document.strip_page_request(question), flags=re.I)
        rules = source or question
        if (previous and previous.get("rotation")) or (_FACTOR.search(rules) and _CHOICE.search(rules) and not _RULE.search(rules)):
            from . import strategy_rotation
            draft = strategy_rotation.compile_rotation(question, source, language, job["as_of"], previous)
        else:
            draft = None if source or previous else _propose(question, language)
            if not draft:
                draft = strategy_instructions.compile_request(question, source_text=source, previous=previous,
                                                               output_language=language)
                if previous and previous.get("proposal"):
                    draft["proposal"] = True
        if draft.get("status") == "ready" and not draft.get("rotation"):
            from .strategy_rules import validate_spec, describe_spec
            spec = validate_spec(draft["spec"])
            if spec.get("end_date", "") > job["as_of"]:
                raise ValueError(t(f"指定結束日超過本題資料截止日 {job['as_of']}，請調整日期。",
                                   f"End date exceeds the task cutoff {job['as_of']}."))
            draft["spec"] = spec
            if auto:
                draft["message"] = describe_spec(spec, language).rsplit("\n\n", 1)[0]
    except ValueError as exc:
        draft = dict(status="clarify", spec=None, partial={}, message=str(exc), **pending)
    body = draft["message"]
    if draft.get("proposal"):
        body = t("以下買賣條件由 Winter 按你選的策略類型提出，參數沒有經過最佳化。",
                 "Winter proposed these entry and exit rules for your requested style. Parameters are unoptimized.") + "\n\n" + body
    if doc:
        body = _citation(doc, t) + "\n\n" + body
        draft["document"] = doc
    if auto and draft["status"] == "ready":
        body += "\n\n" + t("這次只執行歷史回測及風控覆核，不會下單。", "Historical simulation and risk review only. No orders.")
    elif draft["status"] != "ready":
        body += "\n\n" + t("未執行回測。請補充條件或指定單一策略所在的頁碼。" if routing.get("use_document") else
                            "未執行回測。請補充或改寫條件。", "Backtest paused. Clarify the conditions or select a single strategy.")
    title = t(f"策略草案 v{version}", f"Strategy draft v{version}")
    return dict(draft, type="strategy_draft", draft_job_id=job["id"], revision=version,
                draft_source="local_document" if doc else "local_rules", previous_draft_id=routing.get("previous_draft_id"),
                reader_text=job["question"], as_of=job["as_of"], output_language=language, summary=title,
                markdown=f"**{title}**\n\n{body}")
