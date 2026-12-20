"""Run a selected library rule on a local market snapshot and archive the resulting ledger."""
from contextlib import closing
from datetime import date, datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
import sys
import zlib

from . import a1, a3, blend_backtest, factor_idea_drafts, portfolio_draft, qlib_ranking
from . import sector_history_archive as sector
from . import strategy_library, vibe_reports
from .qlib_worker_io import run_worker


def _db():
    return a1.PRIVATE / "department_backtests.sqlite3"


def supports(strategy_id, record):
    if strategy_id.startswith("FD-"):
        return record.get("state") == "draft"
    return (strategy_id.startswith("VF-") or record.get("method") in
            ("custom_rules_v1", "sector_relative_strength_v1", portfolio_draft.METHOD))


def unavailable_reason(strategy_id, record):
    if record.get("backtest_unavailable"):
        return record["backtest_unavailable"]
    if strategy_id.startswith("FD-"):
        draft = factor_idea_drafts.load(strategy_id)
        if draft["questions"]:
            return " ".join(draft["questions"])
    if not supports(strategy_id, record):
        return "此草稿尚缺可執行的規則或所需資料，請在原助手對話補充。"
    return "本機行情缺少共同交易日或足夠的因子預熱期。"


def _strategy(strategy_id, record):
    if record.get("id") != strategy_id or not supports(strategy_id, record):
        raise ValueError("找不到可執行的策略版本。 / No executable strategy version.")
    if strategy_id.startswith("FD-"):
        draft = factor_idea_drafts.load(strategy_id)
        if draft["questions"] or draft["state"] != "draft":
            raise ValueError(unavailable_reason(strategy_id, record))
        blend_backtest._check_spec(draft["spec"])
        return "blend", draft["spec"]
    if strategy_id.startswith("VF-"):
        report = vibe_reports.load(strategy_id)
        return "factor", dict(strategy=qlib_ranking.normalize_strategy(report["strategy"]),
                              factor=report["metadata"], direction=report["direction"])
    method = record["method"]
    if method == "sector_relative_strength_v1":
        return method, dict(symbol=record["symbol"], target_pct=record["target_pct"], lookback_sessions=10)
    if method == portfolio_draft.METHOD:
        return method, portfolio_draft.validate_spec(record["rule_spec"])
    from .strategy_rules import validate_spec
    return method, validate_spec(record["rule_spec"])


@lru_cache(maxsize=128)
def _calendar_for_file(path, mtime_ns, size, post_split):
    # File identity is part of the cache key. Execution reloads and verifies the source.
    chart = json.loads(path.read_bytes())["chart"]["result"][0]
    cutoff = max((a3._day(row["date"]) for row in chart.get("events", {}).get("splits", {}).values()),
                 default="") if post_split else ""
    return tuple(d for t in chart["timestamp"] if (d := a3._day(t)) >= cutoff)


def _calendar(path, post_split=True):
    stat = path.stat()
    return _calendar_for_file(path, stat.st_mtime_ns, stat.st_size, post_split)


def _warmup(method, spec):
    if method == "blend":
        return max(1, *(f["warmup"] + int("returns" in f["fields"]) for f in spec["factors"]))
    if method == "factor":
        from . import vibe_factors
        return max(spec["factor"]["min_warmup_bars"] + int("returns" in vibe_factors.required_fields(spec["factor"])),
                   spec["strategy"]["lookback_sessions"] + 1)
    if method == "custom_rules_v1":
        from .rule_expression import _parse
        from .custom_backtest import _condition
        # Expression warm-up depends only on the expression tree; data values cannot change it.
        ready = []
        for side in ("entry", "exit"):
            rule = spec[side]
            if rule["kind"] == "expression":
                _, warmup = _parse(rule["expr"])
            elif rule["kind"] == "risk_only":
                warmup = 0
            else:
                warmup, _ = _condition(rule, [], [], [])
            ready.append(warmup)
        return max(ready)
    return spec["lookback_sessions"] + int(method == portfolio_draft.METHOD)


def _dataset(identifier, label, label_en, days, warmup=0):
    if len(days) <= warmup:
        return None
    usable = days[warmup:]
    return dict(id=identifier, label=label, label_en=label_en, start=usable[0], end=usable[-1],
                default_start=usable[-min(63, len(usable))], default_end=usable[-1])


def datasets(strategy_id, record):
    """Return compatible locally available sources with usable and default date bounds."""
    if not supports(strategy_id, record):
        return []
    method, spec = _strategy(strategy_id, record)
    if method == "blend" and spec["mode"] == "day_trade":
        if spec.get("pool_kind"):
            from . import custom_pool_data
            digest = spec["sources"]["market"]
            manifest = json.loads(custom_pool_data._get("manifests", digest))
            label = "QQQ 持股" if spec["pool_kind"] == "qqq_holdings" else "自訂股票池"
            item = _dataset(digest, label + " · 5 分鐘行情", "Stock pool · 5-minute bars",
                            sorted(manifest["session_last"]))
            if item and spec["pool_kind"] == "qqq_holdings":
                roster = spec["pool_info"]["as_of"]
                item.update(note=f"全期固定使用 {roster} 的 QQQ 持股名單。期間內的成分變動未逐日還原，早於名單日期的結果含前視及存活者偏差。",
                            note_en=f"The QQQ roster is fixed as of {roster}. Historical additions and removals are not reconstructed. Dates before the roster include look-ahead and survivorship bias.")
        else:
            from . import blend_intraday_data
            item = _dataset("sector_5m", "11 隻板塊 ETF · 5 分鐘行情", "11 sector ETFs · 5-minute bars",
                            sorted(blend_intraday_data.verified_calendar()))
        return [item] if item else []
    single = method in ("custom_rules_v1", "sector_relative_strength_v1")
    options = []
    warmup = _warmup(method, spec)
    if not single:
        days = _calendar(sector.SNAPSHOT / "XLF.json", False)
        if method == "factor":
            from . import vibe_factors
            if "volume" in vibe_factors.required_fields(spec["factor"]):
                # Raw volume is verified on the common post-split basis only.
                days = tuple(d for d in days if d >= "2025-12-05")
        options.append(_dataset("sector_daily", "11 隻板塊 ETF · 長期日線", "11 sector ETFs · long daily archive", days, warmup))
    symbols = {spec["symbol"], spec.get("benchmark", "SPY")} if single else set(sector.SYMBOLS)
    if method == "custom_rules_v1":
        from .strategy_market import history, panel_symbols
        if any(spec[k]["kind"] == "relative_return" or "spy_close" in spec[k].get("expr", "") for k in ("entry", "exit")):
            symbols.add("SPY")
        if symbols.intersection(panel_symbols()) or spec.get("start_date") and sector.SNAPSHOT.is_dir():
            sessions = [set(history(s, "9999-12-31", start=spec.get("start_date"))[0]) for s in sorted(symbols)]
            label = " / ".join(sorted(symbols))
            item = _dataset("price_cache", label + " · 本機日線", label + " · local daily bars",
                            sorted(set.intersection(*sessions)), warmup)
            return [item] if item else []
    paths = [a1.PRIVATE / "sector_price_cache" / (s + ".json") for s in sorted(symbols)]
    if all(p.is_file() for p in paths):
        days = sorted(set.intersection(*(set(_calendar(p)) for p in paths)))
        label = " / ".join(sorted(symbols)) if single else "11 隻板塊 ETF"
        options.append(_dataset("price_cache", label + " · 本機封存日線",
                                (" / ".join(sorted(symbols)) if single else "11 sector ETFs") + " · cached daily bars",
                                days, warmup))
    return [option for option in options if option]


def _cached_bars(symbols, end, fields=()):
    histories = {}
    source = []
    for symbol in symbols:
        rows, meta = a3._history(symbol, end, extra_fields=tuple(sorted(fields)))
        if not rows:
            raise ValueError(f"{symbol} 在所選期間缺少行情。")
        histories[symbol] = rows
        source.append(meta)
    start = max(min(rows) for rows in histories.values())
    finish = min(max(rows) for rows in histories.values())
    calendars = [sorted(d for d in rows if start <= d <= finish) for rows in histories.values()]
    if not calendars[0] or any(days != calendars[0] for days in calendars[1:]):
        raise ValueError("所選資料的共同交易日不完整。 / Missing common trading sessions.")
    return histories, calendars[0], source


def _single(method, spec, strategy_id, settings):
    cash, fee, slip = (settings[k] for k in ("initial_cash", "commission_bps", "slippage_bps"))
    start, end = settings["start"], settings["end"]
    if method == "custom_rules_v1":
        from .custom_backtest import run_custom_backtest
        current = dict(spec, commission_bps=fee, slippage_bps=slip, start_date=start, end_date=end)
        current.pop("split_date", None)  # This form requests one continuous, full-only window.
        result = run_custom_backtest(current, as_of=end, draft_job_id=strategy_id, initial_cash=cash, full_only=True)
        return result["full"], result["history_sources"]
    if str(a1.ENGINE / "src") not in sys.path:
        sys.path.insert(0, str(a1.ENGINE / "src"))
    from early_winter import sector_backtest
    symbol = spec["symbol"]
    bars, days, source = _cached_bars([symbol, "SPY"], end)
    actual = [d for d in days[spec["lookback_sessions"]:] if d >= start]
    if not actual:
        raise ValueError("所選期間沒有可回測的交易日。")
    cycles = a3._cycles(days, bars, symbol, spec["lookback_sessions"])
    book = a3._period(sector_backtest, actual[0], actual[-1], days, bars, cycles, symbol, fee, slip,
                      spec["target_pct"], initial_cash=cash)
    return book, source


def _multi(method, spec, settings):
    from . import vibe_factors
    symbols = tuple(spec.get("universe", sector.SYMBOLS))
    day_trade = method == "blend" and spec["mode"] == "day_trade"
    if day_trade:
        bars, meta, intraday, intraday_meta, fingerprints = blend_backtest._inputs(spec)
        source = [dict(title=k, sha256=v) for k, v in fingerprints.items()]
        days = (blend_backtest._pool_days(symbols, bars, meta) if spec.get("pool_kind")
                else blend_backtest.fixed._calendar(bars, meta))
    elif settings["dataset_id"] == "sector_daily":
        bars, meta = sector.load_verified()
        days = blend_backtest.fixed._calendar(bars, meta)
        source = [dict(title=meta["label"], sha256=meta["sha256"])]
        if method == "factor" and "volume" in vibe_factors.required_fields(spec["factor"]):
            days = [d for d in days if d >= "2025-12-05"]
    else:
        bars, days, source = _cached_bars(symbols, settings["end"], ("high", "low", "volume"))
    days = [d for d in days if d <= settings["end"]]
    actual = [d for d in days if d >= settings["start"]]
    if not actual or days.index(actual[0]) == 0:
        raise ValueError("所選期間缺少前一個交易日的行情。")
    first = days.index(actual[0])
    frequency = spec["frequency"] if method == "blend" else (
        spec["strategy"]["rebalance"] if method == "factor" else spec["rebalance"])
    pairs = [(days[i-1], days[i]) for i in range(first, len(days))
             if (method == "blend" and i == first) or blend_backtest._due(days[i-1], days[i], frequency)]
    if not pairs:
        raise ValueError("所選日期沒有策略的調倉日，請延長回測期間。 / No scheduled rebalance in this period.")
    if method == portfolio_draft.METHOD:
        rule = qlib_ranking.normalize_strategy({k: spec[k] for k in ("lookback_sessions", "top_k", "rebalance")})
        ranking = qlib_ranking.rank(bars, days, actual[0], rule, symbols)
        count = spec["top_k"]
    else:
        if method == "blend":
            factors, count = spec["factors"], spec["top_k"]
        else:
            meta = spec["factor"]
            factors = [dict(id=meta["id"], direction=spec["direction"], source_sha256=meta["source_sha256"],
                            weight_pct=100.)]
            count = spec["strategy"]["top_k"]
        signals = [s for s, _ in pairs]
        raw = blend_backtest._scores(factors, bars, days, signals, symbols)
        ranking = []
        for signal, trade in pairs:
            if method == "blend":
                _, selected = blend_backtest._combine(factors, raw, signal, count, symbols)
            else:
                values = raw[factors[0]["id"]][signal]
                if not all(math.isfinite(v) for v in values.values()):
                    raise ValueError(f"{signal} 缺少有效的因子分數。")
                sign = -1 if spec["direction"] == "strongest" else 1
                selected = sorted(symbols, key=lambda s: (sign * values[s], s))[:count]
            ranking.append(dict(signal_date=signal, trade_date=trade, selected=selected))
    if day_trade:
        # Snapshot verification checks the complete calendar; only the requested sessions are priced.
        selection = {s: {d: intraday[s][d] for d in actual} for s in symbols}
        metadata = dict(intraday_meta, session_last={d: intraday_meta["session_last"][d] for d in actual})
        missing = [row for row in intraday_meta.get("missing_intraday", ()) if row[1] in metadata["session_last"]]
        metadata.update(missing_intraday=missing, missing_count=len(missing))
        blend_backtest._intraday_calendar(selection, metadata, actual, symbols)
        omit = blend_backtest._unpriced_intervals(selection, metadata, spec["entry"], spec["exit"]) if spec.get("pool_kind") else None
        book = blend_backtest._day_book(selection, metadata, actual, ranking, spec["entry"], spec["exit"],
                                        settings["commission_bps"], symbols=symbols, omit=omit,
                                        initial_cash=settings["initial_cash"], slippage_bps=settings["slippage_bps"])
    else:
        subcalendar = [days[first-1], *actual]
        payload = dict(bars={s: {d: bars[s][d] for d in subcalendar} for s in symbols},
                       start=actual[0], end=actual[-1], frequency=frequency, top_k=count, schedules={"blend": ranking},
                       initial_entry=method == "blend", initial_cash=settings["initial_cash"],
                       commission_bps=settings["commission_bps"], slippage_bps=settings["slippage_bps"])
        result = run_worker(Path(__file__).with_name("blend_rotation_worker.py"), payload, isolated=True)
        book = dict(result["book"], qlib_version=result["qlib_version"])
    return dict(book, start=actual[0], end=actual[-1], sessions=len(actual), selections=ranking), source


def run(strategy_id, record, *, dataset_id, start, end, initial_cash, commission_bps, slippage_bps, title=None):
    """Persist one complete configured run and return its revision-pinned research archive locator."""
    if not strategy_library.is_available("strategy", strategy_id):
        raise ValueError("此策略已從策略庫移除。")
    from .research_archives import _configured_sources_visible, _identifier
    from early_winter.department_access import blocked_dependencies
    origin = record.get("job_id") or record.get("source_job_id") or (strategy_id if record.get("assistant_draft") else None)
    source_jobs = list(dict.fromkeys(value for value in (origin, record.get("source_job_id")) if value))
    if source_jobs and not _configured_sources_visible(a1.PRIVATE.parents[2], source_jobs,
                                                       blocked_dependencies(a1.PRIVATE / "knowledge.db"), None):
        raise ValueError("所選策略的來源目前無法在策略部門讀取。 / The strategy's source is unavailable to this department.")
    options = {row["id"]: row for row in datasets(strategy_id, record)}
    if dataset_id not in options:
        raise ValueError("所選資料集與這個策略不相容。")
    selected = options[dataset_id]
    start, end = (date.fromisoformat(str(d)).isoformat() for d in (start, end))
    if not selected["start"] <= start <= end <= selected["end"]:
        raise ValueError(f"可回測日期為 {selected['start']} 至 {selected['end']}。")
    for value in (initial_cash, commission_bps, slippage_bps):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("本金和費用必須是有效數字。")
    if initial_cash <= 0 or not (0 <= commission_bps <= 100 and 0 <= slippage_bps <= 100):
        raise ValueError("本金必須大於零，每邊佣金及滑價各為 0 至 100 基點。")
    settings = dict(dataset_id=dataset_id, dataset_label=selected["label"], start=start, end=end, currency="USD",
                    initial_cash=float(initial_cash), commission_bps=float(commission_bps), slippage_bps=float(slippage_bps))
    settings.update({k: selected[k] for k in ("note", "note_en") if k in selected})
    method, spec = _strategy(strategy_id, record)
    if method in ("custom_rules_v1", "sector_relative_strength_v1"):
        book, source = _single(method, spec, strategy_id, settings)
    else:
        book, source = _multi(method, spec, settings)
    title = (title or record.get("idea") or record.get("factor_id") or record.get("title") or strategy_id).strip()
    doc = dict(book, title=title, strategy_id=strategy_id, method=method, rule=spec, settings=settings,
               source=source, source_jobs=source_jobs, research_only=True, version=1)
    raw = json.dumps(doc, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    identifier = sha256(raw).hexdigest()
    with closing(sqlite3.connect(_db(), timeout=30)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS backtests(
            id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT NOT NULL, end_date TEXT NOT NULL,
            origin_job_id TEXT, source_jobs TEXT NOT NULL, evidence BLOB NOT NULL)""")
        db.execute("INSERT OR IGNORE INTO backtests VALUES(?,?,?,?,?,?,?)",
                   (identifier, title, datetime.now(timezone.utc).isoformat(), doc["end"], origin,
                    json.dumps(source_jobs), zlib.compress(raw)))
    return _identifier("configured", identifier, identifier)
