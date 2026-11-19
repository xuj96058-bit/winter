"""Read-only, source-aware strategy descriptions and historical chart loaders."""
from __future__ import annotations

from copy import deepcopy
import html
import json
import math
from pathlib import Path, PurePosixPath
import unicodedata

import pandas as pd

from . import data


LEGACY = {
    "v4": {"name": "v4 · 半倉起點與原策略風險", "directory": "runs/stage4-diagnosed-20261025", "case": "primary",
           "summary": "以原策略為底，按市場風險與原策略自身風險調整曝險；每段使用當時已凍結的候選。",
           "source": "src/early_winter/half_centered_policy.py · src/early_winter/training_v4.py",
           "stages": [("觀察資料", "QQQ 每日收盤\n原策略扣成本淨值"), ("計算因子", "市場趨勢、波動、回撤\n原策略收益、波動、回撤"),
                      ("凍結每段候選", "50 個候選／歷史前綴選參\n每段保存實際參數"), ("風險與恢復", "預設 0.5／風險時 0\n符合增倉條件才到 1"),
                      ("執行與評估", "收盤決策 → 下一交易日\n扣成本淨值與對照實驗")],
           "detail": "這是原策略的曝險控制器。乘數 0、0.5、1 表示原策略允許曝險的比例，實際持倉仍受成交、資金與風控限制。緊急條件是 QQQ 年化波動 ≥40%、63 日回撤 ≤−12%，或原策略 63 日回撤觸及該段停損門檻。恢復需要確認期與排定的檢查日。"},
    "v3": {"name": "v3 · 加權評分與分段恢復", "directory": "runs/stage3-user-score-20261025", "case": "weighted_search",
           "summary": "以 Sharpe、回撤、收益、穩定度比較候選，並用確認期與分階段恢復控制增倉。",
           "source": "src/early_winter/recovery_policy.py · src/early_winter/scoring_v3.py",
           "stages": [("市場資料", "QQQ 收盤\n原策略交易與帳戶"), ("計算風險", "MA60／20 日波動\n63 日回撤"),
                      ("訓練期選模", "35% Sharpe、25% 回撤\n25% 收益、15% 穩定"), ("曝險與恢復", "減倉／停倉條件\n恢復門檻、確認、檢查日"),
                      ("後續段回放", "使用凍結候選\n扣成本與固定倉位比較")],
           "detail": "權重是同一候選組內的評分比例，不是交易因子的持倉權重。恢復策略可採直接或分階段模式，實際使用方式以該段保存的參數為準。"},
    "v2": {"name": "v2 · 逐段選擇風險門檻", "directory": "runs/stage2-first", "case": "walk_forward",
           "summary": "從有限門檻組合中，僅用當時歷史前綴選參，再將選定規則固定於後續區間。",
           "source": "src/early_winter/training.py · src/early_winter/policies.py",
           "stages": [("市場資料", "QQQ 收盤\n原策略曝險與帳戶"), ("因子", "MA60／20 日波動\n63 日回撤"),
                      ("逐段選參", "初始訓練 252 交易日\n後續每段 63 交易日"), ("門檻規則", "候選以收益及回撤排序\n輸出乘數 0／0.5／1"),
                      ("凍結回放", "下一交易日執行\n與固定半倉及原策略比較")],
           "detail": "選模目標是 CAGR 減去最大回撤幅度；每一段只使用訓練截止日以前的資料。此處的原始回放已參與研究開發，仍屬歷史研究。"},
    "v1": {"name": "v1 · 固定曝險與規則基準", "directory": "runs/stage1-acceptance", "case": "rules",
           "summary": "建立原策略、固定倉位與人工風險規則對照，驗證曝險控制和交易回放。",
           "source": "src/early_winter/policies.py",
           "stages": [("原策略", "既有選股與目標持倉"), ("QQQ 風險", "MA60／20 日波動\n63 日回撤"),
                      ("固定或規則", "固定 0／0.5／1\n或人工風險門檻"), ("目標曝險", "原策略預算 × 乘數"),
                      ("交易回放", "保留成本與成交限制\n比較基準結果")],
           "detail": "人工規則用來驗證流程。預設波動減倉／停倉門檻為 25%／35%，回撤門檻為 −6%／−12%；收盤低於 MA60 時降低曝險。固定倉位對照不使用這些因子。"},
}

FACTOR_ROWS = [
    {"name": "市場趨勢", "definition": "QQQ 收盤與過去 60 個收盤的平均比較。", "usage": "控制增倉／降低曝險；不是直接選股訊號。", "key": "benchmark_close / benchmark_ma60"},
    {"name": "市場波動", "definition": "QQQ 日收益過去 20 期樣本標準差 × √252。", "usage": "超過門檻時降低曝險或停倉。", "key": "benchmark_vol20"},
    {"name": "市場回撤", "definition": "QQQ 收盤 ÷ 過去 63 個收盤最高值 − 1。", "usage": "控制市場風險與恢復資格。", "key": "benchmark_drawdown63"},
]
SHADOW_ROWS = [
    {"name": "原策略近期收益", "definition": "原策略扣成本淨值 ÷ 20 期前淨值 − 1。", "usage": "啟用增倉的候選要求收益 > 0；h002 不啟用此增倉判斷。", "key": "shadow_return20"},
    {"name": "原策略波動", "definition": "原策略過去 21 個日收益樣本標準差 × √252。", "usage": "啟用增倉時需低於該段 shadow_vol_limit。", "key": "shadow_volatility21"},
    {"name": "原策略回撤", "definition": "原策略淨值 ÷ 過去 63 個淨值最高值 − 1。", "usage": "觸及 shadow_stop_drawdown 停倉；啟用增倉時另要求回撤 > −4%。", "key": "shadow_drawdown63"},
]


def book_runs(store):
    """Read managed descriptions fresh so edits/deletions immediately take effect."""
    try:
        from memory_training.book_research import list_runs, get_run
    except ImportError:
        return []
    result = []
    for item in list_runs(store):
        run_id = item.get("run_id", item.get("id"))
        if not run_id:
            continue
        run = item if "strategies" in item else get_run(store, run_id)
        if run:
            result.append(run)
    return result


def catalog(root, entries, store):
    available = {entry["id"] for entry in entries if not entry.get("errors")}
    items = []
    for version, description in LEGACY.items():
        if description["directory"] in available:
            items.append({"id": "legacy-" + version, "name": description["name"], "kind": "既有策略",
                          "summary": description["summary"], "version": version, "status": "歷史研究",
                          "experiment_id": description["directory"]})
    runs = book_runs(store)
    for run in runs:
        source_current = run.get("status") not in {"deleted", "stale", "source_deleted", "source_changed"}
        for number, strategy in enumerate(run.get("strategies", []), 1):
            ident = str(strategy.get("id", strategy.get("candidate_id", number)))
            name = strategy.get("name", ident) if source_current else "來源已變更的歷史策略"
            items.append({"id": f"book-{run['run_id']}-{ident}", "name": name,
                          "kind": "獨立蠟燭圖", "summary": strategy.get("hypothesis", "") if source_current else "",
                          "status": run.get("status", "待驗證"), "run": run, "record": strategy,
                          "source_current": source_current})
    return items, runs


def legacy_detail(root, version):
    result = deepcopy(LEGACY[version])
    result["factors"] = deepcopy(FACTOR_ROWS + (SHADOW_ROWS if version == "v4" else []))
    experiment = data.load_experiment(root, result["directory"])
    result["experiment"] = experiment
    cases = {case["id"]: case for case in experiment["cases"]}
    result["focus"] = cases.get(result["case"], next(iter(cases.values()), {}))
    selected = Path(root) / result["directory"] / "selected_parameters.json"
    result["selections"] = []
    if selected.is_file():
        if selected.stat().st_size > 20_000_000:
            raise data.ArtifactError("選模紀錄超過讀取上限。")
        try:
            payload = json.loads(selected.read_text(encoding="utf-8-sig"))
        except (ValueError, OSError, UnicodeError):
            raise data.ArtifactError("無法讀取保存的選模紀錄。") from None
        if not isinstance(payload, (list, dict)):
            raise data.ArtifactError("保存的選模紀錄格式無效。")
        rows = payload if isinstance(payload, list) else payload.get("primary" if version == "v4" else "selections", [])
        if isinstance(rows, list):
            result["selections"] = [{key: row.get(key) for key in ("fold_id", "candidate_id", "family",
                "validation_start", "validation_end", "parameters")} for row in rows if isinstance(row, dict)]
    return result


def framework_svg(title, stages):
    """A reproducible image from the displayed specification, never model artwork."""
    def safe(text):
        return html.escape(str(text), quote=True)

    def wrap(text):
        lines = []
        for paragraph in str(text).splitlines():
            line, count = "", 0
            for char in paragraph:
                units = 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
                if line and count + units > 25:
                    lines.append(line)
                    line, count = "", 0
                line, count = line + char, count + units
            if line:
                lines.append(line)
        return lines

    width, height = 1360, 326
    left, top, box_w, box_h, gap = 26, 76, 242, 208, 24
    blocks = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" aria-label="{safe(title)}">',
              '<defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="6" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8" fill="#4c806c"/></marker></defs>',
              f'<rect width="{width}" height="{height}" rx="18" fill="#f0f3ed"/>',
              f'<text x="26" y="42" fill="#173f32" font-size="24" font-family="sans-serif" font-weight="700">{safe(title)}</text>']
    for index, (name, detail) in enumerate(stages[:5]):
        x = left + index * (box_w + gap)
        blocks.extend([f'<rect x="{x}" y="{top}" width="{box_w}" height="{box_h}" rx="12" fill="#fffefa" stroke="#cbd9cc"/>',
                       f'<text x="{x+18}" y="{top+32}" fill="#658275" font-family="sans-serif" font-size="14">0{index+1}</text>',
                       f'<text x="{x+18}" y="{top+65}" fill="#164f3c" font-family="sans-serif" font-size="21" font-weight="700">{safe(name)}</text>'])
        for line, text in enumerate(wrap(detail)[:4]):
            blocks.append(f'<text x="{x+18}" y="{top+103+line*26}" fill="#36574a" font-family="sans-serif" font-size="16">{safe(text)}</text>')
        if index < min(len(stages), 5) - 1:
            blocks.append(f'<path d="M{x+box_w+3},{top+82} L{x+box_w+gap-5},{top+82}" stroke="#4c806c" stroke-width="2" marker-end="url(#arrow)"/>')
    blocks.append('</svg>')
    return ''.join(blocks)


def candle_factors(spec):
    from memory_training.candlestick_strategy import describe_strategy
    return describe_strategy(spec)


def candle_stages(spec):
    names = {"hammer": "錘子線", "bullish_engulfing": "看漲吞沒", "morning_star": "晨星"}
    pattern = spec.get("pattern", {})
    trend = spec.get("trend", {})
    exit_rule = spec.get("exit", {})
    filters = spec.get("filters", {})
    enabled = [label for key, label in (("volume_ratio_min", "成交量"), ("atr_pct_max", "波動")) if filters.get(key)]
    filter_text = "、".join(enabled) + "過濾" if enabled else "無額外量價過濾"
    confirmation = "下一收盤突破形態高點" if spec.get("confirmation") == "next_close_above_high" else "形態完成收盤確認"
    return [("行情與語境", "完整日線 OHLCV\n" + (f"前 {trend.get('lookback', '—')} 日趨勢條件" if trend.get("required") else "未啟用前置趨勢過濾")),
            ("形態與過濾", names.get(pattern.get("name"), str(pattern.get("name", "未定義"))) + "\n" + filter_text),
            ("確認與進場", confirmation + "\n下一交易日開盤買入"),
            ("持倉與退出", f"目標倉位 {spec.get('position_fraction', 0):.0%}\n持有上限 {exit_rule.get('max_holding_sessions', '—')} 日"),
            ("回測與回饋", "收盤觸發退出 → 次日開盤\n扣成本／基準／寫回記憶")]


PARAMETER_LABELS = {
    "pattern.name": "蠟燭形態", "pattern.body_max_ratio": "實體／全幅上限",
    "pattern.lower_shadow_min_body": "下影／實體下限", "pattern.upper_shadow_max_body": "上影／實體上限",
    "pattern.min_body_ratio": "吞沒實體比例下限", "pattern.star_body_max_ratio": "中間星線實體比例上限",
    "pattern.recovery_min_fraction": "收復首根陰線實體比例", "trend.lookback": "形態前趨勢回看日數",
    "trend.max_return": "形態前報酬上限", "trend.required": "啟用前置趨勢",
    "confirmation": "進場確認", "filters.volume_ratio_min": "相對成交量下限",
    "filters.atr_pct_max": "ATR／收盤上限", "exit.max_holding_sessions": "持有日數上限",
    "exit.stop_loss_pct": "收盤停損門檻", "exit.take_profit_pct": "收盤停利門檻",
    "exit.bearish_engulfing": "啟用反向吞沒退出", "position_fraction": "進場資金比例",
}
PERCENT_PARAMETERS = {"trend.max_return", "filters.atr_pct_max", "exit.stop_loss_pct", "exit.take_profit_pct", "position_fraction"}


def parameter_text(path, value):
    if isinstance(value, bool):
        return "啟用" if value else "停用"
    if path in PERCENT_PARAMETERS and type(value) in (int, float):
        return f"{value:.2%}"
    if path == "confirmation":
        return {"none": "形態完成確認", "next_close_above_high": "下一收盤突破形態高點"}.get(value, str(value))
    return "—" if value is None else str(value)


def compare_research_round(run, record):
    """Resolve actual feedback dependencies; compare an unambiguous same-pattern predecessor."""
    feedback_ids = set(record.get("previous_feedback_ids", []))
    consumed = [row for row in run.get("strategies", []) if row.get("feedback_note_id") in feedback_ids
                and row.get("id") != record.get("id") and row.get("round", 0) < record.get("round", 0)]
    pattern = (record.get("strategy") or {}).get("pattern", {}).get("name")
    same = [row for row in consumed if (row.get("strategy") or {}).get("pattern", {}).get("name") == pattern]
    predecessor = same[0] if len(same) == 1 else None

    def flatten(value, prefix=""):
        rows = {}
        for key, item in value.items():
            path = prefix + "." + key if prefix else key
            if isinstance(item, dict):
                rows.update(flatten(item, path))
            else:
                rows[path] = item
        return rows

    changes = []
    if predecessor:
        previous, current = flatten(predecessor.get("strategy", {})), flatten(record.get("strategy", {}))
        for path in sorted(previous.keys() | current.keys()):
            if previous.get(path) != current.get(path):
                changes.append({"field": path, "label": PARAMETER_LABELS.get(path, path),
                                "before": previous.get(path), "after": current.get(path)})
    return {"consumed": consumed, "predecessor": predecessor, "changes": changes}


def artifact_path(root, run_id, relative):
    """Only numeric artifacts belonging to this run may be loaded."""
    if not isinstance(relative, str) or not isinstance(run_id, str):
        raise data.ArtifactError("策略結果路徑無效。")
    parts = PurePosixPath(relative.replace("\\", "/")).parts
    if (len(parts) < 3 or parts[0] not in {"runs", "research_history"} or parts[1] != run_id
            or any(part in {"..", "."} for part in parts) or ":" in relative or relative.startswith(("/", "\\"))):
        raise data.ArtifactError("策略結果必須位於本次研究的資料夾內。")
    path = (Path(root) / Path(*parts)).resolve()
    run_dir = (Path(root) / parts[0] / run_id).resolve()
    if not run_dir.is_relative_to(Path(root).resolve()) or not path.is_relative_to(run_dir):
        raise data.ArtifactError("策略結果路徑超出本次研究。")
    return path


def load_numeric_table(root, run_id, relative, kind):
    path = artifact_path(root, run_id, relative)
    if not path.is_file():
        return pd.DataFrame()
    if path.stat().st_size > 50_000_000:
        raise data.ArtifactError("策略結果表格超過 50 MB。")
    try:
        result = pd.read_csv(path, encoding="utf-8-sig")
    except pd.errors.EmptyDataError:
        return pd.DataFrame()
    except (OSError, ValueError, UnicodeError):
        raise data.ArtifactError("策略結果表格無法讀取。") from None
    for column in ("date", "signal_date", "entry_date", "exit_date"):
        if column in result:
            result[column] = pd.to_datetime(result[column], errors="raise")
    if kind == "curve":
        if not {"date", "equity"}.issubset(result) or result.date.duplicated().any():
            raise data.ArtifactError("策略曲線缺少日期／淨值，或日期重複。")
        result["equity"] = pd.to_numeric(result.equity, errors="raise")
        if not result.equity.map(lambda x: math.isfinite(x) and x > 0).all():
            raise data.ArtifactError("策略淨值必須是有限正數。")
        result = result.sort_values("date", ignore_index=True)
    return result
