"""Cross-sectional state review. The only account data read are already signed attachments."""
from __future__ import annotations

from collections import Counter
import math
import pandas as pd

from ..alpha_lab import protocol, service, study as alpha
from ..phase11 import archive, contract, experiments as ex, filings, portfolio
from . import design, intervals


def cross_check(rows, reference):
    if len(rows)!=len(reference) or not rows:
        raise ValueError("原始市場狀態缺漏。")
    for original,current in zip(reference,rows):
        if any(original[k]!=current[k] for k in original):
            raise ValueError("成員、行業或風險時鐘不同。")


def inputs(parent,source,win,cal,names,tick):
    cfg={**source["config"],"extras":[]}
    root=service.market_root()
    panel,meta=alpha._panel(root,names,cal,cfg,win["protected_from"],win["snapshot"],tick)
    fields=["day","symbol","close","member"]
    panel=panel[fields]
    original=parent["original"]
    if (any(meta[k]!=original[k] for k in ("version","requested_symbols","member_symbols","member_rows",
             "priced_member_rows","missing_member_prices","warmup_start","sessions","start","end"))
        or any(meta["tables"][t]!=original["tables"][t] for t in ("us_history","us_universe"))
        or not pd.MultiIndex.from_product([pd.DatetimeIndex(cal),names]).equals(pd.MultiIndex.from_frame(panel[["day","symbol"]]))):
        raise ValueError("簡化資料與原始市場面板不符。")
    # Reuse the approved scope. The financial fields are not passed into the signal calculation.
    facts,receipt=filings.build(root,names,cal,pack=contract.pack(),tick=tick)
    if protocol.digest(receipt)!=protocol.digest(parent["filings"]):
        raise ValueError("核實行業及申報收據有變。")
    return panel,facts[["day","symbol","sector"]]


def coverage(panel,facts,parent,tick):
    from ..phase11.study import _surface
    days=parent["days"]
    states=portfolio.prepare(panel)
    groups=ex.sectors_by_day(facts,days)
    snapshot=_surface(states,groups,days)
    cross_check(snapshot["daily"],parent["markets"]["daily"])
    if snapshot!=parent["markets"]:
        raise ValueError("原始市場可用日與基準覆蓋未能重現。")
    evidence=intervals.analyse(panel,states,days,tick)
    if evidence["original_counts"]!=snapshot["counts"]:
        raise ValueError("原有分組被改動。")
    industry,risk=Counter(),Counter()
    both=all_industry=all_risk=0
    for day in days:
        stock=states[day]["stocks"]
        sector_missing=set(stock)-groups[day].keys()
        missing_risk={s for s,r in stock.items() if r["beta"] is None or r["vol"] is None}
        industry.update(sorted(sector_missing))
        risk.update(sorted(missing_risk))
        all_industry+=int(not sector_missing)
        all_risk+=int(not missing_risk)
        both+=int(len(stock)>=5 and not sector_missing and not missing_risk)
    evidence["universe"]=dict(full_days=both,classified_days=all_industry,estimated_days=all_risk,
                       subset_days=snapshot["usable_subset"],missing_sector_by_stock=dict(industry),
                       missing_risk_by_stock=dict(risk))
    return evidence


def regroup(parent,clock,request,tick,progress):
    states={r["day"]:{"day":r["day"],"regime":r["regime"]} for r in clock["daily"]}
    pairs={a+"-"+b for a,b in request["pairs"]}
    result={}
    for step,case in enumerate(request["conditions"]):
        progress(.29+.16*step,"逐筆核對原帳戶，僅重分收市狀態 · "+case)
        accounts={}
        for arm in ex.ARMS:
            tick()
            record=archive.read(parent,case+"_"+arm.replace("/","_"))
            if any(parent["accounts"][case][arm][field]!=record["summary"][field]
                   for field in ("fees","fills","matched","first_gap","cost","cash","execution_authorized")):
                raise ValueError("舊帳戶銜接不完整。")
            accounts[arm]={k:record[k] for k in ("daily","summary","orders","closed","events","targets")}
        rows=ex.contrasts(states,parent["days"],accounts,tick)
        if set(rows["pairs"])!=pairs or rows["selection_allowed"] or rows["execution_authorized"]:
            raise ValueError("市況比較超出登記範圍。")
        res={}
        keep=("days","mean_net_diff","hac_se","sufficient","win_rate","mean_cost_diff","mean_turnover_diff",
              "mean_gross_diff","positive_years","negative_years")
        for name,v in rows["pairs"].items():
            prior=parent["comparisons"][case][name]
            if any(v[k]!=prior[k] for k in ("overall","first_gap","complete","days")):
                raise ValueError("重新分組改動了整期結果。")
            cells=v["by_regime"]
            if set(cells)!=set(request["regimes"]) or sum(a["days"] for a in cells.values())!=v["days"]:
                raise ValueError("配對日期遺失。")
            if v["days"]:
                weighted=math.fsum((m["mean_net_diff"] or 0.)*m["days"] for m in cells.values())/v["days"]
                if not math.isclose(weighted,v["overall"]["mean_net_diff"],abs_tol=1.e-12):
                    raise ArithmeticError("狀態加權差額無法核對。")
            res[name]=dict(days=v["days"],complete=v["complete"],first_gap=v["first_gap"],
                       cash_only=[arm for arm in (v["left"],v["right"]) if parent["accounts"][case][arm]["no_exposure"]],
                       by_regime={key:{k:m[k] for k in keep} for key,m in cells.items()})
        result[case]=res
        del accounts,record
    return result


def execute(rid,signed,digest,request,parent,source,win,tick,progress):
    progress(.04,"核對已見樣本及保留組邊界。")
    cal,names,boundary=contract.reserve(rid,source,win)
    if boundary!=parent["boundary"] or boundary["witness_quotes"] or len(names)!=win["count"]:
        raise ValueError("研究樣本邊界已變更。")
    progress(.09,"重建原始市況、行業資料和價量缺口。")
    panel,facts=inputs(parent,source,win,cal,names,tick)
    progress(.23,"檢查缺少個股回報時能否唯一判定典型股票的市況。")
    clock=coverage(panel,facts,parent,tick)
    result=regroup(parent,clock,request,tick,progress)
    progress(.96,"確認沒有改動模型、權重與任何一筆成交。")
    return dict(id=rid,**design.sealed(signed["window"],parent),boundary=boundary,clock=clock,comparisons=result,
        config=source["config"],protocol_hash=digest,days=parent["days"],
        gate=dict(passed=False,selection_permitted=False,independent_test=False,p_value=None,
                  prior=signed["prior_trials"],new_trials=design.TRIALS,trials=signed["prior_trials"]+design.TRIALS),
        trace=dict(source_signature=parent["signature"],attachment_hash=protocol.digest(parent["attachments"]),
                  original_untouched=True,cases=list(ex.CASES),accounts_per_case=len(ex.ARMS)),
        verdict="已核對市況缺口及典型股票的狀態。只作事後診斷，未更改原有回報，不能挑選策略或下單。")
