"""Supplemental account evidence, separate from forecasts, targets and releases."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
import math

import numpy as np
import pandas as pd

from .. import quant_statistics as statistics
from ..quant_science import audit, evidence
from .portfolio_regimes import PAIRS, _close, _prefix
from .portfolio_risk import finite


PRIMARY, CONTROL = "X/regime", "X/risk"
FAMILY = (PRIMARY, *sorted({key for pair in PAIRS for key in pair}-{PRIMARY}))
ALLOCATION = ("X/fixed","X/buffer","X/risk","X/regime","X/adjusted")
OPEN_FIELDS = ("window_open","window_vwap","window_twap","bar_close")
OPEN_LIMIT_BPS = 10.
KEYS = ("dsr","hac","lo","psr","gmv","invvol","underwater","shortfall",
        "benford","pbo","es","scenarios","kelly","bootstrap")
UNAVAILABLE = {
    "gmv":"缺少同日全體個股收盤矩陣與獨立求解核對，帳戶權益不能代替股票協方差。",
    "shortfall":"每日帳本沒有可對齊的六根連續五分鐘成交量及典型價，無法按原規格核對 VWAP、TWAP 及執行落差。",
    "benford":"缺少原股票池成交量分布。模擬成交股數不代表市場成交量。",
    "scenarios":"沒有同一批事前凍結的人工市場路徑與模型重播，成交成本情境不能代替人工行情。"}


def _kelly(report, dates):
    """Recombine partial closes and corporate successors by original purchase lot."""
    basis = defaultdict(float)
    paid = defaultdict(float)
    profit = defaultdict(float)
    dates = set(dates)
    for order in report["orders"]:
        if order["day"] in dates and order["filled"]>0:
            basis[order["symbol"],order["day"]] += order["notional"]+order["cost"]
    for part in report["closed"]:
        if part["exit_day"] not in dates:
            continue
        key = part["origin"],part["entry_day"]
        if (key not in basis or part["exit_day"] < part["entry_day"]
                or not all(finite(part.get(k)) for k in ("paid","profit","proceeds","income"))
                or part["paid"]<=0
                or not _close(part["profit"],part["proceeds"]+part["income"]-part["paid"])):
            raise ValueError("未能核對原始建倉與分批出場損益。")
        paid[key] += part["paid"]
        profit[key] += part["profit"]
        if paid[key]>basis[key] and not _close(paid[key],basis[key]):
            raise ValueError("分批出場本金超出原建倉成本。")
    closed = [profit[k] for k in paid if _close(paid[k],basis[k])]
    if report["summary"]["matched"] and len(dates)==report["summary"]["days"] and len(closed)!=len(basis):
        raise ValueError("已結清帳戶的每筆原建倉本金未能完整核對。")
    wins,losses = [x for x in closed if x>0],[x for x in closed if x<0]
    item = dict(closed_lots=len(closed),incomplete_lots=len(basis)-len(closed),wins=len(wins),
                losses=len(losses),ties=len(closed)-len(wins)-len(losses),quarter_kelly=None)
    if len(closed)>=30 and wins and losses:
        odds = -(math.fsum(wins)/len(wins))/(math.fsum(losses)/len(losses))
        p = len(wins)/len(closed)
        item.update(odds=odds,quarter_kelly=round(.25*(p-(1-p)/odds),6))
    return item


def _distinct(frame):
    """Use visible, aligned paths only for the retrospective dispersion diagnostic."""
    keep, excluded = [],{}
    for name,x in frame.items():
        if len(x)<2 or x.std(ddof=1)<=1e-12:
            excluded[name] = "zero_variance"
        elif any(x.equals(frame[other]) for other in keep):
            excluded[name] = "duplicate"
        else:
            keep.append(name)
    return frame[keep],excluded


def _family_cards(frame,trials,put,tick,complete):
    table,excluded = _distinct(frame)
    n = len(table)
    total = trials if type(trials) is int and trials>=0 else None
    detail = dict(paths=list(table.columns),excluded=excluded,registered_trials=total,
                  visible_only=True,complete_accounts=complete)
    def show(key,active,reason,value=None):
        put(key,active,reason,value,n=n,extra=detail)
    dsr = None
    if n<252 or PRIMARY not in table or table.shape[1]<2:
        for key in ("dsr","pbo"):
            show(key,False,"需至少 252 個共同交易日，以及包含主帳戶的兩條不同且有波動的費後路徑。")
    else:
        values = table.to_numpy(dtype=float)
        if type(trials) is not int or trials<len(FAMILY):
            show("dsr",False,"缺少完整歷史嘗試次數，或次數少於預定帳戶數。")
        else:
            try:
                dsr = statistics._dsr(table[PRIMARY].to_numpy(),statistics._scores(values),trials)
                if trials != table.shape[1] or not complete:
                    put("dsr",False,"缺少歷史其餘嘗試的獨立路徑或帳戶未結清。條件估算僅將全部次數套用於可見 Sharpe 離散度，無法驗證完整搜尋家族。",
                        n=n,extra=dict(detail,conditional_estimate=dsr,
                                       unobserved_trials=trials-table.shape[1],full_history=False))
                    dsr = None
                else:
                    put("dsr",True,"歷史嘗試數與已核對的不同路徑數一致，仍依賴各次嘗試獨立的近似。",
                        dsr,n=n,extra=dict(detail,unobserved_trials=0,full_history=True))
            except (ArithmeticError,ValueError):
                show("dsr",False,"各版本 Sharpe 缺少離散程度，或日收益矩無法估算。")
        tick()
        try:
            pbo = statistics._pbo(values,list(table.columns))
            show("pbo",True,"只比較已列出的帳戶。對稱組合分割只供開發期過度擬合診斷。",pbo)
        except (ValueError,ArithmeticError):
            show("pbo",False,"至少一個對稱分割內的帳戶零波動或無法計算 Sharpe。")
    tick()
    if n<40 or PRIMARY not in table or table.shape[1]<2 or CONTROL not in frame:
        show("bootstrap",False,"配對及多版本最大值檢查需 40 個共同日、主帳戶、風控對照及兩條不同的有效路徑。")
    else:
        a,b = frame[PRIMARY],frame[CONTROL]
        paired = audit.paired(a,b)
        joint = audit.joint_null(table)
        show("bootstrap",True,"原規格使用共享五日區塊。配對為 X/regime 減 X/risk，多版本最大值只涵蓋可見路徑。",
             dict(primary=PRIMARY,control=CONTROL,paired=paired,joint=joint,paired_seed=412,joint_seed=413))
    return dsr


def _independent(ref,estimate):
    """Rebuild the Ledoit-Wolf matrix and solve by SLSQP, independently of projected gradient."""
    from ..alpha_lab import dependencies
    dependencies.enable()
    from scipy.optimize import minimize

    raw = np.asarray(ref["returns"],float)
    m,n = raw.shape
    centered = raw-raw.mean(axis=0)
    sample = np.cov(raw,bias=True,rowvar=False)
    target = np.eye(n)*(np.trace(sample)/n)
    delta = float(np.sum((sample-target)**2))
    # Accumulate one observation at a time so the reference uses O(n²) space.
    beta = math.fsum(float(np.sum((np.outer(v,v)-sample)**2)) for v in centered)/(m*m)
    shrink = min(1.,beta/delta) if delta>1.e-30*n else 0.
    cov = sample + shrink*(target-sample)
    if not np.allclose(cov,ref["matrix"],rtol=2.e-7,atol=1.e-12):
        return False
    scale = float(np.trace(cov)/n)
    if scale<=0:
        return False
    a = cov/scale
    solved = minimize(lambda x:float(x@a@x),np.full(n,1./n),jac=lambda x:2*a@x,
                      method="SLSQP",bounds=[(0.,.4)]*n,options={"ftol":1.e-12,"maxiter":200},
                      constraints=dict(type="eq",fun=lambda x:x.sum()-1,jac=lambda x:np.ones(n)))
    return bool(solved.success and solved.x.min()>=-1.e-10 and solved.x.max()<=.400000001
                and abs(solved.x.sum()-1)<1.e-8
                and math.isclose(solved.fun*scale,estimate["variance"],rel_tol=1.e-6,abs_tol=1.e-11))


def _gmv(close,members,start,tick):
    counts = Counter()
    observed = []
    for i in range(start,len(close),21):
        tick()
        stamp = close.index[i].date().isoformat()
        names = members.columns[members.iloc[i].to_numpy(dtype=bool)]
        if i<63 or len(names)<3:
            counts["insufficient"] += 1
            continue
        if i+21>=len(close):
            counts["boundary"] += 1
            continue
        # Freeze the entire membership at this close. No forward completeness
        # filter, and no later substitutions for an unpriced security.
        sample = close.loc[:,names].iloc[i-63:i+1]
        allocation,refs = evidence.allocation({"close":sample})
        estimate = allocation["rebalances"][0]
        if estimate["status"]!="ok":
            counts[estimate["status"]] += 1
            continue
        if not _independent(refs[0],estimate):
            counts["independent_mismatch"] += 1
            continue
        future = close.loc[:,names].iloc[i:i+22].to_numpy(float)
        if not np.isfinite(future).all():
            counts["incomplete_followup"] += 1
            continue
        wealth = future/future[0]
        def realized(w):
            nav = wealth@w
            return float(np.std(nav[1:]/nav[:-1]-1.,ddof=1))
        weighted = realized(np.array([estimate["weights"][s] for s in names]))
        equal = realized(np.full(len(names),1./len(names)))
        observed.append(dict(date=stamp,end=close.index[i+21].date().isoformat(),stocks=len(names),
                             sample_days=estimate["n"],shrinkage=estimate["shrink"],
                             condition=estimate["condition"],raw_condition=estimate["raw_condition"],
                             realized=weighted,equal=equal,variance=estimate["variance"],
                             max_weight=max(estimate["weights"].values())))
    value = dict(blocks=len(observed),skipped=dict(counts),cap=.40,lookback=63,
                 lower=sum(x["realized"]<x["equal"] for x in observed),rebalances=observed,
                 condition_check="Ledoit-Wolf/SLSQP",holding_days=21)
    return bool(observed and not counts["independent_mismatch"]),value


def _market(panel,dates,put,tick):
    if panel is None:
        return
    fields = {"day","symbol","member","volume","close"}
    def missing(why):
        put("gmv",False,why)
        put("benford",False,why)
    if (not isinstance(panel,pd.DataFrame) or not fields.issubset(panel.columns)
            or not panel.columns.is_unique or not pd.api.types.is_datetime64_any_dtype(panel.day)
            or panel.day.dt.tz is not None or panel.day.isna().any()):
        return missing("缺少已對齊的日線成員、價格或成交量。")
    sample = panel.loc[panel.day<=pd.Timestamp(dates[-1]),sorted(fields)]
    if (sample.empty or not sample.day.is_monotonic_increasing or sample.duplicated(["day","symbol"]).any()
            or not pd.api.types.is_bool_dtype(sample.member) or sample.member.isna().any()
            or not all(isinstance(s,str) and s for s in sample.symbol.unique())
            or not (sample.day==sample.day.dt.normalize()).all()):
        return missing("日線代碼、時間順序或有效會員資料無法核對。")
    members = sample.pivot(index="day",columns="symbol",values="member")
    if members.isna().to_numpy().any() or not members.index[-len(dates):].equals(pd.DatetimeIndex(dates)):
        return missing("評估交易日與日線矩陣不符或成員狀態缺失。")
    start = len(members)-len(dates)
    if pd.api.types.is_numeric_dtype(sample.volume) and not pd.api.types.is_bool_dtype(sample.volume):
        volume = sample.pivot(index="day",columns="symbol",values="volume").astype(float).where(members)
        ben = audit.benford(volume.iloc[start:])
        active = ben["mad"] is not None
        put("benford",active,"僅核對評估期間當日成員的正成交量首位數，不能據此判定操縱。"
            if active else "少於一百筆可核對的正成交量。",ben)
    if pd.api.types.is_numeric_dtype(sample.close) and not pd.api.types.is_bool_dtype(sample.close):
        close = sample.pivot(index="day",columns="symbol",values="close").astype(float)
        close = close.where((close>0) & np.isfinite(close))
        try:
            ok,value = _gmv(close,members,start,tick)
        except (ImportError,OSError):
            put("gmv",False,"原生獨立數值求解器不可用，未採用替代權重。")
        except (np.linalg.LinAlgError,FloatingPointError):
            put("gmv",False,"無法核對股票協方差或獨立數值解。")
        else:
            put("gmv",ok,"當期成員鎖定，前 63 日估計且至少 42 日完整。與等權比較後續完整 21 日的費前已實現波動，權重不傳帳本。"
                if ok else "缺少完整可核對的估計或持有區段，或獨立求解不一致。",value)


def _shortfall(report,dates,panel,opening,put,tick):
    """Use only executed, adjacent-day orders on the same verified price basis."""
    if opening is None:
        return
    def reject(reason):
        put("shortfall",False,reason)
    if (report["summary"].get("basis")!="adjusted" or not isinstance(panel,pd.DataFrame)
            or not {"day","symbol","open","close"}.issubset(panel.columns)
            or not isinstance(opening,dict)
            or not all(isinstance(opening.get(k),pd.DataFrame) for k in OPEN_FIELDS)):
        return reject("缺少完整開盤六根五分鐘報價或復權日線對照。")
    blocks = [opening[k] for k in OPEN_FIELDS]
    index,names = blocks[0].index,blocks[0].columns
    if (not isinstance(index,pd.DatetimeIndex) or index.tz is not None or index.hasnans
            or not index.is_monotonic_increasing or not index.is_unique or not names.is_unique
            or not (index==index.normalize()).all()
            or any(not a.index.equals(index) or not a.columns.equals(names) for a in blocks)):
        return reject("執行窗成交日或證券鍵不一致。")
    fields = [k for k in ("day","symbol","open","close","low","high") if k in panel]
    data = panel.loc[panel.day.between(dates[0],dates[-1]),fields].set_index(["day","symbol"])
    if not data.index.is_unique:
        return reject("交易日與股票出現重複報價。")
    previous = dict(zip(dates[1:],dates[:-1]))
    usable = set(dates)
    changed = set()
    for event in report.get("events",[]):
        if event["day"] in usable and event.get("kind") in (
                "halt","resume","split","exchange","delist","liquidation","cash","dividend"):
            for s in (event.get("symbol"),event.get("successor"),*event.get("quantity_change",{})):
                if s:
                    changed.add((event["day"],s))

    def references(order):
        stamp,src,s = order["day"],order["signal_day"],order["symbol"]
        if src!=previous.get(stamp) or order.get("retry"):
            return None,"not_adjacent"
        if (stamp,s) in changed or order["reason"]=="exchange_exit":
            return None,"corporate_event"
        day = pd.Timestamp(stamp)
        if day not in index or s not in names or (day,s) not in data.index or (pd.Timestamp(src),s) not in data.index:
            return None,"unmatched_symbol_or_day"
        o,vwap,twap,last = (block.at[day,s] for block in blocks)
        official,close = data.at[(day,s),"open"],data.at[(day,s),"close"]
        decision = data.at[(pd.Timestamp(src),s),"close"]
        if not all(finite(x) and x>0 for x in (o,vwap,twap,last,official,close,decision)):
            return None,"incomplete_window"
        # A close-time conversion is allowed only for this retrospective audit.
        factor = float(close)/float(last)
        if (not _close(official,order["opening_price"])
                or abs(o*factor/official-1.)>OPEN_LIMIT_BPS/1.e4+1.e-12):
            return None,"opening_basis"
        converted = (float(vwap)*factor,float(twap)*factor)
        if not all(finite(v) and v>0 for v in converted):
            return None,"invalid_conversion"
        if "low" in data and "high" in data:
            lo,hi = data.at[(day,s),"low"],data.at[(day,s),"high"]
            if (not finite(lo) or not finite(hi) or not 0<lo<=hi
                    or min(converted)<lo*(1.-OPEN_LIMIT_BPS/1.e4)
                    or max(converted)>hi*(1.+OPEN_LIMIT_BPS/1.e4)):
                return None,"outside_adjusted_range"
        return (float(decision),*converted),None

    def side(sign):
        orders = [r for r in report["orders"] if r["day"] in usable and r["filled"]*sign>0]
        skips = Counter()
        total = np.zeros((3,2),float)
        matched = 0
        notional = cost = 0.
        for i,order in enumerate(orders):
            if not i%128:
                tick()
            refs,skip = references(order)
            if skip:
                skips[skip]+=1
                continue
            matched += 1
            notional += order["notional"]
            cost += order["cost"]
            quantity = abs(order["filled"])
            for j,price in enumerate(refs):
                total[j,0] += sign*quantity*(order["opening_price"]-price)+order["cost"]
                total[j,1] += quantity*price
        def bp(j):
            return float(total[j,0]/total[j,1]*1.e4) if total[j,1]>0 else None
        filled = math.fsum(x["notional"] for x in orders)
        return dict(filled=len(orders),matched=matched,window_matches=matched,
                    omitted=len(orders)-matched,skipped=dict(skips),
                    filled_notional=filled,matched_notional=notional,
                    omitted_notional=max(0.,filled-notional),matched_fees=cost,
                    shortfall_bp=bp(0),vwap_bp=bp(1),twap_bp=bp(2),
                    shortfall_cash=float(total[0,0]) if matched else None)
    entry,exit_side = side(1),side(-1)
    matches = entry["matched"]+exit_side["matched"]
    value = dict(entry=entry,exit=exit_side,bars=6,fees_included=True,
                 complete=bool(matches and not entry["omitted"] and not exit_side["omitted"]),
                 open_tolerance_bps=OPEN_LIMIT_BPS,unfilled_opportunity_cost=None,
                 basis="調整價成交相對前日收盤及當日開盤首六根五分鐘典型價。按日末收盤比例事後換算，逐筆計實際費用，正值為成本。")
    put("shortfall",matches>0,"只列時鐘、價格尺度和執行窗都可配對的已成交部分。未成交機會成本未知。"
        if matches else "沒有可核對的相鄰日成交與完整六根執行窗。",value)


def diagnose(accounts,days,*,trials,panel=None,opening=None,tick=lambda:None):
    """Use only the initial, reconciled part of each account. No model choice."""
    days = list(days)
    if not days or days!=sorted(set(days)) or any(date.fromisoformat(d).isoformat()!=d for d in days):
        raise ValueError("帳戶診斷須使用完整有序的交易日曆。")
    verified = {k:_prefix(accounts.get(k),days,tick) for k in FAMILY}
    rows,issue,settled = verified[PRIMARY]
    count = len(rows)
    cards = {}
    def put(key,active,reason,value=None,*,n=None,extra=None):
        size = count if n is None else n
        cards[key] = dict(active=bool(active),reason=reason,value=value,account=PRIMARY,days=size,
                          first=days[0] if size else None,last=days[size-1] if size else None,
                          primary_complete=settled,primary_issue=issue,
                          primary_first_gap=days[count] if count<len(days) else None,
                          diagnostic_only=True,selection_allowed=False,execution_authorized=False,
                          **(extra or {}))
    for key,why in UNAVAILABLE.items():
        put(key,False,why)
    if not count:
        for key in KEYS:
            if key not in cards:
                put(key,False,"主帳戶沒有可核對的連續費後交易日。")
        return cards

    def matrix(names):
        size = min(len(verified[name][0]) for name in names)
        return pd.DataFrame({name:[r["net"] for r in verified[name][0][:size]] for name in names},
                            index=pd.DatetimeIndex(days[:size]),dtype=float)
    x = matrix((PRIMARY,))[PRIMARY]
    # The single-account statistics use all reconciled sessions, including the
    # first close measured against initial capital. Comparisons use only common dates.
    table = matrix(FAMILY)
    dsr = _family_cards(table,trials,put,tick,all(v[2] for v in verified.values()))
    h = audit.hac(x)
    supported = h is not None and h["t"] is not None
    put("hac",supported,"按原規格使用五階 Bartlett 權重，日均值及誤差以基點列示。"
        if supported else "少於十二日或無法估算非零均值標準誤。",h)
    benchmark = dsr["benchmark_sharpe"]/math.sqrt(252) if dsr and len(table)==count else None
    moments = evidence.confidence(x,h,benchmark)
    lo = {k:moments.get(k) for k in ("n","lags","t","lo_t","annual","lo_sharpe")}
    put("lo",lo["lo_t"] is not None,"並列獨立及自相關調整後的 t，年化按 252 日。"
        if lo["lo_t"] is not None else "日數、收益變異或五階長期變異不足。",lo)
    if benchmark is not None and ("adjusted" not in moments
                                  or abs(moments["adjusted"]-dsr["probability"])>1.e-10):
        raise ArithmeticError("同一搜尋基準的 DSR 與 PSR 未能交叉核對。")
    put("psr","psr" in moments,moments.get("reason") or "日 Sharpe 以零及同期間搜尋基準各自計算，最少觀察期以交易日列示。",moments)
    threshold = float(x.quantile(.05))
    tail = x[x<=threshold]
    put("es",True,"按歷史費後日回報第五百分位與該門檻以下全部日期估算，包含同值，無法評估未見極端跌幅。",
        dict(var95_pct=round(-threshold*100,6),es95_pct=round(-float(tail.mean())*100,6),tail_days=len(tail)))
    put("underwater",True,"日終淨值相對歷史高位。尚未恢復保留原狀，僅涵蓋可核對片段。",evidence.recovery(x))
    try:
        trades = _kelly(accounts[PRIMARY],days[:count])
        ok = trades["quarter_kelly"] is not None
        put("kelly",ok,"分批退出按原始建倉合併。四分之一 Kelly 只是已實現盈虧診斷。"
            if ok else "合併分批退出後，至少需要三十個已核完整的建倉批次，且同時有盈有虧。",trades)
    except (KeyError,ValueError,TypeError,ArithmeticError):
        put("kelly",False,"原始建倉及分批退出帳目缺失或金額無法核對。")
    tick()
    # Keep the allocation universe fixed. Do not exclude a policy because its
    # realised path later became identical, flat, or hard to estimate.
    overlay = matrix(ALLOCATION)
    result = statistics.allocate(overlay)
    ok = result["status"]=="ok"
    fields = ("method","risk_cap","lookback","simulation_start","concentration","correlations")
    data = {k:result.get(k) for k in fields}
    data.update(rebalances=len(result["weights"]),last=result["weights"][-1] if result["weights"] else None,
                reason_codes=result.get("reason_codes",[]))
    put("invvol",ok,"固定五條 X 帳戶路徑的月度資金診斷。使用過去 63 日波動及原 40% 上限，權重不傳交易帳本。"
        if ok else "原月度逆波動率規格缺完整歷史、足夠換倉期或非零波動，未縮減帳戶集合。",
        data,n=len(overlay),extra=dict(paths=list(ALLOCATION)))
    _market(panel,days[:count],put,tick)
    _shortfall(accounts[PRIMARY],days[:count],panel,opening,put,tick)
    return {key:cards[key] for key in KEYS}
