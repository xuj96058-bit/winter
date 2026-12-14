"""One-year sector sensitivities. E-IDs establish the base, drivers are assumptions.

Rates are fractions unless suffixed _pct. No implied target price, signal or capital
allocation. The standalone calculator uses the same engine as calculate_finance.
"""
from __future__ import annotations

import math
import re

from .analyst_valuation import _Inputs

VERSION = "sector-driver-v1"
CASES = ("bear", "base", "bull")
# Each policy is (Chinese name, disclosure caveat, key: three illustrative inputs).
# The templates never serve as fallbacks when a submitted scenario is incomplete.
MODELS = {
    "semis": ("半導體", "銷量與售價分開變動。庫存天數按情境銷貨成本計算，未估製程良率或訂單取消。",
              dict(volume_growth=[-.10,.08,.18], asp_growth=[-.12,0,.07],
                   gross_margin=[.40,.50,.55], inventory_days=[130,90,70], capex_rate=[.20,.16,.14])),
    "saas": ("軟件 SaaS", "以假設期初 ARR／基期營收和年內均勻簽約估算訂閱收入。ARR 與確認收入分列。",
             dict(arr_to_sales=[1,1,1], nrr=[.90,1.06,1.16], new_arr_rate=[.05,.12,.20],
                  services_rate=[.02,.04,.06], gross_margin=[.67,.75,.80], fcf_margin=[-.05,.10,.20])),
    "bank": ("銀行", "基期為總資產。生息資產、貸款與費用率按平均資產估算，CET1 為靜態資本壓力試算。",
             dict(asset_growth=[-.04,.03,.07], earning_share=[.84,.87,.90], nim=[.018,.025,.031],
                  loan_share=[.6,.6,.6], credit_cost=[.018,.008,.004], fee_rate=[.006,.007,.008],
                  opex_rate=[.016,.015,.014], tax=[.2,.2,.2], equity_share=[.09,.09,.09],
                  opening_cet1_to_assets=[.075,.075,.075], rwa_share=[.65,.6,.58],
                  payout=[.3,.3,.3])),
    "reit": ("REIT", "將基期收入視為租金。資產淨值只含租賃資產及假設淨負債，AFFO 為簡化代理。",
             dict(opening_occupancy=[.93,.93,.93], occupancy=[.82,.93,.97], rent_growth=[-.05,.02,.05],
                  noi_margin=[.55,.65,.72], cap_rate=[.075,.06,.05], net_debt_to_sales=[4,4,4],
                  interest_rate=[.06,.05,.04], recurring_capex_rate=[.12,.08,.06])),
    "insurance": ("財產及意外保險", "以收入估算已賺保費，未處理再保或準備金重估，不適用於壽險。",
                  dict(premium_share=[.9,.9,.9], premium_growth=[-.04,.05,.12],
                       loss_ratio=[.83,.67,.58], expense_ratio=[.29,.26,.24],
                       float_to_premium=[1.5,1.5,1.5], yield_rate=[.02,.035,.045])),
    "retail": ("消費零售", "假設新店平均生產力與現有門店相同，未估門店蠶食效應。",
               dict(store_growth=[-.05,.03,.08], traffic_growth=[-.07,.01,.05],
                    ticket_growth=[-.02,.03,.05], gross_margin=[.24,.31,.35], inventory_days=[80,55,40])),
    "energy": ("能源及原材料", "簡化為單一商品，成本按基期收入換算。未估套保或運輸差價。",
               dict(output_growth=[-.08,.02,.06], commodity_growth=[-.25,0,.20],
                    unit_cost_to_old_price=[.65,.55,.48], sustaining_capex=[.18,.15,.12])),
    "pharma": ("醫療製藥", "專利到期銷售侵蝕與單一候選藥的概率加權收入。未估臨床階段間相依性。",
               dict(expiring_share=[.25,.25,.25], erosion=[.8,.6,.4], other_growth=[0,.05,.10],
                    approval_probability=[.1,.4,.7], launch_to_sales=[.2,.2,.2], rd_share=[.28,.23,.20])),
}
LABELS = {
    "volume_growth":"銷量增長", "asp_growth":"平均售價增長", "gross_margin":"毛利率", "inventory_days":"庫存天數",
    "capex_rate":"資本支出率", "arr_to_sales":"期初 ARR／營收", "nrr":"淨收入留存率", "new_arr_rate":"新增 ARR／期初 ARR",
    "services_rate":"服務收入／基期營收", "fcf_margin":"自由現金流率", "asset_growth":"資產增長",
    "earning_share":"生息資產佔比", "nim":"淨息差", "loan_share":"貸款佔比", "credit_cost":"貸款信用成本率",
    "fee_rate":"費用收入／資產", "opex_rate":"營運支出／資產", "tax":"稅率", "equity_share":"權益／資產",
    "opening_cet1_to_assets":"期初 CET1／總資產", "rwa_share":"風險加權資產佔比", "payout":"派息率",
    "opening_occupancy":"基期出租率", "occupancy":"出租率", "rent_growth":"租金增長", "noi_margin":"淨營運收入率",
    "cap_rate":"資本化率", "net_debt_to_sales":"淨債務／基期營收", "interest_rate":"利率", "recurring_capex_rate":"維護支出率",
    "premium_share":"保費收入佔比", "premium_growth":"保費增長", "loss_ratio":"賠付率", "expense_ratio":"費用率",
    "float_to_premium":"浮存金／已賺保費", "yield_rate":"投資收益率", "store_growth":"門店增長", "traffic_growth":"客流增長",
    "ticket_growth":"客單價增長", "output_growth":"產量增長", "commodity_growth":"商品價格增長",
    "unit_cost_to_old_price":"單位成本／基期售價", "sustaining_capex":"維持性支出率", "expiring_share":"專利到期營收比重",
    "erosion":"到期品銷售跌幅", "other_growth":"其他收入增長", "approval_probability":"獲批機率",
    "launch_to_sales":"上市收入／基期營收", "rd_share":"研發費率",
    "revenue":"營收", "gross_profit":"毛利", "gross_margin_pct":"毛利率 %", "inventory":"存貨", "capex":"資本支出",
    "closing_arr":"期末 ARR", "fcf_proxy":"自由現金流估算", "net_interest":"淨利息收入", "provision":"信貸撥備",
    "net_income":"淨利潤", "roe_pct":"ROE %", "cet1_pct":"CET1 比率 %", "noi":"淨營運收入", "nav_proxy":"估算 NAV",
    "affo_proxy":"估算 AFFO", "earned_premium":"已賺保費", "combined_ratio_pct":"綜合成本率 %", "underwriting":"承保利潤",
    "pretax_proxy":"估算稅前盈利", "margin_after_capex":"扣維持開支後貢獻", "pipeline":"風險調整新藥收入", "rd":"研發費用",
}


def schema():
    return ('{"symbol":"AAA","profile":"E1","income":"E2","period":"2025-12-31","currency":"USD",'
            '"sector":"semis","drivers":{"volume_growth":[-0.1,0,0.1], "asp_growth":[-0.1,0,0.1],'
            '"gross_margin":[0.3,0.4,0.5],"inventory_days":[120,90,60],"capex_rate":[0.2,0.2,0.2]}} '
            'Annual Yahoo total revenue except bank (replace income with balance E ID for Total Assets). '
            'Each driver [bear,base,bull] in fractions, ratios or days. Explicit scenario assumptions only. '
            'For 2-10y equity scenarios add income (incl. bank), Diluted Average Shares required, '
            'and "projection":{"years":3,"cost_of_equity":0.10,"exit_multiple":15,"expense_rate":0.2,'
            '"tax":0.21,"payout":0.25}. Bank P/B omits expense_rate,tax,payout. REIT P/AFFO uses '
            'depreciation / sales as expense_rate. Others P/E, additional pre-tax expense / sales '
            '(insurance / premiums), excluding modeled costs. Only P&C. Full required keys by sector: ' +
            ' | '.join(k+' '+','.join(v[2]) for k,v in MODELS.items()))


def _valid(key, value):
    if type(value) not in (int,float) or not math.isfinite(value):
        return False
    if key.endswith("_growth"):
        return -1 < value <= 10
    if key in ("equity_share","rwa_share","opening_occupancy","cap_rate"):
        return 0 < value <= 1
    if key in ("gross_margin","fcf_margin","noi_margin","nim"):
        return -1 <= value <= 1
    if key in ("nrr","arr_to_sales","new_arr_rate","float_to_premium","net_debt_to_sales",
               "unit_cost_to_old_price","loss_ratio","expense_ratio","launch_to_sales"):
        return 0 <= value <= 100
    return 0 <= value <= (3650 if key=="inventory_days" else 1)


def _case(sector, initial, d):
    if sector in ("semis", "retail"):
        scale = ((1+d["volume_growth"])*(1+d["asp_growth"]) if sector=="semis" else
                 (1+d["store_growth"])*(1+d["traffic_growth"])*(1+d["ticket_growth"]))
        revenue = initial*scale
        result = dict(revenue=revenue, gross_profit=revenue*d["gross_margin"],
                      gross_margin_pct=100*d["gross_margin"],
                      inventory=revenue*(1-d["gross_margin"])*d["inventory_days"]/365)
        if sector=="semis":
            result["capex"] = revenue*d["capex_rate"]
        return result
    if sector=="saas":
        start = initial*d["arr_to_sales"]
        close = start*(d["nrr"]+d["new_arr_rate"])
        revenue = (start+close)/2 + initial*d["services_rate"]
        return dict(revenue=revenue, closing_arr=close, gross_profit=revenue*d["gross_margin"],
                    gross_margin_pct=100*d["gross_margin"], fcf_proxy=revenue*d["fcf_margin"])
    if sector=="bank":
        if d["loan_share"] > d["earning_share"] or d["opening_cet1_to_assets"] > d["equity_share"]:
            raise ValueError("bank_inconsistent_shares")
        end = initial*(1+d["asset_growth"])
        average = (initial+end)/2
        nii = average*d["earning_share"]*d["nim"]
        provision = average*d["loan_share"]*d["credit_cost"]
        pre = nii-provision + average*(d["fee_rate"]-d["opex_rate"])
        net = pre-max(pre,0)*d["tax"]
        capital = initial*d["opening_cet1_to_assets"]+net-max(net,0)*d["payout"]
        return dict(net_interest=nii, provision=provision, net_income=net,
                    roe_pct=100*net/(average*d["equity_share"]), cet1_pct=100*capital/(end*d["rwa_share"]))
    if sector=="reit":
        revenue = initial*d["occupancy"]/d["opening_occupancy"]*(1+d["rent_growth"])
        noi, debt = revenue*d["noi_margin"], initial*d["net_debt_to_sales"]
        return dict(revenue=revenue, noi=noi, nav_proxy=noi/d["cap_rate"]-debt,
                    affo_proxy=noi-debt*d["interest_rate"]-revenue*d["recurring_capex_rate"])
    if sector=="insurance":
        premium = initial*d["premium_share"]*(1+d["premium_growth"])
        ratio = d["loss_ratio"]+d["expense_ratio"]
        return dict(earned_premium=premium, combined_ratio_pct=100*ratio, underwriting=premium*(1-ratio),
                    pretax_proxy=premium*(1-ratio+d["float_to_premium"]*d["yield_rate"]))
    if sector=="energy":
        volume = initial*(1+d["output_growth"])
        revenue = volume*(1+d["commodity_growth"])
        return dict(revenue=revenue, margin_after_capex=revenue*(1-d["sustaining_capex"])-volume*d["unit_cost_to_old_price"])
    pipeline = initial*d["approval_probability"]*d["launch_to_sales"]
    sales = initial*(d["expiring_share"]*(1-d["erosion"])+(1-d["expiring_share"])*(1+d["other_growth"]))+pipeline
    return dict(revenue=sales, pipeline=pipeline, rd=sales*d["rd_share"])


def scenarios(sector, initial, drivers):
    if sector not in MODELS or type(initial) not in (int,float) or not 0 < initial <= 1e20:
        raise ValueError("invalid_anchor_or_sector")
    if not isinstance(drivers,dict) or set(drivers) != set(MODELS[sector][2]):
        raise ValueError("missing_or_extra_driver")
    for key, values in drivers.items():
        if type(values) is not list or len(values)!=3 or not all(_valid(key,v) for v in values):
            raise ValueError("invalid_driver_"+key)
    result = {case: _case(sector,initial,{k:v[i] for k,v in drivers.items()}) for i,case in enumerate(CASES)}
    if not all(math.isfinite(v) for case in result.values() for v in case.values()):
        raise ValueError("invalid_scenario_numeric")
    return result


_INDUSTRIES = dict(semis="semiconductor", saas="software", bank=r"\bbanks?\b", reit="reit",
                   insurance="insurance.*(property|casualty)", retail="retail|stores|apparel",
                   energy="oil|gas|coal|metal|mining|gold|steel|copper|aluminum|uranium|silver",
                   pharma="biotech|drug|pharma")


def calculate(spec, evidence, cutoff):
    sector = spec["sector"]
    role = "balance" if sector=="bank" else "income"
    fields = {"symbol","profile","period","currency",role,"sector","drivers"}
    if "projection" in spec:
        fields.update({"projection","income"})
    if sector not in MODELS or set(spec)!=fields:
        raise ValueError("invalid_sector_spec")
    source = _Inputs(spec,evidence,cutoff)
    if source.currency != spec["currency"] or not source.period:
        raise ValueError("sector_currency_or_period")
    industry = str(source.profile.get("industry",""))
    if not re.search(_INDUSTRIES[sector],industry,re.I):
        raise ValueError("sector_unconfirmed_or_mismatch")
    field = "Total Assets" if sector=="bank" else "Total Revenue"
    initial = float(source.line(role,field))
    values = scenarios(sector,initial,spec["drivers"])
    extra = {}
    if "projection" in spec:
        from .analyst_sector_projection import project
        shares = float(source.line("income","Diluted Average Shares",unit="shares"))
        extra["projection"] = project(sector,initial,shares,spec["drivers"],source.period,spec["projection"])
        source.warnings.append("Fiscal-base scenario only. Flat diluted shares. No valuation where exit basis or capital fails.")
    return dict(status="limited", symbol=source.symbol, period=source.period, currency=source.currency,**extra,
                evidence_ids=list(source.ids.values()), model_version=VERSION, sector=sector,
                anchor=field, initial=initial, drivers=spec["drivers"], scenarios=values,
                warnings=[*source.warnings, "Only the annual base is evidenced. Drivers are hypothetical.",
                          MODELS[sector][1]])
