"""Offline Vibe adapter. All writable artifacts live in a disposable directory."""
import base64
from dataclasses import asdict
from hashlib import sha256
from importlib.metadata import version
import json
import math
from pathlib import Path
import sys
from unittest.mock import patch


def decay(job):
    from src.strategy_store.decay import DecayEvaluator
    from src.strategy_store.metrics import compute_decay_metrics, has_decay_inputs
    from src.strategy_store.models import BenchResult
    evaluator = DecayEvaluator()
    observations, output = [], []
    for item in job["observations"]:
        observations.append(BenchResult(ic_mean=item["ic"]))
        metrics = compute_decay_metrics(observations[::-1])
        rating = evaluator.evaluate_decay(ic_ratio=metrics["ic_ratio"], ir=metrics["rolling_ir"],
                                          ic_positive_ratio=metrics["ic_positive_ratio"]).value if has_decay_inputs(metrics) else "insufficient_data"
        output.append(dict(**item, **metrics, rating=rating))
    return dict(series=output, engine="Vibe DecayEvaluator / compute_decay_metrics")


def journal(job):
    import pandas as pd
    from src.tools import trade_journal_parsers as parsers
    from src.tools import trade_journal_tool as analysis
    from src.shadow_account import extractor
    from backtest.engines._market_hooks import code_currency
    if job["ext"] not in (".csv", ".xlsx", ".xls"):
        raise ValueError("Unsupported journal type")
    path = Path.cwd() / ("journal"+job["ext"])
    path.write_bytes(base64.b64decode(job["blob"], validate=True))
    fmt, records = parsers.parse_file(path)
    df = parsers.records_to_dataframe(records)
    if df.empty or len(df)>40000 or df["datetime"].isna().any():
        raise ValueError("The journal requires 1–40,000 recognized records with valid timestamps.")
    if job.get("as_of") and any(d.isoformat() > job["as_of"] for d in df.datetime.dt.date):
        raise ValueError("Journal dates exceed the research cutoff.")
    fills = df[df.side.isin(["buy","sell"])]
    if fills.empty or not all(math.isfinite(float(v)) and float(v)>0 for k in ("quantity","price") for v in fills[k]):
        raise ValueError("Invalid execution price or quantity")
    if not all(math.isfinite(float(v)) and float(v)>=0 for v in df["fee"]):
        raise ValueError("Invalid fee")
    currencies = df.symbol.map(code_currency)
    profiles = []
    for currency, group in df.groupby(currencies):
        p = analysis._compute_profile(group)
        profiles.append(dict(currency=currency, **{k:p[k] for k in ("total_trades","total_roundtrips","win_rate",
                            "total_pnl","total_dividends","avg_holding_days")}))
    trips = analysis.pair_trades_fifo(df)
    unique_days = sorted(set(fills.datetime.dt.date))
    diagnostics=analysis._compute_behavior(df)
    output = dict(format=fmt, fills=len(fills), parsed=len(df), profiles=profiles, rules=[], test=[], exits=[],
                  behavior={k:v["severity"] for k,v in diagnostics.items() if isinstance(v,dict) and "severity" in v},
                  train_complete=0, train_winners=0, test_complete=0, crossing=0, cutoff=None)
    if len(unique_days)<2:
        return output
    boundary = pd.Timestamp(unique_days[max(1,min(len(unique_days)-1, int(.7*len(unique_days))))])
    train = [r for r in trips if r["sell_dt"] < boundary]
    test = [r for r in trips if r["buy_dt"] >= boundary]
    wins = [r for r in train if r["pnl"]>0]
    output.update(cutoff=boundary.date().isoformat(), train_complete=len(train),train_winners=len(wins),
                  test_complete=len(test),crossing=len(trips)-len(test)-len(train))
    if len(wins) < extractor.MIN_PROFITABLE_ROUNDTRIPS:
        return output
    # Local journals disclose exact entry hours and markets. No symbol goes to a quote provider.
    training_df = df[df.datetime < boundary]
    with patch.object(extractor,"_fetch_price_history",return_value=None):
        features = extractor._compute_features(wins, training_df)
    rules = extractor._extract_rules(features,min_support=extractor.DEFAULT_MIN_SUPPORT,
                                     max_rules=3,llm_translator=None)
    market = dict(zip(df.symbol,df.market))
    closing_prices={}
    if job.get("closing_csv"):
        import io
        closes=pd.read_csv(io.BytesIO(base64.b64decode(job["closing_csv"],validate=True)))
        if not {"date","symbol","close"}<=set(closes) or len(closes)>50000:
            raise ValueError("Closing prices require date,symbol,close.")
        for q in closes.itertuples(index=False):
            day=pd.Timestamp(q.date).date().isoformat()
            if job.get("as_of") and day > job["as_of"]:
                raise ValueError("Closing prices exceed the research cutoff.")
            key=(str(q.symbol),day)
            value=float(q.close)
            if key in closing_prices or not math.isfinite(value) or value<=0:
                raise ValueError("Duplicate or invalid closing price")
            closing_prices[key]=value
    def summarize(rows):
        return dict(n=len(rows), pnl=round(math.fsum(x["pnl"] for x in rows),2),
                    winners=sum(x["pnl"]>0 for x in rows))
    for rule in rules:
        criterion = rule.entry_condition
        if set(criterion) != {"entry_hour","market"}:
            raise ValueError("Unknown native entry rule")
        lo,hi = criterion["entry_hour"]["min"],criterion["entry_hour"]["max"]
        output["rules"].append(dict(id=rule.rule_id,market=criterion["market"],hour_min=lo,hour_max=hi,
                                    support=rule.support_count, native_holding_range=list(rule.holding_days_range)))
        for currency in sorted(set(x["currency"] for x in test)):
            cohort = [x for x in test if x["currency"]==currency]
            retained=[x for x in cohort if market[x["symbol"]]==criterion["market"] and lo<=x["buy_dt"].hour<=hi]
            output["test"].append(dict(rule=rule.rule_id,currency=currency,filtered=summarize(retained),all=summarize(cohort)))
            if job.get("closing_csv") and criterion["market"]=="us":
                import exchange_calendars as xcals
                cal=xcals.get_calendar("XNYS")
                hold=max(1,round(sum(rule.holding_days_range)/2))
                pnl=[0.,0.]
                unavailable=[]
                future=0
                for entry in retained:
                    stamp=pd.Timestamp(entry["buy_dt"])
                    local=(stamp.tz_localize("America/New_York") if stamp.tzinfo is None else stamp.tz_convert("America/New_York"))
                    day=local.date()
                    if (not cal.is_session(day.isoformat()) or not
                            cal.session_open(day.isoformat())<=local<cal.session_close(day.isoformat())):
                        unavailable.append(str(day)+" "+entry["symbol"])
                        continue
                    exit_day=cal.session_offset(day.isoformat(),hold-1).date()
                    if exit_day>unique_days[-1]:
                        future+=1
                        continue
                    closing=closing_prices.get((entry["symbol"],exit_day.isoformat()))
                    if closing is None:
                        unavailable.append(exit_day.isoformat()+" "+entry["symbol"])
                        continue
                    bought=entry["buy_price"] if entry["side"]=="long" else closing
                    sold=closing if entry["side"]=="long" else entry["buy_price"]
                    for idx,fee in enumerate((.0005,.001)):
                        pnl[idx]+=entry["qty"]*(sold*(1-fee)**2-bought*(1+fee)**2)
                output["exits"].append(dict(rule=rule.rule_id,currency=currency,hold_sessions=hold,
                    tested=len(retained)-len(unavailable)-future,missing=unavailable,beyond_end=future,
                    base_pnl=round(pnl[0],2),double_pnl=round(pnl[1],2)))
    return output


def _curve(rows, threshold, fee, rotation):
    cash, receivable = 100000.,0.
    positions, nav = {}, []
    trades = 0
    buy, sell = (1+fee)**2,(1-fee)**2
    for n,row in enumerate(rows):
        if not rotation:
            active=row["score"]>=threshold
            if active:
                cash *= row["gross"] * sell/buy
                trades += 1
            nav.append(cash)
            continue
        quotes=row["bars"]
        receivable += math.fsum(q*quotes[s][2] for s,q in positions.items())
        if row.get("selection") is not None:
            selected=set(row["selection"]) if row["score"]>=threshold else set()
            if selected: trades+=1
            values={s:q*quotes[s][0] for s,q in positions.items()}
            if selected:
                low,high=0.,(cash+sum(values.values()))/len(selected)
                for _ in range(48):
                    target=(low+high)/2
                    delta=[(target if s in selected else 0)-values.get(s,0.) for s in sorted(selected|set(values))]
                    if cash>=math.fsum(x*(buy if x>=0 else sell) for x in delta):
                        low=target
                    else: high=target
                positions={s:low/quotes[s][0] for s in sorted(selected)}
                cash=0.
            else:
                cash+=sum(values.values())*sell
                positions={}
        mark=math.fsum(q*quotes[s][1] for s,q in positions.items())
        # Vibe starts each segment in cash and closes its last session after costs.
        if n==len(rows)-1: mark*=sell
        nav.append(cash+receivable+mark)
    return nav, trades


def validation(job):
    import pandas as pd
    from src.config.paths import get_runs_dir
    from src.research_lab import studies
    rows=job["rows"]
    calendar=pd.DatetimeIndex([r["date"] for r in rows])
    root=get_runs_dir()/"winter-historical-blend"
    root.mkdir(parents=True,exist_ok=False)
    manifest=root/"input.json"
    manifest.write_text(json.dumps(job,sort_keys=True,allow_nan=False),encoding="utf8")
    code=Path(__file__).read_bytes()
    (root/"signal_engine.py").write_bytes(code)
    def freeze(source,destination,*,use_evaluation_calendar):
        if source!=root.resolve() or destination!=root or not use_evaluation_calendar:
            raise ValueError("Unexpected study scope")
        return {"engine":"daily","initial_cash":100000},manifest,calendar,sha256(code).hexdigest()
    def evaluate(start,end,threshold,fee):
        block=calendar.slice_indexer(start,end)
        nav,trades=_curve(rows[block], threshold, fee, job["mode"]=="rotation")
        return pd.DataFrame({"equity":nav},index=calendar[block]), trades
    def trial(destination,name,settings,source,*,parameters):
        if destination!=root or source!=manifest: raise ValueError("Unexpected study input")
        frame,count=evaluate(settings["evaluation_start_date"],settings["end_date"],parameters["threshold"],.0005)
        return dict(equity=frame,metrics=dict(total_return=frame.equity.iloc[-1]/100000-1,traded=count),run_dir=name)
    request=studies.WalkForwardRequest(run_dir=root.name,candidates=[dict(name=f"cutoff_{v}",parameters={"threshold":v}) for v in job["thresholds"]],
              objective="total_return",training="expanding",train_bars=job["train"],test_bars=job["test"],
              holdout_bars=job["holdout"],max_folds=job["folds"])
    with patch.object(studies,"freeze_run",freeze),patch.object(studies,"trial",trial):
        report=studies.walk_forward(request,root,lambda _:None)
    folds=[]
    for fold in [*report["folds"],report["holdout"]]:
        if not fold:continue
        result=dict(kind="final" if fold is report["holdout"] else "validation",
                    train_end=fold["training_end"][:10],start=fold["test_start"][:10],
                    end=fold["test_end"][:10], threshold=fold["parameters"]["threshold"],
                    selection_sha256=fold["selection_sha256"])
        for name,t in (("filtered",result["threshold"]),("always",0.)):
            result[name]={}
            for level,fee in (("base",.0005),("double",.001)):
                frame,count=evaluate(result["start"],result["end"],t,fee)
                peak=100000.
                drawdown=0.
                for value in frame.equity:
                    peak=max(peak,value)
                    drawdown=max(drawdown,100*(1-value/peak))
                result[name][level]=dict(return_pct=100*(frame.equity.iloc[-1]/100000-1),entry_signals=count,
                    eod_max_drawdown_pct=drawdown,closing_nav=[[str(d.date()),float(v)] for d,v in frame.equity.items()])
        if not math.isclose(result["filtered"]["base"]["return_pct"]/100,fold["test"]["metrics"]["total_return"],abs_tol=1e-10):
            raise ValueError("Independent fold check differs")
        folds.append(result)
    return dict(folds=folds,plan_sha256=report["plan_sha256"],input_sha256=report["input_manifest_sha256"],
                worker_sha256=sha256(code).hexdigest(),sessions=len(rows),mode=job["mode"],
                top_k=job["k"],unused=report["unused_validation_bars"],engine="Vibe Research Lab")


def fixed(job):
    result=[]
    for t in sorted({job["threshold"],0.}):
        for case,fee in (("base",.0005),("double",.001)):
            nav,count=_curve(job["rows"],t,fee,job["mode"]=="rotation")
            peak=100000.
            drawdown=0.
            for value in nav:
                peak=max(peak,value)
                drawdown=max(drawdown,100*(1-value/peak))
            result.append(dict(threshold=t,case=case,return_pct=100*(nav[-1]/100000.-1),
                               eod_max_drawdown_pct=drawdown,entry_signals=count))
    return dict(rows=result)


if __name__=="__main__":
    from src.tools.trade_journal_tool import _json_safe
    payload=json.load(sys.stdin)
    if version("vibe-trading-ai")!="0.1.20":raise ValueError("Unsupported Vibe version")
    entry={"journal":journal,"decay":decay,"validation":validation,"fixed":fixed}[payload["action"]]
    answer=entry(payload)
    print(json.dumps(_json_safe(answer),allow_nan=False))

