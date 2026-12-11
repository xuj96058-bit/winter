"""One-shot allowlisted adapters for the installed Vibe 0.1.20 finance library."""
from datetime import date
import json
import math
import re
import sys
from importlib.metadata import version


def require(ok, message):
    if not ok:
        raise ValueError(message)


def finite(value):
    require(type(value) in (int, float) and math.isfinite(value), "Expected a finite number")
    return float(value)


def date_key(value):
    require(date.fromisoformat(value).isoformat() == value, "Expected YYYY-MM-DD")
    return value


def risk(request):
    import pandas as pd
    from backtest.risk_xray import compute_risk_xray
    weights = request["weights"]
    require(isinstance(weights, dict) and 1 <= len(weights) <= 100 and
            all(re.fullmatch(r"[A-Z][A-Z0-9.-]{0,15}",s) for s in weights),
            "Use 1–100 distinct symbols")
    signed = [finite(v) for v in weights.values()]
    require(all(v != 0 for v in signed) and (min(signed) < 0 or math.isclose(sum(signed), 1, abs_tol=1e-8)),
            "Use nonzero signed weights; long-only weights must sum to 1")
    rows = request["closes"]
    require(30 <= len(rows) <= 5000, "Use 30–5000 daily close rows")
    dates = [date_key(r["date"]) for r in rows]
    require(dates == sorted(set(dates)), "Price dates must increase without duplicates")
    require(all(set(row) == {"date",*weights} and all(finite(row[s]) > 0 for s in weights) for row in rows),
            "Supply positive observations for every symbol and date")
    frame = pd.DataFrame(rows).set_index("date")
    frame.index = pd.to_datetime(frame.index)
    result=compute_risk_xray(frame, weights, periods_per_year=252)
    require(not result["skipped"] and result["inputs"]["return_observations"]==len(rows)-1,
            "Incomplete shared daily price panel")
    return result


def bond(request):
    from src.quantlib import fixedincome as fi
    face, rate, ytm = (finite(request[k]) for k in ("face","coupon_rate","ytm"))
    n, freq = request["periods"], request["frequency"]
    require(type(n) is int and 1<=n<=1200 and type(freq) is int and freq in (1,2,4,12),
            "Invalid coupon count or frequency")
    require(face>0 and rate>=0 and ytm > -freq,"Invalid face, coupon or yield")
    args=(face,rate,ytm,n,freq)
    price=fi.bond_price(*args)
    market=finite(request.get("market_price",price))
    require(market>0,"Quoted market price must be positive")
    times, amounts=fi.bond_cashflows(face,rate,n,freq)
    return dict(price=price, quoted_price=market, implied_ytm=fi.ytm_solve(market,face,rate,n,freq),
                macaulay_years=fi.macaulay_duration(*args), modified_years=fi.modified_duration(*args),
                convexity=fi.convexity(*args),dv01=fi.dv01(*args,par_amount=face),
                price_if_yield_plus_100bp=fi.bond_price(face,rate,ytm+.01,n,freq),
                cashflows=[dict(period=int(t),amount=float(v)) for t,v in zip(times,amounts,strict=True)])


def options(request):
    from src.tools.options_strategy_compare_tool import OptionsStrategyCompareTool
    from src.quantlib.options import bs_price, bs_greeks
    allowed={"strategies","entry_spot","expiry_days","risk_free_rate","volatility","multiplier",
             "commission_rate","baseline_index","scenario_iv_values"}
    require(set(request)<=allowed,"Unexpected option settings")
    # Bound collection sizes before the native tool runs.
    require(2<=len(request["strategies"])<=4 and all(0<len(s["legs"])<=10 for s in request["strategies"]),
            "Compare 2–4 strategies, each with 1–10 legs")
    require(all(type(leg["qty"]) is int and leg["qty"] and abs(leg["qty"])<=10000
                for s in request["strategies"] for leg in s["legs"]), "Use signed nonzero integer quantities")
    require(finite(request["expiry_days"])>0,"Time to expiry must be positive for pre-expiry scenarios")
    request={"risk_free_rate":.04,"volatility":.25,"multiplier":100.,"commission_rate":0.,**request}
    result=json.loads(OptionsStrategyCompareTool().execute(**request,spot_points=61))
    require(result.get("status")=="ok",str(result.get("error","Option comparison unavailable")))
    marks=[]
    for strategy in request["strategies"]:
        for leg in strategy["legs"]:
            args=(request["entry_spot"],leg["strike"],request["expiry_days"]/365.,
                  request["risk_free_rate"],request["volatility"],leg["option_type"])
            marks.append(dict(strategy=strategy["name"],option_type=leg["option_type"],qty=leg["qty"],
                              strike=leg["strike"],value_per_unit=bs_price(*args),**bs_greeks(*args)))
    return dict(result,per_leg_marks=marks)


def performance(request):
    from src.tools.cashflow_analytics_tool import CashFlowPerformanceTool
    from src.quantlib.performance import DEFAULT_EXTERNAL_KINDS, DEFAULT_INTERNAL_KINDS
    vals,flows=request["valuations"],request["flows"]
    require(2<=len(vals)<=4000 and len(flows)<=4000,"Use 2–4000 valuations and up to 4000 flows")
    days=[date_key(v["date"]) for v in vals]
    require(days==sorted(set(days)) and all(finite(v["value"])>=0 for v in vals) and vals[0]["value"]>0,
            "Valuations must be nonnegative, ordered, distinct and start above zero")
    for f in flows:
        date_key(f["date"])
        kind=f["kind"]
        require(kind in DEFAULT_EXTERNAL_KINDS or kind in DEFAULT_INTERNAL_KINDS,"Unrecognized cash-flow kind")
        amount=finite(f["amount"])
        if kind in DEFAULT_EXTERNAL_KINDS:
            incoming=kind in ("contribution","capital_call","subscription","transfer_in")
            require((incoming and amount<0) or (not incoming and amount>0),
                    "Investor contributions are negative; payments to the investor are positive")
    currency=request.get("currency","USD")
    require(re.fullmatch("[A-Z]{3}",currency),"Use a single three-letter reporting currency")
    result=json.loads(CashFlowPerformanceTool().execute(valuations=vals,
        flows=[{k:x[k] for k in ("date","kind","amount")} for x in flows],currency=currency,flow_timing="end"))
    require(result.get("status")=="ok",str(result.get("error","Invalid portfolio valuations or flows")))
    missing=sorted({f["date"] for f in flows if f["kind"] in DEFAULT_EXTERNAL_KINDS}-set(days))
    return dict(result,unmarked_flow_dates=missing,exact_flow_marks=not missing)


def chain(request):
    from src.tools.options_chain_tool import OptionsChainTool
    ticker=str(request["ticker"]).strip().upper().removesuffix(".US")
    require(re.fullmatch(r"[A-Z][A-Z0-9.-]{0,15}",ticker),"Invalid U.S. symbol")
    expiry=request.get("expiration")
    require(expiry is None or type(expiry) is int and expiry>0,"Invalid expiration timestamp")
    result=json.loads(OptionsChainTool().execute(ticker=ticker+".US",expiration=expiry,near_spot_count=12))
    require(result.get("ok"),str(result.get("error","The provider returned no option chain"))[:320])
    require(result.get("source") and isinstance(result.get("data"),dict) and
            any(result["data"].get(side) for side in ("calls","puts")), "No sourced option quotes")
    return result


def main(message):
    require(version("vibe-trading-ai")=="0.1.20","Expected Vibe 0.1.20")
    functions={"bond":bond,"options":options,"risk":risk,"performance":performance,"chain":chain}
    require(message["kind"] in functions,"Unsupported calculation")
    return functions[message["kind"]](message["payload"])


if __name__=="__main__":
    try:
        print(json.dumps(dict(ok=True,result=main(json.load(sys.stdin))),allow_nan=False))
    except (ValueError,OverflowError,ArithmeticError,TypeError,KeyError,RuntimeError,OSError) as exc:
        print(json.dumps(dict(ok=False,error=str(exc)[:450])))
