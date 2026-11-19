"""Source-backed operating forecasts, expectations and FCFF valuation.

No network, model API, credentials, formula execution, or state mutation.  This
is an operating model and valuation bridge, not a complete three-statement model.
Each scalar is {value, unit, period, assumption, reason OR source_ids/evidence_quote}.
Derived disclosed values may use derivation={operation: sum|subtract|ratio, items: []}.
Mechanical quote checks cannot establish the accounting meaning of a disclosure.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, time, timezone
import calendar
from decimal import Decimal, localcontext
import hashlib
import json
import re
from zoneinfo import ZoneInfo

from .research_engine import _number, _source_map, _time, _validate_quote, _citation, _available

SCHEMA_VERSION = 1
_ZERO, _ONE = Decimal(0), Decimal(1)
_COMMON = ("gross_margin", "opex_ratio", "tax_rate", "da_ratio", "capex_ratio", "nwc_ratio", "dilution_rate")
_DRIVERS = {
    "ai_infrastructure": ("exposed_share", "demand_growth", "realization_rate", "other_growth"),
    "consumer_retail": ("comparable_share", "traffic_growth", "ticket_growth", "new_space_growth"),
}
_MONEY_BASE = ("revenue", "gross_profit", "operating_expenses", "depreciation_amortization",
               "capital_expenditure", "operating_working_capital", "cash", "debt")
_LIMITS = [
    "此為年度營運預測與FCFF估值橋，並非完整三表模型；沒有預測完整資產負債表或融資現金流。",
    "來源數值經字串、倍率、時間與單位核對；會計範圍、收入認列與語義仍須研究者核驗。",
    "預測與估值為明示假設情境，不是概率預測、分析師共識或投資報酬承諾。",
    "虧損年度不計即期稅盾；模型未追蹤遞延稅、虧損結轉及所有非營運資產或少數股東權益。",
    "股權稀釋以預測期末股數估計全部每股價值，是明示簡化；沒有建模期權行使收益或完整股權報酬成本。",
    "終值以永續增長和終端ROIC推導再投資；結果高度依賴折現率、終值與資本回報假設。",
]


def _jsonable(value):
    if isinstance(value, Decimal):
        if not value.is_finite() or abs(value) > Decimal("1e30"):
            raise ValueError("calculated value is non-finite or outside supported magnitude")
        return float(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _hash(value):
    return hashlib.sha256(json.dumps(_jsonable(value), sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(label + " must be nonempty text")
    return value.strip()


def _table_quote(item, number, sources, field, unit):
    """Admit table numbers only with an explicit same-source unit heading.

    Tables often put the scale in a header instead of every row. Both fragments
    remain exact source substrings; no generated scaled sentence becomes proof.
    """
    quote = _text(item.get("evidence_quote"), field + " evidence_quote")
    heading = _text(item.get("evidence_unit_quote"), field + " evidence_unit_quote")
    ids = _citation(item, sources, field)
    if not any(quote in str(sources[sid].get("text", "")) and heading in str(sources[sid].get("text", "")) for sid in ids):
        raise ValueError(field + " number and unit heading must occur in the same cited source")
    scale = _number(item.get("evidence_scale"), field + " evidence_scale")
    raw = _number(item.get("evidence_value"), field + " evidence_value")
    scale_name = {Decimal(1000): "thousands", Decimal(10**6): "millions"}.get(scale)
    if scale_name is None or raw * scale != number:
        raise ValueError(field + " unsupported or inconsistent table scale")
    if unit == "shares":
        pattern = rf"\b(?:diluted\s+)?shares(?:\s+in)?\s+{scale_name}\b"
    elif unit == "USD":
        pattern = rf"\bUSD(?:\s+in)?\s+{scale_name}\b"
    else:
        raise ValueError(field + " table scale is only supported for USD and shares")
    if not re.search(pattern, heading, re.I):
        raise ValueError(field + " unit heading does not establish the declared unit and scale")
    raw_item = {key: value for key, value in item.items() if key not in {"evidence_value", "evidence_scale", "evidence_unit_quote"}}
    raw_item["value"] = raw
    return _validate_quote(raw_item, raw, sources, field)


def _scalar(item, *, field, unit, period, sources, trace, company=None, depth=0):
    if not isinstance(item, dict):
        raise ValueError(field + " must be a provenance input")
    if depth > 5:
        raise ValueError("derived input nesting is too deep")
    number = _number(item.get("value"), field)
    if item.get("unit") != unit:
        raise ValueError(field + " unit must be " + unit)
    if item.get("period") != period:
        raise ValueError(field + " period must be " + period)
    if item.get("company") and company and item["company"] != company:
        raise ValueError(field + " belongs to another company")
    assumption = item.get("assumption", False)
    if not isinstance(assumption, bool):
        raise ValueError(field + " assumption must be boolean")
    if assumption and item.get("derivation"):
        raise ValueError(field + " cannot be both an assumption and a derived disclosure")
    node = {"field": field, "value": number, "unit": unit, "period": period, "assumption": assumption}
    if assumption:
        node["reason"] = _text(item.get("reason"), field + " assumption reason")
        node["source_ids"] = _citation(item, sources, field, required=False)
    elif item.get("derivation"):
        derivation = item["derivation"]
        if not isinstance(derivation, dict) or derivation.get("operation") not in {"sum", "subtract", "ratio"}:
            raise ValueError(field + " unsupported derivation")
        parts = derivation.get("items")
        if not isinstance(parts, list) or not 2 <= len(parts) <= 20:
            raise ValueError(field + " derivation requires 2 to 20 items")
        if any(part.get("assumption", False) for part in parts if isinstance(part, dict)):
            raise ValueError(field + " derived disclosures cannot hide assumed components")
        operation = derivation["operation"]
        if operation == "ratio":
            if unit != "ratio" or len(parts) != 2 or parts[0].get("unit") != parts[1].get("unit"):
                raise ValueError(field + " ratio requires two equal-unit inputs")
            part_unit = parts[0]["unit"]
        else:
            part_unit = unit
        values = [_scalar(part, field=f"{field}.items[{i}]", unit=part_unit, period=period,
                          sources=sources, trace=trace, company=company, depth=depth + 1)
                  for i, part in enumerate(parts)]
        if operation == "ratio":
            if values[1] == 0:
                raise ValueError(field + " ratio denominator cannot be zero")
            calculated = values[0] / values[1]
        elif operation == "sum":
            calculated = sum(values, _ZERO)
        else:
            calculated = values[0] - sum(values[1:], _ZERO)
        if abs(calculated - number) > max(Decimal("1e-10"), abs(calculated) * Decimal("1e-10")):
            raise ValueError(field + " derived value does not reconcile")
        node["derivation"] = deepcopy(derivation)
        node["source_ids"] = sorted({sid for row in trace if row["field"].startswith(field + ".items[") for sid in row["source_ids"]})
    else:
        if "evidence_unit_quote" in item:
            node["source_ids"] = _table_quote(item, number, sources, field, unit)
            node.update(evidence_unit_quote=item["evidence_unit_quote"], evidence_value=item["evidence_value"], evidence_scale=item["evidence_scale"])
        else:
            quoted = {**item, "unit": unit.split("/")[0]} if "/" in unit else item
            node["source_ids"] = _validate_quote(quoted, number, sources, field)
        node["evidence_quote"] = item["evidence_quote"]
    trace.append(node)
    return number


def _ratio_bounds(values):
    shares = {"exposed_share", "realization_rate", "comparable_share", "gross_margin", "tax_rate"}
    nonnegative = {"opex_ratio", "da_ratio", "capex_ratio", "new_space_growth"}
    growth = {"demand_growth", "other_growth", "traffic_growth", "ticket_growth"}
    for name, value in values.items():
        if name in shares and not 0 <= value <= 1:
            raise ValueError(name + " must be in [0, 1]")
        if name in nonnegative and not 0 <= value <= 2:
            raise ValueError(name + " must be in [0, 2]")
        if name in growth and not -1 <= value <= 5:
            raise ValueError(name + " must be in [-1, 5]")
        if name == "nwc_ratio" and not -1 <= value <= 2:
            raise ValueError("nwc_ratio must be in [-1, 2]")
        if name == "dilution_rate" and not Decimal("-.5") <= value <= 1:
            raise ValueError("dilution_rate must be in [-0.5, 1]")


def _run_forecasts(base, forecasts, sector, overrides=None, constant_growth=None):
    revenue, nwc, shares = base["revenue"], base["operating_working_capital"], base["diluted_shares"]
    rows = []
    for forecast in forecasts:
        inputs = {**forecast["inputs"], **(overrides or {})}
        _ratio_bounds(inputs)
        if constant_growth is not None:
            growth = constant_growth
        elif sector == "ai_infrastructure":
            growth = (inputs["exposed_share"] * inputs["demand_growth"] * inputs["realization_rate"]
                      + (1 - inputs["exposed_share"]) * inputs["other_growth"])
        else:
            growth = inputs["comparable_share"] * ((1 + inputs["traffic_growth"]) * (1 + inputs["ticket_growth"]) - 1) + inputs["new_space_growth"]
        if growth <= -1:
            raise ValueError("forecast revenue must remain positive")
        revenue *= 1 + growth
        gross = revenue * inputs["gross_margin"]
        opex = revenue * inputs["opex_ratio"]
        ebit = gross - opex
        tax = max(ebit, _ZERO) * inputs["tax_rate"]
        nopat = ebit - tax
        da = revenue * inputs["da_ratio"]
        capex = revenue * inputs["capex_ratio"]
        new_nwc = revenue * inputs["nwc_ratio"]
        change_nwc = new_nwc - nwc
        shares *= 1 + inputs["dilution_rate"]
        rows.append({"period": forecast["period"], "revenue": revenue, "growth": growth,
                     "period_start": forecast["period_start"], "period_end": forecast["period_end"],
                     "discount_years": forecast["discount_years"],
                     "gross_profit": gross, "gross_margin": inputs["gross_margin"],
                     "operating_expenses": opex, "ebit": ebit, "cash_operating_tax": tax,
                     "nopat": nopat, "depreciation_amortization": da, "capital_expenditure": capex,
                     "operating_working_capital": new_nwc, "change_working_capital": change_nwc,
                     "fcff": nopat + da - capex - change_nwc, "diluted_shares": shares,
                     "operating_margin": ebit / revenue, "inputs": inputs})
        nwc = new_nwc
    return rows


def _discount(rows, base, valuation, price):
    wacc, growth, roic = valuation["wacc"], valuation["terminal_growth"], valuation["terminal_roic"]
    if not 0 < wacc <= 1 or not 0 <= growth < wacc or not growth < roic <= 1:
        raise ValueError("require 0 <= terminal_growth < wacc <= 1 and terminal_roic > terminal_growth")
    if rows[-1]["nopat"] <= 0:
        raise ValueError("positive terminal NOPAT required; perpetual-loss DCF needs another model")
    discounted = [r["fcff"] / ((1 + wacc) ** (i + 1)) for i, r in enumerate(rows)]
    terminal_nopat = rows[-1]["nopat"] * (1 + growth)
    reinvestment = terminal_nopat * growth / roic
    terminal_fcff = terminal_nopat - reinvestment
    terminal_value = terminal_fcff / (wacc - growth)
    terminal_present = terminal_value / ((1 + wacc) ** len(rows))
    enterprise = sum(discounted, _ZERO) + terminal_present
    equity = enterprise - base["net_debt"]
    per_share = equity / rows[-1]["diluted_shares"]
    return {**valuation, "discounted_fcff": discounted, "terminal_nopat": terminal_nopat,
            "terminal_reinvestment": reinvestment, "terminal_fcff": terminal_fcff,
            "terminal_value": terminal_value, "terminal_present_value": terminal_present,
            "terminal_value_share": terminal_present / enterprise if enterprise != 0 else None,
            "enterprise_value": enterprise, "net_debt": base["net_debt"], "equity_value": equity,
            "per_share": per_share, "shares_used": rows[-1]["diluted_shares"],
            "current_price": price, "upside_ratio": per_share / price - 1}


def _reverse(base, forecasts, sector, valuation, price):
    """One-dimensional sensitivity, not a unique extraction of market beliefs."""
    low, high = Decimal("-.5"), Decimal(2)
    def gap(growth):
        rows = _run_forecasts(base, forecasts, sector, constant_growth=growth)
        return _discount(rows, base, valuation, price)["per_share"] - price
    low_gap, high_gap = gap(low), gap(high)
    if low_gap * high_gap > 0:
        return {"status": "not_bracketed", "growth_search_range": [low, high],
                "interpretation": "固定其他假設時，在搜尋範圍內沒有找到與股價相等的收入增長率。"}
    # A negative net incremental investment response can make the function
    # nonmonotonic.  Expose ambiguity rather than manufacture a unique belief.
    grid = [low + (high - low) * Decimal(i) / 20 for i in range(21)]
    values = [gap(point) for point in grid]
    if any(values[i + 1] <= values[i] for i in range(20)):
        return {"status": "non_monotonic", "growth_search_range": [low, high],
                "interpretation": "收入增長與股權價值不是單調關係，不能用單一反推增長率代表價格。"}
    for _ in range(90):
        middle = (low + high) / 2
        if gap(middle) > 0:
            high = middle
        else:
            low = middle
    return {"status": "solved", "required_constant_revenue_growth": (low + high) / 2,
            "interpretation": "固定利潤率、再投資、折現率、稀釋與終值假設，反推各年相同收入增長率；不是實際分析師共識，也不是市場唯一隱含預期。"}


def analyze_company(spec, sources, as_of):
    """Validate and recalculate a company operating model and FCFF valuation.

    Required spec keys: company, sector, currency, base_period, base, forecasts,
    valuation. Forecast periods Y1..Y10 are consecutive forward twelve-month
    periods from as_of; they are deliberately not labelled as fiscal actuals.
    Optional balance_period applies to cash/debt/shares, working_capital_period
    to opening operating working capital; scenarios contain name,
    overrides (period='forecast') and valuation_overrides (period='valuation').
    The price input uses currency/share, its session date as period, observed_at,
    and price_type='close' (default) or 'intraday'.
    """
    if not isinstance(spec, dict):
        raise ValueError("company spec must be an object")
    company = _text(spec.get("company"), "company")
    sector = spec.get("sector")
    if sector not in _DRIVERS:
        raise ValueError("unsupported sector")
    currency = _text(spec.get("currency"), "currency")
    if currency != "USD":
        raise ValueError("first release supports USD models only")
    base_period = _text(spec.get("base_period"), "base_period")
    balance_period = spec.get("balance_period", base_period)
    working_capital_period = spec.get("working_capital_period", base_period)
    available = _source_map(sources, as_of)
    trace = []
    raw_base = spec.get("base", {})
    base = {}
    for name in (*_MONEY_BASE, "diluted_shares"):
        period = balance_period if name in {"cash", "debt", "diluted_shares"} else base_period
        if name == "operating_working_capital":
            period = working_capital_period
        base[name] = _scalar(raw_base.get(name), field="base." + name,
                             unit="shares" if name == "diluted_shares" else currency,
                             period=period, sources=available, trace=trace, company=company)
    if base["revenue"] <= 0 or base["diluted_shares"] <= 0:
        raise ValueError("base revenue and diluted shares must be positive")
    for name in ("gross_profit", "operating_expenses", "depreciation_amortization", "capital_expenditure", "cash", "debt"):
        if base[name] < 0:
            raise ValueError(name + " cannot be negative")
    if base["gross_profit"] > base["revenue"]:
        raise ValueError("gross profit cannot exceed revenue")
    base["operating_income"] = base["gross_profit"] - base["operating_expenses"]
    reconciliation = {"status": "derived", "calculated_operating_income": base["operating_income"]}
    if "operating_income" in raw_base:
        reported = _scalar(raw_base["operating_income"], field="base.operating_income", unit=currency,
                           period=base_period, sources=available, trace=trace, company=company)
        # No silently invented reconciliation plug: differences need explicit
        # corrected inputs or a separately explained model, not an adjustable tolerance.
        if abs(reported - base["operating_income"]) > Decimal(".01"):
            raise ValueError("reported operating income does not reconcile with gross profit minus operating expenses")
        reconciliation = {"status": "consistent", "calculated_operating_income": base["operating_income"], "reported_operating_income": reported}
    base["net_debt"] = base["debt"] - base["cash"]
    base["gross_margin"] = base["gross_profit"] / base["revenue"]
    base["operating_margin"] = base["operating_income"] / base["revenue"]
    raw_forecasts = spec.get("forecasts")
    if not isinstance(raw_forecasts, list) or not 2 <= len(raw_forecasts) <= 10:
        raise ValueError("forecasts must contain 2 to 10 annual periods")
    raw_valuation = spec.get("valuation", {})
    if raw_valuation.get("cashflow_timing") != "forward_12_month_periods":
        raise ValueError("cashflow_timing must be forward_12_month_periods; a partly elapsed fiscal year cannot be treated as a future full year")
    start_date = _time(as_of).date()
    def anniversary(years):
        year = start_date.year + years
        return date(year, start_date.month, min(start_date.day, calendar.monthrange(year, start_date.month)[1]))
    forecasts = []
    for index, raw in enumerate(raw_forecasts):
        period = _text(raw.get("period"), "forecast period")
        if period != f"Y{index + 1}":
            raise ValueError("forward forecast periods must be consecutive Y1, Y2, ...")
        values = {name: _scalar(raw.get("inputs", {}).get(name), field=f"forecasts[{index}].{name}",
                    unit="ratio", period=period, sources=available, trace=trace, company=company)
                  for name in (*_COMMON, *_DRIVERS[sector])}
        _ratio_bounds(values)
        forecasts.append({"period": period, "inputs": values,
                          "period_start": anniversary(index).isoformat(),
                          "period_end": anniversary(index + 1).isoformat(), "discount_years": index + 1})
    if not (base_period.startswith("FY") and len(base_period) == 6 and base_period[2:].isdigit()):
        raise ValueError("base_period must be annual FYyyyy; quarter annualization cannot be reported as annual actuals")
    valuation = {name: _scalar(raw_valuation.get(name), field="valuation." + name, unit="ratio", period="valuation",
                              sources=available, trace=trace, company=company)
                 for name in ("wacc", "terminal_growth", "terminal_roic")}
    raw_price = raw_valuation.get("price", {})
    price_date = _text(raw_price.get("period"), "price date")
    try:
        session = date.fromisoformat(price_date)
    except ValueError:
        raise ValueError("price period must be YYYY-MM-DD") from None
    observed = _time(raw_price.get("observed_at"), "price observed_at")
    if observed > _time(as_of):
        raise ValueError("price cannot be later than research cutoff")
    local = observed.astimezone(ZoneInfo("America/New_York"))
    if local.date() != session:
        raise ValueError("price session date must match observed_at in New York")
    kind = raw_price.get("price_type", "close")
    if kind not in {"close", "intraday"}:
        raise ValueError("price_type must be close or intraday")
    if kind == "close" and local.time().replace(tzinfo=None) < time(16):
        raise ValueError("closing price cannot be available before the conservative 16:00 New York close")
    if raw_price.get("assumption", False) or raw_price.get("derivation"):
        raise ValueError("market price must be a directly sourced observation")
    price = _scalar(raw_price, field="valuation.price", unit=currency + "/share", period=price_date,
                    sources=available, trace=trace, company=company)
    if price <= 0:
        raise ValueError("market price must be positive")
    with localcontext() as context:
        context.prec = 34
        rows = _run_forecasts(base, forecasts, sector)
        result = _discount(rows, base, valuation, price)
        result.update(price_date=price_date, price_observed_at=observed.isoformat(), price_type=kind)
        scenarios = [{"name": "base", "forecasts": rows, "valuation": result}]
        used_names = {"base"}
        for index, scenario in enumerate(spec.get("scenarios", [])):
            name = _text(scenario.get("name"), "scenario name")
            if name in used_names:
                raise ValueError("scenario names must be unique")
            used_names.add(name)
            overrides = {}
            for field, item in sorted(scenario.get("overrides", {}).items()):
                if field not in {*_COMMON, *_DRIVERS[sector]}:
                    raise ValueError("unknown scenario driver " + field)
                overrides[field] = _scalar(item, field=f"scenarios[{index}].{field}", unit="ratio", period="forecast",
                                           sources=available, trace=trace, company=company)
            alt_valuation = dict(valuation)
            for field, item in sorted(scenario.get("valuation_overrides", {}).items()):
                if field not in valuation:
                    raise ValueError("unknown valuation override")
                alt_valuation[field] = _scalar(item, field=f"scenarios[{index}].{field}", unit="ratio", period="valuation",
                                              sources=available, trace=trace, company=company)
            scenario_rows = _run_forecasts(base, forecasts, sector, overrides)
            scenarios.append({"name": name, "forecasts": scenario_rows,
                              "valuation": _discount(scenario_rows, base, alt_valuation, price)})
        reverse = _reverse(base, forecasts, sector, valuation, price)
    limits = list(_LIMITS)
    limits.append("Y1起每個預測期均為證據截止日後的完整12個月；歷史年度只作校準，非已過大半會計年度的整年現金流，亦非當日已知的TTM。")
    limits.append("期初營運資金、現金、負債與股數使用指定的最近可得披露或明示假設，未假定披露日至估值日之間完全不變。")
    assumed_base = [row["field"] for row in trace if row["field"].startswith("base.") and row["assumption"]]
    if assumed_base:
        limits.append("基期仍包含假設而非披露數據：" + ", ".join(assumed_base))
    if base["net_debt"] < 0:
        limits.append("淨現金全額加入股權價值；未另行扣除受限或營運必需現金，須核對可分配性。")
    if result["equity_value"] < 0:
        limits.append("估值橋得到負股權殘值；這不是可交易的負股價，表示該情境未支持正股權價值。")
    used = sorted({sid for row in trace for sid in row.get("source_ids", [])})
    return _jsonable({"schema_version": SCHEMA_VERSION, "company": company, "sector": sector, "currency": currency,
             "base_period": base_period, "balance_period": balance_period, "working_capital_period": working_capital_period,
             "cashflow_timing": "forward_12_month_periods", "as_of": as_of, "base": base,
             "base_reconciliation": reconciliation, "forecasts": rows, "valuation": result, "scenarios": scenarios,
             "reverse_valuation": reverse, "trace": trace, "limitations": limits, "input_hash": _hash(spec),
             "source_hashes": {sid: _hash(available[sid]) for sid in used},
             "equations": {"fcff": "EBIT - max(EBIT,0)*tax_rate + D&A - capex - change_operating_working_capital",
                           "terminal_fcff": "final_NOPAT*(1+terminal_growth)*(1-terminal_growth/terminal_roic)",
                           "equity": "DCF enterprise value - (debt-cash)",
                           "per_share": "equity value / forecast final-year diluted shares"}})


def compare_expectations(spec, sources, as_of):
    """Compare a reported outcome against genuinely earlier stated benchmarks.

    spec={company,metric,period,unit,basis,actual:{scalar...,reported_at},
          benchmarks:[{kind,issued_at,estimate:{scalar...} OR range:{low:{scalar...},high:{scalar...}},
                       provider?,contributor_count?}]}
    Metadata company/metric/basis/period/unit must also appear on each actual and
    estimate/range endpoint to prevent silent mixes. Consensus requires a named
    provider; contributor_count may be None when the source does not disclose it.
    When disclosed it must be at least two. A missing consensus is kept
    missing; guidance is never promoted to consensus.
    """
    if not isinstance(spec, dict):
        raise ValueError("expectations spec must be an object")
    metadata = {name: _text(spec.get(name), name) for name in ("company", "metric", "period", "unit", "basis")}
    available = _source_map(sources, as_of)
    trace = []
    actual = spec.get("actual", {})
    def value(item, field):
        if not isinstance(item, dict):
            raise ValueError(field + " must be an evidence input")
        if any(item.get(key) != expected for key, expected in metadata.items()):
            raise ValueError(field + " company, metric, period, unit and basis must match")
        if item.get("assumption", False):
            raise ValueError("actuals and external expectations cannot be model assumptions")
        return _scalar(item, field=field, unit=metadata["unit"], period=metadata["period"],
                       sources=available, trace=trace, company=metadata["company"])
    actual_value = value(actual, "actual")
    reported = _time(actual.get("reported_at"), "actual reported_at")
    if reported > _time(as_of):
        raise ValueError("actual is after cutoff")
    actual_ids = {sid for row in trace for sid in row["source_ids"]}
    # reported_at cannot pretend that the cited outcome appeared later, allowing
    # a post-result estimate to pass as an advance benchmark.
    if any(reported > _time(available[sid]["published_at"]) for sid in actual_ids):
        raise ValueError("actual reported_at cannot be later than its cited publication")
    comparisons = []
    seen = set()
    for index, benchmark in enumerate(spec.get("benchmarks", [])):
        kind = benchmark.get("kind")
        if kind not in {"company_guidance", "analyst_consensus"}:
            raise ValueError("benchmark kind must be company_guidance or analyst_consensus")
        issued = _time(benchmark.get("issued_at"), "benchmark issued_at")
        if issued >= reported:
            raise ValueError("benchmark must precede actual disclosure")
        if kind == "analyst_consensus":
            _text(benchmark.get("provider"), "consensus provider")
            count = benchmark.get("contributor_count")
            if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 2):
                raise ValueError("consensus needs at least two contributing analysts")
        start = len(trace)
        if ("estimate" in benchmark) == ("range" in benchmark):
            raise ValueError("benchmark requires exactly one estimate or range")
        row = {"kind": kind, "issued_at": issued.isoformat(), "provider": benchmark.get("provider"),
               "contributor_count": benchmark.get("contributor_count")}
        if "estimate" in benchmark:
            estimate = value(benchmark["estimate"], f"benchmarks[{index}].estimate")
            delta = actual_value - estimate
            row.update(estimate=estimate, difference=delta,
                       relative_difference=delta / abs(estimate) if estimate != 0 else None,
                       status="above" if delta > 0 else "below" if delta < 0 else "equal")
        else:
            low = value(benchmark["range"].get("low"), f"benchmarks[{index}].low")
            high = value(benchmark["range"].get("high"), f"benchmarks[{index}].high")
            if low > high:
                raise ValueError("benchmark range is reversed")
            midpoint = (low + high) / 2
            row.update(low=low, high=high, midpoint=midpoint, difference_from_midpoint=actual_value-midpoint,
                       relative_difference_from_midpoint=(actual_value-midpoint)/abs(midpoint) if midpoint else None,
                       status="below" if actual_value < low else "above" if actual_value > high else "within")
        ids = sorted({sid for node in trace[start:] for sid in node["source_ids"]})
        if any(_available(available[sid]) >= reported or _time(available[sid]["published_at"]) > issued for sid in ids):
            raise ValueError("benchmark evidence was not available before actual disclosure or stated issue time")
        if set(ids) & actual_ids:
            raise ValueError("benchmark must have a separate pre-result evidence source")
        key = (kind, issued.isoformat(), tuple(ids))
        if key in seen:
            raise ValueError("duplicate benchmark evidence")
        seen.add(key)
        row["source_ids"] = ids
        comparisons.append(row)
    used = sorted({sid for row in trace for sid in row["source_ids"]})
    return _jsonable({**metadata, "schema_version": SCHEMA_VERSION, "as_of": as_of, "actual": actual_value,
             "reported_at": reported.isoformat(), "comparisons": comparisons,
             "consensus_status": "available" if any(row["kind"] == "analyst_consensus" for row in comparisons) else "missing",
             "consensus_coverage_status": "count_unknown" if any(row["kind"] == "analyst_consensus" and row["contributor_count"] is None for row in comparisons)
                 else "count_disclosed" if any(row["kind"] == "analyst_consensus" for row in comparisons) else "missing",
             "guidance_status": "available" if any(row["kind"] == "company_guidance" for row in comparisons) else "missing",
             "trace": trace, "input_hash": _hash(spec), "source_hashes": {sid: _hash(available[sid]) for sid in used},
             "limitations": ["公司指引、分析師共識和自設情境分開；缺少共識時不能宣稱超出市場預期。",
                             "超過先前基準只描述指定財務指標；不能單獨證明股票低估或可獲超額回報。",
                             "來源與數字經機械核對；基準的代表性、會計語義及覆蓋範圍仍須人工核驗。",
                             "共識來源未披露估計人數時保留未知；評級分析師人數不可當成盈利或營收估計的樣本人數。"]})
