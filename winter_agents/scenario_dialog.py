"""Bind an assistant turn to an immutable portfolio comparison or a reviewed draft."""
import json
import re
import unicodedata

from . import portfolio_draft, qlib_ranking, scenario_chat_rules, strategy_drafts
from .output_language import wording


_ID = re.compile(r"(?i)(?<![a-z0-9])QC-([0-9a-f]{8,64})(?![a-z0-9])")
_ARCHIVE = re.compile(r"已[儲储存保]|[儲储]存|保存|[頁页]面|策略[開开][發发]部|最新|最近|saved|latest|most recent|comparison page", re.I)
_LAST = re.compile(r"最新|最近|上一?次|latest|most recent|last saved", re.I)
_REUSE = re.compile(r"沿用|以上次|[用按]上次|上次的|用已存|use (?:the )?(?:saved|previous|last)|reuse", re.I)
_COMPARE = re.compile(r"分段|成本[測测試试]|[雙双]倍|情境|比較[頁页]|比较[页頁]|scenario|double cost|split period", re.I)
_LAST_TWO = re.compile(r"(?:剛才|刚才|剛剛|刚刚|最近|最新|先前|之前|上|前)\s*的?\s*(?:兩|两|2)\s*(?:個|个|次|套|種|种|份|筆|笔)?\s*(?:Qlib\s*)?(?:策略|回[測测]|比較|比较)|"
                       r"(?:last|previous|recent|latest)\s+(?:two|2)\s+(?:confirmed\s+|saved\s+|Qlib\s+)?(?:strategies|backtests|comparisons)", re.I)
_RERUN = re.compile(r"重跑|再跑|重新(?:跑|回[測测])|重新執行|rerun|re-run|run again|"
                    r"^(?:(?:那|請|请|幫我|帮我|please)\s*)*(?:跑|回[測测]|執行|执行|測試|测试|run\b|test\b|backtest\b)", re.I)
_TEXT = str.maketrans("双后周测较组费", "雙後週測較組費")


def _normal(text):
    return unicodedata.normalize("NFKC", text).casefold().translate(_TEXT)


def _key(text):
    return re.sub(r"[\s,，。.!！]+", "", _normal(text))


def _reference(workflow, question, current_id, language):
    """Disambiguate a named result before claiming it addresses the question."""
    t = wording(language)
    records = workflow.list_scenario_comparisons()
    codes = [m.group().lower() for m in _ID.finditer(question)]
    if re.search(r"(?i)(?<![a-z0-9])qc-", question):
        if len(set(codes)) != 1:
            return None, t("請指定一個有效的 QC 比較編號。", "Specify one valid QC comparison ID.")
        matches = [r for r in records if r["id"].lower().startswith(codes[0])]
        if len(matches) == 1:
            return matches[0]["id"], None
        return None, t("比較編號未能對應至唯一紀錄，請核對編號。", "That comparison ID did not identify a unique saved result.")
    if not records:
        return None, t("策略開發部還沒有已儲存的組合比較。", "Strategy development has no saved portfolio comparisons yet.")
    labels = {_key(n) for r in records for n in r["scenario_names"]}
    named = set()
    remaining = _normal(question)
    names = {n for r in records for n in r["scenario_names"] if n}
    for name in sorted(names, key=lambda n: len(_key(n)), reverse=True):
        # Mark mentions by span. In "全期與全期雙倍成本" both are requested,
        # while mentioning only "全期雙倍成本" selects just the longer name.
        tokens = re.findall(r"[a-z]+|[0-9]+|[^\sa-z0-9]", _normal(name))
        pattern = r"\s*".join(map(re.escape, tokens))
        if re.match("[a-z0-9]", tokens[0]):
            pattern = r"(?<![a-z0-9])" + pattern
        if re.match("[a-z0-9]", tokens[-1]):
            pattern += r"(?![a-z0-9])"
        remaining, count = re.subn(pattern, " ", remaining)
        if count:
            named.add(_key(name))
    # Natural descriptions of the department's standard presets work in either UI language.
    alias_requested = False
    for pattern, label_pattern in (
        (r"前\s*\d+\s*[週周]|first\s*\d+\s*weeks?", r"前(\d+)[週周]|first(\d+)weeks?"),
        (r"[後后]\s*\d+\s*[週周]|last\s*\d+\s*weeks?", r"[後后](\d+)[週周]|last(\d+)weeks?"),
        (r"[雙双]倍成本|double\s*costs?", r"[雙双]倍成本|doublecosts?"),
        (r"前半[段期]?|上半[段期]|first\s*half", r"前\d+週|前半|前段|上半|first(?:half|\d+weeks?)"),
        (r"[後后]半[段期]?|下半[段期]|last\s*half|second\s*half", r"後\d+週|後半|後段|下半|(?:last|second)(?:half|\d+weeks?)"),
    ):
        if m := re.search(pattern, question, re.I):
            alias_requested = True
            count = re.search(r"\d+", m.group())
            matching = {n for n in labels if (m := re.search(label_pattern, n, re.I)) and (not count or count.group() in m.groups())}
            # Chinese and English UI labels can refer to the same preset.
            if not (matching & named):
                records = [r for r in records if matching & {_key(s) for s in r["scenario_names"]}]
    quoted = re.findall(r"[「“\x22]([^」”\x22]+)[」”\x22]", question)
    named.update(_key(s) for s in quoted)
    candidates = [r for r in records if named <= {_key(s) for s in r["scenario_names"]}]
    if not candidates:
        return None, t("找不到含有這些情境名稱的已存比較。請提供比較編號或已存名稱。",
                       "No saved comparison matches those scenario names. Give the saved name or comparison ID.")
    if not _LAST.search(question):
        if current_id and any(r["id"] == current_id for r in candidates):
            return current_id, None
        if (named or alias_requested) and len(candidates) > 1:
            choices = "\n".join(f"- {r['created_at'][:19]} · {', '.join(r['scenario_names'])} · `{r['id']}`" for r in candidates[:4])
            return None, t("多次比較使用了這些名稱。請指定比較編號，或查詢最新一筆。", "Several comparisons use those names. Specify an ID or ask for the latest.") + "\n" + choices
    return candidates[0]["id"], None


def dispatch(db, workflow, conversation_id, question, route, options, as_of, *, report_conversion):
    if route not in ("auto", "chat", "a3") or options.get("confirm_draft_id") or strategy_drafts._CONFIRM.fullmatch(question):
        return None
    last = db.execute("""SELECT id,status,route,as_of,
        json_extract(result,'$.strategy_draft.draft_source') AS source,
        json_extract(result,'$.a3.strategy_version') AS method,
        json_extract(result,'$.chat.gs_quant_job') AS legacy_risk_job,
        coalesce(json_extract(result,'$.a3.comparison_id'),json_extract(result,'$.chat.comparison_id')) AS comparison_id,
        json_extract(result,'$.chat.comparison_ids') AS pair_ids,
        json_extract(routing,'$.pending_comparison_draft_id') AS pending_draft,
        json_extract(routing,'$.previous_comparison_id') AS earlier_id
        FROM jobs WHERE conversation_id=? ORDER BY rowid DESC LIMIT 1""", (conversation_id,)).fetchone()
    legacy = bool(last and (last["source"] == "qlib_preset" or last["method"] == portfolio_draft.METHOD or last["legacy_risk_job"]))
    pending = (last["id"] if last["source"] == "qlib_scenarios" else last["pending_draft"]) if last else None
    source_is_portfolio = bool(last and (legacy or pending or last["comparison_id"] or last["pair_ids"]))
    pair = bool((source_is_portfolio or re.search(r"qlib", question, re.I)) and _LAST_TWO.search(question))
    action = scenario_chat_rules.classify(question, in_context=source_is_portfolio or bool(_ID.search(question)))
    if pair:
        action = "draft" if _RERUN.search(question) else "lookup"
    if action is None and re.fullmatch(r"(?i)qc-[a-z0-9-]+", question.strip()):
        action = "lookup"
    if action is None or (report_conversion and not _COMPARE.search(question)):
        return None
    if action == "draft" and route == "chat":
        return None
    if set(options) - {"output_language", "allow_paid", "max_usd"}:
        raise ValueError("請把組合條件寫入對話，清除其他派工設定。 / Describe the portfolio in the message and clear other route-specific settings.")
    language = options.get("output_language", "zh-Hant")
    t = wording(language)
    current_id = last["comparison_id"] or last["earlier_id"] if last else None
    if action in ("lookup", "read"):
        if pair:
            ids = [r["qc"] for r in db.execute("""SELECT json_extract(result,'$.a3.comparison_id') AS qc,
                max(rowid) AS newest FROM jobs WHERE conversation_id=? AND status='completed'
                AND json_extract(routing,'$.intent')='strategy_confirm' AND json_type(result,'$.a3.comparison_id')='text'
                GROUP BY qc ORDER BY newest DESC LIMIT 2""", (conversation_id,))]
            if len(ids) == 2:
                return {"intent": "scenario_lookup", "source": "rule", "comparison_ids": ids[::-1]}
            if len(ids) == 1:
                only = workflow.get_scenario_comparison(ids[0])
                if only and len(only["scenarios"]) > 1:
                    return {"intent": "scenario_lookup", "source": "rule", "comparison_id": ids[0]}
            return {"intent": "scenario_lookup", "source": "rule", "message": t(
                "這段對話目前未有兩次不同的已確認 Qlib 比較，可指名查閱策略開發部已存的情境。",
                "This conversation has fewer than two distinct confirmed Qlib comparisons. You can look up a saved department scenario by name.")}
        if last and last["pair_ids"] and not (_ARCHIVE.search(question) or _COMPARE.search(question) or _ID.search(question)):
            return {"intent": "scenario_lookup", "source": "rule", "comparison_ids": json.loads(last["pair_ids"])}
        if legacy and not (_COMPARE.search(question) or _ARCHIVE.search(question) or _ID.search(question)):
            return None
        if pending and not (_ARCHIVE.search(question) or _ID.search(question)):
            return {"intent": "scenario_lookup", "source": "rule", "pending_comparison_draft_id": pending,
                    "as_of": last["as_of"], "message": t("這份比較草案還沒有回測結果。請核對並確認已完成的草案，或補充待釐清的條件。",
                    "This comparison draft has no result yet. Review and confirm a ready draft, or complete the missing conditions.")}
        found, missing = _reference(workflow, question, current_id, language)
        return {"intent": "scenario_lookup", "source": "rule", "comparison_id": found, "message": missing}
    if portfolio_draft.is_request(question) and portfolio_draft.prepare(question, None, language)["status"] == "ready":
        return None
    prior_draft = strategy_drafts.latest(db, conversation_id)
    parent = pending or (last["id"] if legacy and last["route"] == "strategy_draft" else None)
    found = current_id if source_is_portfolio else None
    explicit_reference = bool(re.search(r"(?i)(?<![a-z0-9])qc-", question) or
                              (_REUSE.search(question) and (_ARCHIVE.search(question) or _LAST.search(question))))
    if last and last["pair_ids"] and not explicit_reference:
        ids = json.loads(last["pair_ids"])
        return {"intent": "scenario_lookup", "source": "rule", "message": t(
            "請在修改條件的訊息內指明要沿用的比較編號。", "Include the comparison ID to revise in the same message as the changes.") +
            "\n\n" + "\n".join(f"- `{i}`" for i in ids)}
    if explicit_reference:
        found, missing = _reference(workflow, question, current_id, language)
        if missing:
            return {"intent": "scenario_lookup", "source": "rule", "message": missing}
        parent = None
    return {"intent": "strategy_draft", "source": "rule", "scenario_comparison": True,
            "revision": int(prior_draft["revision"] or 0) + 1 if prior_draft else 1,
            "previous_draft_id": parent, "previous_comparison_id": found,
            "as_of": as_of or (last["as_of"] if parent else None)}


def previous_spec(stored):
    """Strip result metrics and NAV before passing saved conditions back to the drafter."""
    fields = ("name", "start_date", "end_date", "commission_bps", "slippage_bps", "strategy")
    rows = [{k: row[k] for k in fields if k in row} for row in stored["scenarios"]]
    return {"spec": {"kind": scenario_chat_rules.METHOD, "scenarios": rows}}


def prepare(job, previous, workflow):
    from .qlib_scenarios import metadata, validate_scenarios

    def meta(strategy=None):
        return metadata(as_of=job["as_of"], strategy=strategy) if strategy else metadata(as_of=job["as_of"])

    saved_id = job["routing"].get("previous_comparison_id")
    if previous is None and saved_id:
        stored = workflow.get_scenario_comparison(saved_id)
        if stored is None:
            raise ValueError("已存比較不存在。 / The saved comparison is unavailable.")
        previous = previous_spec(stored)
    if previous and (previous.get("spec") or {}).get("kind") == portfolio_draft.METHOD:
        bounds = meta()
        previous = previous_spec({"scenarios": [{"name": "全期" if job["options"].get("output_language") != "en" else "Full period",
            "start_date": bounds["first_trade_date"], "end_date": bounds["last_date"], "commission_bps":5, "slippage_bps":5}]})
    draft = scenario_chat_rules.prepare(job["question"], previous, meta, job["options"].get("output_language", "zh-Hant"))
    if draft["status"] == "ready":
        rows = draft["spec"]["scenarios"]
        try:
            draft["spec"]["scenarios"] = validate_scenarios(rows, as_of=job["as_of"])
        except ValueError as exc:
            draft.update(status="clarify", spec=None, partial={"scenarios": rows}, message=str(exc))
    return dict(draft, draft_source="qlib_scenarios")


def artifact(stored, question, language, *, draft_id=None):
    title = wording(language)("Qlib 組合比較", "Qlib portfolio comparison")
    markdown = scenario_chat_rules.summarize(stored, question, language)
    result = {"type": "qlib_comparison", "id": stored["id"], "comparison_id": stored["id"],
              "title": title, "summary": markdown, "markdown": markdown, "output_language": language}
    if draft_id:
        result["draft_job_id"] = draft_id
    return result


def pair_artifact(records, language):
    """Compare confirmed runs only on identical requested and realized windows and costs."""
    t = wording(language)
    title = t("最近兩次 Qlib 回測比較", "Last two confirmed Qlib backtests")
    lines = [f"**{title}**"]
    books = []
    for record, ordinal in zip(records, (t("較早", "Earlier"), t("較新", "Later"))):
        lines.append(f"**{ordinal}** · `{record['id']}`")
        result = []
        for row in record["scenarios"]:
            key = qlib_ranking.book_keys(row.get("strategy"))[0]
            gain = row["strategies"][key]["metrics"]["return_pct"]
            rule = qlib_ranking.normalize_strategy(row.get("strategy"))
            period = t("每週", "weekly") if rule["rebalance"] == "weekly" else t("每月", "monthly")
            direction = t("最強", "strongest") if rule["rank_direction"] == "strongest" else t("最弱", "weakest")
            n, k = rule["lookback_sessions"], rule["top_k"]
            fee, slip = row["commission_bps"], row["slippage_bps"]
            dates = f"{row['start']} – {row['end']}"
            if (row["start_date"], row["end_date"]) != (row["start"], row["end"]):
                selected = f"{row['start_date']} – {row['end_date']}"
                dates = t(f"選定 {selected}，實際 {dates}", f"requested {selected}, realized {dates}")
            lines.append(t(f"- {row['name']} · {period}按 {n} 日升幅選{direction} {k} 隻 · {dates} · 單邊佣金 {fee:g}、滑價 {slip:g} 基點 · 扣成本回報 {gain:+.2f}%",
                           f"- {row['name']} · {period}, {k} {direction} by {n}-session return · {dates} · {fee:g} bps commission, {slip:g} bps slippage per side · net {gain:+.2f}%"))
            settings = tuple(row[field] for field in ("start_date", "end_date", "start", "end", "commission_bps", "slippage_bps"))
            result.append((settings, row["name"], gain))
        books.append(result)
    pairs = [(a, b) for a in books[0] for b in books[1] if a[0] == b[0]]
    for earlier, later in pairs:
        diff = later[2] - earlier[2]
        lines.append(t(f"相同時段與成本下，較新「{later[1]}」相對較早「{earlier[1]}」的淨回報差為 {diff:+.2f} 個百分點。",
                       f"At matched dates and costs, later “{later[1]}” minus earlier “{earlier[1]}” returned {diff:+.2f} percentage points."))
    if len(pairs) < len(books[0]) * len(books[1]):
        lines.append(t("所選或實際時段、費率不同的情境無法直接判定哪套規則較好。",
                       "Scenarios with different requested dates, realized dates or cost assumptions cannot establish which rule performed better on equal terms."))
    body = "\n\n".join(lines)
    return {"type": "qlib_comparison_pair", "comparison_ids": [r["id"] for r in records], "title": title,
            "summary": body, "markdown": body, "output_language": language}
