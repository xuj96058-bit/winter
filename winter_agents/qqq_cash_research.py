"""Compare the sealed QQQ constituent cash filter with its controls on identical dates."""
import math
import re
from . import blend_backtest, qqq_lab, qqq_lab_store
from .output_language import wording


def matches(text):
    return bool(re.search(r"QQQ", text, re.I) and re.search(r"弱訊號|弱信号|弱信號|弱勢訊號|weak signals?", text, re.I)
                and re.search(r"現金|现金|cash", text, re.I))


def followup(text):
    return bool(re.search(r"滑[價价點点]|成本|手續費|手续费|年|半年|回撤|風險|风险|drawdown|slippage|costs?|years?", text, re.I))


def run(question, cutoff, language):
    t = wording(language)
    study = qqq_lab_store.load_for(blend_backtest.load(qqq_lab_store.RESULT))
    title = t("QQQ 成分股弱訊號留現金歷史比較", "Historical QQQ constituent cash-filter comparison")
    fields = dict(type="qqq_cash_comparison", title=title, research_only=True, as_of=cutoff, output_language=language)
    if study["end"] > cutoff[:10]:
        msg = t("此研究版本的驗證區間晚於提問的截止日期。", "This study's validation window ends after the requested cutoff.")
        return dict(fields, status="insufficient_evidence", summary=msg, markdown=msg)
    rows = study["decisions"]
    calendars = [r["date"] for r in rows]
    cases = ["base", "double"]
    twice_slippage = bool(re.search(r"(?:滑[價价點点]|slippage).{0,8}(?:雙倍|双倍|加倍|兩倍|两倍|2倍|double)|(?:雙倍|双倍|兩倍|两倍|加倍|double).{0,6}(?:滑[價价點点]|slippage)", question, re.I))
    if twice_slippage:
        cases.append("double_slippage")
    names = {"base": t("一般成本", "Base costs"), "double": t("雙倍佣金及滑價", "Double commission and slippage"),
             "double_slippage": t("只加倍滑價", "Double slippage only")}
    books = {}
    lines = []
    for case in cases:
        for rule in ("filtered", "always", "cash"):
            capital, peak, worst = 100000.0, 100000.0, 0.0
            nav = []
            for row in rows:
                if not row["signal_date"] < row["date"] or not math.isclose(math.fsum(row["scores"])/3, row["mean_score"]):
                    raise ValueError("Invalid dated QQQ ranking.")
                active = rule == "always" or (rule == "filtered" and row["mean_score"] >= row["threshold"])
                if active:
                    daily = row[case] if case != "double_slippage" else ((1+row["zero"]) * (1-.0005)/(1+.0005) * (1-.001)/(1+.001) - 1)
                    capital *= 1 + daily
                peak = max(peak, capital)
                worst = max(worst, 100 * (1-capital/peak))
                nav.append(dict(date=row["date"], nav=capital))
            metrics = dict(return_pct=100*(capital/100000-1), max_drawdown_pct=worst)
            if case in ("base", "double"):
                published = study["comparison"][rule][case]
                qqq_lab._equal(metrics["return_pct"], published["return_pct"])
                qqq_lab._equal(worst, published["eod_max_drawdown_pct"])
            books[f"{case}_{rule}"] = dict(nav=nav, metrics=metrics)
        filtered, always = (books[f"{case}_{key}"]["metrics"] for key in ("filtered","always"))
        lines.append(f"| {names[case]} | {filtered['return_pct']:+.2f}% | {always['return_pct']:+.2f}% | 0.00% | {filtered['max_drawdown_pct']:.2f}% | {always['max_drawdown_pct']:.2f}% |")
    filtered, always = (books[f"base_{key}"]["metrics"]["return_pct"] for key in ("filtered","always"))
    summary = t(f"在可核對的 {len(rows)} 個逐段驗證日，一般成本下，弱訊號留現金相對每日交易的回報差為 {filtered-always:+.2f} 個百分點。",
                f"Across {len(rows)} walk-forward evaluation sessions, holding cash on weak signals changed the standard-cost return by {filtered-always:+.2f} percentage points versus trading every session.")
    description = t("比較以相同評估日、前一交易日的排名和事前鎖定的門檻重播。固定成分名單及已使用過的歷史樣本限制結果的適用範圍。回撤只計收市淨值。",
                    "Each rule uses the same evaluation days, prior-session rankings and walk-forward thresholds. The fixed roster and previously studied sample limit inference. Drawdown uses closing NAV.")
    period = t("實際驗證", "Realized evaluation") + f" {calendars[0]} – {calendars[-1]}."
    gap = bool(re.search(r"(?:兩|两|二|[2-9])\s*年|two years|[2-9]\s*years", question, re.I))
    if gap:
        period += " " + t("現有同版資料不足兩年，兩年期問題仍待驗證。", "This revision does not cover two years. The two-year question remains open.")
    headers = t("| 成本 | 留現金回報 | 每日交易回報 | 全期現金回報 | 留現金回撤 | 每日交易回撤 |",
                "| Cost | Filter return | Always-trade return | Cash return | Filter drawdown | Always-trade drawdown |")
    source = dict(id=study["sha256"], title=title, locator="data/qqq_lab/fixed_roster.json", version=study["sha256"],
                  origin="department_calculation", department="strategy", usage="cited")
    revision = qqq_lab._hash([study["sha256"], cutoff, cases, gap, books])
    return dict(fields, id="QQQ-"+revision[:24], revision_id=revision, source_version=study["sha256"],
                status="partial" if gap else "completed", summary=summary, markdown="\n\n".join([summary, period, description,
                    "\n".join([headers, "|---|---:|---:|---:|---:|---:|", *lines])]),
                start=calendars[0], end=calendars[-1], initial_cash=100000, strategies=books, evidence=[source],
                department_references=[source], threshold_folds=[{k:f[k] for k in ("train_end","test_start","test_end","threshold")} for f in study["folds"]])
