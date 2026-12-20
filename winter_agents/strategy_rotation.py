"""Run a reader-specified sector rotation on a frozen daily archive using the existing Qlib runner."""
from datetime import date
import math
import re

from . import a1, blend_backtest, department_backtest_runner as runner, factor_idea_drafts, strategy_instructions
from .output_language import wording


def compile_rotation(question, source, language, cutoff, previous=None):
    t = wording(language)
    file_text, settings, problems = strategy_instructions.extract_settings(source)
    text, user, errors = strategy_instructions.extract_settings(question)
    if previous and previous.get("rotation"):
        settings.update(previous["rotation"]["settings"])
        settings.pop("dataset_id", None)
        settings["start_date"] = settings.pop("start")
        settings["end_date"] = settings.pop("end")
    settings.update(user)
    if problems or errors:
        raise ValueError("\n".join(problems + errors))
    unknown = set(settings) - {"initial_cash", "start_date", "end_date", "slippage_bps", "commission_bps", "split_date"}
    if unknown:
        raise ValueError(t("板塊輪動支援期間、本金、佣金、滑價與樣本外日期。以下設定尚未能套用，請調整要求。 ",
                           "Sector rotation accepts dates, capital, costs and a holdout date. Unsupported settings include ") +
                         ", ".join(sorted(unknown)))
    if source:
        text = strategy_instructions._WRAPPER.sub("", text.strip())
    text = re.sub(r"^(?:只要草稿|draft only)", "", text, flags=re.I)
    combined = (file_text + " " + text).strip(" ,、。；;\n")
    if previous and previous.get("rotation") and not text.strip(" ,、。；;\n"):
        spec = previous["rotation"]["spec"]
    else:
        if re.search(r"日[内內]|當沖|day trad|即日|[個个]股|成分股|成份股|股票池|qqq|納斯達克|標普", combined, re.I):
            raise ValueError(t("指定期間的多因子回測使用美國 11 隻板塊 ETF 日線。指定股票池及日內交易請使用中文策略草稿。",
                               "Dated factor studies use eleven US sector ETFs. Use Strategy ideas for intraday pools."))
        parsed = factor_idea_drafts._terms(combined)
        if parsed["questions"]:
            raise ValueError("\n".join(parsed["questions"]))
        spec = parsed["spec"]
    blend_backtest._check_spec(spec)
    if spec["mode"] != "rotation":
        raise ValueError("這個版本只支援日線輪動。")
    start = settings.get("start_date", spec["periods"][0]["start"])
    end = settings.get("end_date", min(cutoff, spec["periods"][0]["end"]))
    split = settings.get("split_date")
    for day in [start, end] + ([split] if split else []):
        date.fromisoformat(day)
    if start >= end or end > min(cutoff, spec["periods"][0]["end"]) or (split and not start < split <= end):
        raise ValueError(t(f"請檢查回測或樣本外日期。這份板塊行情可使用至 {min(cutoff, spec['periods'][0]['end'])}。",
                           "Check the test dates and the holdout date against the local archive."))
    config = dict(dataset_id="sector_daily", start=start, end=end, initial_cash=settings.get("initial_cash", 100000),
                  commission_bps=settings.get("commission_bps", 5), slippage_bps=settings.get("slippage_bps", 5))
    if split:
        config["split_date"] = split
    if (not math.isfinite(config["initial_cash"]) or config["initial_cash"] <= 0
            or any(not 0 <= config[k] <= 100 for k in ("commission_bps", "slippage_bps"))):
        raise ValueError(t("本金必須為正數，佣金及滑價各為 0 至 100 基點。", "Invalid starting cash or transaction cost."))
    # Only formula IDs and validated settings are saved. Free-form passages stay in the attachment store.
    factors = " · ".join(f"{f['name'] if language!='en' else f['id']} {f['weight_pct']:g}%" for f in spec["factors"])
    freq = {"daily":"每日","weekly":"每週","monthly":"每月"}[spec["frequency"]]
    summary = t(f"11 隻美國板塊 ETF，{freq}按上次收市資料選前 {spec['top_k']} 隻，下一開市等權持有。",
                f"Rank 11 US sector ETFs {spec['frequency']} at the prior close and hold the top {spec['top_k']} equally at the next open.")
    details = t(f"本金 {config['initial_cash']:,.2f} 美元 · 每邊佣金 {config['commission_bps']:g} 基點 · 滑價 {config['slippage_bps']:g} 基點",
                f"USD {config['initial_cash']:,.2f} · Commission {config['commission_bps']:g} bps · Slippage {config['slippage_bps']:g} bps per side")
    message = "\n\n".join([summary, factors, f"{start} – {end} · {details}"])
    if split:
        message += "\n\n" + t("樣本外起日 ", "Holdout from ") + split
    return dict(status="ready", rotation=dict(spec=spec, settings=config), spec={"kind":"sector_rotation"},
                partial={}, message=message)


def run(draft, language):
    t = wording(language)
    spec, config = draft["rotation"]["spec"], draft["rotation"]["settings"]
    blend_backtest._check_spec(spec)
    calendar = runner._calendar(runner.sector.SNAPSHOT / "XLF.json", False)
    days = [d for d in calendar if config["start"] <= d <= config["end"]]
    if len(days) < 2 or config["start"] < calendar[runner._warmup("blend", spec)]:
        raise ValueError(t("板塊輪動缺少足夠的指標預熱日或交易日，請調整日期。", "Insufficient sessions or warm-up history."))
    windows = {"full": dict(config)}
    split = config.get("split_date")
    if split:
        if split not in days[1:]:
            raise ValueError(t("樣本外起日須為實際交易日。", "The holdout must start on a trading session."))
        windows.update(train=dict(config,end=days[days.index(split)-1]), holdout=dict(config,start=split))
    books, lines = {}, [t("### 板塊輪動回測", "### Sector rotation"), draft["message"],
                        t("| 期間 | 扣成本回報 | 最大回撤 | 成交數 |\n|---|---:|---:|---:|",
                          "| Period | Net return | Max drawdown | Fills |\n|---|---:|---:|")]
    rows = []
    for name, settings in windows.items():
        book, sources = runner._multi("blend", spec, settings)
        m = book["metrics"]
        m["initial_cash"] = config["initial_cash"]
        books[name] = book
        label = {"full":t("全期","Full"), "train":t("開發期","Development"), "holdout":t("樣本外","Holdout")}[name]
        rows.append(f"| {label} · {book['start']} – {book['end']} | {m['return_pct']:+.2f}% | {m['max_drawdown_pct']:.2f}% | {m['trade_count']} |")
    lines[-1] += "\n" + "\n".join(rows)
    result = dict(type="sector_rotation_backtest", strategy_version="sector_rotation_v1", research_only=True,
                  draft_job_id=draft["draft_job_id"], rule_spec=spec, settings=config, history_sources=sources,
                  document=draft.get("document"), metrics=books["full"]["metrics"], **books,
                  markdown="\n\n".join(lines), summary=t("板塊輪動回測", "Sector rotation"))
    digest = a1._digest(result)
    return dict(result, revision_id=digest, id="ROT-" + digest[:20])
