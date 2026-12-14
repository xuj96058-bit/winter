"""Display verified calculations separately from the research model's interpretation."""
from __future__ import annotations

from early_winter.analyst_roster import ANALYST_PROFILES


def _pct(value):
    return f"{100*value:,.2f}%"


def _summary(kind, v, t):
    from early_winter import analyst_models
    if kind=="forecast":
        names={"eps":"EPS","revenue":t("營收","Revenue"),"gross_margin_pct":t("毛利率 %","Gross margin %")}
        return [v["symbol"]+" · "+v["target_period"]+" · "+v["currency"],
                t("明確申報的財務預測","Explicit fundamental forecast"),
                *[names[k]+f" {n:,.3f}" for k,n in v["predictions"].items()]]
    if kind=="sector":
        from early_winter.analyst_sector import MODELS, LABELS
        metric = {"bank":"net_income","insurance":"underwriting"}.get(v["sector"],"revenue")
        scenarios = v["scenarios"]
        parts = [v["symbol"]+" · "+v["period"]+" · "+t(MODELS[v["sector"]][0],v["sector"]),
                t("悲觀／基準／樂觀","Bear/base/bull")+" "+t(LABELS[metric],metric)+" "+v["currency"]+" "+
                " / ".join(f"{scenarios[k][metric]:,.2f}" for k in ("bear","base","bull")),
                t("只有基期金額已核對，其餘為假設。","Only the base is sourced. Drivers are assumed.")]
        if forecast:=v.get("projection"):
            parts.append(t("基準情境每年 EPS","Annual base EPS")+" "+
                         " / ".join(f"{r['eps']:,.2f}" for r in forecast["cases"]["base"]["years"]))
            parts.append(forecast["method"]+t(" 基期每股折現情境"," discounted scenarios per share")+" "+
                         " / ".join(f"{r['per_share']:,.2f}" if r['per_share'] is not None else "N/A"
                                    for r in (forecast["cases"][k] for k in ("bear","base","bull"))))
        return parts
    if kind in analyst_models.SCHEMAS:
        return [v["symbol"]+" · "+v["period"],*analyst_models.summary(kind,v,t)]
    if kind=="etf":
        inputs=v["inputs"]
        funds=", ".join(f"{w:g}% × {m:+g} → {r:+.2f}%" for w,m,r in
                        zip(inputs["weights_pct"],inputs["daily_multiples"],v["funds_pct"]))
        path=inputs["returns_pct"]
        moves=", ".join(f"{r:+g}%" for r in path[:10])
        if len(path)>10:
            moves+=f" … ({len(path)} "+t("日","days")+")"
        return [t("每日重設 ETF 假設情境","Daily reset ETF scenario"),
                t("期初權重 × 每日倍數 → 各基金累計回報","Opening weight × daily multiple → cumulative fund return")+" "+funds,
                t("指數每日回報","Daily index returns")+" "+moves,
                t("期初淨／總曝險","Initial net / gross exposure")+f" {v['net_pct']:.2f}% / {v['gross_pct']:.2f}%",
                t("指數／組合累計","Cumulative index / portfolio")+f" {v['index_pct']:.2f}% / {v['portfolio_pct']:.2f}%",
                t("同指數，每日達標，不調倉，現金零息，忽略費用。","One index, exact daily targets, no rebalancing, cash yield or costs.")]
    if kind=="portfolio":
        window = v["window"]
        parts=[t("歷史組合風險","Historical portfolio risk"),
               f"{window['start']} – {window['end']}",str(window["returns"])+t(" 個共同日回報"," matched daily returns"),
               t("固定權重，美元股票或 ETF，現金零息。","Constant weights, US stocks or ETFs, zero cash yield.")]
        symbols=v.get("symbols",{})
        weights=[symbols.get(p["evidence_id"],p["evidence_id"])+f" {p['weight_pct']:g}%" for p in v["positions"]]
        parts.append(", ".join([*weights,t("現金","Cash")+f" {v['cash_pct']:g}%"]))
        for level in (95,99):
            tail=(v["risk"] or {}).get("historical_"+str(level))
            if tail and tail.get("var_pct") is not None:
                parts.append(f"{level}% "+t("單日 VaR／ES","1-day VaR / ES")+
                             f" {tail['var_pct']:.3f}% / {tail['es_pct']:.3f}%")
            else:
                parts.append(f"{level}% "+t("樣本不足","insufficient observations"))
        for row in v["correlations"]:
            if row["pearson"] is not None:
                parts.append("ρ("+", ".join(row["ids"])+f") {row['pearson']:.3f}")
        for value,shocks in zip(v["stress_pct"],v["shocks"]):
            moves=", ".join(symbols.get(s["evidence_id"],s["evidence_id"])+f" {s['return_pct']:+g}%" for s in shocks)
            parts.append(t("假設衝擊","Shock")+" "+moves+f" → {value:+.2f}%")
        if "provider_history_truncated" in v["limitations"]:
            parts.append(t("供應商回傳的歷史序列有截斷。","Provider history truncated."))
        if "window_end_older_than_seven_days" in v["limitations"]:
            parts.append(t("最近共同交易日距截止日超過七天。","Last common session is over seven days old."))
        if v["limitations"]:
            parts.append(t("僅供有限樣本參考，缺失日不補值。","Limited sample. Missing dates are not filled."))
        return parts
    parts=[v["symbol"]+" "+v["currency"]+" "+(v["period"] or "")]
    if kind=="multiples":
        labels={"trailingPE":"P/E (TTM)", "forwardPE":"P/E (fwd)", "priceToBook":"P/B",
                "price_sales_fy":"P/S (FY)", "price_operating_revenue_fy":"P/Operating revenue (FY)",
                "ev_sales_fy":"EV/Sales (FY)", "ev_operating_revenue_fy":"EV/Operating revenue (FY)",
                "market_cap_net_income_fy":"P/E (FY)", "ev_ebitda_fy":"EV/EBITDA (FY)",
                "ev_normalized_ebitda_fy":"EV/Normalized EBITDA (FY)"}
        parts.extend(f"{labels[k]} {x:.2f}×" for k,x in v["multiples"].items() if k in labels)
    else:
        inputs=v["assumptions"]
        parts.append("WACC "+_pct(v["wacc"]))
        for key,tag in (("tax",("稅率","tax")),("rf",("無風險利率","risk-free rate")),
                        ("erp",("股權風險溢價","equity risk premium")),("debt_cost",("稅前債務成本","debt cost"))):
            if key in inputs:
                parts.append(t(*tag)+" "+_pct(inputs[key]))
        if "debt_weight" in v:
            parts.extend([t("股權成本","Cost of equity")+" "+_pct(v["cost_of_equity"]),
                          t("債務權重","Debt weight")+" "+_pct(v["debt_weight"])])
            parts.append(t("債務以帳面值近似。","Book debt proxy."))
        elif "wacc" in inputs:
            parts.append(t("WACC 為指定情境假設。","WACC is a supplied scenario assumption."))
    if kind=="dcf":
        parts.extend([t("基期 FCFF","Base FCFF")+f" {v['base_fcff']:,.2f}",
                      t("假設逐年增長","Annual growth assumptions")+" / ".join(_pct(x) for x in inputs["growth"]),
                      t("永續增長","Terminal growth")+" "+_pct(inputs["terminal_growth"]),
                      t("終值現值佔企業價值","PV of terminal value / EV")+" "+_pct(v["terminal_share"]),
                      t("DCF 情境每股","DCF per share scenario")+f" {v['per_share']:,.2f}"])
        grid=[x for line in v["sensitivity"]["per_share"] for x in line if x is not None]
        parts.append(t("折現率及永續增長各變動 ±1 個百分點時的有效情境範圍","Valid range at ±1 pp WACC and terminal growth")+
                     f" {min(grid):,.2f} – {max(grid):,.2f}")
        if v["terminal_share"]>.75:
            parts.append(t("終值佔比高，估值對長期假設敏感。","High terminal value dependence."))
        parts.append(t("情境試算，尚未調整少數股權及非營運資產。","Scenario excludes minority interest and nonoperating asset adjustments."))
    if any("currency is assumed" in s for s in v["warnings"]):
        parts.append(t("財報幣別為明示假設，須核對。","Verify the assumed statement currency."))
    if any("old." in s for s in v["warnings"]):
        parts.append(t("包含較舊資料，僅供歷史分析。","Includes stale observations, historical use only."))
    return parts


def section(records,t,*,local=False):
    lines=[]
    for entry in records:
        try:
            label = t("本機試算","Local calculation") if local else (
                "A1" if entry["actor"]=="A1" else ANALYST_PROFILES[entry["actor"]]["name"])
            refs=" ".join("["+x+"]" for x in entry["evidence_ids"])
            parts = _summary(entry["kind"],entry["values"],t)
            lines.append(f"- **{label}**　"+" · ".join(parts)+"　"+refs+" `"+entry["calculation_id"]+"`")
        except (TypeError,ValueError,KeyError,IndexError,ArithmeticError):
            continue
    if lines:
        return t("### 金融計算與假設","### Financial calculations and assumptions")+"\n\n"+"\n".join(lines)
    return ""


def quality_section(audits,t):
    flags={
        "scenario_drivers":t("行業情境假設需覆核","Review sector assumptions"),
        "terminal_dependency":t("終值現值佔比超過 75%","Terminal value exceeds 75% of EV"),
        "thin_discount_spread":t("折現率與永續增長率相差不足 2 個百分點","Discount spread below 2 pp"),
        "aggressive_growth":t("增長假設需要覆核","Review growth inputs"),
        "funding_gap":t("存在未融資現金缺口","Unfunded cash shortfall"),
        "assumed_segments":t("分部按情境拆分","Segment split is hypothetical"),
        "sample_limits":t("行情樣本受限","Limited price history"),
        "small_tail":t("99% 尾部少於 5 個等效樣本","Fewer than 5 effective observations in the 99% tail"),
        "no_matched_claim":t("未辨認到可直接核對的數字","No directly comparable metric in prose"),
        "peer_evidence_needed":t("同業結論需另查證","Peer claims need corroboration")}
    lines=[]
    for label,a in audits.items():
        actor=a.get("actor")
        name="A1" if actor=="A1" else ANALYST_PROFILES.get(actor,{}).get("name")
        if not name:
            continue
        tag={"checked":t("數值吻合","Matched"),"review":t("需覆核","Review"),
             "blocked":t("未採用","Withheld")}.get(a.get("status"))
        notes=[flags.get(x,t("有指標需查證","Verify additional metrics")) for x in a.get("warnings",[])]
        if a.get("errors"):
            notes.append(t("指標、單位、來源或結論未通過核對","Metric, unit, source or interpretation failed validation"))
        if label!="A1":
            name=label+" · "+name
        lines.append(" · ".join(["- **"+name+"**",tag,t("已對照數值","Matched figures")+" "+str(a["checked"]),*dict.fromkeys(notes)]))
    return (t("### 研究品質覆核","### Research checks")+"\n\n"+"\n".join(lines)+"\n\n"+
            t("只核對可辨認的指標與計算紀錄。仍須審閱假設、論據及預測。",
              "Only recognized figures were reconciled. Assumptions, arguments and forecasts still require review."))
