"""Offline replay CLI with frozen inputs, checks, logs and a local HTML report."""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import hashlib
import html
import importlib.metadata
import json
import math
from pathlib import Path
import platform
import sys
from unittest.mock import patch

import numpy as np
import pandas as pd

from . import __version__
from .policies import FixedPolicy, RuleConfig, RulePolicy, market_observations

BASE_COMMIT = "8d3460b3f4367da6aeed681328be161c69ed9418"
LIMITATIONS = [
    "這是第一階段工程回放。人工規則未訓練，結果不是獨立樣本外績效驗證。",
    "2025 與部分 2026 資料曾參與既有研究；FINRA 使用估計發布落後及最新版本，歷史成分來源與覆蓋尚未完整核實。",
    "QFQ／碎股研究單位；沒有模擬實盤借券、保證金、利息、稅費或交易所排隊。",
    "資金／持倉限制可以拒絕增倉；拒單不等於成交。期末新指令若沒有下一交易日，保留為未執行。",
]


def clean_json(value):
    if isinstance(value, dict):
        return {str(k): clean_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean_json(v) for v in value]
    if isinstance(value, (np.generic,)):
        return clean_json(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (Path, pd.Timestamp, datetime)):
        return str(value)
    return value


def write_json(path, value):
    path.write_text(json.dumps(clean_json(value), ensure_ascii=False, indent=2,
                               allow_nan=False) + "\n", encoding="utf-8")


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_configuration(root, config_path):
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    if config.get("stage") != 1 or config.get("completion_policy") != "constrained":
        raise ValueError("Stage 1 requires stage=1 and explicit constrained completion")
    if pd.Timestamp(config["start"]) > pd.Timestamp(config["end"]):
        raise ValueError("Start date must not be after end date")
    for field in ("initial_cash", "cost_bps"):
        value = config[field]
        if isinstance(value, bool) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{field} must be finite and nonnegative")
    if config["initial_cash"] <= 0:
        raise ValueError("initial_cash must be positive")
    RuleConfig(**config["rules"])
    # The upstream config module imports dotenv. Suppress that side effect and
    # instantiate the recorded public settings directly: no .env or env overrides.
    with patch("dotenv.load_dotenv", return_value=False):
        from ndxbots.config import Settings
    frozen = json.loads((root / "config" / "baseline_settings.json").read_text(encoding="utf-8-sig"))
    for key in ("plate_keywords", "extra_codes", "strategy_factors", "strategy_invert", "rebalance_weekdays"):
        frozen[key] = tuple(frozen[key])
    frozen.update(data_root=root / "data", intraday_root=root / "data" / "intraday" / "kline")
    settings = replace(Settings(**frozen), bt_start=config["start"], bt_end=config["end"],
                       initial_cash=float(config["initial_cash"]), cost_bps=float(config["cost_bps"]),
                       regime_missing_policy="error")
    return config, settings


def verify_inputs(data):
    manifest_path = data / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError("Missing data snapshot. Run scripts/prepare_data.py first.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    # Input hash verification is intentionally strict; never silently use stale data.
    entries = manifest.get("files", [])
    if not entries:
        raise ValueError("Snapshot manifest has no files")
    expected = set()
    for entry in entries:
        relpath = entry["snapshot_path"]
        if Path(relpath).is_absolute():
            raise ValueError("Snapshot paths must be relative")
        path = (data / relpath).resolve()
        if not path.is_relative_to(data.resolve()):
            raise ValueError("Snapshot path escapes data directory")
        canonical = path.relative_to(data.resolve()).as_posix().casefold()
        if canonical in expected:
            raise ValueError(f"Duplicate snapshot path: {relpath}")
        expected.add(canonical)
        if not path.is_file() or sha256(path) != entry["snapshot_sha256"]:
            raise ValueError(f"Input changed or is missing: {relpath}; rebuild snapshot explicitly")
    mandatory = {"panel/daily.parquet", "factors/daily.parquet", "strategy/scored.parquet",
                 "regime/daily.parquet", "intraday/calendar.parquet"}
    if not mandatory.issubset(expected):
        raise ValueError(f"Manifest omits mandatory files: {sorted(mandatory - expected)}")
    actual = {p.relative_to(data).as_posix().casefold() for p in data.rglob("*") if p.is_file()}
    extra = actual - expected - {"manifest.json"}
    if extra:
        raise ValueError(f"Unmanifested snapshot files: {sorted(extra)}")
    return manifest


def load_inputs(root, settings):
    data = root / "data"
    manifest = verify_inputs(data)
    scope = manifest["scope"]
    if (pd.Timestamp(settings.bt_start) < pd.Timestamp(scope["backtest_start"])
            or pd.Timestamp(settings.bt_end) > pd.Timestamp(scope["backtest_end"])):
        raise ValueError("Requested dates exceed the frozen minute snapshot")
    frames = [pd.read_parquet(data / name) for name in (
        "panel/daily.parquet", "factors/daily.parquet", "strategy/scored.parquet")]
    for name, frame in zip(("panel", "factors", "scored"), frames):
        frame["date"] = pd.to_datetime(frame.date).dt.normalize()
        if frame.duplicated(["date", "code"]).any():
            raise ValueError(f"Duplicate date/code rows in {name}")
    panel, factors, scored = frames
    dates = pd.DatetimeIndex(panel.loc[panel.code.eq(settings.benchmark), "date"].sort_values())
    if pd.Timestamp(settings.bt_start) not in dates or pd.Timestamp(settings.bt_end) not in dates:
        raise ValueError("Replay boundaries must be observed benchmark sessions")
    observations = market_observations(panel, settings.benchmark)
    required = observations.loc[settings.bt_start:settings.bt_end]
    if required.empty or required.isna().any().any():
        raise ValueError("Market feature warmup or replay coverage is incomplete")
    return frames, observations, manifest


def result_checks(result, settings):
    curve = result["curve"]
    checks = {
        "one_decision_per_session": len(result["decisions"]) == len(curve),
        "decision_dates_unique": not result["decisions"].date.duplicated().any(),
        "allowed_actions": bool(result["decisions"].multiplier.isin([0, 0.5, 1]).all()),
        "no_cash_borrowing": bool(curve.cash.ge(-1e-7).all()),
        "positive_nav": bool(curve.equity.gt(0).all()),
        "holding_limit": bool(curve.n_hold.le(settings.max_hold).all()),
        "no_execution_failures": result["audit"].get("execution_failure_rows", 0) == 0,
        "no_stale_held_prices": result["audit"]["stale_position_marks"] == 0,
        "no_missing_signal_quotes": result["audit"]["signal_missing_quotes"] == 0,
    }
    decisions = result["decisions"]
    checks["multiplier_applied_once"] = bool(np.allclose(
        decisions.target_gross, decisions.original_gross * decisions.multiplier,
        rtol=0, atol=1e-12))
    prior = dict(zip(pd.to_datetime(curve.date).iloc[1:], pd.to_datetime(curve.date).iloc[:-1]))
    fills = result["fills"]
    checks["fills_exactly_next_session"] = all(
        pd.Timestamp(row.signal_date) == prior.get(pd.Timestamp(row.date))
        for row in fills.itertuples())
    for key in ("max_pnl_conservation_error", "max_fill_nav_conservation_error"):
        checks[key] = result["audit"][key] <= max(1e-7, float(curve.equity.max()) * 1e-10)
    if not all(checks.values()):
        raise AssertionError(f"Replay invariant failed: {[k for k, v in checks.items() if not v]}")
    return checks


def metrics(result, settings):
    curve, completion, decisions = result["curve"], result["completion"], result["decisions"]
    nav = curve.equity
    equity_with_start = pd.Series([settings.initial_cash, *nav.tolist()])
    fills = result["fills"]
    return {
        "sessions": len(curve), "start": str(curve.date.iloc[0].date()),
        "end": str(curve.date.iloc[-1].date()), "initial_cash": settings.initial_cash,
        "ending_equity": float(nav.iloc[-1]), "total_return": float(nav.iloc[-1] / settings.initial_cash - 1),
        "max_drawdown": float((equity_with_start / equity_with_start.cummax() - 1).min()),
        "fill_rows": len(fills), "costs": float(fills.cost.sum()),
        "action_counts": {str(k): int(v) for k, v in decisions.multiplier.value_counts().sort_index().items()},
        "execution_status_counts": {str(k): int(v) for k, v in completion.execution_status.value_counts().items()},
        "terminal_pending_orders": result["audit"]["last_unexecuted_order_rows"],
        "minimum_cash": float(curve.cash.min()),
    }


def save_case(directory, result, observations, settings):
    directory.mkdir(parents=True, exist_ok=False)
    # CSV uses UTF-8 BOM to make Chinese and column names readable in Excel.
    for name, value in result.items():
        if isinstance(value, pd.DataFrame):
            if name == "scored":
                continue
            if name == "decisions":
                value = value.merge(observations.reset_index(), on="date", how="left", validate="one_to_one")
            value.to_csv(directory / f"{name}.csv", index=False, encoding="utf-8-sig")
    summary = metrics(result, settings)
    write_json(directory / "summary.json", summary)
    write_json(directory / "audit.json", result["audit"])
    checks = result_checks(result, settings)
    write_json(directory / "checks.json", checks)
    (directory / "stats.txt").write_text(result["stats"], encoding="utf-8")
    return summary, checks


def check_baseline_identity(baseline, always_one):
    compared = []
    for key in ("curve", "fills", "holdings", "targets", "completion", "logs"):
        if key not in baseline:
            continue
        a, b = baseline[key], always_one[key]
        cols = [c for c in a.columns if c != "agent_reason"]
        pd.testing.assert_frame_equal(a[cols].reset_index(drop=True), b[cols].reset_index(drop=True),
                                      check_exact=True)
        compared.append(key)
    return {"passed": True, "compared_tables": compared, "comparison": "exact; only agent_reason excluded"}


def render_report(output, summaries, acceptance):
    labels = {"baseline": "基準：修正後的資金受限回測", "always_one": "Agent 固定 ×1",
              "always_half": "Agent 固定 ×0.5", "always_zero": "Agent 固定 ×0", "rules": "人工規則示例"}
    rows, details = [], []
    for name, summary in summaries.items():
        counts = summary["execution_status_counts"]
        rows.append(f'<tr><td><a href="{name}/summary.json">{html.escape(labels.get(name, name))}</a></td>'
                    f'<td>{summary["ending_equity"]:,.2f}</td><td>{summary["total_return"]:.2%}</td>'
                    f'<td>{summary["max_drawdown"]:.2%}</td><td>{summary["costs"]:,.2f}</td>'
                    f'<td>{counts.get("rejected", 0)}</td><td>{counts.get("capped", 0)}</td>'
                    f'<td>{summary["terminal_pending_orders"]}</td></tr>')
        actions = " / ".join(f'×{k}: {v} 日' for k, v in summary["action_counts"].items())
        details.append(f'<li><b>{html.escape(labels.get(name, name))}</b>：{html.escape(actions)}。 '
                       f'<a href="{name}/decisions.csv">每日觀察與決策</a> · '
                       f'<a href="{name}/fills.csv">模擬成交</a> · '
                       f'<a href="{name}/completion.csv">成交與拒單狀態</a> · '
                       f'<a href="{name}/curve.csv">帳戶曲線資料</a></li>')
    notes = "".join(f"<li>{html.escape(note)}</li>" for note in LIMITATIONS)
    status = "通過" if acceptance.get("passed") else "未通過"
    body = f'''<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<title>Early Winter · 第一階段驗收</title><style>
body{{font:16px/1.7 system-ui,"Microsoft JhengHei",sans-serif;color:#173128;background:#f4f6f1;max-width:1150px;margin:40px auto;padding:0 24px}}
h1{{font-size:32px;margin-bottom:0}}h2{{margin-top:30px;font-size:21px}}p{{max-width:980px}}
.status{{display:inline-block;background:#dceadd;padding:6px 15px;border-radius:20px}}
table{{border-collapse:collapse;width:100%;background:white;font-size:14px}}td,th{{border-bottom:1px solid #dce4dc;padding:12px;text-align:right}}td:first-child,th:first-child{{text-align:left}}
a{{color:#17624b}}li{{margin:9px 0}}.note{{padding:14px 20px;background:#fff3d7;border-left:4px solid #b68b32}}
</style><h1>Early Winter <small>第一階段</small></h1>
<p>本機歷史資料 → 規則決策 → 下一交易日模擬執行 → 決策、成交與拒單紀錄</p>
<p>回放區間：{html.escape(next(iter(summaries.values()))['start'])} 至 {html.escape(next(iter(summaries.values()))['end'])}，共 {next(iter(summaries.values()))['sessions']} 個交易日。</p>
<span class="status">{'完整工程驗收' if acceptance.get('command') == 'verify' else '本次回放不變條件檢查'}：{status}</span>
<p class="note">目前是離線規則版，沒有訓練模型、連接大模型或送出券商委託。下列數字供核對程式行為，不代表規則已被證明有效。</p>
<h2>同一資料與成本下的回放</h2><table><thead><tr><th>模式</th><th>期末淨值</th><th>累計報酬</th><th>最大回撤</th><th>模擬成本</th><th>拒單</th><th>預算受限</th><th>期末待執行</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
<h2>逐日紀錄</h2><ul>{''.join(details)}</ul>
<h2>驗收與版本</h2><p><a href="acceptance.json">驗收結果</a> · <a href="run_manifest.json">本次設定、程式與資料雜湊</a></p>
<p>{'本次已檢查固定 ×1 與無 agent 的資金受限基準逐項一致，固定 ×0 全程無成交。' if acceptance.get('command') == 'verify' else '本次是單一模式回放；執行 verify 才會進行固定 ×1 基準一致與 ×0 無成交驗收。'}各模式檢查 T+1 成交、現金非負、持倉上限、帳戶守恆及三種合法動作。</p>
<h2>解讀限制</h2><ul>{notes}</ul></html>'''
    (output / "report.html").write_text(body, encoding="utf-8")


def main(root):
    parser = argparse.ArgumentParser(description="Early Winter stage 1: offline ndxbots replay")
    parser.add_argument("command", choices=("verify", "run"), nargs="?", default="verify")
    parser.add_argument("--policy", choices=("rules", "fixed"), default="rules")
    parser.add_argument("--multiplier", type=float, choices=(0, 0.5, 1), default=1)
    parser.add_argument("--config", type=Path, default=root / "config" / "agent.json")
    parser.add_argument("--output", type=Path, help="New output directory; existing paths are never overwritten")
    args = parser.parse_args()
    timestamp = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=8))).strftime("%Y%m%d-%H%M%S-%f")
    output = (args.output or root / "runs" / timestamp).resolve()
    if output.exists():
        parser.error(f"Output directory already exists: {output}")
    output.mkdir(parents=True)
    try:
        config, settings = load_configuration(root, args.config)
        print("Checking frozen input files...", flush=True)
        frames, observations, manifest = load_inputs(root, settings)
        from ndxbots.backtest.intraday import run_intraday_backtest
        from ndxbots.backtest.intraday_prices import IntradayPriceStore
        rules = RulePolicy(observations, RuleConfig(**config["rules"]))
        if args.command == "verify":
            cases = {"baseline": None, "always_one": FixedPolicy(1), "always_half": FixedPolicy(0.5),
                     "always_zero": FixedPolicy(0), "rules": rules}
        else:
            cases = {"rules" if args.policy == "rules" else f"fixed_{args.multiplier:g}":
                     rules if args.policy == "rules" else FixedPolicy(args.multiplier)}
        store = IntradayPriceStore(settings.intraday_root)
        results, summaries, checks = {}, {}, {}
        for name, policy in cases.items():
            print(f"Replaying {name}...", flush=True)
            result = run_intraday_backtest(settings, *frames, minute_store=store,
                                          completion_policy="constrained", exposure_policy=policy)
            summaries[name], checks[name] = save_case(output / name, result, observations, settings)
            results[name] = result
        acceptance = {"passed": True, "command": args.command, "case_checks": checks}
        if args.command == "verify":
            acceptance["baseline_identity"] = check_baseline_identity(results["baseline"], results["always_one"])
            zero = results["always_zero"]
            flat = zero["fills"].empty and bool(zero["curve"].equity.eq(settings.initial_cash).all())
            if not flat:
                raise AssertionError("Always-zero policy must remain cash with no fills")
            acceptance["always_zero_no_fills_and_flat_equity"] = flat
        code_paths = [root / "run.py", *sorted((root / "src").rglob("*.py")),
                      *sorted((root / "vendor" / "ndxbots" / "src").rglob("*.py"))]
        packages = {name: importlib.metadata.version(name) for name in ("pandas", "numpy", "pyarrow", "PyYAML", "python-dotenv")}
        run_manifest = {"version": __version__, "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                        "source_commit": BASE_COMMIT, "python": platform.python_version(), "packages": packages,
                        "config": config, "settings": asdict(settings), "network_used": False,
                        "broker_orders_sent": False, "model_trained": False,
                        "data_manifest_sha256": sha256(root / "data" / "manifest.json"),
                        "config_sha256": sha256(args.config),
                        "baseline_settings_sha256": sha256(root / "config" / "baseline_settings.json"),
                        "code_sha256": {str(p.relative_to(root)).replace("\\", "/"): sha256(p) for p in code_paths},
                        "limitations": LIMITATIONS}
        write_json(output / "run_manifest.json", run_manifest)
        write_json(output / "acceptance.json", acceptance)
        render_report(output, summaries, acceptance)
        print(f"PASS: {output / 'report.html'}", flush=True)
        return 0
    except Exception as exc:
        write_json(output / "failure.json", {"passed": False, "error_type": type(exc).__name__, "error": str(exc)})
        print(f"FAILED: {type(exc).__name__}: {exc}\nDiagnostic: {output / 'failure.json'}", file=sys.stderr)
        return 1
