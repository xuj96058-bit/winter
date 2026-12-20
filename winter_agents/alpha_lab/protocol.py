"""Frozen experimental controls and sample ownership for offline alpha discovery."""
from __future__ import annotations

from collections import Counter
from datetime import date
import hashlib
import json
from pathlib import Path
import re

from ..strategy_rsi import journal
from ..continuous import samples
from . import identity

VERSION = "alpha-9.0"
WARMUP = 180
SEED = 81823
EXTRAS = ("30m", "5m", "1m", "xbrl", "form4", "13f", "factors", "minute_audit")
MODELS = ("lightgbm", "xgboost")
POLICIES = ("standard", "buffer", "regime", "combined")
DEFAULTS = dict(start="2016-01-04", end="2018-07-03", limit=48, train_days=252,
                folds=3, horizon=5, mode="daily", extras=[], hypothesis="discovery",
                cost_bps=20, top_k=5, rounds=1, use_agenda=False, model="lightgbm",
                policy="standard", buffer_bps=10, fresh_only=False)
GUARDS = dict(seed=SEED, warmup=WARMUP, cost_multiplier=2, additional_cost=1.5,
              per_name=.20, max_concentration=.65, min_trades=30, embargo=1,
              maximum_drawdown=.15, bootstrap=1999, level=.05, target="next_open_net_v1",
              independent_release=False, execution_authorized=False, opening_cash_reuse=False,
              intraday_check_max_bps=10, xbrl_exploration_only=True,
              breadth_threshold=.50, breadth_min_names=5, breadth_min_coverage=.5,
              volatility_history=63, volatility_min=20, volatility_quantile=.75,
              daily_cooldown_cap=5, intraday_cooldown="session", stress_sizing=.5,
              ensemble_weights=[.5,.5], diagnostic_promotions=False)
ALLOW = {"train", "old_train", "factor_lab", "quant_lab", "alpha_dev"}


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def engine_hash():
    folder = Path(__file__).parent
    src = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
           for p in sorted(folder.glob("*.py")) if p.name not in ("ui.py", "ui_report.py", "ui_phase9.py")}
    for name in ("quant_science/estimators.py", "quant_science/algebra.py", "continuous/samples.py","continuous/alpha_exchange.py",
                 "quant_science/catalog.py", "lab_data_sources.py", "lab_data_calendar.py", "quant_statistics.py"):
        src[name] = hashlib.sha256((folder.parent / name).read_bytes()).hexdigest()
    return digest(src)


def checked(params):
    if type(params) is not dict or params.keys() - DEFAULTS.keys():
        raise ValueError("研究設定包含未登記的欄位。")
    cfg = {**DEFAULTS, **params}
    for k in ("start", "end"):
        if type(cfg[k]) is not str or date.fromisoformat(cfg[k]).isoformat() != cfg[k]:
            raise ValueError("日期必須採用 YYYY-MM-DD。")
    if not "2005-01-03" <= cfg["start"] < cfg["end"] <= date.today().isoformat():
        raise ValueError("研究日期無效或包含未來日期。")
    for key, vals in (("mode", ("daily", "breakout")), ("model", MODELS), ("policy", POLICIES),
                      ("hypothesis", ("momentum", "reversion", "liquidity", "discovery"))):
        if type(cfg[key]) is not str or cfg[key] not in vals:
            raise ValueError("未登記的研究方法。")
    if type(cfg["use_agenda"]) is not bool or type(cfg["fresh_only"]) is not bool:
        raise ValueError("請明確選擇課題來源。")
    limits = dict(limit=(8, 128 if cfg["mode"] == "breakout" else 1024), train_days=(80, 1260),
                  folds=(2, 6), cost_bps=(0, 200), top_k=(1, 20), rounds=(1, 4), buffer_bps=(0,100))
    for key, (lo, hi) in limits.items():
        if type(cfg[key]) is not int or not lo <= cfg[key] <= hi:
            raise ValueError(f"{key} 必須為 {lo} 至 {hi} 的整數。")
    if type(cfg["horizon"]) is not int or cfg["horizon"] not in (1, 5, 10, 20):
        raise ValueError("持有期選擇不正確。")
    if cfg["top_k"]>cfg["limit"]:
        raise ValueError("倉位數不能超出股票上限。")
    extra = cfg["extras"]
    if type(extra) not in (list, tuple) or any(x not in EXTRAS for x in extra):
        raise ValueError("額外資料來源未登記。")
    cfg["extras"] = [x for x in EXTRAS if x in extra]
    if "minute_audit" in extra and cfg["mode"]!="breakout":
        raise ValueError("一分鐘成交核對僅供盤中研究。")
    return cfg


def dates(root, cfg):
    from . import hub
    dates = hub.sessions(root)
    if not dates or cfg["start"] < dates[0] or cfg["end"] > dates[-1]:
        raise ValueError("請選擇金融數據中心內已有的研究日期。")
    subset = [d for d in dates if cfg["start"] <= d <= cfg["end"]]
    minimum = cfg["train_days"] + cfg["folds"] * max(20, 2 + cfg["horizon"])
    if len(subset) < minimum:
        raise ValueError(f"這組設定最少需要 {minimum} 個交易日，目前有 {len(subset)} 日。")
    return subset


def _key(name):
    # Block all vintages of a ticker on conflict. The historical identifier still keys prices.
    if not re.fullmatch(r"[A-Z]{1,6}(?:[.-][A-Z])?(?:~[0-9]{6})?", name):
        return ""
    return samples._symbol(name.split("~")[0])


def choose(names, lo, hi, history, limit, *, aliases=None, fresh_only=False):
    aliases = aliases or {}
    denied, reused = set(), set()
    reasons = Counter()
    for row in history:
        if row["lo"] <= hi and row["hi"] >= lo:
            key = _key(row["symbol"])
            if not key:
                continue
            if row["role"] not in ALLOW:
                denied.update(identity.keys(key, aliases))
            else:
                reused.update(identity.keys(key, aliases))
    selected, keys = [], set()
    # Fixed priority never depends on returns, price completeness or terminal membership.
    by_date = names if isinstance(names, dict) else {}
    for name in sorted(set(names), key=lambda s: (by_date.get(s, ""), digest([SEED, s]))):
        key = _key(name)
        if not key:
            reasons["invalid_id"] += 1
        elif key in denied:
            reasons["protected"] += 1
        elif fresh_only and key in reused:
            reasons["previously_used"] += 1
        elif key in keys:
            reasons["ambiguous_ticker"] += 1
        elif len(selected) >= limit:
            reasons["limit"] += 1
        else:
            keys.update(identity.keys(key,aliases))
            selected.append(name)
    if len(selected) < 8:
        raise ValueError("扣除已保留區間後可用股票不足八隻，請更換較早的研究期間。")
    # Positions in admission order are permanent, including after new constituents join.
    # Diagnostic split inside development, never called an independent final.
    witness = sorted(selected[2::5])
    return sorted(selected), witness, dict(exclusions=dict(reasons), reused_symbols=sum(_key(s) in reused for s in selected),
                                           conflict_keys=len(keys), additional_aliases=len(keys)-len(selected),
                                           membership_symbols=len(set(names)), selection=digest(sorted(selected)))


def _sip_names(root, start):
    # The session at the anchor is already over at the beginning of the study.
    # Use the symbol list from historical coverage, not a hindsight screen of test sessions.
    from .hub_io import Snapshot
    from datetime import timedelta
    src = Snapshot(root)
    item = src.tables["us_intraday_checks"]
    anchor = date.fromisoformat(start)
    if not item["start"] <= start <= item["end"]:
        raise ValueError("研究起日沒有當時可用的盤中覆蓋紀錄。")
    roster=src.read("us_intraday_checks", ["symbol","available_on"],anchor-timedelta(days=60),anchor)
    return set(roster.loc[roster.available_on.dt.date<=anchor,"symbol"])


def replay_source(cfg, seal):
    """Reconstruct a single local action from a verified development report."""
    from ..continuous import alpha_exchange as exchange
    from . import registry
    if "cohort_source" not in seal:
        return None
    rid=seal["cohort_source"]
    registry.check_id(rid)
    doc=registry.read(rid)
    if (doc.get("signature")!=seal["cohort_signature"] or not exchange.usable(doc)
            or doc["version"]!=VERSION or doc["engine"]!=seal["engine"]
            or doc["coverage"]["version"]!=seal["market"] or doc["versions"]!=seal["versions"]
            or doc["registration"]["config"]!=doc["config"] or doc["registration"]["id"]!=rid):
        raise ValueError("原提案來源或版本已變更。")
    plan=exchange.preview(doc,encode(dict(source=doc["protocol_hash"],action=seal["action"])))
    if cfg!=plan["config"]:
        raise ValueError("提案只可更改確認的一項條件。")
    return doc["registration"]


def cohort(root, cfg, rid, calendar, *, source=None):
    """Reserve the *development* exposure atomically before any price or feature is opened."""
    from . import hub
    lo, hi = hub.warmup_start(root, calendar[0], WARMUP), calendar[-1]
    names = hub.admissions(root, calendar[0], hi)
    total = len(names)
    alias_map = identity.aliases(root,lo,hi)
    if cfg["mode"] == "breakout":
        if calendar[0] < "2016-01-04":
            raise ValueError("盤中研究由 2016 年 1 月 4 日起提供。")
        anchors = _sip_names(root, calendar[0])
        names = {n: when for n, when in names.items() if n in anchors}
    with journal.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        samples.sync(db)
        history = samples.rows(db)
        available = names
        if source:
            pinned = set(source["names"])
            available = {n:d for n,d in names.items() if n in pinned}
        symbols, witness, audit = choose(available, lo, hi, history, cfg["limit"], aliases=alias_map,
                                         fresh_only=cfg.get("fresh_only",False) and not source)
        if len(calendar)*len(symbols)>4_000_000:
            raise ValueError("資料超過單輪 400 萬個證券日上限，請縮短時段或降低股票上限。")
        protected = {key for name in symbols for key in identity.keys(name,alias_map)}
        if source:
            recorded = {r[0] for r in db.execute(
                "SELECT symbol FROM a3_external WHERE run=? AND role='alpha_dev' AND lo=? AND hi=?",
                (source["id"],lo,hi))}
            if (symbols!=source["names"] or witness!=source["witness"] or protected!=recorded
                    or source["selection"]["protected_from"]!=lo or audit["selection"]!=source["selection"]["selection"]):
                raise ValueError("原開發股票、跨股票分組或用途登記有變，停止重播。")
            audit.update(cohort_source=source["id"], fresh_only=False, membership_symbols=len(names))
        else:
            audit["fresh_only"]=bool(cfg.get("fresh_only"))
        for key in sorted(protected):
            samples._append(db, rid, key, lo, hi, "alpha_dev")
        count = db.execute("SELECT count(*) FROM a3_external WHERE run=? AND role='alpha_dev'", (rid,)).fetchone()[0]
        if count != len(protected):
            raise ValueError("樣本用途登記與本次研究不一致，停止讀取。")
    return symbols, witness, {**audit, "requested_symbols": cfg["limit"], "selected_symbols": len(symbols),
                              "unused_symbols": total - len(symbols), "initial_universe": total,
                              "no_sip_at_anchor": total - len(names), "protected_from": lo,
                              "witness_symbols": len(witness), "train_symbols": len(symbols) - len(witness)}
