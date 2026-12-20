"""Two independent local-currency studies. No FX, combined NAV or shared market clock."""
from __future__ import annotations

import csv
from io import StringIO
import re

from . import lab_data, lab_data_sources, lab_loop, lab_request
from .lab_instruments import day, digest, normalized, require

MARKER = r"跨市場比較|跨市场比较|跨市場比较|跨市比較|cross[- ]market comparison"
TICKER = r"(?:HK\.\d{1,5}|\d{1,5}\.HK|(?:US\.)?[A-Z]{1,6}(?:[.-][A-Z])?(?:\.US)?)"


def requested(text):
    return bool(re.search(MARKER, normalized(text), re.I))


def parse(text):
    """Scope both independent requests before compiling or loading any prices."""
    text = normalized(text)
    match = re.search(rf"(?:{MARKER})\s*[:：]?\s*({TICKER})[\s,、/]+({TICKER})(?![A-Za-z0-9.-])", text, re.I)
    require(match, "請在「跨市場比較」後列出一個美股和一個港股代號，再指定同一條因子公式。")
    symbols = [lab_data.normalize_symbol(k) for k in match.groups()]
    require(sum(k.endswith(".HK") for k in symbols)==1, "跨市場比較需要一個美股和一個港股代號。")
    components = []
    for symbol in symbols:
        question = text[:match.start()] + " " + symbol + " " + text[match.end():]
        spec, request, rules = lab_request.parse(question)
        require(spec["kind"]=="targets" and spec["symbols"]==[symbol] and "formula" in rules
                and not rules["iterate"] and not rules["local"] and rules["count"]==1,
                "跨市場比較只支援一次單股因子回測，請移除其他標的、模型和多輪研究條件。")
        require("currency" not in spec, "兩個市場各以當地貨幣獨立起算，請只寫起始金額或使用預設值。")
        components.append((dict(spec, kind="cross", symbols=symbols, interval=request["interval"]),
                           dict(request, symbols=symbols), rules))
    require(components[0]==components[1], "兩個市場的條件不一致。")
    return components[0]


def _split(files, names):
    if not files:
        return {}
    require(set(files)=={"csv_text"}, "跨市場比較僅接受一份同時包含兩個代號的股票 CSV。")
    rows = lab_data._csv_prices(files["csv_text"], names)
    parts = {}
    for symbol, records in rows.items():
        buf = StringIO(newline="")
        writer = csv.DictWriter(buf, fieldnames=list(records[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)
        parts[symbol] = buf.getvalue()
    return parts


def run(spec, request, rules, cutoff, audit, files=None, *, registry=None):
    names = spec["symbols"]
    require(spec["kind"]=="cross" and len(names)==2 and request["symbols"]==names
            and sum(k.endswith(".HK") for k in names)==1 and "currency" not in spec,
            "請分別指定美股和港股，分開計算。")
    require("formula" in rules and not rules.get("iterate") and not rules.get("local")
            and rules.get("count",1)==1, "只接受單次因子比較。")
    require(not request.get("end_date") or day(request["end_date"])<=day(cutoff), "結束日超過本題截止日。")
    parts = _split(files,names)
    warnings = ["兩個帳戶各以當地貨幣獨立起算，未換匯、合併資產或跨市場調撥資金。兩地交易日及收線時刻可能不同。"]
    legs = []
    for name in names:
        query = dict(request, symbols=[name], cutoff=cutoff)
        if parts:
            query.update(csv_text=parts[name], allow_download=False)
        bars, dataset = lab_data.load(query)
        currency = lab_data_sources.market(name)[1]
        require(dataset["currency"]==currency and list(bars)==[name], f"{name} 行情標的或貨幣不符。")
        single = dict(spec, symbols=[name], kind="targets", currency=currency)
        if registry and not name.endswith(".HK"):
            from .continuous import samples
            days=[r["date"][:10] for r in bars[name]]
            if days:
                root,job=registry
                samples.lab(root,"cross-"+job,[name],{"lab_explored":(min(days),max(days))})
        details = {}
        result = lab_loop.single(single, bars, rules, details)
        result["metrics"].update(lab_loop.stats(result))
        if "developer" in details:
            audit["developer"] = details["developer"]
        leg = dict(result, dataset=dataset, symbol=name)
        leg["revision_id"] = digest(leg)
        legs.append(leg)
        warnings.extend(f"{name} · {item}" for item in dataset.get("warnings",[]))
    for item in dict.fromkeys(w for leg in legs for w in leg["warnings"]):
        warnings.append(item)
    datasets = [leg["dataset"] for leg in legs]
    audit["dataset"] = dict(dataset_id=digest([d["dataset_id"] for d in datasets]), symbols=names,
                            interval=request["interval"], source="independent_markets", legs=datasets)
    audit.setdefault("warnings",[]).extend(warnings)
    header = "跨市場分帳比較"
    lines = ["### "+header, "", f"因子 {rules['formula']}。高於 {rules['entry']:g} 做多，不高於 {rules['exit']:g} 離場。"
             "各市場收線後判斷，於當地下一根開盤成交。",
             "", "| 代號 | 貨幣 | 當地期間 | 起始資金 | 期末淨值 | 扣成本回報 | 最大回撤 | 成交筆數 |",
             "|---|---|---|---:|---:|---:|---:|---:|"]
    for leg in legs:
        m = leg["metrics"]
        lines.append(f"| {leg['symbol']} | {leg['spec']['currency']} | {leg['start']} 至 {leg['end']} | "
                     f"{m['initial_cash']:,.2f} | {m['ending_nav']:,.2f} | {m['return_pct']:+.2f}% | "
                     f"{m['max_drawdown_pct']:.2f}% | {m['trade_count']} |")
    rates = legs[0]["spec"]
    lines.extend(("", f"兩個帳戶每邊均按 {rates['commission_bps']:g} bps 佣金及 {rates['slippage_bps']:g} bps 滑價計算。",
                  "", "\n\n".join(warnings)))
    result = dict(type="lab_cross", spec=spec, summary=header, markdown="\n".join(lines), legs=legs,
                  warnings=warnings, protocol={"accounts":"independent", "fx":False, "combined_nav":False},
                  execution_authorized=False, research_only=True)
    revision = digest(result)
    return dict(result, revision_id=revision, id="CROSS-"+revision[:20])
