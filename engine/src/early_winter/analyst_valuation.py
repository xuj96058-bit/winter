"""A1 valuation of one issuer from the evidence already held by this research run.

Statement amounts are in unscaled currency units. Rates are fractions.
The model selects E IDs. Only the code selects and reads the numerical paths.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
import re

from .filing_financials import CONCEPTS
from .investment_evidence_views import resolve_json_pointer
from .research_engine import _number, _time
from .research_valuation import _jsonable

SCHEMAS = {
    "wacc": ('{"symbol":"MSFT","profile":"E1","balance":"E2","period":"2025-06-30",'
             '"assumptions":{"reporting_currency":"USD","rf":0.04,"erp":0.05,"debt_cost":0.05,'
             '"tax":0.21,"reason":"explain rates and currency"}}. CAPM. E1 Yahoo get_company_info '
             '(marketCap, beta), E2 get_financials balance (Total Debt). Rates are fractions.'),
    "dcf": ('{"symbol":"MSFT","profile":"E1","income":"E2","balance":"E3","cashflow":"E4",'
            '"period":"2025-06-30","assumptions":{"reporting_currency":"USD","tax":0.21,'
            '"wacc":0.09,"growth":[0.08,0.06,0.04],"terminal_growth":0.025,"reason":"justify assumptions"}}. '
            'Yahoo get_company_info + aligned annual get_financials. FCFF growth 1-10 years. '
            'Replace wacc with rf,erp,debt_cost for CAPM. Optional sec:{"operating_income":"E5"} from SEC 10-K.'),
    "multiples": ('{"symbol":"MSFT","profile":"E1"} Yahoo get_company_info P/E and P/B. '
                  'Optional aligned annual Yahoo get_financials: "income":"E2","balance":"E3",'
                  '"period":"2025-06-30","assumptions":{"reporting_currency":"USD","reason":"basis"}. '
                  'Optional "sec":{"revenue":"E4","net_income":"E5"} from SEC 10-K for fiscal multiples.'),
}


def _rate(a, key, lo=0, hi=1):
    value = _number(a.get(key), key)
    if not lo <= value <= hi:
        raise ValueError(f"{key} outside [{lo},{hi}], supply a decimal fraction")
    return value


class _Inputs:
    """Select fields by financial meaning. Pointers are relative to A1's source data."""

    def __init__(self, spec, sources, cutoff):
        self.spec, self.sources, self.cutoff = spec, sources, cutoff
        self.symbol, self.period = spec.get("symbol"), spec.get("period")
        if not isinstance(self.symbol, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,24}", self.symbol):
            raise ValueError("An uppercase ticker is required")
        self.ids, self.facts, self.warnings, self.data = {}, {}, [], {}
        self.profile = self.load("profile", spec.get("profile"), "get_company_info")
        self.currency = self.profile.get("currency")
        if not isinstance(self.currency, str) or not re.fullmatch("[A-Z]{3}", self.currency):
            raise ValueError("Require a Yahoo quote currency in ISO units")
        if self.profile.get("quoteType", "EQUITY") != "EQUITY":
            raise ValueError("Use issuer equity evidence")
        if self.period is not None:
            if not isinstance(self.period, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", self.period):
                raise ValueError("Require a YYYY-MM-DD fiscal year end")
            age = (cutoff.date() - date.fromisoformat(self.period)).days
            if age < 0:
                raise ValueError("Future fiscal period")
            if age > 455:
                self.warnings.append("Annual inputs over 455 days old. Historical scenario only.")
        for role in ("income", "balance", "cashflow"):
            if role in spec:
                self.load(role, spec[role], "get_financials")

    def load(self, role, eid, tool):
        if not isinstance(eid, str) or not re.fullmatch(r"E[1-9]\d*", eid):
            raise ValueError(f"{role} requires an A1 E ID")
        source = self.sources.get(eid)
        if (not isinstance(source, dict) or source.get("id") != eid or source.get("tool") != tool
                or not isinstance(source.get("data"), dict) or not isinstance(source.get("arguments"), dict)):
            raise ValueError(f"{role} requires {tool} evidence")
        data, args = source["data"], source["arguments"]
        if (data.get("symbol") != self.symbol or args.get("symbol") != self.symbol
                or data.get("resolved_symbol", self.symbol) != self.symbol):
            raise ValueError("Issuer mismatch")
        stamp = _time(source.get("available_at"))
        if stamp > self.cutoff:
            raise ValueError("Future valuation evidence")
        if tool == "get_company_info" and (self.cutoff - stamp).days > 7:
            self.warnings.append("Profile snapshot over seven days old. Do not present it as a live quote.")
        if "sha256" in source:
            encoded = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            if hashlib.sha256(encoded.encode()).hexdigest() != source["sha256"]:
                raise ValueError("Evidence fingerprint mismatch")
        if tool != "get_company_info":
            if not self.period or self.period > stamp.date().isoformat():
                raise ValueError("Report requires fiscal period at or before observation")
            if any(obj.get(k, self.currency) != self.currency for obj in (self.profile, data)
                   for k in ("currency", "financialCurrency")):
                raise ValueError("Mixed currencies require a separate FX model")
            if tool == "get_financials":
                if (data.get("statement") != role or data.get("freq") != "annual"
                        or args.get("statement", role) != role or args.get("freq", "annual") != "annual"
                        or not isinstance(data.get("rows"), list)):
                    raise ValueError(f"{role} must be an annual Yahoo statement")
                self.check_unit(data, self.currency)
                if not any(k in data for k in ("financialCurrency", "currency")):
                    notice = "Yahoo statement currency is assumed, not disclosed. Verify units and FX before relying on values."
                    if notice not in self.warnings:
                        self.warnings.append(notice)
        self.ids[role], self.data[role] = eid, data
        return data

    @staticmethod
    def check_unit(row, expected):
        if (row.get("unit", expected) != expected or row.get("currency", expected) != expected
                or _number(row.get("scale", 1), "scale") != 1):
            raise ValueError("Incompatible unit, currency or scale. Use unscaled statement values.")

    def number(self, role, path, name, unit=None):
        value = _number(resolve_json_pointer(self.data[role], path), name)
        self.facts[name] = dict(id=self.ids[role], path=path, value=value, unit=unit or self.currency)
        return value

    def profile_value(self, key, unit="ratio"):
        return self.number("profile", "/" + key, key, unit)

    def line(self, role, label, *, optional=False, unit=None):
        labels = (label,) if isinstance(label, str) else label
        for name in labels:
            indices = [i for i, row in enumerate(self.data.get(role, {}).get("rows", []))
                       if isinstance(row, dict) and row.get("item") == name and row.get(self.period) is not None]
            if len(indices) > 1:
                raise ValueError(f"Ambiguous {name} row")
            if indices:
                self.check_unit(self.data[role]["rows"][indices[0]], unit or self.currency)
                return self.number(role, f"/rows/{indices[0]}/{self.period}", name, unit)
        if not optional:
            raise ValueError(f"Missing {role} {labels[0]} for {self.period}")
        return None

    def annual(self, metric, label, *, optional=False):
        author = self.spec.get("sec", {})
        if metric not in author:
            return self.line("income", label, optional=optional)
        data = self.load(metric, author[metric], "research_filing_financials")
        if (self.currency != "USD" or data.get("unit") != "USD" or data.get("metric") != metric
                or data.get("report_end") != self.period):
            raise ValueError("SEC fiscal period, metric or currency mismatch")
        item = resolve_json_pointer(data, "/periods/fiscal_ytd")
        if (not isinstance(item, dict) or item.get("basis") != "filed" or item.get("end") != self.period
                or not isinstance(item.get("start"), str) or not isinstance(item.get("sources"), list)
                or len(item["sources"]) != 1 or not isinstance(item["sources"][0], dict)
                or not 350 <= (date.fromisoformat(self.period) - date.fromisoformat(item["start"])).days <= 380):
            raise ValueError("Require a full fiscal year, not a quarterly or interim SEC filing")
        src = item["sources"][0]
        if (src.get("form") not in ("10-K", "10-K/A") or src.get("unit") != "USD"
                or src.get("tag") not in CONCEPTS[metric] or src.get("start") != item["start"]
                or src.get("end") != self.period or _number(src.get("value"), metric) != item.get("value")
                or _time(src.get("accepted_at")) > _time(self.sources[author[metric]]["available_at"])
                or _time(src.get("accepted_at")).date() < date.fromisoformat(self.period)):
            raise ValueError("SEC annual source does not reconcile")
        value = self.number(metric, "/periods/fiscal_ytd/value", metric)
        comparison = self.line("income", label, optional=True)
        if comparison is not None and comparison != value:
            raise ValueError("Conflicting annual SEC and Yahoo amounts. Resolve basis or revision first.")
        return value


def _capital(inputs):
    equity = inputs.profile_value("marketCap", inputs.currency)
    debt = inputs.line("balance", "Total Debt")
    if equity <= 0 or debt < 0:
        raise ValueError("Require positive market capitalization and nonnegative gross debt")
    return equity, debt


def _wacc(inputs, a):
    equity, debt = _capital(inputs)
    beta = inputs.profile_value("beta")
    ke = _rate(a, "rf", -1) + beta * _rate(a, "erp")
    kd = _rate(a, "debt_cost") * (1 - _rate(a, "tax"))
    dw = debt / (equity + debt)
    rate = (1-dw)*ke + dw*kd
    if not 0 < rate <= 1:
        raise ValueError("CAPM yielded an unsupported discount rate")
    inputs.warnings.append("Book debt proxies market debt. Equity weight uses the observed market cap.")
    return dict(wacc=rate, cost_of_equity=ke, after_tax_debt_cost=kd, debt_weight=dw, equity_weight=1-dw)


def _bridge(inputs):
    _, debt = _capital(inputs)
    cash = inputs.line("balance", "Cash And Cash Equivalents")
    if cash < 0:
        raise ValueError("Cash must be nonnegative")
    inputs.warnings.append("EV bridge uses gross debt less cash only. Check minority interests and non-operating assets.")
    return debt - cash


def _multiples(inputs):
    metrics = {}
    for key in ("trailingPE", "forwardPE", "priceToBook"):
        if inputs.profile.get(key) is not None:
            value = inputs.profile_value(key, "x")
            if value > 0:
                metrics[key] = value
            else:
                inputs.warnings.append(f"{key} nonpositive, excluded.")
    if inputs.period:
        cap = inputs.profile_value("marketCap", inputs.currency)
        if cap <= 0:
            raise ValueError("Positive market capitalization required")
        sales = inputs.annual("revenue", "Total Revenue", optional=True)
        sales_key = "sales"
        if sales is None:
            sales = inputs.line("income", "Operating Revenue", optional=True)
            sales_key = "operating_revenue"
        earnings = inputs.annual("net_income", "Net Income", optional=True)
        if sales is None and earnings is None:
            raise ValueError("Require annual revenue or net income")
        ev = cap + _bridge(inputs) if "balance" in inputs.ids else None
        if ev is not None and ev <= 0:
            inputs.warnings.append("Nonpositive enterprise value, EV multiples omitted.")
            ev = None
        if sales is not None and sales > 0:
            metrics[f"price_{sales_key}_fy"] = cap / sales
            if ev is not None:
                metrics[f"ev_{sales_key}_fy"] = ev / sales
        if earnings is not None and earnings > 0:
            metrics["market_cap_net_income_fy"] = cap / earnings
        elif earnings is not None:
            inputs.warnings.append("Nonpositive FY profit, historical P/E omitted.")
        if ev is not None:
            ebitda = inputs.line("income", "EBITDA", optional=True)
            if ebitda is not None and ebitda > 0:
                metrics["ev_ebitda_fy"] = ev / ebitda
            elif ebitda is None:
                adjusted = inputs.line("income", "Normalized EBITDA", optional=True)
                if adjusted is not None and adjusted > 0:
                    metrics["ev_normalized_ebitda_fy"] = ev / adjusted
    if not metrics:
        raise ValueError("No meaningful positive multiples in these sources")
    return {"multiples": metrics}


def _discount_fcff(flows, rate, g, net_debt, shares):
    # Explicit FCFF growth and a Gordon terminal cash flow. This model does not
    # infer terminal ROIC or re-use a NOPAT forecast as a free-cash-flow series.
    pv = [v / (1+rate)**t for t, v in enumerate(flows, 1)]
    terminal = flows[-1] * (1+g) / (rate-g)
    terminal_pv = terminal / (1+rate)**len(flows)
    ev = sum(pv) + terminal_pv
    return dict(pv_fcff=pv, terminal_value=terminal, pv_terminal=terminal_pv,
                terminal_share=terminal_pv / ev, enterprise_value=ev, net_debt=net_debt,
                equity_value=ev-net_debt, per_share=(ev-net_debt)/shares)


def _dcf(inputs, a):
    if str(inputs.profile.get("sector", "")).lower() in ("financial services", "financials"):
        raise ValueError("Use a financial-institution equity model instead of industrial FCFF")
    tax = _rate(a, "tax")
    cost = {"wacc": _rate(a, "wacc")} if "wacc" in a else _wacc(inputs, a)
    rate, g = cost["wacc"], _rate(a, "terminal_growth", Decimal("-.2"), Decimal(".2"))
    if not 0 < rate or not g < rate:
        raise ValueError("Require a positive WACC strictly above perpetual growth")
    if not isinstance(a.get("growth"), list) or not 1 <= len(a["growth"]) <= 10:
        raise ValueError("Provide 1-10 explicit annual FCFF growth rates")
    profit = inputs.annual("operating_income", "Operating Income")
    da = inputs.line("cashflow", ("Depreciation And Amortization", "Depreciation Amortization Depletion"))
    capex = inputs.line("cashflow", "Capital Expenditure")
    working = inputs.line("cashflow", "Change In Working Capital")
    net_debt = _bridge(inputs)
    shares = inputs.line("income", "Diluted Average Shares", optional=True, unit="shares")
    if shares is None:
        shares = inputs.line("balance", "Ordinary Shares Number", unit="shares")
        inputs.warnings.append("Uses period-end ordinary shares. Dilution is not modeled.")
    else:
        inputs.warnings.append("Uses historical weighted diluted shares held constant throughout.")
    if da < 0 or capex > 0 or shares <= 0:
        raise ValueError("Require nonnegative D&A, signed capex outflow <= 0 and positive share count")
    nopat = profit - max(profit, 0)*tax
    fcff = nopat + da + capex + working
    if fcff <= 0:
        raise ValueError("Nonpositive FCFF needs an explicit turnaround forecast")
    flows = []
    last = fcff
    for growth in a["growth"]:
        growth = _number(growth, "FCFF growth")
        if not -1 < growth <= 1:
            raise ValueError("Annual growth outside (-1,1]")
        last *= 1+growth
        flows.append(last)
    main = _discount_fcff(flows, rate, g, net_debt, shares)
    if main["terminal_share"] > Decimal("0.75"):
        inputs.warnings.append("Over 75% of EV depends on the terminal value.")
    if main["equity_value"] <= 0:
        inputs.warnings.append("Nonpositive equity residual. Do not treat as an executable share price.")
    d = Decimal(".01")
    rates, growths = [rate-d, rate, rate+d], [g-d, g, g+d]
    grid = [[_discount_fcff(flows, r, h, net_debt, shares)["per_share"]
             if 0 < r <= 1 and h < r else None for h in growths] for r in rates]
    inputs.warnings.append("Annual FCFF scenario from valuation date. No stub period or intra-year cash flows.")
    return dict(**cost, **main, nopat=nopat, base_fcff=fcff, fcff=flows, shares=shares,
                formula="FCFF = operating income - tax on positive EBIT + D&A + signed CapEx + signed WC cash flow",
                sensitivity=dict(wacc_rows=rates, terminal_growth_columns=growths, per_share=grid))


def calculate_valuation(kind, spec, sources, as_of):
    """Compute a deterministic scenario. Raises ValueError for unsafe or unsupported comparisons."""
    if not isinstance(kind, str) or kind not in SCHEMAS or not isinstance(spec, dict) or not isinstance(sources, dict):
        raise ValueError("Require a supported valuation kind, specification and source map")
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        raise ValueError("Require a timezone-aware valuation cutoff")
    cutoff = as_of.astimezone(timezone.utc)
    allowed = {"symbol", "profile", "period", "assumptions", "balance"}
    if kind != "wacc":
        allowed.update({"income", "sec"})
    if kind == "dcf":
        allowed.add("cashflow")
    if spec.keys() - allowed:
        raise ValueError("Unknown valuation input. Do not supply unverified financial numbers.")
    sec = spec.get("sec", {})
    if not isinstance(sec, dict) or sec.keys() - ({"operating_income"} if kind == "dcf" else {"revenue", "net_income"}):
        raise ValueError("Unsupported SEC metric")
    a = spec.get("assumptions", {})
    detailed = kind != "multiples" or any(k in spec for k in ("income", "balance", "period", "sec"))
    fields = {"reporting_currency", "reason"} if detailed else set()
    if kind != "multiples":
        fields.add("tax")
        if kind == "dcf":
            fields.update({"growth", "terminal_growth"})
        if kind == "dcf" and isinstance(a, dict) and "wacc" in a:
            fields.add("wacc")
        else:
            fields.update({"rf", "erp", "debt_cost"})
    if not isinstance(a, dict) or set(a) != fields:
        raise ValueError("Required assumptions: " + ", ".join(sorted(fields)))
    with localcontext() as ctx:
        ctx.prec = 32
        inputs = _Inputs(spec, sources, cutoff)
        if detailed:
            if not inputs.period or a["reporting_currency"] != inputs.currency:
                raise ValueError("Require a matching reporting currency and annual period. No implicit FX conversion.")
            if not isinstance(a["reason"], str) or not 1 <= len(a["reason"].strip()) <= 300:
                raise ValueError("Explain valuation assumptions in 1-300 characters")
        result = {"dcf": _dcf, "wacc": _wacc, "multiples": lambda x, _: _multiples(x)}[kind](inputs, a)
        ids = list(dict.fromkeys(f["id"] for f in inputs.facts.values()))
        if set(ids) != set(inputs.ids.values()):
            raise ValueError("Unused evidence. Remove statements that do not supply an input.")
        stamp = {eid: sources[eid]["available_at"] for eid in ids}
        record = dict(kind=kind, status="ok", symbol=inputs.symbol, as_of=cutoff.isoformat(), period=inputs.period,
                      currency=inputs.currency, evidence_ids=ids, available_at=stamp, facts=inputs.facts,
                      assumptions=a, warnings=inputs.warnings, **result)
        output = _jsonable(record)
        json.dumps(output, allow_nan=False)
        return output
