"""Offline Phase 11 close mandates. A caller owns every execution and ledger."""
from __future__ import annotations

from collections import Counter
import math

from . import portfolio_policy as policy
from . import portfolio_neutral as neutral
from .portfolio_neutral import neutral_factor
from . import portfolio_risk as risk
from .portfolio_risk import audit, prepare, verified_state


MODES = policy.MODES


def rules():
    """Fixed numerical choices available for registration before any run."""
    return dict(
        modes=list(MODES),interval=policy.INTERVAL,slots=risk.SLOTS,
        per_name=risk.MAX_NAME,fixed_weight=1./risk.SLOTS,anchor=policy.ANCHOR,
        keep_rank=policy.KEEP,discretionary_swaps=policy.SWAPS,
        repair_days=1,opening_cash_reuse=False,opening_slot_reuse=False,
        volatility_period=risk.FAST,beta_period=risk.SLOW,annualization=risk.ANNUAL,
        volatility_budget=risk.VOL_LIMIT,absolute_beta_limit=risk.BETA_LIMIT,
        market_minimum=risk.MIN_POOL,stress_quantile=risk.QUANTILE,
        regime_caps=dict(risk.REGIMES),drawdown_brakes=[[policy.DD1,.75],[policy.DD2,.50],[policy.STOP,0.]],
        daily_loss=policy.DAILY_STOP,cooldown=policy.PAUSE,probe=policy.PROBE,probe_loss=policy.PROBE_STOP,
        sector_tolerance=risk.SECTOR_TOL,beta_tolerance=risk.BETA_TOL,
        minimum_subset=risk.MIN_SUBSET,minimum_subset_fraction=risk.SUBSET_FRACTION,
        exposure_epsilon=risk.EPS,execution_authorized=False,
        selection="收市正分按高至低，同分依代碼。固定每十個交易日重選。緩衝組保留仍為正分且未滿二十日或排名前十五的股票。",
        recovery="賣出佔用名額或資金時，下一次收盤可按新分數補倉一次。平倉前先核可用資金與名額。風險減倉、失去資格與失去正分不受主動換股數限制。",
        market="前一交易日有價成員等權，任一回報缺失即停計。二十日複合趨勢及波動與之前六十三個波動觀察值的第七十五百分位比較。資料不全視為未知。",
        sizing="個股權重乘年化波動不逾總波動預算十分之一。各股絕對市場敏感度加權和不逾一。風控版只持有歷史完整的股票。風險調整分數為原分數除以年化波動及一與絕對 β 的較大值。",
        brake="五或八個百分點回撤只准減倉。觸發全退或制動期已全退後冷卻十日，之後可有限試倉，從試倉權益高位再失百分之二重新冷卻。原高水位保留，不能保證回撤上限。",
        benchmark="可投資基準為當日有價成員等權。獨立子池只保留當日可核對行業和風險的成員。按股票部分核對行業與預估 β 差額，另列相對全池偏差。",
        neutrality="優先覆蓋必要行業，按基準占比與已有數量分配其餘名額，行業內沿用調整排名。在所選名單內核對行業上下限與 β 可行範圍，無解不擴大範圍。",
        factor="多空研究在分數中剔除行業及 β 的線性部分，淨額、各行業淨額與市場 β 核對為零。無借券、融資或實際成交假設。")


def _actions(old, target):
    actions = {}
    for symbol in sorted(old.keys() | target.keys()):
        before,after = old.get(symbol,0.),target.get(symbol,0.)
        actions[symbol] = ("exit" if not after else "buy" if after > before+risk.EPS
                           else "trim" if after < before-risk.EPS else "hold")
    return actions


def decide(mode, state, scores, sectors, account, step):
    """Set targets at the close for a later opening auction.

    Carry only this account's returned brake record to its next observation.
    Null preserves all outstanding instructions. An empty mapping liquidates.
    """
    old, memory, prior = policy.account_state(mode,state,account,step)
    stocks, regime = state["stocks"],state["regime"]
    gross_cap, allow, status = policy.brake(mode,regime,account,old,memory,prior)
    risk_mode = mode not in ("fixed","buffer")
    paired = mode=="neutral"
    scheduled = step % policy.INTERVAL == 0
    refill = bool(not scheduled and prior.get("refill"))
    review = scheduled or refill
    reject = Counter()
    reference = risk.benchmark(state,sectors)
    swaps = 0
    eligible = None
    reason = "hold"
    if gross_cap<=0:
        plan,reason = {},status
        reject[reason] += 1
    elif paired and not reference["verified"]:
        plan,reason = {},"unverified_benchmark"
        allow = False
        reject.update(reference["reasons"])
    elif review:
        ranked = policy.rank(mode,scores,stocks,reject)
        eligible = len(ranked)
        if not allow:
            ranked = [s for s in ranked if s in old]
        held,swaps = policy.select(mode,ranked,old,account["ages"],refill,prior,sectors,reference)
        caps = policy.bounds(mode,held,stocks,old,allow,set(ranked))
        if paired:
            plan = neutral.project(caps,gross_cap,stocks,sectors,reference)
        else:
            plan = policy.limit(caps,gross_cap,stocks,risk_mode)
        reason = "refill" if refill else "rebalance"
        if not plan:
            reason = "neutral_infeasible" if caps and paired else "no_eligible_position"
            reject[reason] += 1
    else:
        # Between anchors only capacity, mandate or risk reductions are permitted.
        caps = policy.bounds(mode,old,stocks,old,False,set())
        if len(caps) < len(old):
            reject["lost_eligibility_or_risk"] += len(old)-len(caps)
        plan = policy.limit(caps,gross_cap,stocks,risk_mode)
    targets = policy.fund(plan,old,account["cash"]/account["nav"],memory,reject,
                          catchup=refill,paired=paired)
    if memory["refill"]:
        reason = "reserve_then_refill"
    report = risk.inspect(state,targets,sectors,reference)
    actions = _actions(old,targets)
    changed = any(v!="hold" for v in actions.values())
    if changed and status in ("drawdown_5","drawdown_8") and reason in ("rebalance","refill","hold"):
        reason = status
    elif reason=="hold" and changed:
        reason = "mandatory_reduction"
    # Independent safety invariants also cover constrained transition days.
    buys = math.fsum(max(0.,w-old.get(s,0.)) for s,w in targets.items())
    if (len(old.keys() | targets.keys()) > risk.SLOTS
            or report["largest"] > risk.MAX_NAME+risk.EPS or report["gross"] > gross_cap+risk.EPS
            or buys > account["cash"]/account["nav"]+risk.EPS
            or buys>risk.EPS and not allow or risk_mode and not report["risk_limits"]
            or paired and buys>risk.EPS and not report["neutral"]):
        raise ArithmeticError("目標權重未通過名額、現金、風險或中性獨立核對。")
    if not changed and not review and gross_cap>0:
        targets = None
    return dict(day=state["day"],mode=mode,targets=targets,reason=reason,brake=memory,
                regime=regime,rebalance=scheduled,refill=refill,gross_cap=gross_cap,
                braked=status!="normal",brake_reason=status,can_increase=allow,
                actions=actions,eligible=eligible,swaps=swaps,rejections=dict(reject),
                audit=report,neutral_feasible=report["neutral"] if paired else None)
