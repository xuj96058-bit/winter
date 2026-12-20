"""Phase 10 cash-only, fractional USD price and liquidity assumptions.

The existing forward cost engine owns both the participation limit and
the square-root impact calculation. Each call settles a single reserved
instruction. It cannot spend the proceeds of any other opening trade.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from ... import evidence_forward_cost as forward


CAPITAL = 100_000.
WINDOW = 20
RANGE_SHARE = .05
SCENARIOS = ("fixed", "double", "thin", "delay", "10x")
CHARGES = forward.CHARGES


def spec():
    """Return a fresh copy suitable for protocol registration."""
    rates = forward.settings()
    scenarios = {k: dict(forward.SCENARIOS[k]) for k in ("base", *SCENARIOS) if k != "fixed"}
    scenarios["fixed"] = {"round_trip_bps": "cfg.cost_bps", "liquidity_limit": False}
    return dict(
        version="daily-usd-v1", capital=CAPITAL, currency="USD", long_only=True,
        fractional=True, opening_cash_reuse=False, opening_slot_reuse=False,
        execution_authorized=False, rates=rates, scenarios=scenarios,
        history_sessions=WINDOW, range_share=RANGE_SHARE,
        sizing="每一版本獨立現金帳戶。按訊號收市權益與可用現金決定含費預算，單股上限為權益的 20% 與名額等權的較小者。",
        capacity="每股每次開盤最多使用截至昨收連續 20 日的未復權收市價乘成交量的平均美元成交額之 1%。"
                 "以當次復權開市價換算等效股數。沒有開盤競價成交量，未另設競價上限。",
        volatility="截至昨收 20 個連續復權收市對數報酬的樣本標準差。需 21 個收市價。",
        spread="全價差基點以 8 和截至昨收 20 日 log(最高/最低) 中位數乘 10,000 再乘 5% 的較大者估算。"
               "每邊扣一半。沒有歷史買賣盤，這是代理假設。",
        friction="單邊佣金 5 bp、稅 0 bp、額外滑點 1 bp。衝擊率為 0.5 × 昨日止波動率 × "
                 "sqrt(實際成交等效股數 / max(有效 ADV 等效股數, 1))。雙倍情境將所有摩擦乘二。",
        basis="日線使用資料中心復權開收市價及可分割等效股數。公司行動由復權價比反映，"
              "不重複派息或拆股。供應商事後修訂、停牌及退市清算仍可能影響估算。",
        missing="各基準在訊號收市先剔除缺少成本歷史的候選，不先看次日價格。"
                "預選委託缺價、成交時缺成本、持倉缺收市價、品質問題或期末未清倉時不列可評估績效。"
                "買入未成交部分失效。沽出容量不足時餘股逐日於其後開盤再嘗試，缺價時凍結持倉。",
        stresses="固定費、雙倍摩擦、四分一流動性、延後一日及十倍本金沿用各版本基準買入名單和初始本金比例。"
                 "只能減單，不替補。延後同時平移入場和預定離場，與扣除相同尾單的基準比較。",
        phase9="另用 Phase 9 原有回放獨立籌劃固定費帳戶。相同意圖的固定費情境只用作摩擦比較。",
        units="除另註美元、股數、價格、基點或百分比外，損益、費用、成交額和持倉均以該情境初始本金為 1。"
              "日回報以昨日權益為分母，成交額包括買賣兩邊。",
        tca="外部對帳由當日未復權與復權收市價比例反推報價單位，只供成交後核算。"
            "自報成交未經驗證。時機、價差、滑點與衝擊無法從成交均價單獨識別。",
    )


def valid(x):
    return math.isfinite(x) and x > 0


class Liquidity:
    """Dense calendar. Missing dates cannot be compressed into fewer sessions."""

    def __init__(self, panel, days):
        self.rates = forward.settings()
        shape = (len(days), -1)

        def values(name):
            if name not in panel:
                return pd.DataFrame(np.full(len(panel), np.nan).reshape(shape))
            a = panel[name].to_numpy(dtype=float).reshape(shape)
            return pd.DataFrame(np.where(np.isfinite(a) & (a > 0), a, np.nan))

        close = values("close")
        raw = values("_quote")
        high, low = values("high"), values("low")
        dollar = raw * values("volume")
        ranges = np.log(high / low).where(high >= low)
        self.adv = dollar.rolling(WINDOW).mean().shift(1).to_numpy()
        self.sigma = np.log(close).diff().rolling(WINDOW).std(ddof=1).shift(1).to_numpy()
        prior_range = ranges.rolling(WINDOW).median().shift(1).to_numpy()
        self.spread = np.maximum(self.rates["spread_bps"], prior_range * RANGE_SHARE * 10_000)
        self._raw, self._adjusted = raw.to_numpy(), close.to_numpy()

    def quote_factor(self, day, code):
        """For the TCA export only, after the entire account has settled."""
        raw, adjusted = float(self._raw[day, code]), float(self._adjusted[day, code])
        if valid(raw) and valid(adjusted):
            factor = raw / adjusted
            return factor if valid(factor) else None
        return None

    def history(self, day, code):
        adv = float(self.adv[day, code])
        sigma = float(self.sigma[day, code])
        spread = float(self.spread[day, code])
        if valid(adv) and math.isfinite(sigma) and sigma >= 0 and valid(spread):
            return adv, sigma, spread
        return None

    def settle(self, scenario, mark, buy_usd, sell_units, history, fixed_bps):
        """Exactly one of buy_usd and sell_units is positive. Dollar amounts internally."""
        if not valid(mark) or (bool(buy_usd) == bool(sell_units)):
            raise ArithmeticError("成交價格或委託方向有誤。")
        if scenario == "fixed":
            charge = fixed_bps / 20_000
            filled = buy_usd / (1 + charge) / mark if buy_usd else -sell_units
            fees = dict.fromkeys(CHARGES, 0.)
            fees["fixed"] = abs(filled * mark) * charge
            return dict(requested=filled, filled=filled, cap=None, opening_price=mark,
                        lagged_sigma=None, effective_adv=None, spread_bps=None, dollar_adv=None,
                        fees=fees, reasons=[])

        adv, sigma, spread = history
        # Synthetic one-leg sub-book. The open is also its temporary closing mark.
        # The parent account alone marks actual inventory at the close. There are
        # no dividends or split units to post on top of adjusted-price returns.
        quote = dict(open=mark, close=mark, prev=mark, dividend=0., split=1.,
                     adv=adv / mark, open_volume=None, sigma=sigma, spread_bps=spread,
                     borrow_bps=0., locate=0., halted=False)
        book = forward.initial(buy_usd or sell_units * mark)
        if sell_units:
            book.update(cash=0., qty={"leg": sell_units})
        target = {"leg": 1.} if buy_usd else {}
        result = forward.advance(book, target, {"leg": quote}, self.rates, scenario)
        leg = result["legs"].get("leg")
        if not leg:
            raise ArithmeticError("委託金額低於成交模型精度。")
        # 'cash' here means the forward model reserved its own buy-side costs.
        reasons = ["fee_reserve" if k == "cash" else k for k in leg["reasons"]]
        filled, cap, fees = leg["filled"], leg["cap"], result["fees"]
        adjustment = {}
        # A rolling dollar ADV divided by a different day's opening price
        # can round an equal share cap just below the outstanding position.
        # Only snap a cap-bound sale within a few representable floats.
        # Record the unsnapped cap, and post the exact units and matching
        # fees to every ledger. Genuine liquidity shortfalls still roll.
        if (sell_units and "capacity" in reasons and -filled == cap
                and 0. < sell_units - cap <= 8 * math.ulp(sell_units)):
            adjustment["cap_before_roundoff"] = cap
            cap, filled = sell_units, -sell_units
            reasons = ["capacity_roundoff" if k == "capacity" else k for k in reasons]
            friction = forward.SCENARIOS[scenario].get("friction", 1.)
            fees = dict(forward._fees(filled, mark, self.rates, spread, sigma,
                                      leg["effective_adv"], friction), borrow=0.)
        return dict(requested=leg["requested"], filled=filled, cap=cap,
                    opening_price=mark, lagged_sigma=sigma, effective_adv=leg["effective_adv"],
                    dollar_adv=adv, spread_bps=spread, fees=fees, reasons=reasons, **adjustment)
