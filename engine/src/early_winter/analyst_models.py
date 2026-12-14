"""Annual research scenarios over A1 evidence. No network, persistence or execution.

Use the same validated Yahoo fields, enterprise-to-equity bridge, annual FCFF
definition and discounting as analyst_valuation. All amounts are unscaled.
"""
from __future__ import annotations

from calendar import monthrange
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
import json
from statistics import median

from .analyst_valuation import _Inputs, _bridge, _dcf, _discount_fcff, _rate
from .research_engine import _number, _time
from .research_valuation import _jsonable

_EXAMPLE = ('{"symbol":"MSFT","profile":"E1","income":"E2","balance":"E3","period":"2026-06-30",')
_ANNUAL = _EXAMPLE + '"cashflow":"E4","assumptions":{"reporting_currency":"USD",'
SCHEMAS = {
    "statements": (_ANNUAL + '"revenue_growth":[0.10,0.08,0.06],"operating_margin":0.44,'
                   '"tax":0.21,"interest_rate":0.05,"da_sales":0.11,"capex_sales":0.22,'
                   '"nwc_sales":0.02,"payout":0.2,"reason":"justify forecast drivers"}}. '
                   'Yahoo profile and aligned annual statements. 2-10 yearly revenue growth fractions. '
                   'Other drivers constant, CapEx positive, NWC = AR + inventory - AP.'),
    "reverse_dcf": (_ANNUAL + '"tax":0.21,"wacc":0.09,"terminal_growth":0.025,"years":5,'
                    '"reason":"justify discount and perpetual growth rates"}}. '
                    'Yahoo profile and aligned annual statements. Solve constant FCFF growth for market cap. '
                    '1-10 years, decimal rates, terminal growth below WACC.'),
    "peers": (_EXAMPLE + '"peers":[{"symbol":"ORCL","profile":"E7","income":"E8","balance":"E9",'
              '"period":"2026-05-31"},{"symbol":"INTU","profile":"E10","income":"E11","balance":"E12",'
              '"period":"2026-07-31"}],"assumptions":{"reporting_currency":"USD","reason":"justify peers"}}. '
              'Yahoo profiles and aligned annual statements. 2-8 distinct peers. Same currency, '
              'year ends within 100 days, profile observations within 24h.'),
    "sotp": (_EXAMPLE + '"assumptions":{"reporting_currency":"USD","parts":[{"name":"A","weight":0.6,'
             '"ev_sales":5},{"name":"B","weight":0.4,"ev_sales":3}],"corporate_cost_pv":0,'
             '"reason":"justify hypothetical splits and multiples"}}. Yahoo profile and aligned annual statements. '
             '2-12 parts. Weights total 1, or replace weight with supplied unscaled revenue per part. '
             'Both are scenarios. For reported revenue omit weights and amounts, supply top-level segment_source '
             'E ID from research_company_disclosures with matching SEC 10-K segments, use exact segment names.'),
}

_ISSUER = {"symbol", "profile", "income", "balance", "period"}
_DRIVERS = {
    "statements": {"revenue_growth", "operating_margin", "tax", "interest_rate", "da_sales",
                   "capex_sales", "nwc_sales", "payout"},
    "reverse_dcf": {"tax", "wacc", "terminal_growth", "years"},
    "peers": set(),
    "sotp": {"parts", "corporate_cost_pv"},
}


def _exact(obj, fields):
    if not isinstance(obj, dict) or set(obj) != fields:
        raise ValueError("Expected exactly these fields: " + ", ".join(sorted(fields)))


def _issuer(spec, evidence, cutoff, currency):
    x = _Inputs(spec, evidence, cutoff)
    if not x.period or x.currency != currency:
        raise ValueError("Require annual data in the declared reporting currency, no implicit FX")
    if str(x.profile.get("sector", "")).strip().lower() in ("financial services", "financials"):
        raise ValueError("Industrial operating and debt assumptions do not apply to financial institutions")
    _Inputs.check_unit(x.profile, x.currency)
    return x


def _shares(x, *, earnings=False):
    if earnings:
        diluted = x.line("income", "Diluted Average Shares", unit="shares", optional=True)
        if diluted is not None:
            if diluted <= 0:
                raise ValueError("Invalid diluted shares")
            x.warnings.append("Constant historical weighted-average diluted shares. No issuance or repurchases.")
            return diluted, "weighted_diluted"
        x.warnings.append("EPS proxy uses constant year-end ordinary shares. No dilution modeled.")
    count = x.line("balance", "Ordinary Shares Number", unit="shares")
    if count <= 0:
        raise ValueError("Require positive ordinary shares")
    return count, "year_end_ordinary"


def _sales(x, label=("Total Revenue", "Operating Revenue")):
    revenue = x.line("income", label)
    if revenue <= 0:
        raise ValueError("Require positive annual revenue")
    if "Total Revenue" not in x.facts:
        x.warnings.append("Uses operating revenue as the annual sales base.")
    return revenue


def _check(left, right, message):
    # Decimal operations include divisions such as the base payables ratio.
    if abs(left - right) > max(abs(left), abs(right), 1) * Decimal("1e-20"):
        raise ValueError(message)
    return 0


def _opening(x):
    """Cross-check the reported balance sheet and cash position before rolling them forward."""
    b = {key: x.line("balance", label) for key, label in {
        "cash": "Cash And Cash Equivalents", "assets": "Total Assets",
        "liabilities": "Total Liabilities Net Minority Interest", "debt": "Total Debt",
        "equity": ("Total Equity Gross Minority Interest", "Stockholders Equity"),
        "ar": "Accounts Receivable", "inventory": "Inventory", "ap": "Accounts Payable", "ppe": "Net PPE",
    }.items()}
    if any(value < 0 for key, value in b.items() if key != "equity") or b["assets"] <= 0:
        raise ValueError("Invalid opening balances")
    b["balance_error"] = _check(b["assets"], b["liabilities"] + b["equity"], "Unbalanced opening balance sheet")
    b["nwc"] = b["ar"] + b["inventory"] - b["ap"]
    b["other_assets"] = b["assets"] - b["cash"] - b["ar"] - b["inventory"] - b["ppe"]
    b["other_liabilities"] = b["liabilities"] - b["debt"] - b["ap"]
    if min(b["other_assets"], b["other_liabilities"]) < 0:
        raise ValueError("Opening components exceed reported totals")
    cf = {key: x.line("cashflow", label) for key, label in {
        "opening_cash": "Beginning Cash Position", "cfo": "Operating Cash Flow", "cfi": "Investing Cash Flow",
        "cff": "Financing Cash Flow", "closing_cash": "End Cash Position",
    }.items()}
    fx = x.line("cashflow", "Effect Of Exchange Rate Changes", optional=True)
    change = cf["cfo"] + cf["cfi"] + cf["cff"]
    disclosed = x.line("cashflow", "Changes In Cash", optional=True)
    if disclosed is not None:
        _check(change, disclosed, "Opening cash flow subtotals do not tie")
    cf["fx"] = fx if fx is not None else 0
    cf["cash_error"] = _check(cf["opening_cash"] + change + cf["fx"], cf["closing_cash"],
                              "Opening cash flow statement does not tie")
    _check(cf["closing_cash"], b["cash"], "Cash flow and balance sheet cash disagree")
    ni = x.line("income", "Net Income")
    common = x.line("income", "Net Income Common Stockholders", optional=True)
    if common is not None and ni != common:
        raise ValueError("EPS requires an explicit bridge to income available to common shareholders")
    return dict(**b, **cf, revenue=_sales(x), net_income=ni,
                ebit=x.line("income", "Operating Income"), period=x.period)


def _statements(x, a):
    path = a["revenue_growth"]
    if not isinstance(path, list) or not 2 <= len(path) <= 10:
        raise ValueError("Supply 2-10 annual revenue growth rates")
    rates = {key: _rate(a, key, -1 if key in {"operating_margin", "nwc_sales"} else 0)
             for key in _DRIVERS["statements"] - {"revenue_growth"}}
    base = _opening(x)
    shares, basis = _shares(x, earnings=True)
    base["eps"] = base["net_income"] / shares
    # No financing or balancing plugs. A negative projected cash balance is the
    # cumulative external funding requirement under the specified policy.
    years, previous, status = [], base, "ok"
    end = date.fromisoformat(x.period)
    for n, raw in enumerate(path, 1):
        growth = _number(raw, "revenue growth")
        if not -1 < growth <= 1:
            raise ValueError("Annual revenue growth must be in (-1,1]")
        fiscal = date(end.year + n, end.month, min(end.day, monthrange(end.year + n, end.month)[1]))
        revenue = previous["revenue"] * (1 + growth)
        ebit = revenue * rates["operating_margin"]
        interest = base["debt"] * rates["interest_rate"]
        tax = max(ebit - interest, 0) * rates["tax"]
        earnings = ebit - interest - tax
        dividends = max(earnings, 0) * rates["payout"]
        da, capex = revenue * rates["da_sales"], revenue * rates["capex_sales"]
        ppe = previous["ppe"] + capex - da
        nwc = revenue * rates["nwc_sales"]
        ap = base["ap"] * revenue / base["revenue"]
        receivables_inventory = nwc + ap
        if min(ppe, receivables_inventory) < 0:
            raise ValueError("Scenario implies negative net PPE or negative operating current assets")
        delta_nwc = nwc - previous["nwc"]
        cfo, cfi, cff = earnings + da - delta_nwc, -capex, -dividends
        cash = previous["cash"] + cfo + cfi + cff
        equity = previous["equity"] + earnings - dividends
        liabilities = base["debt"] + ap + base["other_liabilities"]
        assets = cash + receivables_inventory + ppe + base["other_assets"]
        balance_error = _check(assets, liabilities + equity, "Forecast balance sheet mismatch")
        # Reconstruct closing cash independently from the non-cash balance sheet.
        implied = liabilities + equity - receivables_inventory - ppe - base["other_assets"]
        cash_error = _check(cash, implied, "Forecast cash roll-forward mismatch")
        if cash < 0:
            status = "limited"
        previous = dict(period=fiscal.isoformat(), revenue=revenue, ebit=ebit, interest=interest,
                        tax=tax, net_income=earnings, eps=earnings/shares, dividends=dividends,
                        da=da, capex=capex, delta_nwc=delta_nwc, cfo=cfo, cfi=cfi, cff=cff,
                        cash=cash, ppe=ppe, nwc=nwc, ar_inventory=receivables_inventory, ap=ap,
                        debt=base["debt"], assets=assets, liabilities=liabilities, equity=equity,
                        balance_error=balance_error, cash_error=cash_error, funding_gap=max(-cash, 0))
        years.append(previous)
    if status == "limited":
        x.warnings.append("Negative pro forma cash is an unfunded shortfall. No financing assumed.")
    if years[0]["period"] <= x.cutoff.date().isoformat():
        status = "limited"
        x.warnings.append("The first modeled year has already ended. Historical scenario only.")
    x.warnings.extend([
        "NWC = receivables + inventory - payables. Payables track sales. D&A reduces net PPE.",
        "Debt and other balances held flat. No FX, new capital, tax benefits on losses or non-operating income.",
        "Forecast periods follow fiscal anniversaries. EPS assumes all projected net income accrues to common shares.",
    ])
    return dict(status=status, shares=shares, share_basis=basis, base=base, years=years)


def _reverse_dcf(x, a):
    n = a["years"]
    if type(n) is not int or not 1 <= n <= 10:
        raise ValueError("Require 1-10 whole forecast years")
    # Seed once to inherit the exact basis of the forward valuation tool.
    before = len(x.warnings)
    seed = _dcf(x, dict(a, growth=[0]*n))
    target = x.facts["marketCap"]["value"]
    rate = seed["wacc"]
    g = _number(a["terminal_growth"], "terminal growth")

    def price(growth):
        flows = [seed["base_fcff"]*(1+growth)**year for year in range(1, n+1)]
        return _discount_fcff(flows, rate, g, seed["net_debt"], seed["shares"])["equity_value"]

    lo, hi = Decimal("-.95"), Decimal(1)
    bounds = [price(lo), price(hi)]
    common = dict(target_equity=target, wacc=rate, net_debt=seed["net_debt"], shares=seed["shares"],
                  base_fcff=seed["base_fcff"], growth_bounds=[lo, hi], equity_bounds=bounds)
    if not bounds[0] <= target <= bounds[1]:
        x.warnings[before:] = ["Market cap lies outside the -95% to +100% annual FCFF growth range. No solution."]
        return dict(**common, status="limited", implied_growth=None, modeled_equity=None,
                    relative_error=None, terminal_share=None, fcff=[])
    # FCFF0 > 0, WACC > g and growth > -1 ensure a strictly increasing PV.
    for _ in range(100):
        mid = (lo + hi) / 2
        if price(mid) < target:
            lo = mid
        else:
            hi = mid
    # Reprice the *published* growth, including its JSON rounding, using the
    # forward model rather than relying on a small bisection interval.
    growth = float((lo + hi) / 2)
    del x.warnings[before:]
    fit = _dcf(x, dict(a, growth=[growth]*n))
    error = abs(fit["equity_value"] - target) / target
    if error > Decimal("1e-9"):
        raise ValueError("Reverse DCF replay exceeds relative tolerance")
    x.warnings.append("Implied constant FCFF growth conditional on the assumed discount and terminal rates.")
    return dict(**common, status="ok", implied_growth=growth, modeled_equity=fit["equity_value"],
                relative_error=error, terminal_share=fit["terminal_share"], fcff=fit["fcff"],
                pv_terminal=fit["pv_terminal"], enterprise_value=fit["enterprise_value"],
                per_share=fit["per_share"])


def _common_field(group, labels):
    for label in labels:
        if all(any(isinstance(row, dict) and row.get("item") == label and row.get(x.period) is not None
                   for row in x.data["income"]["rows"]) for x in group):
            return label
    raise ValueError("No common annual reporting basis for " + labels[0])


def _peers(group):
    x = group[0]
    periods = [date.fromisoformat(p.period) for p in group]
    stamps = [_time(p.sources[p.ids["profile"]]["available_at"]) for p in group]
    if len({p.symbol for p in group}) != len(group):
        raise ValueError("Target and peers must be distinct")
    if max(periods) - min(periods) > timedelta(days=100) or max(stamps) - min(stamps) > timedelta(days=1):
        raise ValueError("Peer group year ends or market observations are not aligned")
    sales = _common_field(group, ("Total Revenue", "Operating Revenue"))
    earnings = _common_field(group, ("Net Income Common Stockholders", "Net Income"))
    if earnings == "Net Income":
        x.warnings.append("P/E uses consolidated net income as a proxy. Review preferred and minority claims.")
    if len(set(periods)) > 1:
        x.warnings.append("Fiscal year ends differ. No calendarization or trailing-twelve-month adjustment.")
    mixed = len({str(p.profile.get("sector", "")) for p in group}) > 1
    if mixed:
        x.warnings.append("Different sectors. Reassess peer selection.")
    rows = []
    for p in group:
        revenue = _sales(p, sales)
        income = p.line("income", earnings)
        net_debt = _bridge(p)
        cap = p.facts["marketCap"]["value"]
        ev = cap + net_debt
        if ev <= 0:
            raise ValueError("Nonpositive enterprise value is unsupported for peer EV/sales")
        rows.append(dict(symbol=p.symbol, period=p.period, revenue=revenue, earnings=income,
                         market_cap=cap, net_debt=net_debt, enterprise_value=ev,
                         ev_sales=ev/revenue, pe=cap/income if income > 0 else None))
    target, peers = rows[0], rows[1:]
    positive = [r["pe"] for r in peers if r["pe"] is not None]
    medians = dict(ev_sales=median(r["ev_sales"] for r in peers),
                   pe=median(positive) if len(positive) >= 2 else None)
    implied = dict(ev_sales=medians["ev_sales"]*target["revenue"] - target["net_debt"],
                   pe=medians["pe"]*target["earnings"] if medians["pe"] and target["pe"] else None)
    if len(positive) < len(peers) or target["pe"] is None:
        x.warnings.append("P/E excludes losses and zero profit. Implied P/E value needs two profitable peers and a profitable target.")
    shares, basis = _shares(x)
    per_share = {k: v/shares if v is not None else None for k, v in implied.items()}
    x.warnings.append("Unweighted peer medians exclude the target. No growth, profitability or control adjustment.")
    if implied["ev_sales"] <= 0:
        x.warnings.append("Nonpositive EV/sales equity residual. Do not use as an actionable price.")
    return dict(status="ok" if implied["ev_sales"] > 0 and implied["pe"] is not None and not mixed else "limited",
                sales_basis=sales, earnings_basis=earnings, target=target, peers=peers, medians=medians,
                implied_equity=implied, per_share=per_share, shares=shares, share_basis=basis)


def _segment_name(row):
    name = row.get("name") if isinstance(row, dict) else None
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100 or not name.isprintable():
        raise ValueError("Require a short printable segment name")
    return name.strip().casefold()


def _segment_index(x, count):
    from .analyst_models_segments import validate_receipt

    eid = x.spec["segment_source"]
    data = x.load("segments", eid, "research_company_disclosures")
    x.check_unit(data, x.currency)
    rows = data.get("segments")
    if (data.get("period") != x.period or data.get("currency") != x.currency
            or not isinstance(rows, list) or len(rows) != count):
        raise ValueError("Require matching annual period, currency and complete segment coverage")
    validate_receipt(data, x.sources[eid].get("url"), x.period)
    index = {}
    for i, row in enumerate(rows):
        name = _segment_name(row)
        if name in index:
            raise ValueError("Ambiguous reported segments")
        x.check_unit(row, x.currency)
        index[name] = i
    return index


def _sotp(x, a):
    parts = a["parts"]
    if not isinstance(parts, list) or not 2 <= len(parts) <= 12:
        raise ValueError("Require 2-12 segments")
    corporate = _number(a["corporate_cost_pv"], "corporate_cost_pv")
    if corporate < 0:
        raise ValueError("Corporate cost PV must be nonnegative")
    sales, net_debt = _sales(x), _bridge(x)
    shares, basis = _shares(x)
    reported = "segment_source" in x.spec
    supplied = not reported and isinstance(parts[0], dict) and "revenue" in parts[0]
    split = "reported" if reported else "supplied" if supplied else "assumed"
    required = {"name", "ev_sales"}
    if not reported:
        required.add("revenue" if supplied else "weight")
    index = _segment_index(x, len(parts)) if reported else {}
    if reported:
        total = x.number("segments", "/segment_reconciliation/revenue", "consolidated_revenue")
        _check(total, sales, "Conflicting SEC and Yahoo annual sales")
    rows, names = [], set()
    for i, part in enumerate(parts, 1):
        _exact(part, required)
        name = _segment_name(part)
        if name in names:
            raise ValueError("Duplicate segments")
        names.add(name)
        multiple = _rate(part, "ev_sales", 0, 100)
        if reported:
            if name not in index:
                raise ValueError("Unknown reported segment")
            revenue = x.number("segments", f"/segments/{index[name]}/revenue", f"segment_{i}")
            weight = revenue / sales
        elif supplied:
            revenue = _number(part["revenue"], "segment revenue")
            weight = revenue / sales
        else:
            weight = _rate(part, "weight")
            revenue = sales * weight
        if weight <= 0 or multiple <= 0:
            raise ValueError("Segment multiple and sales must be positive")
        rows.append(dict(part=i, weight=weight, revenue=revenue, ev_sales=multiple,
                         enterprise_value=revenue * multiple))
        if reported:
            rows[-1]["member"] = x.data["segments"]["segments"][index[name]]["member"]
    _check(sum(row["revenue"] for row in rows), sales, "Segment revenue must reconcile to annual revenue")
    ev = sum(row["enterprise_value"] for row in rows) - corporate
    equity = ev - net_debt
    if supplied:
        x.warnings.append("Supplied revenue amounts reconcile arithmetically only. Segment mix remains unverified.")
    elif not reported:
        x.warnings.append("Hypothetical allocation of consolidated sales. No reported segment mix supplied.")
    if equity <= 0:
        x.warnings.append("Nonpositive equity residual. Revisit assumed multiples and corporate costs.")
    x.warnings.append("Multiples and present value of corporate costs are assumptions. Check for double counting.")
    return dict(status="ok" if reported and equity > 0 else "limited",
                segment_basis=split, revenue=sales, parts=rows,
                corporate_cost_pv=corporate, enterprise_value=ev, net_debt=net_debt,
                equity_value=equity, per_share=equity/shares, shares=shares, share_basis=basis)


def calculate_model(kind, spec, evidence, cutoff_datetime):
    """Run one model. Unsupported evidence or ambiguous inputs raise ValueError."""
    if (not isinstance(kind, str) or kind not in SCHEMAS or not isinstance(spec, dict)
            or not isinstance(evidence, dict)):
        raise ValueError("Require supported model, specification and evidence map")
    if not isinstance(cutoff_datetime, datetime) or cutoff_datetime.utcoffset() is None:
        raise ValueError("Require a timezone-aware cutoff")
    cutoff = cutoff_datetime.astimezone(timezone.utc)
    fields = _ISSUER | {"assumptions"}
    if kind in {"statements", "reverse_dcf"}:
        fields.add("cashflow")
    elif kind == "peers":
        fields.add("peers")
    elif "segment_source" in spec:
        fields.add("segment_source")
    _exact(spec, fields)
    a = spec["assumptions"]
    _exact(a, _DRIVERS[kind] | {"reporting_currency", "reason"})
    if not isinstance(a["reason"], str) or not 1 <= len(a["reason"].strip()) <= 300:
        raise ValueError("Explain the scenario in 1-300 characters")
    with localcontext() as ctx:
        ctx.prec = 40
        x = _issuer(spec, evidence, cutoff, a["reporting_currency"])
        group = [x]
        if kind == "peers":
            if not isinstance(spec["peers"], list) or not 2 <= len(spec["peers"]) <= 8:
                raise ValueError("Require 2-8 peers")
            for peer in spec["peers"]:
                _exact(peer, _ISSUER)
                group.append(_issuer(peer, evidence, cutoff, x.currency))
            values = _peers(group)
        else:
            values = {"statements": _statements, "reverse_dcf": _reverse_dcf, "sotp": _sotp}[kind](x, a)
        ids = [eid for p in group for eid in p.ids.values()]
        if len(ids) != len(set(ids)):
            raise ValueError("Repeated source assignment")
        warnings = list(dict.fromkeys(w for p in group for w in p.warnings))
        if any((cutoff.date() - date.fromisoformat(p.period)).days > 455 or
               (cutoff - _time(evidence[p.ids["profile"]]["available_at"])).days > 7 for p in group):
            values["status"] = "limited"
        output = _jsonable(dict(kind=kind, symbol=x.symbol, currency=x.currency, period=x.period,
                                as_of=cutoff.isoformat(), assumptions=a, evidence_ids=ids,
                                available_at={eid: evidence[eid]["available_at"] for eid in ids},
                                facts={p.symbol: p.facts for p in group}, warnings=warnings, **values))
        json.dumps(output, allow_nan=False)
        return output


def brief(kind, result, spec):
    """Persist numerical drivers and reconciliations without arbitrary analyst or source text."""
    if kind not in SCHEMAS or result["kind"] != kind:
        raise ValueError("Unexpected model result")
    values = {key: deepcopy(value) for key, value in result.items()
              if key not in {"available_at", "as_of", "evidence_ids", "kind", "status", "facts", "assumptions"}}
    drivers = {k: deepcopy(v) for k, v in result["assumptions"].items() if k not in {"reason", "parts"}}
    if kind == "sotp":
        keys = {"reported": (), "assumed": ("weight",), "supplied": ("revenue",)}[values["segment_basis"]]
        drivers["parts"] = [{k: row[k] for k in ("part", "ev_sales", *keys)} for row in values["parts"]]
        if values["segment_basis"] == "reported":
            for row in values["parts"]:
                fact = result["facts"][result["symbol"]][f"segment_{row['part']}"]
                row["source"] = fact["id"] + fact["path"]
    return dict(**values, assumptions=drivers)


def summary(kind, values, t):
    """Concise UI lines based on the persisted ledger, in Traditional Chinese or English."""
    a = values["assumptions"]
    unit = values["currency"]
    if kind == "statements":
        rows = [f"{y['period']} · EPS {y['eps']:,.2f} {unit} · " +
                t("淨利", "Net income") + f" {y['net_income']:,.0f} · " + t("期末現金", "Cash") +
                f" {y['cash']:,.0f}" for y in values["years"]]
        if values["share_basis"] == "year_end_ordinary":
            rows.append(t("EPS 按固定期末普通股數估算，未計攤薄。", "EPS uses closing ordinary shares without dilution."))
        if any(y["funding_gap"] > 0 for y in values["years"]):
            rows.append(t("負現金代表資金缺口，尚未安排融資。", "Negative cash indicates an unfunded shortfall."))
        return rows
    if kind == "reverse_dcf":
        if values["implied_growth"] is None:
            return [t("在指定增長範圍內無法回推市值。", "No implied growth within the search bounds.")]
        return [t("隱含 FCFF 年增長", "Implied annual FCFF growth") + f" {values['implied_growth']:.2%} · "
                + f"WACC {a['wacc']:.2%} · g {a['terminal_growth']:.2%} · {a['years']}" + t(" 年", " years"),
                t("回代股權價值", "Repriced equity") + f" {values['modeled_equity']:,.0f} {unit} · "
                + t("相對誤差", "Relative error") + f" {values['relative_error']:.2e} · "
                + t("終值佔比", "Terminal share") + f" {values['terminal_share']:.1%}"]
    if kind == "peers":
        rows = [t("同業", "Peers") + " · " + ", ".join(row["symbol"] for row in values["peers"])]
        for key, label in (("ev_sales", "EV/Sales"), ("pe", "P/E")):
            multiple, price = values["medians"][key], values["per_share"][key]
            if price is None:
                rows.append(label + " · " + t("盈利資料不足或非正數", "Insufficient positive earnings"))
            else:
                rows.append(label + " " + t("中位數", "median") + f" {multiple:.2f}× · "
                            + t("每股", "Per share") + f" {price:,.2f} {unit}")
        return rows
    if kind == "sotp":
        basis = {"assumed": t("假設拆分，未取得分部營收", "Hypothetical split, no reported segment sales"),
                 "supplied": t("輸入金額加總相符，未核實分部營收", "Supplied amounts sum correctly, split unverified"),
                 "reported": t("已核對分部營收", "Reconciled segment sales")}[values["segment_basis"]]
        return [basis + f" · EV {values['enterprise_value']:,.0f} {unit}",
                t("股權價值", "Equity") + f" {values['equity_value']:,.0f} {unit} · "
                + t("每股", "Per share") + f" {values['per_share']:,.2f} {unit}"]
    raise ValueError("Unsupported model")
