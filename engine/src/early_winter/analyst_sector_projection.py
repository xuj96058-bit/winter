"""Explicit annual earning bridges and discounted equity exit scenarios.

All prices here are conditional on stated assumptions. No price targets or trading hooks.
"""
from calendar import monthrange
from datetime import date
from math import isfinite

from .analyst_sector import _case, scenarios, CASES

VERSION = "sector-earnings-1"
METHODS = {
    "semis": ("P/E","毛利扣除營運費用及利息",.26,16.0),
    "saas": ("P/E","訂閱及服務毛利扣除研發、銷售及利息",.60,22.0),
    "bank": ("P/B","由期初權益加留存盈利推算期末賬面值，稅率和派息率沿用銀行情境",0.,1.1),
    "reit": ("P/AFFO","淨營運收入扣利息及折舊估算盈利，估值使用維護支出後 AFFO",.18,14.0),
    "insurance": ("P/E","承保損益加浮存金收益，扣除其他稅前費用",.01,12.0),
    "retail": ("P/E","門店毛利扣除租賃、人事、利息及其他支出",.23,14.0),
    "energy": ("P/E","商品收入扣生產成本、折舊及其他開支，維持性資本支出另列",.16,9.0),
    "pharma": ("P/E","現有及風險調整新藥收入扣研發、製造及銷售等成本",.51,16.0),
}


def fiscal_next(period,years=1):
    d=date.fromisoformat(period)
    y=d.year+years
    return date(y,d.month,min(d.day,monthrange(y,d.month)[1])).isoformat()


def _bounded(v,lo,hi):
    return type(v) in (int,float) and isfinite(v) and lo<=v<=hi


def sensitivity(projection):
    """Reprice one fixed operating path. No inference from market multiples."""
    policy=projection["policy"]
    cost,multiple=policy["cost_of_equity"],policy["exit_multiple"]
    rates=[x for x in (cost-.01,cost,cost+.01) if .0001<=x<=1]
    multiples=[x for x in (multiple*.8,multiple,multiple*1.2) if .01<=x<=200]
    base=projection["cases"]["base"]
    years=base["years"]
    grid=[]
    for rate in rates:
        dividends=sum(y["dps"]/(1+rate)**n for n,y in enumerate(years,1))
        for exit_multiple in multiples:
            pv_exit=years[-1]["exit_basis"]*exit_multiple/projection["shares"]/(1+rate)**len(years)
            valid=base["status"]=="conditional"
            price=dividends+pv_exit if valid else None
            grid.append(dict(cost_of_equity=rate,exit_multiple=exit_multiple,per_share=price,
                     terminal_share=pv_exit/price if price else None,central=(rate==cost and exit_multiple==multiple)))
    return grid


def project(sector,anchor,shares,drivers,period,policy):
    """Hold growth rates fixed. Roll the business state, not the reported ratios."""
    first = scenarios(sector,anchor,drivers)
    if not _bounded(shares,1e-9,1e20) or type(policy) is not dict:
        raise ValueError("invalid_shares_or_policy")
    keys = {"years","cost_of_equity","exit_multiple"}
    if sector!="bank":
        keys.update({"expense_rate","tax","payout"})
    if set(policy)!=keys or type(policy["years"]) is not int or not 2<=policy["years"]<=10:
        raise ValueError("invalid_projection_parameters")
    if not (_bounded(policy["cost_of_equity"],.0001,1) and _bounded(policy["exit_multiple"],.01,200)
            and all(_bounded(policy[k],0,1) for k in keys-{"years","cost_of_equity","exit_multiple"})):
        raise ValueError("invalid_valuation_rate")
    method = METHODS[sector][0]
    discount = policy["cost_of_equity"]
    result = {}
    for i,case in enumerate(CASES):
        d = {k:v[i] for k,v in drivers.items()}
        tax = d["tax"] if sector=="bank" else policy["tax"]
        payout = d["payout"] if sector=="bank" else policy["payout"]
        burden = policy.get("expense_rate",0)
        capital = anchor*d.get("opening_cet1_to_assets",0)
        equity = anchor*d.get("equity_share",0)
        debt = anchor*d.get("net_debt_to_sales",0)
        opening = anchor
        years = []
        for n in range(1,policy["years"]+1):
            y = dict(first[case]) if n==1 else _case(sector,opening,d)
            if sector=="bank":
                closing = opening*(1+d["asset_growth"])
                net = y["net_income"]
                dividend = max(net,0)*payout
                new_equity = equity+net-dividend
                capital += net-dividend
                y.update(assets=closing,book_value=new_equity,
                         roe_pct=200*net/(equity+new_equity) if equity>0 and new_equity>0 else None,
                         cet1_pct=100*capital/(closing*d["rwa_share"]))
                equity = new_equity
                basis = equity
            else:
                if sector=="insurance":
                    closing = y["earned_premium"]
                    pretax = y["pretax_proxy"]-closing*burden
                    d["premium_share"] = 1
                else:
                    closing = y["revenue"]
                    if sector=="reit":
                        pretax = y["noi"]-debt*d["interest_rate"]-closing*burden
                        # Constant occupancy after year one. Debt remains nominally fixed.
                        d.update(opening_occupancy=1,occupancy=1,net_debt_to_sales=debt/closing if closing else 0)
                        y.update(nav_proxy=y["noi"]/d["cap_rate"]-debt,
                                 affo_proxy=y["noi"]-debt*d["interest_rate"]-closing*d["recurring_capex_rate"])
                    elif sector=="energy":
                        pretax = y["margin_after_capex"]+closing*(d["sustaining_capex"]-burden)
                    elif sector=="pharma":
                        pretax = closing*(1-burden)-y["rd"]
                        # No repeat credit for the same launch or repeated expiry shock.
                        d.update(expiring_share=0,launch_to_sales=0)
                    else:
                        pretax = y["gross_profit"]-closing*burden
                        if sector=="saas":
                            d["arr_to_sales"]=y["closing_arr"]/closing if closing else 0
                net = pretax-max(0,pretax)*tax
                basis = y["affo_proxy"] if sector=="reit" else net
                dividend = max(0,basis)*payout
                y.update(pretax=pretax)
            y.update(period=fiscal_next(period,n),net_income=net,eps=net/shares,
                     dividend=dividend,dps=dividend/shares,exit_basis=basis)
            if not all(_bounded(v,-1e26,1e26) for k,v in y.items() if k!="period" and v is not None):
                raise ValueError("projection_not_finite")
            years.append(y)
            opening = closing
        pv_income = sum(y["dps"]/(1+discount)**n for n,y in enumerate(years,1))
        supported = basis>0 and (sector!="bank" or all(y["book_value"]>0 and y["cet1_pct"]>0 for y in years))
        pv_exit = basis*policy["exit_multiple"]/shares/(1+discount)**len(years) if supported else None
        result[case] = dict(years=years,pv_dividends=pv_income,pv_exit=pv_exit,
                            per_share=pv_income+pv_exit if supported else None,
                            status="conditional" if supported else "invalid_exit_or_capital")
    return dict(version=VERSION,method=method,shares=shares,policy=dict(policy),cases=result,
                basis="Base fiscal close. Flat operating rates, fixed diluted shares. Discounted dividends plus exit multiple. No new equity or loss tax credits.")
