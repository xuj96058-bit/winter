"""Local calculation tools shared by A1 and evidence-scoped analyst reviews."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
import re

from .analyst_valuation import calculate_valuation, SCHEMAS
from .etf_scenario import calculate
from .workbench.task_store import clean
from .workbench.task_tools import _definition, _text_schema, _validate

TOOL = "calculate_finance"
MODELS = ("statements", "reverse_dcf", "peers", "sotp")
KINDS = ("multiples", "wacc", "dcf", "portfolio", "etf", *MODELS, "sector","forecast")
ETF = ('{"weights_pct":[30,10],"daily_multiples":[2,-1],"returns_pct":[-5,3,1]} '
       'Hypothetical same-index daily resets. Use explicit scenario inputs only, in percent except multiples. '
       'No fees, zero cash return, no rebalancing. Do not infer product terms or actual holdings.')
GUIDE = ("Use calculate_finance for multiples, WACC, FCFF DCF with sensitivity, portfolio correlations, "
         "historical one-day VaR/ES, shocks and daily-reset ETF scenarios. "
         "Use query_yahoo for get_company_info and aligned annual get_financials (income/balance/cashflow), "
         "or get_history (1y,1d) per asset. spec_json is a JSON string. Use {} to inspect a schema. "
         "Use statements for linked annual financials and EPS, reverse_dcf for implied growth, "
         "peers for matched annual multiples (target + 2 peers), sotp for segment value. "
         "For sector-specific bear/base/bull models use sector, inspect schema first. "
         "Provide annual income (balance instead for banks) and profile with matching industry. "
         "For multi-year sector EPS and equity value, include projection and annual income for diluted shares. "
         "For company fundamentals, supply get_company_info and get_financials (income, annual) for "
         "the same issuer to the assigned company reviewer. When a forward estimate is warranted, "
         "call calculate_finance with kind=forecast before submission. Set period to the latest reported "
         "annual end. Enter only the next unexpired fiscal year's supported USD revenue, diluted EPS or "
         "gross margin (%) and explain their drivers. Do not copy a trend, a scenario or consensus as "
         "your forecast. If evidence is insufficient, explain what is missing and omit the estimate. "
         "Include all supporting E IDs in the final evidence set. "
         "Report every driver as an assumption. Never infer a recommendation from these sensitivities. "
         "Get the requested schema first. For reported SOTP first query research_company_disclosures for "
         "'10-K segments' and pass the reconciled segment_source. Flag unavailable or assumed splits. "
         "Use market scope for cross-company mandates if appropriate. "
         "Cite all E IDs used. State scenario assumptions, units, sensitivity and limitations. "
         "Do not use example values as facts or claim a calculation if the tool failed.")


def schema(kind):
    if kind == "forecast":
        from .analyst_forecast import SCHEMA as forecast_schema
        return forecast_schema
    if kind == "sector":
        from .analyst_sector import schema as sector_schema
        return sector_schema()
    if kind in MODELS:
        from .analyst_models import SCHEMAS as advanced
        return advanced[kind]
    if kind == "portfolio":
        from .analyst_portfolio import SCHEMA
        return SCHEMA
    return ETF if kind == "etf" else SCHEMAS[kind]


def definition(kinds=KINDS, *, detailed=False):
    guide = ("Calculate from your supplied E IDs only. spec_json is a JSON string. Examples illustrate shape, "
             "not evidence. Rates are fractions in DCF/WACC, percent in portfolio/ETF. "
             + "\n".join(k+" "+schema(k) for k in kinds)) if detailed else (
             "Execute a financial calculation locally. spec_json='{}' returns the requested schema. "
             "Use actual E IDs from this run, explicit assumptions, and report caveats. "
             'For simple multiples use {"symbol":"MSFT","profile":"E1"} with get_company_info.')
    if len(guide)>5900 and "sector" in kinds:
        guide=guide.replace(schema("sector"),"Send {} for full sector schema including multi-year projection.")
    if len(guide)>5900:
        guide = ("Use assigned E IDs only. Rates in fractions except portfolio/ETF percent. "
                 "Send spec_json='{}' to inspect the schema before calculation. "
                 "Do not present assumptions as facts.")
    return _definition(TOOL, guide, {"kind":{"type":"string","enum":list(kinds)}, "spec_json":_text_schema(6500)})


def eligible(rows, question):
    """A reviewer can calculate only with the packet delegated by A1."""
    tools = {row["tool"] for row in rows}
    statements = {row["arguments"].get("statement") for row in rows
                  if row["tool"] == "get_financials" and row["arguments"].get("freq") == "annual"}
    kinds = []
    if "get_company_info" in tools:
        kinds.append("multiples")
        if "balance" in statements:
            kinds.append("wacc")
            if "cashflow" in statements and ("income" in statements or "research_filing_financials" in tools):
                kinds.append("dcf")
    if "get_history" in tools:
        kinds.append("portfolio")
    annual = {}
    for row in rows:
        args = row["arguments"]
        sym = args.get("symbol")
        if not sym:
            continue
        if row["tool"]=="get_company_info":
            annual.setdefault(sym,set()).add("profile")
        if row["tool"]=="get_financials" and args.get("freq")=="annual":
            annual.setdefault(sym,set()).add(args.get("statement"))
    firms=[v for v in annual.values() if {"income","balance","profile"}<=v]
    if any({"profile","income"}<=v for v in annual.values()):
        kinds.append("forecast")
    if any("profile" in v and v.intersection({"income","balance"}) for v in annual.values()):
        kinds.append("sector")
    if firms:
        kinds.append("sotp")
        if any("cashflow" in v for v in firms):
            kinds.extend(("statements","reverse_dcf"))
        if len(firms)>=3:
            kinds.append("peers")
    if re.search(r"ETF|槓桿|杠杆|反向|每日重設|leverag|daily.reset|曝險",question,re.I):
        kinds.append("etf")
    return kinds


def requirements(question):
    """An explicit quantitative assignment gets a computation before the review."""
    import unicodedata
    question=unicodedata.normalize("NFKC",question)
    reverse=r"reverse[\s-]*DCF|反[向推]式?\s*DCF|逆向\s*DCF|反推.{0,10}(?:增長|成長)|implied (?:FCFF )?growth"
    # Do not silently substitute an ordinary DCF for the inverse problem.
    text=re.sub(reverse," reverse_model ",question,flags=re.I)
    patterns = {
        "forecast": (r"登記財務預測|登記基本面預測|record fundamental forecast|"
                     r"(?:預測|預估|估算).{0,10}(?:明年|下一?財年).{0,8}(?:營收|收入|毛利率|EPS|每股盈利)|"
                     r"(?:明年|下一?財年).{0,8}(?:營收|收入|毛利率|EPS|每股盈利).{0,4}預測|"
                     r"(?:forecast|estimate) (?:the )?next (?:fiscal )?year['’s ]*(?:revenue|gross margin|EPS)"),
        "sector": r"行業(?:專屬)?(?:模型|情境)|產業(?:模型|情境)|sector[- ](?:model|scenario)",
        "statements": r"三表|三份財[務報]|三大[財報]|財務報表預測|盈利預測|預測.{0,6}(?:盈利|EPS)|(?:EPS|earnings) (?:forecast|projection)|(?:linked|three|3)[ -]statement",
        "reverse_dcf": r"reverse_model",
        "peers": r"同業(?:估值|比較|對比|可比)|可比公司|peer (?:comparison|multiples|valuation)|trading comps",
        "sotp": r"分[部拆]估值|分部加總|SOTP|sum.of.(?:the.)?parts",
        "dcf": r"\bDCF\b|現金流[折貼]現|自由現金流估值",
        "wacc": r"WACC|加權(?:平均)?資本成本",
        "multiples": r"multiples|\bP/[EBS]\b|市盈率|本益比|市[帳賬淨]率|市銷率|估值倍數|EV/EBITDA",
        "portfolio": r"\b(?:VaR|ES)\b|expected shortfall|預期短缺|風險值|組合風險|相關[性係]|壓力測試|portfolio risk|correlation|stress test",
    }
    if re.search(r"calculate_finance|核算|試算|計算|算出|算一算|驗算|建模|建立|構建|估算|推算|求解|推導|預測|calculate|compute|model\b|build|derive|estimate|forecast|project\b",question,re.I) or (
            re.search(r"請|用|做|進行|執行|給[我出]|perform|run\b|show\b|provide",question,re.I) and
            any(re.search(patterns[k],text,re.I) for k in (*MODELS,"sector"))):
        declared = re.search(r"(?<![a-z])kind\W*(?:為|为|is)?\W*("+"|".join(KINDS)+r")\b",question,re.I|re.ASCII)
        if declared:
            return [declared[1].lower()]
        found = [k for k,p in patterns.items() if re.search(p,text,re.I|re.ASCII)]
        if "statements" in found and {"sector","forecast"}.intersection(found) and not re.search(
                r"三表|三份財|三大財|three.statement|linked.statement",text,re.I):
            found.remove("statements")
        if re.search(r"\bFCFF\b",text,re.I|re.ASCII) and not {"reverse_dcf","dcf"}.intersection(found):
            found.append("dcf")
        if "wacc" in found and re.search(r"(?:以|指定|採用|假設|using|assume)\s*WACC|WACC\s*(?:為|=|at)?\s*\d+(?:\.\d+)?%",text,re.I):
            found.remove("wacc")
        if "peers" in found and "multiples" in found and not re.search(r"市盈率|P/[EBS]\b|市[賬帳]率|EV/EBITDA",text,re.I|re.ASCII):
            found.remove("multiples")
        if not found and re.search(r"ETF|每日[倍重]|daily.reset",question,re.I) and re.search(
                r"每日[倍重]|曝險|槓桿|反向|daily.reset|leverag|權重|倍數",question,re.I):
            found.append("etf")
        return found
    return []


def requested(question):
    return next(iter(requirements(question)),None)


def satisfies(kind, question, entry):
    if not entry:
        return False
    if kind=="wacc" and entry["kind"]=="dcf":
        return "cost_of_equity" in entry["values"]
    if entry["kind"]!=kind:
        return False
    values = entry["values"]
    if kind=="sector" and re.search(r"多年|(?<!\d)(?:10|[2-9二三四五六七八九十])\s*年|每股盈利|EPS|multi.year|projection|行業估值",question,re.I):
        if not values.get("projection"):
            return False
        years = re.search(r"(?<!\d)(10|[2-9二三四五六七八九十])\s*(?:年|[- ]?years?)",question,re.I)
        if years:
            n=int(years[1]) if years[1].isascii() else 2+"二三四五六七八九十".index(years[1])
            if values["projection"]["policy"]["years"]!=n:
                return False
    if kind=="reverse_dcf" and values.get("implied_growth") is None:
        return False
    if kind=="statements" and not values.get("years"):
        return False
    if kind=="multiples":
        keys = set(values["multiples"])
        for pattern,choices in (
                (r"P/E|市盈率|本益比",{"trailingPE","forwardPE","market_cap_net_income_fy"}),
                (r"(?:歷史|往績|trailing)\s*(?:P/E|市盈率|本益比)",{"trailingPE"}),
                (r"(?:預期|遠期|forward)\s*(?:P/E|市盈率|本益比)",{"forwardPE"}),
                (r"P/B|市[帳賬淨]率",{"priceToBook"}),(r"P/S|市銷率",{"price_sales_fy"}),
                (r"EV/EBITDA",{"ev_ebitda_fy"})):
            if re.search(pattern,question,re.I) and not keys.intersection(choices):
                return False
    if kind=="portfolio":
        levels=re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)[%％]\s*(?:(?:單日|歷史|日|1-day|信心水平)\s*){0,2}(?:VaR|ES|風險值|預期短缺|expected shortfall)",question,re.I|re.ASCII)
        levels+=re.findall(r"(?:\b(?:VaR|ES)|風險值|預期短缺|expected shortfall)\s*(?:為|at)?\s*(\d+(?:\.\d+)?)[%％]",question,re.I|re.ASCII)
        if any(float(x) not in (95,99) for x in levels):
            return False
        if re.search(r"\b(?:VaR|ES)\b|expected shortfall|預期短缺|風險值",question,re.I|re.ASCII):
            level = "99" if re.search(r"99\s*[%％]|(?:VaR|ES)\s*99",question,re.I) else "95"
            if not (values.get("risk") or {}).get("historical_"+level):
                return False
        if re.search(r"相關[性係]|correlat",question,re.I) and (
                not values["correlations"] or any(row["pearson"] is None for row in values["correlations"])):
            return False
        if re.search(r"壓力測試|stress test",question,re.I) and not values["shocks"]:
            return False
    return True


def _digest(obj):
    raw = json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate_key")
    return obj


def _scenario(spec):
    if set(spec) != {"weights_pct","daily_multiples","returns_pct"}:
        raise ValueError("etf_invalid_inputs")
    for key,values in spec.items():
        limit = 252 if key=="returns_pct" else 20
        if (not isinstance(values,list) or not 1 <= len(values) <= limit or
                any(type(x) not in (int,float) or not math.isfinite(x) or abs(x)>100000 for x in values)):
            raise ValueError("etf_invalid_inputs")
    out = calculate(**spec)
    values = {k: [float(v) for v in x] if isinstance(x,list) else float(x) for k,x in out.items()}
    return dict(status="ok",evidence_ids=[],hypothetical=True,**values,
                basis="Explicit same-index scenario only. Exact daily reset, fixed initial holdings, zero fees and cash yield.")


def _brief(kind,result,spec):
    """Extract reusable results, excluding source payloads, analyst prose, and any arbitrary text."""
    if kind in ("sector","forecast"):
        return {k:v for k,v in result.items() if k not in ("status","evidence_ids")}
    if kind in MODELS:
        from .analyst_models import brief
        return brief(kind,result,spec)
    if kind=="portfolio":
        return dict(window=result["window"],risk=result["risk"],limitations=result["limitations"],
                    symbols={p["evidence_id"]:p["symbol"] for p in result["sources"]},
                    positions=spec["positions"],cash_pct=spec["cash_pct"],correlations=result["correlations"],
                    stress_pct=[v["portfolio_return_pct"] for v in result["scenarios"]],
                    shocks=[s["shocks"] for s in spec["scenarios"]])
    if kind=="etf":
        return {**{k:v for k,v in result.items() if k.endswith(("_pct","_pp"))},
                "hypothetical":True,"inputs":spec}
    out = {k:result[k] for k in ("symbol","currency","period","multiples","cost_of_equity","after_tax_debt_cost",
           "debt_weight","wacc","base_fcff","fcff","enterprise_value","equity_value","net_debt","shares",
           "terminal_share","per_share","sensitivity","warnings") if k in result}
    out["assumptions"] = {k:v for k,v in result["assumptions"].items() if k!="reason"}
    return out


def run(args, evidence, cutoff, actor, ledger, *, question="", subject=""):
    """Append only verified numeric results. No submitted text, holdings access, network, or trade hooks."""
    _validate(args,definition()["parameters"])
    kind = args["kind"]
    try:
        spec = json.loads(args["spec_json"],object_pairs_hook=_unique)
        if not isinstance(spec,dict) or clean(spec)!=spec:
            raise ValueError("finance_invalid_input")
        if not spec:
            return dict(status="schema",kind=kind,example_and_requirements=schema(kind))
        _digest(spec)
        from . import analyst_checks
        try:
            analyst_checks.input_check(kind,spec,question,subject)
        except ValueError as exc:
            return dict(status="tool_error",code=str(exc),kind=kind,
                        instruction="Match the assigned issuer and stipulated inputs exactly. No calculation saved.")
        when = datetime.fromisoformat(str(cutoff).replace("Z","+00:00"))
        if when.utcoffset() is None:
            raise ValueError("invalid_cutoff")
        when = min(when.astimezone(timezone.utc),datetime.now(timezone.utc))
        if kind in MODELS:
            from .analyst_models import calculate_model
            output=calculate_model(kind,spec,evidence,when)
        elif kind=="forecast":
            from .analyst_forecast import calculate as annual_forecast
            output = annual_forecast(spec,evidence,when)
        elif kind=="sector":
            from .analyst_sector import calculate as sector_calculation
            output = sector_calculation(spec,evidence,when)
        elif kind=="etf":
            output = _scenario(spec)
        elif kind=="portfolio":
            from .analyst_portfolio import calculate_portfolio
            output = calculate_portfolio(spec,evidence,when)
        else:
            output = calculate_valuation(kind,spec,evidence,when)
        ids = output["evidence_ids"]
        if kind!="etf" and not ids:
            raise ValueError("finance_missing_provenance")
        hashes = {}
        for eid in ids:
            row = evidence[eid]
            ts = datetime.fromisoformat(row["available_at"].replace("Z","+00:00"))
            if (row["id"]!=eid or ts.utcoffset() is None or ts>when or
                    row["sha256"]!=_digest(row["data"])):
                raise ValueError("finance_invalid_evidence")
            hashes[eid] = row["sha256"]
        _digest(output)
        entry = dict(kind=kind,actor=actor,status=output["status"],evidence_ids=ids,
                     evidence_sha256=hashes,values=_brief(kind,output,spec))
        analyst_checks.validate_result(kind,entry["values"],question)
        digest = _digest(entry)
    except (KeyError,AttributeError,TypeError,ValueError,ArithmeticError,RecursionError,IndexError):
        return dict(status="tool_error",code="finance_input_or_evidence_invalid",kind=kind,
                    example_and_requirements=schema(kind),
                    instruction="Check assigned IDs, symbol, alignment, currency, rates, time and data gaps. No result.")
    key = "C"+digest[:12]
    cached = key in ledger
    if not cached:
        if len(ledger)>=12:
            return dict(status="tool_error",kind=kind,code="finance_record_limit")
        ledger[key] = dict(calculation_id=key,**entry)
    return dict(calculation_id=key,actor=actor,kind=kind,cached=cached,result=output,
                status=output["status"],evidence_ids=ids)


def public_rows(records, sources):
    """Never publish an orphan calculation or a modified calculation in a reloaded report."""
    from .analyst_roster import ANALYST_PROFILES
    if not isinstance(records,list):
        return []
    index = {s["id"]:s.get("sha256") for s in sources}
    rows = []
    for item in records[:12]:
        if not isinstance(item,dict):
            continue
        try:
            body = {k:item[k] for k in ("actor","kind","status","values","evidence_ids","evidence_sha256")}
            ids = body["evidence_ids"]
            if (body["kind"] not in KINDS or body["status"] not in ("ok","limited") or
                    body["actor"] not in ("A1", *ANALYST_PROFILES) or
                    (not ids and body["kind"]!="etf") or
                    body["evidence_sha256"]!={eid:index[eid] for eid in ids} or
                    item["calculation_id"]!="C"+_digest(body)[:12]):
                continue
            rows.append(dict(calculation_id=item["calculation_id"],**deepcopy(body)))
        except (KeyError,TypeError,ValueError,RecursionError):
            continue
    return rows
