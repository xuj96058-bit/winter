"""Independent, read-only historical risk assessment of the six locked SC windows.

Review submission writes to an append-only research database. Reading a review,
including a check from another service, cannot create a desk or authorize anything.
"""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import re
import sqlite3

from . import a1, sector_history_archive as archive, strategy_comparison as sc
from . import vibe_factor_worker, vibe_paper_risk as old_risk, vibe_reports

POLICY = "winter-long-drawdown-review-v1"
LIMIT = 10.0
BAD = "長期審查證據不完整或不一致。 / Incomplete or inconsistent long-history evidence."
RULE_FIELDS = ("factor_id","factor_sha256","direction","vibe_version","qlib_version",
               "universe","top_k","rebalance","execution","weighting","tie_break",
               "dividend_policy","allow_short","allow_leverage","capital","fields","warmup")
FORMULAS = {
    # Pinned modules from the installed, verified Alpha Zoo source tree.
    "high52w": ("academic_high52w","strongest",252,
                "82cbd8421fd56a7dddca9a142538a679d76493978544fa320499eb8baf785778"),
    "momentum20": ("qlib158_roc20","weakest",21,
                   "92fa828b2a7f37ca5be1881573724605f054094e1cc568e1f26a74783209c276"),
}


def _rule(key):
    if key not in FORMULAS:
        raise ValueError("請選擇 52 週高位或 20 日動能。 / Choose a supported fixed candidate.")
    fid,direction,warmup,digest = FORMULAS[key]
    return dict(factor_id=fid,factor_sha256=digest,direction=direction,vibe_version="0.1.20",
                qlib_version="0.9.7",universe=list(sc.SYMBOLS),top_k=3,rebalance="weekly",
                execution="next_session_open",weighting="equal_weight_fractional",tie_break="ticker_ascending",
                dividend_policy="prior_close_receivable_unspent",allow_short=False,allow_leverage=False,
                capital=100000.0,fields=["close"],warmup=warmup)


def _require(flag):
    if not flag:
        raise ValueError(BAD)


def _raw(x):
    return json.dumps(x,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(",",":")).encode("utf8")


def _digest(x):
    return sha256(_raw(x)).hexdigest()


def _validate_protocol(p):
    expected = dict(policy_version=sc.VERSION,currency="USD",initial_cash=100000.0,top_k=3,
        rebalance="weekly",universe=list(sc.SYMBOLS),factor_tree_sha256=vibe_factor_worker.SOURCE_TREE_SHA256,
        directions={k:v[1] for k,v in FORMULAS.items()},factor_ids={k:v[0] for k,v in FORMULAS.items()},
        high52w_sessions=252,momentum_sessions=20,vibe_version="0.1.20",qlib_version="0.9.7",
        tie_break="ticker ascending",execution="next session opening price after previous exchange week's last close",
        dividends="prior-close holdings receive ex-date dividend income; not reinvested",
        terminal="mark remaining holdings at closing price; no forced sale",
        initial_allocation="equal-weight fractional shares; separately funded per strategy, cost and period",
        source_units="shares in the snapshot split-adjusted unit basis")
    _require(p == expected)


def _family(anchor):
    key=anchor["id"]
    _require(re.fullmatch(r"SC-[0-9a-f]{64}",key) and anchor["research_only"] is True)
    _validate_protocol(anchor["protocol"])
    periods={(a,b) for a,b,_ in sc.PERIODS}
    found={}
    for x in sc.history():
        if (x["requested_start"],x["requested_end"]) not in periods:
            continue
        r=anchor if x["id"]==key else sc.load(x["id"])
        if r["source"] != anchor["source"] or r["protocol"] != anchor["protocol"]:
            continue
        pair=(r["requested_start"],r["requested_end"])
        _require(pair in periods and pair not in found and r["research_only"] is True and r["schema_version"]==1)
        found[pair]=r
    _require(set(found)==periods and any(r["id"]==key for r in found.values()))
    return [found[(a,b)] for a,b,_ in sc.PERIODS]


def _independent_scores(bars,key):
    # Compute these two fixed, backward-looking formulas directly on the verified
    # common close series. No Alpha Zoo code or pre-sorted recorded scores are used.
    import pandas as pd
    px=pd.DataFrame({s:{d:bars[s][d]["close"] for d in bars[s]} for s in sc.SYMBOLS}).sort_index()
    if key=="high52w":
        ratio=px/(px.rolling(252,min_periods=252).max()+1e-12)
        return ratio.sub(ratio.mean(axis=1),axis=0).div(ratio.std(axis=1,ddof=1),axis=0)
    return px.shift(20)/(px+1e-12)


def _peak(nav,capital):
    _require(nav)
    highest=capital
    high_day=peak_day=trough=nav[0]["date"]
    initial=peak_at_initial=True
    worst=0.
    for x in nav:
        _require(type(x["nav"]) in (int,float) and math.isfinite(x["nav"]) and x["nav"]>0)
        if x["nav"]>highest:
            highest,high_day,initial=x["nav"],x["date"],False
        dd=100*(1-x["nav"]/highest)
        _require(math.isclose(dd,x["drawdown_pct"],abs_tol=1e-7))
        if dd>worst:
            worst,peak_day,trough,peak_at_initial=dd,high_day,x["date"],initial
    return worst,peak_day,trough,peak_at_initial


def _signed_decisions(r,key,scores,weekly):
    rows=r["rankings"][key]
    _require(len(rows)==len(weekly))
    for (_,sd,td),rec in zip(weekly,rows,strict=True):
        _require(rec["signal_date"]==sd and rec["trade_date"]==td)
        values=scores.loc[sd].to_dict()
        _require(all(math.isfinite(v) for v in values.values()))
        sign=-1 if key=="high52w" else 1
        order=sorted(sc.SYMBOLS,key=lambda s:(sign*values[s],s))
        _require(rec["selected"]==order[:3] and [v["symbol"] for v in rec["ranking"]]==order
            and all(math.isclose(v["score"],values[v["symbol"]],abs_tol=1e-12,rel_tol=1e-11) for v in rec["ranking"]))
    return rows


def _rows(r,key,rule,bars,days,scores):
    weekly,sessions=sc._window(days,r["requested_start"],r["requested_end"])
    _require((r["start"],r["end"],r["sessions"],r["warmup_start"],r["first_signal"])==
        (sessions[0],sessions[-1],len(sessions),days[weekly[0][0]-251],weekly[0][1]))
    ranks=_signed_decisions(r,key,scores,weekly)
    prep=dict(days=sessions,data=bars,symbols=list(sc.SYMBOLS),decisions=ranks)
    _require(set(r["scenarios"])=={"base","double"})
    result=[]
    for case,rate in (("base",5),("double",10)):
        scenario=r["scenarios"][case]
        _require(scenario["commission_bps"]==scenario["slippage_bps"]==rate)
        spec=dict(rule,commission_bps=rate,slippage_bps=rate)
        book=scenario["books"][key]
        # Independently reprice all transactions from the verified raw source.
        # Existing pure accounting verifier; no paper desk/account API involved.
        ledger=old_risk._ledger(spec,prep,book)
        dd,peak,trough,opening=_peak(book["nav"],rule["capital"])
        _require(math.isclose(dd,ledger["drawdown"],abs_tol=1e-7))
        result.append(dict(comparison_id=r["id"],label=r["label"],start=r["start"],end=r["end"],
                    requested_start=r["requested_start"],requested_end=r["requested_end"],
                    sessions=r["sessions"],case=case,commission_bps=rate,slippage_bps=rate,
                    drawdown_pct=dd,peak_date=peak,trough_date=trough,peak_at_initial=opening,
                    exceeds=dd>LIMIT+1e-9,return_pct=book["metrics"]["return_pct"],
                    rebalances=ledger["rebalances"],fills=len(book["fills"])))
    return result


def _candidate_matches(candidate,rule):
    return (all(candidate.get(k)==rule[k] for k in RULE_FIELDS)
            and candidate.get("version")=="vibe_paper_rule_v1"
            and candidate.get("mode")=="local_paper_only"
            and candidate.get("rule")=={"lookback_sessions":20,"top_k":3,"rank_direction":"strongest","rebalance":"weekly"}
            and (candidate.get("commission_bps"),candidate.get("slippage_bps")) in ((5,5),(10,10)))


def _legacy(rule,full,key):
    daily={d["trade_date"]:d for d in full["rankings"][key]}
    matches=[]
    for entry in vibe_reports.history():
        if entry["factor_id"]!=rule["factor_id"]:
            continue
        spec=old_risk.candidate(entry["id"])
        if not _candidate_matches(spec,rule):
            continue
        r=vibe_reports.load(entry["id"])
        ranks=r["factor"]["rankings"]
        if not ranks or r["start"] < full["start"] or r["end"] > full["end"]:
            continue
        for x in ranks:
            d=daily.get(x["trade_date"])
            _require(d is not None and x["signal_date"]==d["signal_date"] and x["selected"]==d["selected"]
                and len(x["ranking"])==len(d["ranking"])
                and all(a["symbol"]==b["symbol"] and math.isclose(a["score"],b["score"],rel_tol=1e-9,abs_tol=1e-9)
                        for a,b in zip(x["ranking"],d["ranking"],strict=True)))
        matches.append(dict(report_id=r["id"],candidate_id=spec["id"],start=r["start"],end=r["end"],
                      sessions=r["sessions"],factor_id=rule["factor_id"],overlap_rebalances=len(ranks),
                      drawdown_pct=r["factor"]["metrics"]["max_drawdown_pct"]))
    return sorted(matches,key=lambda x:x["report_id"])


def assess(comparison_id,strategy_key):
    """Build a report in memory. Any missing window, damaged archive or incorrect ledger fails closed."""
    rule=_rule(strategy_key)
    reports=_family(sc.load(comparison_id))
    bars,source=archive.load_verified()
    _require(source==reports[0]["source"])
    dates=sorted(bars[sc.SYMBOLS[0]])
    data=_independent_scores(bars,strategy_key)
    rows=[x for r in reports for x in _rows(r,strategy_key,rule,bars,dates,data)]
    return dict(schema_version=1,policy=POLICY,research_only=True,trading_authorization=False,
                strategy_key=strategy_key,factor_id=rule["factor_id"],rule=rule,rule_sha256=_digest(rule),
                protocol=reports[0]["protocol"],source_sha256=source["sha256"],limit_pct=LIMIT,
                decision_scope="historical maximum drawdown; any prescribed period or cost exceeding the limit",
                status="exceeded" if any(r["exceeds"] for r in rows) else "within_limit",
                full_base_drawdown_pct=rows[0]["drawdown_pct"],full_double_drawdown_pct=rows[1]["drawdown_pct"],
                rows=rows,legacy=_legacy(rule,reports[0],strategy_key))


def _db():
    return a1.PRIVATE/"sector_long_risk_reviews.sqlite3"


def _read(record):
    if record is None:
        raise ValueError("找不到長期風控報告。 / Historical risk review missing.")
    rid,stamp,body,receipt=record
    # One digest binds the stable review contents, another binds the insertion time.
    _require("LR-"+sha256(body).hexdigest()==rid and sha256(stamp.encode()+b"\0"+body).hexdigest()==receipt)
    r=json.loads(body)
    _require(r["policy"]==POLICY and r["research_only"] is True and r["trading_authorization"] is False
             and r["rule_sha256"]==_digest(r["rule"]))
    return dict(r,id=rid,created_at=stamp)


def review(comparison_id,strategy_key):
    report=assess(comparison_id,strategy_key)
    body=_raw(report)
    rid="LR-"+sha256(body).hexdigest()
    stamp=datetime.now(timezone.utc).isoformat(timespec="seconds")
    receipt=sha256(stamp.encode()+b"\0"+body).hexdigest()
    with closing(sqlite3.connect(_db(),timeout=30)) as c,c:
        c.execute("CREATE TABLE IF NOT EXISTS reviews(id TEXT PRIMARY KEY, created TEXT NOT NULL, evidence BLOB NOT NULL, receipt TEXT NOT NULL)")
        c.execute("INSERT OR IGNORE INTO reviews VALUES (?,?,?,?)",(rid,stamp,body,receipt))
        return _read(c.execute("SELECT id,created,evidence,receipt FROM reviews WHERE id=?",(rid,)).fetchone())


def load(review_id):
    if not _db().is_file():
        raise ValueError("未有長期風控報告。 / No historical risk reviews.")
    with closing(sqlite3.connect(_db().as_uri()+"?mode=ro",uri=True)) as c:
        return _read(c.execute("SELECT id,created,evidence,receipt FROM reviews WHERE id=?",(review_id,)).fetchone())


def _all():
    if not _db().is_file():
        return []
    with closing(sqlite3.connect(_db().as_uri()+"?mode=ro",uri=True)) as c:
        return [_read(r) for r in c.execute("SELECT id,created,evidence,receipt FROM reviews ORDER BY rowid DESC")]


def history():
    keys=("id","created_at","factor_id","strategy_key","status","limit_pct","full_base_drawdown_pct",
          "full_double_drawdown_pct","source_sha256","rule_sha256")
    return [{k:r[k] for k in keys} for r in _all()]


def forward_block_reason(candidate):
    """Verified, read-only veto; an absent veto is never an authorization.

    A changed evidence date does not remove a veto for the same rule version. A
    corrupt record/database raises and must prevent the caller from proceeding.
    """
    # Scope this lookup before reading long-risk records. Unrelated strategies
    # use their own policy even when this research database is unavailable.
    if not isinstance(candidate,dict) or not any(_candidate_matches(candidate,_rule(k)) for k in FORMULAS):
        return ""
    matched=False
    for r in _all():
        direct=any(p["report_id"]==candidate.get("report_id") or p["candidate_id"]==candidate.get("id") for p in r["legacy"])
        if direct or _candidate_matches(candidate,r["rule"]):
            matched=True
            if direct and not _candidate_matches(candidate,r["rule"]):
                raise ValueError(BAD)
            if r["status"]=="exceeded":
                return (f"同版本長期風控重審超過 {r['limit_pct']:g}% 回撤上限，不能沿用舊審批開啟前向模擬。"
                        f" / Long-history drawdown exceeds the limit for this rule. Forward authorization is unavailable. {r['id']}")
    # The presence of long studies invalidates reliance on short evidence
    # alone. Even deleting an LR row cannot bring the short approval back.
    if not matched and sc.history():
        return ("已有長期回測，請先完成相同版本的長期風控重審。"
                " / A matching long-history risk review is required before forward authorization.")
    return ""
