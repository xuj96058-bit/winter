"""Execute a confirmed Winter portfolio draft in the local Qlib environment."""
from datetime import date
from pathlib import Path

from . import a1, portfolio_draft, qlib_portfolio_data
from .output_language import wording
from .qlib_worker_io import run_worker


def _compare(result, language):
    t = wording(language)
    rows = result["strategies"]
    ranked = rows["ranked_top3"]["metrics"]
    hold = rows["equal_hold"]["metrics"]
    diff = ranked["return_pct"] - hold["return_pct"]
    summary = t(
        f"每週前三名扣成本回報 {ranked['return_pct']:+.2f}%，11 隻期初等權持有 {hold['return_pct']:+.2f}%，差距 {diff:+.2f} 個百分點。",
        f"Weekly top three returned {ranked['return_pct']:+.2f}% after costs. All eleven held from inception returned {hold['return_pct']:+.2f}%, a difference of {diff:+.2f} percentage points.",
    )
    table = [summary, "", f"{result['start']} – {result['end']}", "",
             t("| 組合 | 扣成本回報 | 期末淨值（美元） | 最大回撤 | 佣金與滑價（美元） |",
               "| Portfolio | Net return | Final NAV (USD) | Max drawdown | Fees and slippage (USD) |"),
             "|---|---:|---:|---:|---:|"]
    for key, name in (
        ("ranked_top3", t("每週前三名等權", "Weekly top three")),
        ("equal_hold", t("11 隻期初等權後持有", "All eleven, buy and hold")),
        ("equal_weekly", t("11 隻每週恢復等權", "All eleven, rebalanced weekly")),
    ):
        m = rows[key]["metrics"]
        table.append(f"| {name} | {m['return_pct']:+.2f}% | {m['ending_nav']:,.2f} | "
                     f"{m['max_drawdown_pct']:.2f}% | {m['total_commission'] + m['total_slippage']:,.2f} |")
    return summary, "\n".join(table)


def run_portfolio_backtest(spec, *, as_of, draft_job_id, output_language="zh-Hant", progress=None, autonomous=False):
    spec = portfolio_draft.validate_spec(spec)
    if not isinstance(draft_job_id, str) or not draft_job_id.strip():
        raise ValueError("Missing confirmed portfolio draft.")
    cutoff = date.fromisoformat(as_of).isoformat()
    t = wording(output_language)
    if progress:
        progress(t("正在核對 11 隻板塊 ETF 的封存行情。", "Checking archived daily bars for the eleven sector ETFs."))
    bars, provenance = qlib_portfolio_data.load_portfolio_data(cutoff)
    settings = {k: spec[k] for k in ("initial_cash", "commission_bps", "slippage_bps")}
    worker = Path(__file__).with_name("qlib_portfolio_worker.py")
    if progress:
        progress(t("Qlib 正在本機模擬前三名及兩種等權組合。", "Qlib is simulating the top three and both equal-weight portfolios locally."))
    result = run_worker(worker, dict(settings, bars=bars, end_date=cutoff), output_language=output_language)
    summary, markdown = _compare(result, output_language)
    artifact = dict(result, type="backtest", strategy_version=portfolio_draft.METHOD,
                    rule_source="assistant_historical_draft" if autonomous else "confirmed_draft", rule_spec=spec, rule_hash=a1._digest(spec),
                    draft_job_id=draft_job_id, as_of=cutoff, output_language=output_language,
                    title=t("Qlib 板塊輪動與等權組合", "Qlib sector rotation and equal-weight portfolios"),
                    summary=summary, markdown=markdown, history_sources=provenance,
                    metrics=result["strategies"]["ranked_top3"]["metrics"], **settings)
    artifact["revision_id"] = a1._digest(artifact)
    artifact["id"] = "A3-" + artifact["revision_id"][:20]
    return artifact
