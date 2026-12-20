"""Fixed paired, close-to-close account diagnostics by prior close state."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
import math

from .portfolio_risk import REGIMES, finite


PAIRS = (
    ("C/fixed","A/fixed"), ("D/fixed","C/fixed"), ("X/fixed","D/fixed"),
    ("Y/fixed","X/fixed"), ("X/buffer","X/fixed"), ("X/risk","X/buffer"),
    ("X/regime","X/risk"), ("X/adjusted","X/regime"),
    ("X/neutral","X/adjusted"), ("X/subset","X/adjusted"), ("X/subset","X/neutral"))
LAGS, MIN_DAYS, MIN_BLOCKS, MIN_DIFFERENT = 20, 60, 5, 20
TIE = 1.e-12
FORCED = frozenset(("mandatory_reduction","daily_stop","drawdown_stop","probe_stop","regime_stop",
                    "cooldown","flat_cooldown","await_flat","drawdown_5","drawdown_8",
                    "unverified_benchmark","neutral_infeasible"))


def _close(x,y):
    return finite(x) and finite(y) and math.isclose(x,y,rel_tol=1.e-10,abs_tol=1.e-7)


def _session(rec, previous, orders):
    """Check the daily accounts against the actual, rather than intended, fills."""
    if (not rec or rec.get("valid") is not True or rec.get("first_gap") or rec.get("issues")
            or not all(finite(rec.get(k)) for k in ("nav","net","pnl","gross_pnl","cost","turnover","audit_error"))
            or rec["nav"]<=0 or rec["cost"]<0 or rec["turnover"]<0
            or not 0 <= rec["audit_error"] <= max(1.e-7,1.e-10*max(rec["nav"],previous))
            or not _close(rec["nav"],previous+rec["pnl"])
            or not _close(rec["gross_pnl"],rec["pnl"]+rec["cost"])
            or abs(rec["net"]-(rec["nav"]/previous-1.))>1.e-10):
        return None
    forced_count = 0
    fees, turnover, forced_fees, forced_turnover = [],[],[],[]
    for x in orders:
        if (not (isinstance(x.get("signal_day"),str) and x["signal_day"] < rec["day"])
                or not isinstance(x.get("reason"),str)
                or not all(finite(x.get(k)) for k in ("filled","cost","notional"))
                or not isinstance(x.get("fees"),dict) or not all(finite(v) for v in x["fees"].values())
                or not _close(math.fsum(x["fees"].values()),x["cost"])
                or x["notional"]<0 or x["cost"]<0):
            return None
        if not x["filled"]:
            if x["cost"] or x["notional"]:
                return None
            continue
        if (not finite(x.get("opening_price")) or x["opening_price"]<=0
                or not _close(abs(x["filled"])*x["opening_price"],x["notional"])):
            return None
        fees.append(x["cost"])
        turnover.append(x["notional"])
        if x["reason"] in FORCED and x["filled"]<0:
            forced_fees.append(x["cost"])
            forced_turnover.append(x["notional"])
            forced_count += 1
    if not (_close(math.fsum(fees),rec["cost"]) and _close(math.fsum(turnover),rec["turnover"])):
        return None
    return dict(net=rec["net"],gross=rec["gross_pnl"]/previous,cost=rec["cost"]/previous,
                turnover=rec["turnover"]/previous,forced_orders=forced_count,
                forced_cost=math.fsum(forced_fees)/previous,
                forced_turnover=math.fsum(forced_turnover)/previous)


def _prefix(account, days, tick):
    """A later recovery never brings an unverified day back into the sample."""
    if not account:
        return [],"missing_account",False
    info = account["summary"]
    previous = info["capital"]
    if not finite(previous) or previous <= 0:
        return [],"unverified_start",False
    calendar = set(days)
    raw = account["daily"]
    keys = [r["day"] for r in raw]
    rows = dict(zip(keys,raw))
    if keys != sorted(set(keys)) or set(keys)-calendar:
        raise ValueError("帳戶交易日重複、亂序或超出指定日曆。")
    recorded = info["first_gap"]
    if recorded is not None and recorded not in calendar:
        raise ValueError("首次缺口沒有對應的評估日期。")
    orders = defaultdict(list)
    for x in account["orders"]:
        if x["day"] not in calendar:
            raise ValueError("成交日期超出帳戶交易日。")
        orders[x["day"]].append(x)
    out = []
    for i,day in enumerate(days):
        if not i%128:
            tick()
        if day==recorded:
            return out,"account_gap",False
        rec = rows.get(day)
        entry = _session(rec,previous,orders.get(day,()))
        if entry is None:
            return out,"missing_or_unreconciled_day",False
        out.append(entry)
        previous = rec["nav"]
    if info["valid"] is not True:
        return [],"unlocated_gap",False
    if info["matched"] is not True:
        return out,"unsettled_end",False
    if (info["days"]!=len(days) or info["unresolved"] or info["pending_buys"]
            or not finite(info.get("net"))
            or not _close(previous,info["capital"]*(1+info["net"]))
            or not _close(math.fsum(x["cost"] for x in raw),info["cost_usd"])
            or not _close(math.fsum(x["turnover"] for x in raw),info["turnover_usd"])):
        return [],"unreconciled_summary",False
    return out,None,True


def _hac(indices, values, average):
    # Days not in this regime contribute zero influence. The lag remains
    # actual trading sessions even when there are gaps between observations.
    z = {i:v-average for i,v in zip(indices,values)}
    quadratic = math.fsum(v*v for v in z.values())
    for lag in range(1,LAGS+1):
        cross = math.fsum(v*z.get(i-lag,0.) for i,v in z.items())
        quadratic += 2.*(1.-lag/(LAGS+1))*cross
    return math.sqrt(max(0.,quadratic))/len(values)


def _detail(series, ids):
    n = len(ids)
    keys = ("net","gross","cost","turnover","forced_cost","forced_turnover")
    averages = {"mean_"+k:math.fsum(series[i][k] for i in ids)/n if n else None for k in keys}
    return dict(averages,forced_orders=sum(series[i]["forced_orders"] for i in ids),
                forced_days=sum(bool(series[i]["forced_orders"]) for i in ids))


def _statistics(days, ids, left, right, *, brief=False):
    n = len(ids)
    delta = [left[i]["net"]-right[i]["net"] for i in ids]
    mean = math.fsum(delta)/n if n else None
    wins = sum(x>TIE for x in delta)
    losses = sum(x< -TIE for x in delta)
    blocks = len({(i-1)//LAGS for i in ids})
    enough = n>=MIN_DAYS and blocks>=MIN_BLOCKS and wins+losses>=MIN_DIFFERENT
    record = dict(days=n,first=days[ids[0]] if n else None,last=days[ids[-1]] if n else None,
                  mean_net_diff=mean,win_rate=wins/n if n else None,wins=wins,losses=losses,
                  ties=n-wins-losses,calendar_blocks=blocks,sufficient=enough)
    if brief:
        return record
    a,b = _detail(left,ids),_detail(right,ids)
    record.update(left_detail=a,right_detail=b,hac_se=_hac(ids,delta,mean) if enough else None)
    for name in ("gross","cost","turnover","forced_cost","forced_turnover"):
        record["mean_"+name+"_diff"] = a["mean_"+name]-b["mean_"+name] if n else None
    if n and abs(record["mean_gross_diff"]-record["mean_cost_diff"]-mean)>1.e-9:
        raise ArithmeticError("配對毛回報、費用與淨回報差不相符。")
    return record


def _pair(states,days,left,right,verified):
    a,why_a,ok_a = verified[left]
    b,why_b,ok_b = verified[right]
    end = min(len(a),len(b))
    ids = list(range(1,end))
    years = sorted({day[:4] for day in days[1:]})
    def yearly(sample,brief=False):
        return {year:_statistics(days,[i for i in sample if days[i][:4]==year],a,b,brief=brief)
                for year in years}
    groups = {}
    for regime in REGIMES:
        sample = [i for i in ids if states[days[i-1]]["regime"]==regime]
        breakdown = yearly(sample,True)
        known = [row["mean_net_diff"] for row in breakdown.values() if row["days"]]
        groups[regime] = dict(_statistics(days,sample,a,b),years=breakdown,observed_years=len(known),
                              positive_years=sum(x>TIE for x in known),
                              negative_years=sum(x< -TIE for x in known))
    return dict(left=left,right=right,days=len(ids),first_gap=days[end] if end<len(days) else None,
                complete=bool(ok_a and ok_b and ids),left_issue=why_a,right_issue=why_b,
                overall=_statistics(days,ids,a,b),by_regime=groups,years=yearly(ids))


def compare(states,days,accounts,*,tick=lambda:None):
    """No trade selection, ranking, hypothesis test, or production release."""
    days = list(days)
    if (len(days)<2 or days!=sorted(set(days)) or any(date.fromisoformat(d).isoformat()!=d for d in days)
            or days!=sorted(d for d in states if days[0]<=d<=days[-1])
            or any(states[d]["day"]!=d or states[d]["regime"] not in REGIMES for d in days)):
        raise ValueError("市況配對須使用完整連續的評估交易日，並逐日核對決策時點。")
    verified = {name:_prefix(accounts.get(name),days,tick)
                for name in sorted({k for pair in PAIRS for k in pair})}
    pairs = {}
    for left,right in PAIRS:
        tick()
        pairs[left+"-"+right] = _pair(states,days,left,right,verified)
    return dict(post_hoc=True,selection_allowed=False,execution_authorized=False,
                method="HAC",lags=LAGS,kernel="Bartlett",comparisons=len(PAIRS),
                regimes=list(REGIMES),calendar_days=len(days),eligible_days=len(days)-1,
                minimum_days=MIN_DAYS,minimum_blocks=MIN_BLOCKS,minimum_different=MIN_DIFFERENT,
                tie_tolerance=TIE,forced_reasons=sorted(FORCED),pairs=pairs,
                notes=[
                    "首個評估日不含前一帳戶收市，從第二日按前一日收市狀態配對。未知市況單列。",
                    "每日報酬、雙邊成交額及費用按各自前日淨值計算，再取左組減右組的日均差。勝率分母包含同分。",
                    "強制項只計指定理由的已成交賣出，按成交日核算。費用差同時包含交易次數、規模與流動性差異。",
                    "任一帳戶缺口起截斷。未結清的有效片段另標不完整。年度按回報入帳日統計。",
                    "HAC 保留交易日之間的間隔。樣本不足留空。分組只作事後診斷，不作顯著性判斷、挑選模型或自動啟用。"])
