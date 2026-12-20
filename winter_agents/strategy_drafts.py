"""Conversation-local review and confirmation of reader-defined trading rules."""
from __future__ import annotations

import json
import re
from calendar import monthrange
from datetime import date, datetime

from .output_language import wording
from . import portfolio_draft


_CONFIRM = re.compile(
    r"(?:我?(?:確認|确认|確定|确定)(?:(?:這|这)(?:一)?(?:版|份)(?:策略|草案)?)?"
    r"(?:[，,、 ]*(?:並|并|開始|开始|執行|执行|進行|进行|可以)?(?:回測|回测))?|"
    r"(?:please )?confirm(?: (?:this|the) (?:draft|strategy))?(?: (?:and )?(?:run (?:the |a )?)?backtest)?)"
    r"[。.!！\s]*", re.I)
_EDIT = re.compile(
    r"(?:改[成為为用做]|改[一下掉]|修改|調整|调整|換[成為为]|换[成为]|取消(?:這個|这个)?條件|"
    r"加(?:入|上|個|个)|另外|還要|还要|再加|只[在有能]|沿用|改回|"
    r"\b(?:change|replace|adjust|revise|instead|only|add a|also require|keep the)\b)", re.I)
_BUY = re.compile(r"買入|买入|買進|买进|進場|进场|入場|入场|建倉|建仓|入[貨货]|吸[納纳]|[撈捞]底|做多|上[車车]|"
                  r"\b(?:buy|enter|entry|go long)\b", re.I)
_SELL = re.compile(r"賣出|卖出|出場|出场|離場|离场|平倉|平仓|清倉|清仓|沽(?:出|[貨货])|落[車车]|出清|走人|"
                   r"\b(?:sell|exit|close (?:my|the) position)\b", re.I)
_WHEN = re.compile(r"就|便|則|则|才|一旦|若|當|当|[時时]|每逢|之?[後后]|放量|縮量|缩量|星期|週[一二三四五]|"
                   r"\b(?:once|after|before|whenever|every|when|if|upon|unless|on (?:a|the))\b", re.I)
_NEW_IDEA = re.compile(r"(?:另(?:外)?一(?:個|个|套|條|条|種|种)|換(?:個|一個)|换(?:个|一个)|全新|新的)"
                       r"(?:想法|策略|規則|规则)|\b(?:a |another |my )?(?:new|different|separate) (?:idea|strategy|rule)", re.I)
_EXPLICIT_TASK = re.compile(r"^(?:(?:先|再|那|另外|我想要?|我希望|請(?:問|幫我)?|请(?:问|帮我)?|幫我|帮我|please)\s*)*"
                            r"(?:分析|研究|了解|查詢|查询|查找|搜尋|搜索|找[一這这]|寫|写|解釋|解释|說明|说明|介紹|介绍|"
                            r"為何|为何|為什麼|为什么|怎樣|怎样|什麼|什么|甚麼|"
                            r"\b(?:research|analy[sz]e|search|show|find|explain|what|how|why|which)\b)", re.I)
_QUESTION = re.compile(r"[?？]\s*$|[嗎吗呢]\s*[。.!！]?\s*$")
_SIDE_OR_SETTING_EDIT = re.compile(
    r"^(?:(?:把|將|将|我的)?(?:買入|买入|賣出|卖出|出場|出场|入場|入场)(?:條件|条件|規則|规则)|"
    r"目標倉位|目标仓位|單邊[佣滑]|单边[佣滑]|佣金|滑價|滑价|(?:entry|exit) (?:rule|condition)|"
    r"target allocation|commission|slippage)", re.I)
_OWN_RULES = re.compile(
    r"(?:自[訂定义定]|自己(?:設定|設立|定義|設計|设定|设计)|自創|自创).{0,10}(?:條件|条件|策略|規則|规则)|"
    r"(?:我的|自選|自选)(?:買賣|买卖)(?:條件|条件|規則|规则)|"
    r"(?:把|將|将)?(?:我的|這個|这个)(?:投資|投资|交易)?想法.{0,12}(?:策略|規則|规则|回測|回测)|"
    r"(?:投[資资]|交易)?想法.{0,18}(?:經理|经理).{0,8}(?:整理|[轉转]成|[開开][發发])|"
    r"(?:寫成|写成|編成|编成|轉成|转成|整理成|生成|設計|设计).{0,12}(?:交易策略|買賣規則|买卖规则|回[測测]的?規[則则])|"
    r"(?:買入|买入|賣出|卖出|進場|入場|出場|离场|exit|entry)\s*(?:條件|条件|規則|规则|rule|condition)|"
    r"(?:回測|回测|驗證|验证)(?:一下)?(?:我的|一個|一个|這個|这个)(?:投資|投资|交易)?想法|"
    r"\b(?:my (?:own )?|custom )(?:trading |entry and exit )?(?:rules?|conditions?|strategy)\b|"
    r"\bbacktest (?:my|this|a|an) (?:trading )?idea\b", re.I)
_RUN = re.compile(r"(?:請|请|幫我|帮我|開始|开始|執行|执行|直接|再)?(?:回測|回测)(?:一下|吧)?[。.!！\s]*|"
                  r"(?:please )?(?:run (?:the |this )?)?backtest(?: it)?[.!\s]*", re.I)
_EXTRA = re.compile(
    r"(?:只[有在能]|才(?:可|能|入|買|买|賣|卖|進|进)|跑[贏赢輸输]|[百個个]分點|[百个]分点|"
    r"百分[點点]|星期[一二三四五六日天]|[週周][一二三四五六日]|(?:增加|加上|另加|另外|條件是|条件是)|"
    r"\b(?:only (?:if|when|on)|percentage points?|(?:mon|tues|wednes|thurs|fri)day[s]?|provided that)\b)", re.I)
_FIXED = re.compile(
    r"(?:回[測测]\s+[A-Z]{1,5}\s*相[對对]\s*SPY\s*的?\s*(?:十|10)日[動动]能|"
    r"backtest [A-Z]{1,5} 10-day momentum relative to SPY)[。.!！\s]*", re.I)
# The old backtester extracts a symbol and momentum keywords. Verify that all
# other words in a legacy-rule request are understood before handing it over.
_MOMENTUM = re.compile(r"(?:動能|动能|強弱|强弱|momentum|relative strength)", re.I)
_LEGACY_WORDS = re.compile(
    r"(?a:\b(?:please|could|can|you|me|help|run|a|the|on|of|for|in|to|use|using|test|backtest|"
    r"relative|compared|with|vs|versus|sector|etf|momentum|strength|ten|10|day[s]?|session[s]?|rule|strategy|"
    r"SPY|XL[BCDEFIKPRUVY]|A3)\b)|"
    r"策略開發經理|策略开发经理|執行|执行|助手|麻煩|麻烦|幫我|帮我|可否|可以|"
    r"請|请|用|幫|帮|我|將|将|把|就|做|進行|进行|回[測测]|行[業业]|板[塊块]|"
    r"相[對对](?:於|于)?|[強强]弱|[動动]能|價[格差]|价格|(?:十|10)(?:個|个)?(?:交易)?[日天]|"
    r"規則|规则|策略|驗證|验证|一下|一次|的|與|与|[嗎吗吧]|[\s.。?!？！,，:：\-]+", re.I)
_REPORT_WORDS = re.compile(
    r"(?a:\b(?:please|backtest|test|this|that|the|in|of|with|previous|above|exact|saved|selected|"
    r"report|its|s|version|price|hypothesis|rule|as|written|A1|A3|it)\b)|"
    r"幫我|帮我|可以|請|请|把|將|将|按|依|用|照|以|剛才|刚才|剛剛|刚刚|這|这|那|該|该|一|"
    r"版本?|份|個|个|當中|当中|上面|上述|上次|上(?:一?[輪轮]|一)|報告|报告|研報|研报|的|提[出及]|"
    r"價格|价格|假[設设]|規則|规则|拿去|改用|驗證|验证|回[測测]|進行|进行|執行|执行|一下|"
    r"[\s.。?!？！,'’：:]+", re.I)


_EMBEDDED_DRAFT = """(j.route='a1' AND j.status='completed'
    AND json_extract(j.routing,'$.intent')='disclosure_comparison'
    AND j.report_job_id=j.id
    AND json_extract(j.result,'$.a1.source_mode')='announcement_comparison'
    AND json_extract(j.result,'$.strategy_draft.type')='strategy_draft'
    AND json_extract(j.result,'$.strategy_draft.draft_job_id')=j.id
    AND json_extract(j.result,'$.strategy_draft.revision')=json_extract(j.routing,'$.revision')
    AND json_extract(j.result,'$.strategy_draft.report_context.job_id')=j.id
    AND json_extract(j.result,'$.strategy_draft.report_context.revision_id')=json_extract(j.routing,'$.report_revision_id')
    AND json_extract(j.result,'$.a1.revision_id')=json_extract(j.routing,'$.report_revision_id'))"""
_DRAFT_ROW = f"((j.route='strategy_draft' AND coalesce(json_extract(j.routing,'$.intent'),'') <> 'blend_research') OR {_EMBEDDED_DRAFT})"


def latest(db, conversation_id, draft_id=None):
    return db.execute(f"""SELECT id, status, coalesce(json_extract(result,'$.strategy_draft.as_of'), as_of) AS as_of,
            json_extract(routing,'$.revision') AS revision,
            json_extract(result,'$.strategy_draft.status') AS draft_status,
            json_extract(routing,'$.portfolio_preset') AS portfolio_preset,
            json_extract(routing,'$.scenario_comparison') AS scenario_comparison,
            json_extract(routing,'$.visual_source_job_id') AS visual_source_job_id,
            json_type(result,'$.strategy_draft.report_context') AS report_bound,
            json_extract(result,'$.strategy_draft.report_basis') AS report_basis,
            json_extract(result,'$.strategy_draft.open_questions[0].slot') AS open_slot,
            json_extract(routing,'$.report_revision_id') AS report_revision_id
        FROM jobs j WHERE conversation_id=? AND {_DRAFT_ROW} AND (? IS NULL OR j.id=?) ORDER BY j.rowid DESC LIMIT 1""",
        (conversation_id, draft_id, draft_id)).fetchone()


def last_job(db, conversation_id):
    return db.execute(f"""SELECT id, route, status, {_EMBEDDED_DRAFT} AS embedded_draft,
        coalesce(CASE WHEN route<>'chat' OR (status='completed' AND json_extract(routing,'$.intent') IN ('sources','result'))
                      THEN json_extract(routing,'$.draft_job_id') END,
                 json_extract(routing,'$.pending_comparison_draft_id')) AS draft_job_id,
        (route='chat' AND status='completed' AND json_extract(routing,'$.intent') IN ('sources','result')
         AND json_type(routing,'$.draft_job_id')='text') AS draft_lookup,
        json_extract(routing,'$.pending_comparison_draft_id') AS pending_comparison
        FROM jobs j WHERE conversation_id=? ORDER BY j.rowid DESC LIMIT 1""", (conversation_id,)).fetchone()


def confirmable_id(db, conversation_id):
    last = last_job(db, conversation_id)
    if last and (last["route"] == "strategy_draft" or last["embedded_draft"] or last["draft_lookup"] or last["pending_comparison"]
                 or (last["draft_job_id"] and last["status"] == "failed")):
        draft = latest(db, conversation_id)
        if draft and draft["id"] in (last["id"], last["draft_job_id"]) and draft["status"] == "completed" and draft["draft_status"] == "ready":
            return draft["id"]
    return None


def describes_triggers(question):
    """Distinguish a reader's trade triggers from a question about a previous trade."""
    return bool(not _QUESTION.search(question) and not _EXPLICIT_TASK.search(question) and
                ((_BUY.search(question) and _SELL.search(question)) or
                 ((_BUY.search(question) or _SELL.search(question)) and _WHEN.search(question))))


def dispatch(db, conversation_id, question, route, selected, options, *, report_reference, is_control, as_of,
             report_conversion=False, continued_draft_id=None):
    """Called inside submit's transaction so concurrent edits and approvals are ordered."""
    from .strategy_rules import looks_like_custom_strategy

    t = wording(options.get("output_language"))
    if set(options) & {"rule_spec", "spec", "entry", "exit", "draft_job_id", "confirmed", "rule_hash"}:
        raise ValueError(t("自訂規則請寫在訊息中，並在草案列出後確認。",
                           "Describe custom rules in your message and confirm the draft after reviewing it."))
    bound = options.get("confirm_draft_id")
    confirming = bool(_CONFIRM.fullmatch(question))
    if "confirm_draft_id" in options and (not isinstance(bound, str) or not bound or not confirming):
        raise ValueError(t("確認操作須指定草案版本，修改請另行提出。", "Confirm a specific draft version. Submit rule changes as a separate message."))
    if route not in ("auto", "a3", "a1_a3"):
        if bound:
            raise ValueError(t("請從策略草案確認回測。", "Confirm the backtest from the strategy draft."))
        return None

    if confirming:
        draft = latest(db, conversation_id)
        last = last_job(db, conversation_id)
        if (not draft or (bound and draft["id"] != bound) or
                (last["id"] != draft["id"] and last["draft_job_id"] != draft["id"])):
            raise ValueError(t("這段對話沒有可確認的當前草案。請查看或重新提交最新條件。",
                               "There is no current draft to confirm in this conversation. Review or resubmit the latest rules."))
        if draft["status"] != "completed" or draft["draft_status"] != "ready":
            if draft["report_basis"] == "event_study":
                raise ValueError(t("這是公告事件研究設計，需要事件歷史資料及事件研究工具。你可以補充樣本期間、資料來源，或修改觀察規則。",
                                   "This disclosure event-study design requires historical events and an event-study runner. You can add the sample period or data source, or revise the observation rules."))
            raise ValueError(t("請先補齊條件並查看完整草案，再確認回測。",
                               "Complete the missing rules and review the finished draft before confirming."))
        if (set(options) - {"output_language", "confirm_draft_id", "allow_paid", "max_usd", "research_model"} or
                (as_of and as_of != draft["as_of"])):
            raise ValueError(t("這次確認只適用於草案已列明的條件及資料日期。請先另發修改。",
                               "Confirmation applies to the reviewed rules and data cutoff. Submit changes for review first."))
        return {"intent": "strategy_confirm", "source": "rule", "draft_job_id": draft["id"],
                "revision": draft["revision"], "as_of": draft["as_of"]}

    if is_control or (_FIXED.fullmatch(question) and not report_conversion):
        return None
    draft = latest(db, conversation_id, continued_draft_id)
    last = last_job(db, conversation_id) if draft else None
    following = draft and not draft["visual_source_job_id"] and (
        continued_draft_id == draft["id"] or last["id"] == draft["id"] or last["draft_job_id"] == draft["id"])
    draft_reference = (following and report_reference and not options.get("report_job_id") and
                       not re.search(r"研報|研报|報告|报告|\breport\b", question, re.I))
    if draft_reference:
        report_reference = False
    if following and not report_conversion and (_RUN.fullmatch(question) or (draft_reference and not _EDIT.search(question) and
                                                    not looks_like_custom_strategy(question))):
        raise ValueError(t("請核對最新草案，並回覆「確認回測」。如有待釐清的條件，請先補齊。",
                           "Review the current draft and reply “confirm backtest”. Complete any missing conditions first."))
    explicit_edit = not _EXPLICIT_TASK.search(question) and bool(_EDIT.search(question) or _SIDE_OR_SETTING_EDIT.search(question))
    # A reader may answer "a 1.5x multiple of the preceding 20 days' average"
    # without naming the buy/sell action again. The compiler resolves the answer
    # against exactly the previous draft, including any still-open questions.
    answer = (following and draft["draft_status"] in ("clarify", None) and
              not _EXPLICIT_TASK.search(question) and not _QUESTION.search(question))
    fresh_pair = _BUY.search(question) and _SELL.search(question) and re.search(r"回[測测]|\bbacktest\b", question, re.I)
    edit = bool(following and not report_conversion and not _NEW_IDEA.search(question) and
                (explicit_edit or (answer and (not fresh_pair or draft["report_bound"] or draft["report_revision_id"]))))
    if following and draft["report_basis"] == "event_study" and not report_conversion and not _NEW_IDEA.search(question):
        edit = _event_input(question, draft["open_slot"]) is not None
    if edit and (draft["portfolio_preset"] or draft["scenario_comparison"]) and describes_triggers(question) and not portfolio_draft.is_request(question):
        edit = False
    portfolio = (not report_conversion and
                 (portfolio_draft.is_request(question) or (edit and draft["portfolio_preset"])))
    if portfolio and set(options) & {"research_mode", "report_id", "report_job_id"}:
        raise ValueError(t("這個組合測試使用封存 ETF 行情。請取消研報或研究模式選擇，再建立組合草稿。",
                           "This portfolio test uses archived ETF prices. Clear the report or research-mode selection and submit the portfolio draft again."))
    if portfolio and edit and not draft["portfolio_preset"]:
        edit = False
    legacy_extra = (selected in ("a3", "a1_a3") and re.search(r"spy", question, re.I) and _MOMENTUM.search(question)
                    and _LEGACY_WORDS.sub("", question))
    implicit_rule = (selected == "a3" and not report_reference and
                     re.search(r"回[測测]|\bbacktest\b", question, re.I) and
                     re.search(r"[突跌穿]破|[連连][漲涨跌升]|放量|[縮缩]量|高[點点位]|低[點点位]|"
                               r"\b(?:breakout|volume|streak|consecutive)\b", question, re.I))
    custom = (looks_like_custom_strategy(question) or describes_triggers(question) or
              (following and _NEW_IDEA.search(question)) or _OWN_RULES.search(question) or implicit_rule or legacy_extra or
              (report_reference and selected == "a3" and _REPORT_WORDS.sub("", question)) or
              ((selected in ("a3", "a1_a3") or report_reference) and _EXTRA.search(question)))
    if not (portfolio or report_conversion or edit or custom):
        return None
    settings = set(options) - {"output_language", "allow_paid", "max_usd", "research_mode", "research_model", "report_id", "report_job_id"}
    if settings:
        raise ValueError(t("請把回測參數寫進買賣條件，讓策略開發經理列入草案供確認。",
                           "Include backtest parameters in the trading rules so the strategy manager can present them for review."))
    if as_of and date.fromisoformat(as_of).isoformat() != as_of:
        raise ValueError(t("行情資料截止日期請使用 YYYY-MM-DD。", "Use YYYY-MM-DD for the market data cutoff."))
    newest = latest(db, conversation_id) if continued_draft_id else draft
    return {"intent": "strategy_draft", "source": "rule", **({"portfolio_preset": True} if portfolio else {}),
            "revision": int(newest["revision"] or 0) + 1 if newest else 1,
            "previous_draft_id": draft["id"] if edit else None,
            "as_of": draft["as_of"] if edit and not as_of else as_of,
            "report_reference": bool(report_reference)}


def read_draft(db, conversation_id, draft_id, *, with_sources=False):
    row = db.execute(f"""SELECT json_extract(result, '$.strategy_draft') AS artifact FROM jobs j
        WHERE id=? AND conversation_id=? AND {_DRAFT_ROW} AND status='completed'""",
        (draft_id, conversation_id)).fetchone()
    if not row or not row["artifact"]:
        raise ValueError("無法讀取指定策略草案。 / The strategy draft is unavailable.")
    draft = json.loads(row["artifact"])
    if with_sources:
        # Always derive the original wording from this conversation's immutable
        # jobs (including older drafts made before source_turns was available).
        chain = db.execute(f"""WITH RECURSIVE turns(n,parent) AS (
            SELECT rowid,json_extract(routing,'$.previous_draft_id')
            FROM jobs WHERE conversation_id=? AND id=?
            UNION ALL
            SELECT j.rowid,json_extract(j.routing,'$.previous_draft_id')
            FROM turns JOIN jobs j ON j.id=turns.parent
            WHERE j.conversation_id=? AND {_DRAFT_ROW} AND j.rowid < turns.n
        ) SELECT j.question, json_extract(j.result,'$.strategy_draft.open_questions') AS prompts,
            CASE WHEN json_extract(j.result,'$.strategy_draft.status')='clarify'
            THEN json_extract(j.result,'$.strategy_draft.message') END AS clarification
            FROM turns JOIN jobs j ON j.rowid=turns.n ORDER BY turns.n""", (conversation_id, draft_id, conversation_id))
        draft["source_turns"] = []
        draft["manager_questions"] = []
        for turn, item in enumerate(chain, start=1):
            draft["source_turns"].append(item["question"])
            prompts = [q["prompt"] for q in json.loads(item["prompts"] or "[]") if q.get("prompt")]
            if not prompts and item["clarification"]:
                prompts = [item["clarification"]]
            draft["manager_questions"].extend({"turn": turn, "question": prompt} for prompt in prompts)
    return draft


_EVENT_FIELDS = {
    "symbol": r"標的|标的|symbol|ticker", "signal": r"訊號|信號|信号|指標|指标|signal",
    "entry": r"入場|入场|進場|进场|觀察起點|观察起点|entry|start time",
    "exit": r"出場|出场|離場|离场|觀察終點|观察终点|exit|end time",
    "window": r"觀察期(?:間)?|观察期(?:间)?|持有期|window|holding period",
    "sample_period": r"樣本(?:期間|區間|範圍)|样本(?:期间|区间|范围)|sample (?:period|range)",
    "data_reference": r"歷史資料來源|历史资料来源|資料來源|资料来源|數據來源|数据来源|data (?:source|reference)"}
_SAMPLE_PERIOD = re.compile(r"(\d{4}(?:-\d\d-\d\d)?)\s*(?:至|到|to|through|[-–—~])\s*(\d{4}(?:-\d\d-\d\d)?)", re.I)
_TRAILING_YEARS = re.compile(r"(?:(?:採用|使用|用)?\s*(?:過去|过去|最近|近)|(?:use\s+)?(?:the\s+)?(?:past|last))"
                             r"\s*([1-9][0-9]?|[一二兩两三四五六七八九十])\s*(?:年|years?)", re.I)


def _event_input(question, open_slot):
    text = question.strip().rstrip("。.!！").strip()
    for key, names in _EVENT_FIELDS.items():
        match = re.fullmatch(r"(?:(?:請|请|把|將|将|change |set )\s*)*(?:" + names + r")(?:條件|条件)?\s*"
                             r"(?:改[成為为]|調整為|调整为|设为|設為|是|為|为|[:：=]|to\s+)?\s*(.+)", text, re.I)
        if match:
            return key, match[1].strip()
    if _SAMPLE_PERIOD.fullmatch(text) or _TRAILING_YEARS.fullmatch(text):
        return "sample_period", text
    if re.fullmatch(r"(?:改(?:成|為|为)|觀察|观察|持有|use|observe)?\s*\d{1,3}\s*(?:個?交易日|个?交易日|trading (?:days?|sessions?))", text, re.I):
        return "window", text
    if re.fullmatch(r"https?://[^\s]+", text):
        return "data_reference", text
    if open_slot == "report_event_data_reference" and re.search(r"EDGAR|Compustat|FactSet|公司官網|交易所|資料庫|資料集|數據庫|数据库|\.(?:csv|json|parquet)\b", text, re.I):
        return "data_reference", text
    if open_slot == "report_event_symbol" and re.fullmatch(r"[a-zA-Z0-9.-]{1,12}", text):
        return "symbol", text.upper()
    if open_slot in {"report_event_entry", "report_event_exit"} and re.search(r"交易|開市|開盤|收市|收盤|公布|\bsessions?|\bopen|\bclose", text, re.I):
        return open_slot[13:], text
    if open_slot == "report_event_signal" and re.search(r"營收|营收|增長|增长|指引|毛利|盈利|上修|下修|[<>%％]|\b(?:revenue|margin|earnings|guidance)\b", text, re.I):
        return "signal", text
    return None


def _comparison_draft(source, question, previous, language, cutoff_day):
    from .report_drafting import draft_from_report
    t = wording(language)
    hypothesis = source.get("hypothesis") or {}
    symbols = source["comparison_symbols"]
    empty = [s for s in symbols if not source["evidence_by_symbol"][s]]
    if not empty and not hypothesis and source.get("ideas"):
        # The original compound request is an instruction to the departments.
        # The signed report alone supplies the first draft's rules.
        return draft_from_report(source, question if previous else "", previous, language)

    def clarification(slot, prompt, basis="pending"):
        return {"status": "clarify", "spec": None, "partial": {}, "report_basis": basis, "message": prompt,
                "open_questions": [{"side": "strategy", "slot": "report_" + slot, "prompt": prompt}]}

    if empty:
        missing = ", ".join(empty)
        return clarification("disclosure", t(f"欠缺 {missing} 可引用的公告正文。請提供這家公司公告的原文連結、發布日期及相關段落，再比較同一項指標。",
                                              f"Please provide the original disclosure, publication date and relevant passage for {missing} so both issuers can be compared on the same metric."))
    if not hypothesis:
        return clarification("hypothesis", t("兩份公告未提出同時有兩方正文支持的可測條件。想檢驗哪項披露指標、甚麼變化觸發觀察，以及何時量度結果？",
                                              "Which disclosed metric, observable change and measurement window should be tested against both announcements?"))
    design = dict((previous or {}).get("research_design") or
                  {k: hypothesis.get(k, "") for k in ("symbol", "signal", "entry", "exit")})
    questions = {
        "symbol": t(f"本次要觀察哪個標的（{' / '.join(symbols)}）？", f"Which instrument should be observed ({' / '.join(symbols)})?"),
        "signal": t("要用哪個披露指標或具體事件判定訊號出現？請說明比較基準、方向及適用門檻。",
                    "Which disclosed metric or event defines the signal? Specify the comparison, direction and applicable threshold."),
        "entry": t("公告公開後，從哪一個可成交時點開始計算？", "At which tradable time following publication should measurement begin?"),
        "exit": t("觀察至哪一個交易日或哪個具體事件？", "Which trading session or observable event ends the measurement window?")}
    note = ""
    if previous:
        slot = next((q.get("slot") for q in previous.get("open_questions", []) if q.get("slot")), None)
        update = _event_input(question, slot)
        if update:
            field, value = update
            if field == "window":
                period = re.search(r"\d+", value)
                if period and 0 < int(period[0]) <= 999:
                    days = period[0]
                    previous_exit = design.get("exit", "")
                    amended, matched = re.subn(r"(?<=第)\s*\d+|(?<=session )\d+|\d+(?=\s*[- ](?:session|day))",
                                               days, previous_exit, count=1, flags=re.I)
                    if matched:
                        design["exit"] = amended
                    else:
                        note = t(f"要改為 {days} 個交易日，請列明最後量測時點，例如「出場改為第 {days} 個交易日收市」。",
                                 f"Please specify the endpoint, for example “exit: close of trading session {days}”.")
                else:
                    note = t("請用交易日數表示觀察期，例如「觀察期 10 個交易日」。", "Enter the window in trading sessions, for example “window 10 trading sessions”.")
            elif field == "sample_period":
                try:
                    relative = _TRAILING_YEARS.fullmatch(value)
                    if relative:
                        if cutoff_day is None:
                            raise ValueError
                        count = relative[1].replace("兩", "二").replace("两", "二")
                        years = int(count) if count.isdecimal() else "一二三四五六七八九十".index(count) + 1
                        year = cutoff_day.year - years
                        day = min(cutoff_day.day, monthrange(year, cutoff_day.month)[1])
                        start = cutoff_day.replace(year=year, day=day)
                        value = f"{start.isoformat()} – {cutoff_day.isoformat()}"
                    match = _SAMPLE_PERIOD.fullmatch(value)
                    if not match or len(match[1]) != len(match[2]) or match[1] > match[2]:
                        raise ValueError
                    for endpoint in match.groups():
                        date.fromisoformat(endpoint if len(endpoint) == 10 else endpoint + "-01-01")
                except ValueError:
                    note = t("請提供順序正確的樣本起訖日期或年份，例如「樣本期間 2020 至 2025」。",
                             "Provide an ordered range of dates or years, for example “sample period 2020 to 2025”.")
                else:
                    design[field] = value
            elif len(value) <= 800:
                design[field] = value.upper() if field == "symbol" else value
    missing = []
    if design.get("symbol") not in symbols:
        missing.append("symbol")
    # Event text needs an observable change or explicit event occurrence.
    # Qualitative judgements alone cannot define a repeatable event sample.
    signal = design.get("signal", "")
    trigger = re.search(r"量化|上[調调修]|下[調调修]|取消|獲批|获批|批准|首次|轉正|转正|轉負|转负|"
                        r"\b(?:numerical|quantitative|raise[sd]?|upward revision|downward revision|cuts?|withdraws?|"
                        r"approv(?:al|ed)|turns? (?:positive|negative)|first)\b", signal, re.I)
    threshold = re.search(r"(?:[<>≤≥=]|[高低大少多]於|[高低大少多]于|超[過过]|[達达]|above|below|over|under)\s*[\d.]+", signal, re.I)
    if not (trigger or threshold) or len(re.findall(r"[A-Za-z\u4e00-\u9fff]", signal)) < 4:
        missing.append("signal")
    for key in ("entry", "exit"):
        if not re.search(r"交易日|開[市盤]|开[市盘]|收[市盤盘]|分鐘|分钟|小時|小时|發布|发布|公布|"
                         r"\b(?:trading|sessions?|days?|close|open|minutes?|hours?|publication|release)\b",
                         design.get(key, ""), re.I):
            missing.append(key)
    names = {"symbol": t("研究標的", "Instrument"), "signal": t("公告訊號", "Disclosure signal"),
             "entry": t("觀察起點", "Start"), "exit": t("觀察終點", "End")}
    body = [f"- {names[k]} · {design[k]}" for k in names if design.get(k)]
    body.extend(f"- {s} · " + ", ".join(source["evidence_by_symbol"][s]) for s in symbols)
    if design.get("sample_period"):
        body.append(t("樣本期間", "Sample period") + " · " + design["sample_period"])
    if design.get("data_reference"):
        body.append(t("讀者提供的歷史資料出處（待核對）", "Reader-provided historical data reference (pending verification)") + " · " + design["data_reference"])
    body.append(t("待備資料包括逐期公告原文與首次公開時間、按同一口徑整理的全部事件（包括未達條件的觀察），以及其後可成交的歷史行情。",
                  "Required data include the original historical disclosures and first-publication times, consistent observations including non-qualifying periods, and tradable prices after publication."))
    if missing:
        prompt = questions[missing[0]]
        draft = clarification("event_" + missing[0], prompt, "event_study")
        body.append(prompt)
    else:
        body.append(t("本輪已有可記錄的觀察規則。現有回測引擎只接受價量規則，這份設計須待事件資料和相應測試工具備妥。",
                      "The observation rules are specified. This design awaits the historical event series and an event-study runner."))
        if not design.get("sample_period"):
            body.append(t("你想研究哪段歷史？可回覆「樣本期間 2020 至 2025」，我會把範圍記入本版設計。",
                          "Which historical period should the study cover? Reply, for example, “sample period 2020 to 2025”."))
        elif not design.get("data_reference"):
            body.append(t("歷史公告樣本來自哪個資料集？可回覆「資料來源」加上資料集名稱或公開連結。",
                          "Which dataset contains the historical announcements? Reply with “data source” and the dataset name or public link."))
        else:
            body.append(t("樣本期間與資料出處已記錄。要修改觀察期，可回覆「觀察期 10 個交易日」。",
                          "The sample period and data reference are recorded. To change the window, reply, for example, “window 10 trading sessions”."))
        draft = {"status": "clarify", "spec": None, "partial": {}, "report_basis": "event_study", "open_questions": []}
        for optional in ("sample_period", "data_reference"):
            if not design.get(optional):
                draft["open_questions"] = [{"side": "strategy", "slot": "report_event_" + optional, "prompt": body[-1]}]
                break
    if note:
        body.append(note)
    return dict(draft, research_design=design, design_status="needs_specification" if missing else "awaiting_event_data",
                message="\n\n".join(body))


def prepare(job, previous, *, api_key=None, strategy_assistant=None, workflow=None):
    from .strategy_rules import draft_strategy

    language = job["options"].get("output_language", "zh-Hant")
    t = wording(language)
    routing = job["routing"]
    source = job.get("report_context") or (previous or {}).get("report_context")
    cutoff_day = None
    if source and source.get("comparison_symbols") and source.get("as_of"):
        try:
            cutoff_day = datetime.fromisoformat(str(source["as_of"])).date()
        except ValueError:
            pass
    if routing.get("scenario_comparison"):
        from . import scenario_dialog
        draft = scenario_dialog.prepare(job, previous, workflow)
    elif routing.get("portfolio_preset"):
        draft = portfolio_draft.prepare(job["question"], previous, language)
    elif routing.get("report_reference") and not source:
        message = t("要修改研報的價格假設，請用一則訊息列明標的、完整買入及賣出條件，包含這次新增的限制。我會把整套規則列出供你確認。",
                    "To change a report hypothesis, specify the instrument and the complete entry and exit rules, including your new restrictions, in one message. I’ll present them together for review.")
        draft = {"status": "clarify", "spec": None, "partial": {}, "message": message}
    else:
        local_previous = previous
        if previous and previous.get("draft_source") == "model":
            # Model-authored follow-ups use the complete reader transcript;
            # the deterministic compiler can resolve only its own typed slots.
            local_previous = dict(previous, open_questions=[
                item for item in previous.get("open_questions", []) if item.get("slot") != "model"])
        comparison = bool(source and source.get("comparison_symbols"))
        if comparison:
            draft = _comparison_draft(source, job["question"], previous, language, cutoff_day)
        elif source:
            from .report_drafting import draft_from_report
            draft = draft_from_report(source, job["question"], previous, language)
            draft["report_context"] = source
        else:
            draft = draft_strategy(job["question"], previous=local_previous, output_language=language)
        draft["source_turns"] = [*(previous or {}).get("source_turns", []), job["question"]]
        report_question = any(q.get("slot", "").startswith("report_") for q in draft.get("open_questions", []))
        if not comparison and not report_question and ((api_key and draft.get("status") != "ready") or
                                    (previous or {}).get("draft_source") == "model"):
            if strategy_assistant is None:
                from .strategy_model import assist_draft as strategy_assistant
            draft["_draft_budget_usd"] = job["options"].get("max_usd", 3.0)
            try:
                draft = strategy_assistant(job["question"], previous, draft, api_key=api_key, output_language=language)
            except Exception:
                # Provider exceptions can carry request metadata. Keep it out
                # of the chat transcript, SQLite errors and dispatch trace.
                raise ValueError(t("策略草稿產生失敗，可重新提交條件再試。",
                                   "The strategy draft could not be generated. Resubmit the conditions to retry.")) from None
        # The original turns are reconstructed from job lineage on each edit.
        # Avoid embedding the cumulative conversation in every saved revision.
        draft.pop("source_turns", None)
        draft.pop("_draft_budget_usd", None)
        draft.pop("manager_questions", None)
        if source:
            from .report_drafting import label_report_draft
            draft = label_report_draft(draft, source, language)
    revision = routing["revision"]
    title = t(f"策略草案 v{revision}", f"Strategy draft v{revision}")
    if draft.get("report_basis") == "event_study":
        title = t(f"公告事件研究設計草稿 v{revision}", f"Disclosure event-study design v{revision}")
        cutoff = (t(f"來源資料截止於 {source['as_of']}。", f"Source information cutoff: {source['as_of']}.")
                  if cutoff_day else t("請核對來源研報的資料截止日。", "Check the source report’s cutoff date."))
    else:
        cutoff = t(f"回測資料最遲取至 {job['as_of']}，實際尾日以本機可用日線為準。",
                   f"The backtest uses local bars dated on or before {job['as_of']}. The last available bar determines the end of the data.")
    body = draft["message"]
    if body.startswith("**"):
        body = f"**v{revision} · {body[2:]}"
    else:
        body = f"**{title}**\n\n{body}"
    return dict(draft, type="strategy_draft", draft_job_id=job["id"], revision=revision,
                reader_text=job["question"], previous_draft_id=routing.get("previous_draft_id"),
                as_of=job["as_of"], output_language=language, summary=title,
                markdown=f"{body}\n\n{cutoff}")
