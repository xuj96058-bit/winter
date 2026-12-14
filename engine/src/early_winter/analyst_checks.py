"""Deterministic review controls. Facts come from receipts, not a second model vote."""
from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import defaultdict
from . import analyst_finance as finance

GUIDE = ("For a calculation assignment invoke calculate_finance on the requested company and inputs. "
         "Never substitute a different issuer or scenario. Report quantitative claims with the metric "
         "immediately before its value and its correct unit, e.g. P/E 18.2x or WACC 8.5%. "
         "Use the user's stated inputs. Label all other forecasts as assumptions. Do not infer cheapness "
         "from a lower forward multiple or safety from VaR. Keep flagged scenarios conditional. "
         "Use all requested named reviewers. Never report an unverified review as independent support.")

# Thresholds below trigger review, not universal market assumptions.
LABELS = {
    "trailingPE":r"(?:(?:往績|歷史|過去|trailing|ttm)\s*)?(?:P/E|本益比|市盈率)(?:\s*\(TTM\))?",
    "forwardPE":r"(?:預期|預測|遠期|forward|fwd)\s*(?:P/E|本益比|市盈率)|P/E\s*\((?:forward|fwd)\)",
    "priceToBook":r"P/B|市[淨賬帳]率",
    "price_sales_fy":r"P/S|市銷率",
    "ev_ebitda_fy":r"EV/EBITDA",
    "ev_sales":r"EV/Sales",
    "pe_median":r"(?:同業|可比公司)\s*(?:P/E|市盈率)(?:中位數)?|(?:P/E|市盈率)\s*(?:中位數|median)",
    "wacc":r"WACC|加權平均資本成本",
    "terminal_growth":r"(?:永續|終值)(?:增長|成長)率?|terminal growth(?: rate)?",
    "tax":r"稅率|tax rate", "rf":r"無風險利率|risk.free rate",
    "erp":r"股權風險溢價|equity risk premium|ERP",
    "net_pct":r"淨(?:曝險|敞口)|net exposure",
    "gross_pct":r"總(?:曝險|敞口)|gross exposure",
    "portfolio_pct":r"組合(?:累計)?回報|portfolio return",
    "per_share":r"(?:DCF|SOTP)\s*(?:情境|估值|估算)?(?:每股(?:價值|估值)?|per share)",
    "implied_growth":r"隱含\s*(?:未來\s*\d+\s*年\s*)?(?:FCFF\s*)?(?:年化|年)?(?:增長|成長)率?|implied (?:FCFF )?growth",
    "eps":r"EPS|每股盈利",
    "pearson":r"相關係數|correlation(?: coefficient)?",
    "var":r"(?:9[59]%\s*(?:單日|歷史|1.day|\s)*)?VaR",
    "es":r"(?:9[59]%\s*(?:單日|歷史|1.day|\s)*)?(?:ES|預期短缺|expected shortfall)",
}
PERCENT = {"wacc","tax","rf","erp","terminal_growth","implied_growth","net_pct","gross_pct","portfolio_pct","var","es"}
RATES = {"wacc","tax","rf","erp","terminal_growth","implied_growth"}
_NUMBER=r"(?P<n>[+-]?(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?)"
_CLAIM=re.compile(r"(?<![a-z])(?P<label>"+'|'.join(
    "(?P<"+key+">"+LABELS[key]+")" for key in ("forwardPE","pe_median",*[k for k in LABELS if k not in ("forwardPE","pe_median")]))+
    r")(?![a-z])(?:\s*\((?:forward\s*PE|trailing\s*PE|priceToBook|P/[ESB]|FY)\))?"
    r"(?:[:=約為是≈]|高達|低至|接近|假設|達到|需達|中位數|median|of|is|at|was|equals|about|around|approximately|\s){0,25}"
    r"(?P<currency>US\$|HK\$|HKD|USD|\$|港元|美元)?\s*"+_NUMBER+
    r"(?P<unit>\s*(?:%|倍|x|×|bp[s]?|(?:萬|億|[千百]萬)?(?:美元|港元|USD|HKD)))?(?![\d.]\d)",re.I)
_INPUTS = ("wacc","rf","erp","tax","terminal_growth")
_SCALES = {"implied_growth","terminal_growth","wacc","rf","tax","erp"}


def claims(text,*,context=False):
    normalized=unicodedata.normalize("NFKC",str(text)).replace("−","-").replace("**","")
    # Separate complete data points from dates, question marks and bracketed E IDs.
    for m in _CLAIM.finditer(normalized):
        label=next(k for k in LABELS if m[k] is not None)
        token=m["n"].replace(",","")
        unit=(m["unit"] or "").strip().lower()
        if len(token)>30:
            continue
        number=float(token)
        precision=len(token.split(".",1)[1]) if "." in token else 0
        if unit in ("bps","bp"):
            number/=100
            precision+=2
            unit="%"
        if label in ("var","es"):
            level=re.search(r"9[59]%",m["label"])
            if level:
                label+=level[0][:2]
        if not unit and normalized[m.end():].startswith(("年","-0","-1")):
            continue
        result=(label,number,unit,max(.5*10**(-precision),1e-8),m["label"])
        yield result+(normalized[max(0,m.start()-100):m.start()],(m["currency"] or "").lower()) if context else result


def for_model(row):
    """Keep complete records on disk. Avoid duplicating raw evidence in the reviewer context."""
    v=row["values"]
    values={k:n for k,n in v.items() if k not in ("warnings","base","facts")}
    if row["kind"]=="statements":
        values["years"]=[{k:y[k] for k in ("period","revenue","net_income","eps","cash","balance_error",
                                             "cash_error","funding_gap")} for y in v["years"]]
    if row["kind"]=="sector" and v.get("projection"):
        p=v["projection"]
        compact={}
        for name,s in p["cases"].items():
            years=[{k:y[k] for k in ("period","net_income","eps","dps")} for y in s["years"]]
            compact[name]={"years":years,"status":s["status"],"per_share":s["per_share"]}
        values["projection"]=dict(p,cases=compact)
    return {k:row[k] for k in ("calculation_id","actor","kind","evidence_ids","status")} | {
        "values":values,"review_flags":risks(row["kind"],v),"limitations":v.get("warnings",[])[:5]}


def _numbers(rows):
    by_key=defaultdict(list)
    def add(k,n):
        if type(n) in (int,float) and math.isfinite(n):
            by_key[k].append(n*100 if k in _SCALES else n)
    for r in rows:
        v=r["values"]
        for k,num in v.get("multiples",{}).items():
            add(k,num)
        if "medians" in v:
            add("pe_median",v["medians"].get("pe"))
            add("ev_sales",v["medians"].get("ev_sales"))
        for k in LABELS:
            add(k,v.get(k))
        for k,num in v.get("assumptions",{}).items():
            if k in _INPUTS:
                add(k,num)
        for year in v.get("years",[]) if isinstance(v.get("years"),list) else []:
            add("eps",year.get("eps"))
        if r["kind"]=="forecast":
            add("eps",v["predictions"].get("eps"))
        for scenario in v.get("projection",{}).get("cases",{}).values():
            for year in scenario["years"]:
                add("eps",year["eps"])
        for x in v.get("correlations",[]):
            add("pearson",x.get("pearson"))
        for level in ("95","99"):
            tail=(v.get("risk") or {}).get("historical_"+level) or {}
            for k in ("var","es"):
                add(k+level,tail.get(k+"_pct"))
                add(k,tail.get(k+"_pct"))
    return by_key


def _near(values,n,tolerance):
    return any(abs(x-n)<=tolerance+1e-8 and (x*n>=0) for x in values)


def _input_series(question,marker,unit):
    num=r"[+\-]?(?:\d+(?:\.\d+)?)"
    token=num+r"\s*(?:"+unit+r")?"
    found=re.search(marker+r"\s*(?:為|分別為|是|=|:|of)?\s*("+token+r"(?:\s*(?:、|,|及|和|與|and|/)\s*"+token+r")*)",question,re.I)
    if not found or not re.search(unit,found[1]):
        return []
    return [float(x) for x in re.findall(num,found[1])]


def input_check(kind,spec,question,subject=""):
    """Reject silent changes to an explicit assumption or a structured ETF path."""
    if not isinstance(spec,dict) or not spec:
        return
    if subject and spec.get("symbol") and spec["symbol"]!=subject:
        raise ValueError("wrong_issuer")
    question=unicodedata.normalize("NFKC",question).replace("−","-")
    a=spec.get("assumptions") or {}
    if not isinstance(a,dict):
        raise ValueError("invalid_assumptions")
    stipulated=defaultdict(set)
    for k,n,unit,_,_ in claims(question):
        if k in _INPUTS and unit=="%":
            stipulated[k].add(n)
    for k,values in stipulated.items():
        if len(values)!=1:
            if k in a and not _near(values,100*a[k],1e-6):
                raise ValueError("changed_"+k)
            continue
        if k not in a:
            if kind in ("dcf","reverse_dcf","wacc") and (
                k in ("rf","erp","tax") or k=="terminal_growth" and kind!="wacc"):
                raise ValueError("omitted_"+k)
            continue
        if type(a[k]) not in (int,float) or not _near(values,100*a[k],1e-6):
            raise ValueError("changed_"+k)
    if kind=="etf":
        for field,pattern,unit in (("weights_pct",r"(?:權重|weights?)","%"),
                ("returns_pct",r"(?:指數(?:逐日|每日)?(?:回報|報酬)?|index returns?)","%"),
                ("daily_multiples",r"(?:每日(?:目標)?(?:倍數)?|daily multiples?)","倍|[x×]")):
            given=_input_series(question,pattern,unit)
            if given and given!=spec.get(field):
                raise ValueError("changed_"+field)
        for match in re.finditer(r"\{[^{}]*\}",question):
            try:
                obj=json.loads(match[0])
            except ValueError:
                continue
            if set(obj)=={"daily_multiples","weights_pct","returns_pct"} and spec!=obj:
                raise ValueError("changed_etf_scenario")
    if kind in ("statements","dcf","reverse_dcf"):
        years=re.search(r"(?:未來|預測|推算|反推|for|next)?\s*(?<![\d.])([1-9]|10)\s*(?:年(?:期|的|增長|盈利|預測|現金流|FCFF|EPS|三表)|[- ]?years?)",question,re.I)
        horizon=a.get("years",len(a.get("growth",a.get("revenue_growth",[]))))
        if years and horizon!=int(years[1]):
            raise ValueError("changed_horizon")
        given=_input_series(question,r"(?:營收|收入|FCFF|revenue)\s*(?:逐年|每年|年均)?(?:增長率?|成長率?|growth)","%")
        growth=a.get("revenue_growth",a.get("growth"))
        if len(given)==1 and growth and re.search(r"逐年|每年|年均|constant|each year",question,re.I):
            given*=len(growth)
        if given and growth and given!=[round(g*100,8) for g in growth]:
            raise ValueError("changed_growth")


def risks(kind,v):
    """Review limits. Invalid accounting identities and failed inversions are not publishable."""
    flags=[]
    a=v.get("assumptions",{})
    if not isinstance(a,dict):
        a={}
    if kind in ("dcf","reverse_dcf"):
        if v.get("terminal_share",0) is not None and (v.get("terminal_share") or 0)>.75:
            flags.append("terminal_dependency")
        if v.get("wacc",a.get("wacc",1))-a.get("terminal_growth",0)<.02:
            flags.append("thin_discount_spread")
        if a.get("terminal_growth",0)>.05 or any(abs(g)>.3 for g in a.get("growth",[])):
            flags.append("aggressive_growth")
    if kind=="statements":
        if any(y.get("funding_gap",0)>0 for y in v["years"]):
            flags.append("funding_gap")
        if any(abs(g)>.3 for g in a.get("revenue_growth",[])):
            flags.append("aggressive_growth")
    if kind=="sotp" and v.get("segment_basis")=="assumed":
        flags.append("assumed_segments")
    if kind in ("sector","forecast"):
        flags.append("scenario_drivers")
    if kind=="portfolio":
        if v["limitations"]:
            flags.append("sample_limits")
        if v["window"]["returns"]<500:
            flags.append("small_tail")
    return flags


def validate_result(kind,values,question=""):
    if kind in ("dcf","wacc","reverse_dcf"):
        rates={n for k,n,u,_,_ in claims(question) if k=="wacc" and u=="%"}
        if len(rates)==1 and not _near(rates,100*values.get("wacc",values.get("assumptions",{}).get("wacc",0)),1e-6):
            raise ValueError("changed_wacc")
    if kind=="statements":
        if not values.get("years"):
            raise ValueError("no_forecast")
        for y in values["years"]:
            if max(abs(y["balance_error"]),abs(y["cash_error"]))>max(0.01,abs(y["assets"])*1e-10):
                raise ValueError("unreconciled_financials")
    if kind=="reverse_dcf" and values.get("implied_growth") is not None:
        if abs(values["relative_error"])>1e-6:
            raise ValueError("inverse_not_reconciled")
    if kind=="sotp" and not math.isclose(values["enterprise_value"]-values["net_debt"],
                                          values["equity_value"],abs_tol=.01):
        raise ValueError("unreconciled_sotp")


def _symbols(text):
    # Read explicit upper-case tickers only. Do not guess the ticker from prose.
    skip=set("AN US USA HK USD HKD EUR CNY RMB GBP CEO CFO EV PE PB PS TTM FY FWD DY IFRS GAAP NON ROE ROI ROIC ROA WACC NOPAT CAPM DCF FCFF FCF FCFE EPS EBITDA EBIT SOTP PEG ERP CAGR IRR NPV ES VAR ETF SEC API AI JSON AND THE FOR FROM VS WHAT IS ARE NEXT PLEASE".split())
    text=re.sub(r"\b(?:P/[EBS]|EV/(?:EBITDA|Sales)|10-K|[ERCD]\d+)\b"," ",text)
    return [s for s in re.findall(r"(?<![a-zA-Z0-9])([A-Z]{2,5}(?:-[A-Z])?)(?![a-zA-Z0-9])",text) if s not in skip]


def evaluate(question,rows,text,*,subject="",required=None):
    """Return reason codes and counts only. Never persist rejected model prose here."""
    required=finance.requirements(question) if required is None else required
    errors=[]
    warnings=[]
    checked=0
    if subject:
        rows=[r for r in rows if not r["values"].get("symbol") or r["values"]["symbol"]==subject]
    for k in required:
        if not any(finance.satisfies(k,question,r) for r in rows):
            errors.append("missing_"+k)
    symbols={r["values"]["symbol"] for r in rows if "symbol" in r["values"]}
    mentioned=_symbols(question)
    if symbols and not subject:
        if len(set(mentioned))==1 and mentioned[0] not in symbols:
            errors.append("wrong_issuer")
        if len(set(mentioned))>1 and set(required)<={"multiples","dcf","wacc","reverse_dcf","statements","sotp"} and required:
            for ticker in set(mentioned):
                if not any(r["values"].get("symbol")==ticker for r in rows):
                    errors.append("omitted_issuer")
    for k,n,u,_,_ in claims(question):
        if k=="wacc" and u=="%" and any(x in required for x in ("wacc","dcf","reverse_dcf")):
            if not _near(_numbers(rows).get("wacc",[]),n,1e-6):
                errors.append("missing_discount_scenario")
    if "portfolio" in required:
        for ticker,pct in re.findall(r"(?<![a-zA-Z])([A-Z]{2,5})\s*(?:權重|weight)?\s*(\d+(?:\.\d+)?)%(?!\s*(?:單日|日|歷史|信心|VaR|ES|置信|confidence))",question):
            if _symbols(ticker) and not any(
                    v.get("symbols",{}).get(p["evidence_id"])==ticker and abs(float(pct)-p["weight_pct"])<1e-6
                    for r in rows if r["kind"]=="portfolio" for v in [r["values"]] for p in v["positions"]):
                errors.append("weight_mismatch")
    for r in rows:
        warnings.extend(risks(r["kind"],r["values"]))
    values=_numbers(rows)
    for k,n,u,tol,label,before,currency in claims(text,context=True):
        names=_symbols(before)
        scoped=[r for r in rows if not r["values"].get("symbol") or r["values"]["symbol"]==names[-1]] if names else rows
        key=k[:3] if k.startswith("var") else "es" if k in ("es95","es99") else k
        candidates=(_numbers(scoped) if names else values).get(k)
        if key=="per_share":
            discounts=[n1 for k1,n1,u1,_,_ in claims(before) if k1=="wacc" and u1=="%"]
            if discounts:
                candidates=[r["values"]["per_share"] for r in scoped if r["kind"] in ("dcf","reverse_dcf")
                            and r["values"].get("per_share") is not None and
                            abs(100*r["values"]["wacc"]-discounts[-1])<.0051]
        if k=="eps" and (dates:=re.findall(r"(?:FY)?(20\d\d)",before)):
            candidates=[y["eps"] for r in scoped if r["kind"]=="statements"
                        for y in r["values"]["years"] if str(y["period"]).startswith(dates[-1])]
            for r in scoped:
                v=r["values"]
                if r["kind"]=="forecast" and v["target_period"].startswith(dates[-1]) and "eps" in v["predictions"]:
                    candidates.append(v["predictions"]["eps"])
                for scenario in v.get("projection",{}).get("cases",{}).values():
                    candidates.extend(y["eps"] for y in scenario["years"] if y["period"].startswith(dates[-1]))
        if not candidates:
            if rows:
                errors.append("unverified_"+k)
            continue
        money={"美元":"USD","港元":"HKD","hk$":"HKD","us$":"USD","usd":"USD","hkd":"HKD","$":"$"}
        cur=[money[x] for x in (currency,u) if x in money]
        if (key in PERCENT and u!="%" or key not in PERCENT and u=="%" or
                key not in ("eps","per_share") and cur or
                key in ("eps","per_share") and (u in ("倍","x","×") or any(
                    x!="$" and not any(r["values"].get("currency")==x for r in scoped) for x in cur)) or
                u.startswith(("萬","億","千","百"))):
            errors.append("unit_"+k)
        elif not _near(candidates,n,tol):
            errors.append("value_"+k)
        else:
            checked+=1
    if any(r["kind"]=="portfolio" for r in rows) and re.search(
            r"(?:VaR|ES)(?:(?!非|不|沒有|not|never|no\b).){0,18}(?:保證不|最多只|最大可能損失|guarantees|maximum possible loss)",text,re.I):
        errors.append("tail_not_loss_cap")
    if "assumed_segments" in warnings and re.search(r"公司披露的分部|reported segment revenue",text,re.I):
        errors.append("assumed_not_reported")
    if any(r["kind"]=="multiples" for r in rows) and not any(r["kind"]=="peers" for r in rows):
        if re.search(r"低於同業|高於同業|below peers|above peers",text,re.I):
            warnings.append("peer_evidence_needed")
    if not any(r["kind"]=="peers" for r in rows) and re.search(
            r"(?:遠超|高於|低於|超過).{0,9}(?:行業|同業|產業|業界|業歷史|業平均|同類)|(?:above|below) (?:industry|peers)",text,re.I):
        warnings.append("peer_evidence_needed")
    if rows and not checked and text:
        warnings.append("no_matched_claim")
    return dict(status="blocked" if errors else "review" if warnings else "checked",
                checked=checked,errors=sorted(set(errors)),warnings=sorted(set(warnings)),
                calculations=[r["calculation_id"] for r in rows])


def missing_reviewers(question,reviews):
    """Do not equate asking for someone's method with delegating to the person."""
    from .analyst_roster import ANALYST_PROFILES
    if not finance.requirements(question):
        return []
    if not re.search(r"安排|交給|分派|委派|請.{0,25}(?:分析師|評閱|覆核)|delegate|consult|assign to",question,re.I):
        return []
    named={k for k in ANALYST_PROFILES if re.search(r"(?<![a-z])"+re.escape(k)+r"(?![a-z])",question,re.I)}
    from .hedge_analyst import supported_abstention
    done={r.get("analyst") for r in reviews if r.get("status")=="reviewed" or supported_abstention(r)}
    return sorted(named-done)
