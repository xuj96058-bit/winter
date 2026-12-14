"""Explicit same-period-next-year forecast, separate from price direction."""
from math import isfinite
import re

from .analyst_valuation import _Inputs
from .analyst_sector_projection import fiscal_next

SCHEMA = ('{"symbol":"AAA","profile":"E1","income":"E2","period":"2025-12-31","currency":"USD",'
          '"predictions":{"revenue":1000,"eps":1.2,"gross_margin_pct":40}}. '
          'Optional explicit company forecasts for the next fiscal year only. '
          'Use unscaled Yahoo annual revenue, diluted EPS and gross margin in percentage points. '
          'Specify only supported metrics with matching actual baselines. Never copy the example.')


def historical(data,period,currency="USD"):
    """Read only unambiguous unscaled data. Do not impute missing EPS or margin."""
    labels = {"Total Revenue":"revenue","Diluted EPS":"eps","Gross Profit":"gross_profit"}
    result = {}
    for row in data["rows"]:
        key = labels.get(row.get("item"))
        n = row.get(period)
        if not key or n is None:
            continue
        allowed={currency} if key!="eps" else {currency+"/"+v for v in ("share","shares")}
        if (key in result or row.get("scale",1)!=1 or row.get("currency",currency)!=currency
                or "unit" in row and row["unit"] not in allowed):
            raise ValueError("ambiguous_fiscal_line")
        if type(n) in (int,float) and isfinite(n) and abs(n)<=1e20:
            result[key]=n
    gross = result.pop("gross_profit",None)
    if gross is not None and result.get("revenue",0)>0:
        rate = 100*gross/result["revenue"]
        if -1000<=rate<=100:
            result["gross_margin_pct"]=rate
    return result


def calculate(spec,evidence,cutoff):
    if set(spec)!={"symbol","period","currency","profile","income","predictions"}:
        raise ValueError("invalid_projection_spec")
    source = _Inputs(spec,evidence,cutoff)
    report = source.data["income"]
    period = source.period
    target = fiscal_next(period)
    if (source.currency!=spec["currency"] or target<=cutoff.date().isoformat()
            or not (report.get("currency") or report.get("financialCurrency") or source.profile.get("financialCurrency"))
            or any(re.fullmatch(r"\d{4}-\d\d-\d\d",k) and k>period and v is not None
                   for row in report["rows"] for k,v in row.items())):
        raise ValueError("invalid_projection_period_or_currency")
    values = spec["predictions"]
    previous = historical(report,period,source.currency)
    if (type(values) is not dict or not values or not set(values)<=previous.keys() or
            any(type(v) not in (int,float) or not isfinite(v) or abs(v)>1e20 for v in values.values())
            or values.get("revenue",0)<0 or not -1000<=values.get("gross_margin_pct",0)<=100):
        raise ValueError("incomplete_projection_inputs")
    return dict(symbol=source.symbol,period=period,target_period=target,currency=source.currency,
                evidence_ids=list(source.ids.values()),predictions=values,
                baseline={k:previous[k] for k in values},status="limited",
                warnings=[*source.warnings,"Conditional fiscal-year projections. Not a price signal."])
