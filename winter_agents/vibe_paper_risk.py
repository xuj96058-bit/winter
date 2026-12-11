"""Rebuild an archived Vibe ETF rule and screen it for Winter's local paper simulator.

All identifiers are content fingerprints. They do not grant trading authorization.
This module never loads a broker SDK, queries the network or submits an order.
"""
from collections import defaultdict
from contextlib import closing
from datetime import date
import math
import json
import re
import sqlite3

from . import a1, gs_quant_risk, qlib_ranking, vibe_compare, vibe_factors, vibe_reports, vibe_review


DEFAULT_LIMITS = {"max_capital_usd": 100000.0, "max_position_pct": 40.0,
                  "max_drawdown_pct": 10.0, "min_rebalances": 2}
VERSION = "vibe_paper_rule_v1"
POLICY = "local_etf_paper_review_v1"
_BAD = "研究或策略與已保存的版本不符。 / Saved research or strategy mismatch."
_BARS_BAD = "封存行情或訊號不符。 / Archive or signal mismatch."


def _decimal(value, low=0, high=float("inf"), *, positive=False):
    if (type(value) not in (float, int) or not math.isfinite(value)
            or value < low or value > high or (positive and value<=0)):
        raise ValueError("數值無效。 / Invalid numeric value.")
    return float(value)


def _iso(day):
    if not isinstance(day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
        raise ValueError("日期無效。 / Invalid date.")
    return date.fromisoformat(day).isoformat()


def _near(x, y, *, tol=1e-7):
    return math.isclose(x,y,rel_tol=1e-10,abs_tol=tol)


def _report(report_id):
    if not isinstance(report_id, str) or not re.fullmatch(r"VF-[0-9a-f]{64}",report_id):
        raise ValueError(_BAD)
    report=vibe_reports.load(report_id)
    if (report.get("research_only") is not True or report.get("vibe_version")!="0.1.20"
            or report.get("qlib_version")!="0.9.7" or report.get("direction") not in ("strongest","weakest")
            or not re.fullmatch(r"QC-[0-9a-f]{64}",report.get("comparison_id",""))):
        raise ValueError(_BAD)
    return report


def _definition(r):
    rule=qlib_ranking.normalize_strategy(r["strategy"])
    protocol=r["protocol"]
    period = "month-end" if rule["rebalance"] == "monthly" else "week-end"
    terms = {
        "engine": "qlib.backtest.exchange.Exchange.deal_order + qlib.backtest.position.Position",
        "trade": f"{period} close rank, next session opening basket; fractional shares sized at execution open",
        "cost": "commission on executed notional; adverse buy/sell slippage on the archived open",
        "dividends": "prior-close holdings earn an ex-date receivable, included in NAV and unspent",
        "end": "gross holdings marked at final close; no forced sale or liquidation charge",
        "original_score": f"{rule['lookback_sessions']}-session price return from post-split closes; ties use ascending ticker",
        "factor_score": vibe_compare.factor_protocol(r["metadata"]),
    }
    if any(protocol.get(k) != v for k, v in terms.items()):
        raise ValueError(_BAD)
    if (r["strategy"]!=rule or r["source_sha256"]!=gs_quant_risk._fingerprints(r["source_details"])
            or not all(re.fullmatch(r"[a-f0-9]{64}",v) for v in r["source_sha256"].values())
            or not (_iso(r["original_start"])<=_iso(r["start"])<=_iso(r["end"])<=_iso(r["as_of"]))
            or not re.fullmatch(r"[a-f0-9]{64}",r["metadata"]["source_sha256"])
            or r["factor_id"]!=r["metadata"]["id"]):
        raise ValueError(_BAD)
    spec=dict(version=VERSION,mode="local_paper_only",report_id=r["id"],comparison_id=r["comparison_id"],
              factor_id=r["factor_id"],factor_sha256=r["metadata"]["source_sha256"],
              vibe_version=r["vibe_version"],qlib_version=r["qlib_version"], direction=r["direction"],
              rule=rule,top_k=rule["top_k"],rebalance=rule["rebalance"],as_of=r["as_of"],
              universe=sorted(a1.SECTORS),capital=_decimal(protocol["capital"],positive=True),
              commission_bps=_decimal(protocol["commission_bps"],0,100),slippage_bps=_decimal(protocol["slippage_bps"],0,100),
              execution="next_session_open",weighting="equal_weight_fractional",allow_short=False,
              allow_leverage=False,tie_break="ticker_ascending",dividend_policy="prior_close_receivable_unspent",
              start=r["start"],end=r["end"],source_sha256=r["source_sha256"],
              fields=sorted(vibe_factors.required_fields(r["metadata"])),warmup=r["metadata"]["min_warmup_bars"])
    return dict(spec,id="PS-"+a1._digest(spec))


def candidate(report_id):
    """Create the deterministic rule fingerprint without granting risk approval."""
    return _definition(_report(report_id))


def _bound(spec):
    if not isinstance(spec,dict):
        raise ValueError(_BAD)
    report=_report(spec.get("report_id"))
    if a1._digest(_definition(report))!=a1._digest(spec):
        raise ValueError(_BAD)
    return report


def _meta(spec,r):
    m=next((m for m in vibe_factors.catalog() if m["id"]==spec["factor_id"]),None)
    if m is None or m!=r["metadata"] or vibe_factors.missing_inputs(m):
        raise ValueError("因子程式、資料欄位或版本不符。 / Factor implementation, fields or version mismatch.")
    return m


def _rank_scores(spec,panel,signals):
    scores=vibe_factors.compute(spec["factor_id"],panel,signal_dates=signals)
    if list(scores.columns)!=spec["universe"] or list(scores.index.strftime("%Y-%m-%d"))!=signals:
        raise ValueError(_BARS_BAD)
    lists=[]
    sign=-1 if spec["direction"]=="strongest" else 1
    for day,(_,row) in zip(signals,scores.iterrows(),strict=True):
        values=row.to_dict()
        if any(not math.isfinite(s) for s in values.values()):
            raise ValueError(f"{day} 部分因子分數無效。 / Non-finite scores.")
        ordered=sorted(values,key=lambda s:(sign*values[s],s))
        lists.append(dict(signal_date=day,ranking=[dict(symbol=s,score=values[s]) for s in ordered],
                          selected=ordered[:spec["top_k"]]))
    return lists


def rank_forward(spec,panel,signal_day):
    """Score an exact complete signal-close panel. Caller binds bar source and exchange calendar."""
    import pandas as pd
    r=_bound(spec)
    m=_meta(spec,r)
    _iso(signal_day)
    if (not isinstance(panel,dict) or not set(spec["fields"])<=set(panel)
            or set(panel)-vibe_factors.FIELDS):
        raise ValueError(_BARS_BAD)
    required={k:panel[k] for k in spec["fields"]}
    for v in panel.values():
        if not isinstance(v,pd.DataFrame) or len(v)<m["min_warmup_bars"] or list(v.columns)!=spec["universe"]:
            raise ValueError("缺少指定交易日或 11 隻 ETF 的暖身資料。 / Incomplete warm-up or universe.")
        index=pd.DatetimeIndex(v.index)
        if not len(index) or index[-1]!=pd.Timestamp(signal_day) or not index.is_monotonic_increasing or not index.is_unique:
            raise ValueError("只接受截至訊號日收市的行情。 / Panel must end at the signal close.")
    return _rank_scores(spec,required,[signal_day])[0]


def prepare(spec):
    """Recompute every archived ranking on its close prefix; validate full ranking, selection and tradability."""
    report=_bound(spec)
    meta=_meta(spec,report)
    prep=vibe_review.prepared_book(report)
    days,data,symbols=prep["days"],prep["data"],prep["symbols"]
    baseline=qlib_ranking.rank(data,days,report["original_start"],spec["rule"],symbols)
    if not baseline or baseline[0]["trade_date"]!=report["original_start"]:
        raise ValueError(_BARS_BAD)
    fields=vibe_factors.required_fields(meta)
    warmup=meta["min_warmup_bars"]
    extend=fields=={"close"} and days.index(baseline[0]["signal_date"])+1<warmup
    panel=vibe_compare._panel(prep,fields,spec["source_sha256"],extend)
    dates=next(iter(panel.values())).index.strftime("%Y-%m-%d").tolist()
    eligible=set(dates[warmup-1:])
    ready=[d for d in baseline if d["signal_date"] in eligible]
    if (not ready or ready[0]["trade_date"]!=spec["start"] or days[-1]!=spec["end"]
            or dates[0]!=report["warmup_start"] or report["skipped"]!=len(baseline)-len(ready)
            or report["adjusted_warmup"]!=(dates[0]<days[0])
            or ready!=report["original"]["rankings"]):
        raise ValueError(_BARS_BAD)
    ranks=_rank_scores(spec,panel,[d["signal_date"] for d in ready])
    if all(len({v["score"] for v in row["ranking"]})==1 for row in ranks):
        raise ValueError("所有訊號日均沒有排名差異。 / All signals are constant across ETFs.")
    for fresh,ref in zip(ranks,ready,strict=True):
        fresh["trade_date"]=ref["trade_date"]
    # Match exact saved values, not rounded display percentages.
    if a1._digest(ranks)!=a1._digest(report["factor"]["rankings"]):
        raise ValueError("重新計算的因子分數或入選結果不符。 / Recomputed ranks or scores do not match the research.")
    start=days.index(spec["start"])
    run_days=days[start:]
    if start<1 or len(run_days)!=report["sessions"]:
        raise ValueError(_BARS_BAD)
    return dict(days=run_days,previous_day=days[start-1],data=data,decisions=ranks,symbols=symbols,
                report_id=spec["report_id"],signal_sha256=a1._digest(ranks))


def _ledger(spec,p,book):
    """Reprice every saved fill, dividend and close NAV; recompute peak allocation and drawdown."""
    decisions={d["trade_date"]:d for d in p["decisions"]}
    days,symbols=p["days"],p["symbols"]
    if (len(book["nav"])!=len(days) or [n["date"] for n in book["nav"]]!=days
            or [(r["date"],r["signal_date"],r["selected"]) for r in book["rebalances"]]
            !=[(r["trade_date"],r["signal_date"],r["selected"]) for r in p["decisions"]]):
        raise ValueError(_BARS_BAD)
    by_day=defaultdict(list)
    touched=set()
    for f in book["fills"]:
        key=(f["date"],f["symbol"])
        if key in touched or f["date"] not in decisions or f["symbol"] not in symbols or f["side"] not in ("buy","sell"):
            raise ValueError(_BARS_BAD)
        touched.add(key)
        by_day[f["date"]].append(f)
    cash=peak=spec["capital"]
    payable=drawdown=total_fee=total_slip=traded=highest_weight=0.0
    divs=[]
    recorded={x["date"]:x["opening_holdings"] for x in book["rebalances"]}
    shares=dict.fromkeys(symbols,0.0)
    slip,fee=spec["slippage_bps"]/10000,spec["commission_bps"]/10000
    for day,mark in zip(days,book["nav"],strict=True):
        bars={s:p["data"][s][day] for s in symbols}
        for s in symbols:
            per_share=_decimal(bars[s]["dividend"])
            if shares[s]>1e-9 and per_share:
                amount=shares[s]*per_share
                payable+=amount
                divs.append(dict(date=day,symbol=s,shares=shares[s],per_share=per_share,amount=amount))
        for f in by_day[day]:
            side=1 if f["side"]=="buy" else -1
            s=f["symbol"]
            if f["signal_date"]!=decisions[day]["signal_date"]:
                raise ValueError(_BARS_BAD)
            qty=_decimal(f["shares"],positive=True)
            opening=float(bars[s]["open"])
            price=opening*(1+side*slip)
            notional=qty*price
            commission=fee*notional
            slippage=qty*abs(price-opening)
            if any(not _near(_decimal(f[k],0),v) for k,v in (
                    ("open",opening),("price",price),("notional",notional),("commission",commission),("slippage",slippage))):
                raise ValueError(_BARS_BAD)
            shares[s]+=side*qty
            cash-=side*notional+commission
            if shares[s]<-1e-7 or cash<-1e-5:
                raise ValueError("出現沽空或透支。 / Short position or overdraft.")
            total_fee+=commission
            total_slip+=slippage
            traded+=notional
        if day in decisions:
            selected=set(decisions[day]["selected"])
            value={s:shares[s]*bars[s]["open"] for s in symbols}
            if (set(recorded[day])!=selected or any(not _near(recorded[day][s],shares[s]) for s in selected)
                    or any(abs(value[s])>0.001 for s in symbols if s not in selected)
                    or any(value[s]<=0 for s in selected)
                    or max(value[s] for s in selected)-min(value[s] for s in selected)>0.001
                    or abs(cash)>0.001):
                raise ValueError("成交後持倉不符合等權規則。 / Opening basket differs from the equal-weight rule.")
        values=[shares[s]*bars[s]["close"] for s in symbols]
        nav=cash+payable+math.fsum(values)
        if not math.isfinite(nav) or nav<=0:
            raise ValueError(_BARS_BAD)
        peak=max(peak,nav)
        dd=(1-nav/peak)*100
        drawdown=max(drawdown,dd)
        highest_weight=max(highest_weight,100*max(values)/nav)
        for k,v in (("nav",nav),("drawdown_pct",dd),("cash",cash),("dividend_receivable",payable)):
            if not _near(float(mark[k]),v,tol=1e-6):
                raise ValueError("模擬成交及每日淨值不符。 / Local mark or holdings differ from the saved ledger.")
    m=book["metrics"]
    totals=dict(max_drawdown_pct=drawdown,total_cost=total_fee+total_slip,total_commission=total_fee,
                total_slippage=total_slip,total_traded_notional=traded,dividend_income=payable,
                ending_nav=nav,return_pct=100*(nav/spec["capital"]-1))
    if (any(not _near(m[k],v,tol=1e-6) for k,v in totals.items())
            or m["trade_count"]!=len(book["fills"]) or m["rebalance_count"]!=len(decisions)
            or set(book["holdings"])!={s for s in symbols if shares[s]>1e-9}
            or any(not _near(v,shares[s]) for s,v in book["holdings"].items())
            or len(divs)!=len(book["dividends"])):
        raise ValueError(_BARS_BAD)
    for a,b in zip(divs,book["dividends"],strict=True):
        if (any(a[k]!=b[k] for k in ("date","symbol"))
                or any(not _near(a[k],b[k]) for k in ("shares","per_share","amount"))):
            raise ValueError(_BARS_BAD)
    return dict(drawdown=drawdown,max_close_weight=highest_weight,rebalances=len(decisions),ending_nav=nav)


def _limits(values):
    if values is None:
        values={}
    if not isinstance(values,dict) or values.keys()-DEFAULT_LIMITS.keys():
        raise ValueError("風控限額欄位無效。 / Invalid risk limit keys.")
    m=dict(DEFAULT_LIMITS,**values)
    _decimal(m["max_capital_usd"],0,1000000,positive=True)
    for key in ("max_position_pct","max_drawdown_pct"):
        _decimal(m[key],0,100,positive=True)
    if type(m["min_rebalances"]) is not int or not 2<=m["min_rebalances"]<=250:
        raise ValueError("最低調倉次數須為 2 至 250 次。 / Minimum rebalances must be 2–250.")
    return m


def default_limits():
    path = a1.PRIVATE / "paper_risk_settings.sqlite3"
    if not path.is_file():
        return dict(DEFAULT_LIMITS)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='risk_defaults'").fetchone():
            return dict(DEFAULT_LIMITS)
        row = db.execute("SELECT limits FROM risk_defaults WHERE id=1").fetchone()
    return _limits(json.loads(row[0])) if row else dict(DEFAULT_LIMITS)


def save_default_limits(values, expected):
    if set(values) != set(DEFAULT_LIMITS):
        raise ValueError("請填寫全部風控限額。 / Enter all four limits.")
    limits = _limits(values)
    path = a1.PRIVATE / "paper_risk_settings.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS risk_defaults(id INTEGER PRIMARY KEY CHECK(id=1), limits TEXT NOT NULL)")
        row = db.execute("SELECT limits FROM risk_defaults WHERE id=1").fetchone()
        if expected != (json.loads(row[0]) if row else DEFAULT_LIMITS):
            raise ValueError("風控設定已更新，請重新載入。 / Risk settings changed. Reload before saving.")
        db.execute("INSERT OR REPLACE INTO risk_defaults VALUES(1,?)", (json.dumps(limits, allow_nan=False),))
    return limits


def assess(spec, limits=None):
    """Risk sign-off recommendation only. User authorization and execution are separate operations."""
    checks=[]
    identifier=spec.get("id") if isinstance(spec,dict) else None
    outcome=dict(status="blocked",policy=POLICY,candidate_id=identifier if isinstance(identifier,str) else None,
                 mode="local_paper_only",checks=checks,warnings=[])
    def check(code,ok,value=None,limit=None,detail=""):
        checks.append(dict(code=code,ok=bool(ok),value=value,limit=limit,detail=detail))
    try:
        caps=default_limits() if limits is None else _limits(limits)
        outcome["limits"]=caps
        prepared=prepare(spec)
        check("signal_integrity",True,len(prepared["decisions"]),None,"封存指紋、程式及全數排名一致。 / Archive, formula and all rankings verified.")
        ledger=_ledger(spec,prepared,_report(spec["report_id"])["factor"])
        check("paper_ledger",True,len(prepared["days"]),None,"已按封存開市價重算成交，並核對每日收市淨值。 / Fills repriced and daily NAV reconciled.")
        check("capital",spec["capital"]<=caps["max_capital_usd"],spec["capital"],caps["max_capital_usd"],"初始虛擬資金（USD） / Starting virtual cash (USD)")
        concentration=max(100/spec["top_k"],ledger["max_close_weight"])
        check("concentration",concentration<=caps["max_position_pct"]+1e-9,concentration,caps["max_position_pct"],
              "最高單一 ETF 比重（目標或歷史收市，%） / Maximum single ETF weight (target or archived close, %)")
        check("drawdown",ledger["drawdown"]<=caps["max_drawdown_pct"]+1e-9,ledger["drawdown"],caps["max_drawdown_pct"],
              "歷史最大回撤（%） / Archived maximum drawdown (%)")
        check("sample",ledger["rebalances"]>=caps["min_rebalances"],ledger["rebalances"],caps["min_rebalances"],
              "可驗證歷史調倉次數 / Verified historical rebalances")
        outcome.update(signal_sha256=prepared["signal_sha256"],sessions=len(prepared["days"]),
                       status="passed" if all(c["ok"] for c in checks) else "blocked")
        outcome["warnings"].append("風控使用已完成的歷史樣本，無法保證未來回報或最大虧損。 / In-sample checks cannot guarantee future returns or loss limits.")
        if ledger["rebalances"]<12:
            outcome["warnings"].append("少於 12 次調倉，樣本很短。 / Evidence is limited to fewer than 12 rebalances.")
    except (KeyError,TypeError,ValueError,IndexError,OverflowError,OSError,RuntimeError,sqlite3.Error) as exc:
        check("verification",False,detail=str(exc)[:300])
    outcome["evidence_sha256"]=a1._digest(outcome)
    return outcome
