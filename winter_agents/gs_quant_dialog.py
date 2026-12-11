"""Read-only gs-quant follow-ups bound to a specific completed Qlib result."""
import json
import re

from . import portfolio_draft, scenario_chat_rules, scenario_dialog
from .output_language import wording


_TOOL = re.compile(r"gs[-_ ]?quant", re.I)
_METRIC = re.compile(
    r"同跌|[齊齐]跌|(?:同[時时]|同日|一起|全[部數数])下?跌|相[關关](?:性|係數|系数)|波[動动]率|風險貢獻|风险贡献|"
    r"correlation|volatility|risk contribution|(?:fall|fell|decline|down) together|all (?:fall|fell|down|decline)", re.I)
_DATE = re.compile(r"\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?")
_WINDOW = re.compile(r"(\d+)[ -]*(?:個?\s*(?:交易日|日|天)|(?:trading[ -]*)?(?:sessions?|days?))", re.I)
_SIZE = re.compile(r"(?<![a-z0-9])(" + scenario_chat_rules._N + r")\s*(?:隻|只|個\s*ETF|(?:selected\s+)?ETFs?)", re.I)
_QUOTES = re.compile(r'[「“"]([^」”"]+)[」”"]')


def dispatch(db, workflow, conversation_id, question, route, options):
    if route not in ("auto", "a3", "chat") or options.get("confirm_draft_id"):
        return None
    s = scenario_chat_rules._text(question)
    explicit = _TOOL.search(s)
    if not (explicit or _METRIC.search(s)):
        return None
    t = wording(options.get("output_language"))
    lookup = {"intent": "scenario_lookup", "source": "rule", "gs_quant": True}
    if (scenario_dialog._RERUN.search(s) or re.search(
            r"改(?:成|為|用)|換成|調整|改策略|買入|賣出|按.{0,12}排名|選最|"
            r"加[入上]|剔除|\b(?:change|switch|buy|sell|rank by|replace|rerun|add|remove)\b", s)):
        if not explicit:
            return None
        return dict(lookup, message=t("請分開提出策略修改和 gs-quant 查詢。", "Request strategy changes and gs-quant analysis separately."))
    last = db.execute("""SELECT id, status,
            json_extract(result,'$.a3.strategy_version') AS method,
            json_extract(result,'$.chat.gs_quant_job') AS legacy,
            coalesce(json_extract(result,'$.a3.comparison_id'),json_extract(result,'$.chat.comparison_id')) AS qc,
            json_extract(result,'$.chat.comparison_ids') AS pair,
            coalesce(json_extract(result,'$.strategy_draft.draft_source'),json_extract(routing,'$.pending_comparison_draft_id')) AS pending
        FROM jobs WHERE conversation_id=? ORDER BY rowid DESC LIMIT 1""", (conversation_id,)).fetchone()
    current = last["qc"] if last and last["status"] == "completed" else None
    legacy = (last["id"] if last["method"] == portfolio_draft.METHOD else last["legacy"]) if last and last["status"] == "completed" else None
    scoped = re.search(r"qlib|qc-|板塊|(?:剛才|刚才|選出|入選|selected).*etf", s)
    if not explicit and not (scoped or current or legacy or (last and last["pair"])):
        return None
    if scenario_chat_rules._SECURITY.search(s):
        return dict(lookup, message=t("助手可以分析該次入選的整組 ETF。請移除指定的代碼。",
                                      "The assistant analyzes the full selection. Omit individual tickers.")) if explicit else None
    if re.search(r"qc-|已[儲储存保]|保存|saved|(?:最新|latest).{0,12}(?:比較|comparison)", s):
        code, error = scenario_dialog._reference(workflow, question, current, options.get("output_language"))
        return dict(lookup, comparison_id=code, message=error)
    if last and last["pair"]:
        return dict(lookup, comparison_ids=json.loads(last["pair"]))
    if current:
        return dict(lookup, comparison_id=current)
    if legacy:
        return dict(lookup, gs_quant_job=legacy)
    if last and last["pending"] and (last["pending"] == "qlib_scenarios" or last["pending"].startswith("job-")):
        lookup["pending_comparison_draft_id"] = last["id"] if last["pending"] == "qlib_scenarios" else last["pending"]
    return dict(lookup, message=t(
        "請先打開一筆已完成的 Qlib 組合回測，或在問題中指定已存的 QC 比較編號。",
        "Open a completed Qlib portfolio backtest or include a saved QC comparison ID in the question."))


def reply(app, job, language):
    from . import gs_quant_risk

    t = wording(language)
    ref, question = job["routing"], job["question"]
    artifact = {"type": "gs_quant_analysis", "output_language": language,
                "title": t("gs-quant 入選組合分析", "gs-quant selected portfolio analysis")}

    def answer(text):
        return dict(artifact, markdown=text, summary=text)

    if pair := ref.get("comparison_ids"):
        artifact.update(type="qlib_comparison_pair", comparison_ids=pair)
        return answer(t("請在 gs-quant 問題中指定其中一個比較編號。", "Include one of these IDs in the gs-quant question.") +
                      "\n\n" + "\n".join(f"- {i}" for i in pair))
    row = None
    if code := ref.get("comparison_id"):
        record = app.workflow.get_scenario_comparison(code)
        if not record:
            return t("找不到已存比較。", "Saved comparison unavailable.")
        artifact.update(type="qlib_comparison", comparison_id=code)
        rows = record["scenarios"]
        quoted = _QUOTES.findall(question)
        if quoted:
            matches = [r for r in rows if r["name"] in quoted]
        elif len(rows) == 1:
            matches = rows
        else:
            matches = [r for r in rows if r["name"] in question]
        if len(matches) != 1 or len(quoted) > 1:
            return answer(t("請在 gs-quant 問題中用引號指定一個情境。", "Include one quoted scenario name in the gs-quant question.") +
                          "\n\n" + "\n".join(f"- {r['name']}" for r in rows))
        row = matches[0]
        question = question.replace(row["name"], "") if quoted or len(rows) > 1 else question
    else:
        previous = app.get_job(ref["gs_quant_job"])
        if not previous or previous["conversation_id"] != job["conversation_id"]:
            return t("找不到這次組合回測。", "Portfolio backtest unavailable.")
        record = previous["result"]["a3"]
        artifact["gs_quant_job"] = previous["id"]
    s = scenario_chat_rules._text(scenario_dialog._ID.sub("", question))
    counts = _SIZE.findall(s)
    s = _SIZE.sub("", s)
    dates = _DATE.findall(s)
    windows = _WINDOW.findall(_DATE.sub("", s))
    if (len(dates) > 1 or len(windows) > 1 or (windows and windows[0] not in ("20", "60"))
            or re.search(r"\d|[一二三四五六七八九十]+個?(?:交易日|天|日)", _WINDOW.sub("", _DATE.sub("", s)))):
        return answer(t("請用 YYYY-MM-DD 指定一個訊號日，選 20 或 60 個交易日。", "Use one YYYY-MM-DD signal date and 20 or 60 sessions."))
    window = int(windows[0]) if windows else 60
    try:
        prepared = gs_quant_risk.prepare(record, row)
        selected_date = prepared["decisions"][-1]["signal_date"]
        if dates:
            y, m, d = map(int, re.findall(r"\d+", dates[0]))
            selected_date = f"{y:04d}-{m:02d}-{d:02d}"
        decision = next((d for d in prepared["decisions"] if d["signal_date"] == selected_date), None)
        if counts and decision:
            try:
                sizes = {scenario_chat_rules._count(c) for c in counts}
            except (KeyError, ValueError):
                sizes = set()
            size = len(decision["selected"])
            if sizes != {size}:
                return answer(t(f"{selected_date} 共選出 {size} 隻 ETF。請核對比較編號、情境或訊號日。",
                                f"{size} ETFs were selected on {selected_date}. Check the comparison ID, scenario or signal date."))
        data = gs_quant_risk.analyze(prepared, selected_date, window)
    except (ValueError, RuntimeError) as exc:
        return answer(str(exc))
    artifact["gs_quant"] = data
    corr = f"{data['mean_corr']:.2f}" if data["mean_corr"] is not None else t("不適用", "N/A")
    names = ", ".join(data["selected"])
    heading = (row["name"] + " · " if row else "") + f"gs-quant {data['version']}"
    n, start, end = data["all_down_days"], data["start"], data["signal_date"]
    vol, all_vol = data["vol_pct"], data["universe_vol_pct"]
    contributions = []
    for asset in data["assets"]:
        share = asset["risk_share_pct"]
        pct = f"{share:.2f}%" if share is not None else t("不適用", "N/A")
        contributions.append(f"{asset['symbol']} {pct}")
    shares = "\n\n" + t("各 ETF 對組合變異數的貢獻佔比為 ", "Shares of portfolio variance are ") + ", ".join(contributions)
    return answer(t(
        f"**{window} 個交易日中有 {n} 天，{names} 全部下跌。**\n\n{heading} · {end} 收市選出，{data['trade_date']} 調倉。"
        f"以 {start} 至 {end} 的含息日回報計算，平均兩兩相關係數為 {corr}。"
        f"按等權計算，入選組合年化波動率為 {vol:.2f}%，全部 11 隻為 {all_vol:.2f}%。"
        "這是對當次入選 ETF 的歷史分析，年化按 252 個交易日計。",
        f"**{names} all fell on {n} of {window} sessions.**\n\n{heading} · Selected at the {end} close for the {data['trade_date']} rebalance. "
        f"Daily returns including dividends from {start} to {end} had mean pairwise correlation {corr}. "
        f"Equal-weight historical volatility annualized over 252 sessions was {vol:.2f}% for this selection and {all_vol:.2f}% for all 11 ETFs.") +
        (shares if contributions else ""))
