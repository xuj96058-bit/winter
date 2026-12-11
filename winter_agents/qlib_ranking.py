"""Shared definition of supported ETF return rankings and their execution calendars."""
from datetime import date


DEFAULT = {"lookback_sessions": 20, "top_k": 3, "rank_direction": "strongest", "rebalance": "weekly"}
VERSION = "qlib_sector_ranking_v2"


def normalize_strategy(strategy=None):
    if strategy is None:
        return DEFAULT.copy()
    if not isinstance(strategy, dict) or strategy.keys() - DEFAULT.keys():
        raise ValueError("不支援此板塊排名規則。 / Unsupported sector ranking fields.")
    rule = dict(DEFAULT, **strategy)
    if type(rule["lookback_sessions"]) is not int or not 1 <= rule["lookback_sessions"] <= 250:
        raise ValueError("排名回看期須為 1 至 250 個交易日。 / Lookback must be 1–250 trading sessions.")
    if type(rule["top_k"]) is not int or not 1 <= rule["top_k"] <= 11:
        raise ValueError("持有數量須為 1 至 11 隻。 / The number held must be 1–11.")
    if rule["rank_direction"] not in ("strongest", "weakest") or rule["rebalance"] not in ("weekly", "monthly"):
        raise ValueError("請選最強或最弱，並按週或月調倉。 / Select strongest or weakest, rebalanced weekly or monthly.")
    return rule


def book_keys(strategy=None):
    if normalize_strategy(strategy) == DEFAULT:
        return ("ranked_top3", "equal_hold", "equal_weekly")
    return ("ranked", "equal_hold", "equal_rebalanced")


def decision_windows(calendar, rule):
    """Yield lookback start, completed signal close and next execution open."""
    lookback = rule["lookback_sessions"]
    for i in range(lookback, len(calendar) - 1):
        signal, trade = calendar[i:i + 2]
        if rule["rebalance"] == "monthly":
            crossed = signal[:7] != trade[:7]
        else:
            crossed = date.fromisoformat(signal).isocalendar()[:2] != date.fromisoformat(trade).isocalendar()[:2]
        if crossed:
            yield calendar[i - lookback], signal, trade


def rank(data, days, earliest_trade, rule, symbols):
    """One ranking definition for live Qlib runs and archived scenario inspection."""
    decisions = []
    direction = -1 if rule["rank_direction"] == "strongest" else 1
    for prior, signal_day, trade_day in decision_windows(days, rule):
        if trade_day < earliest_trade:
            continue
        ranks = [{"symbol": s, "score": data[s][signal_day]["close"] / data[s][prior]["close"] - 1}
                 for s in symbols]
        ranks.sort(key=lambda row: (direction * row["score"], row["symbol"]))
        decisions.append({"lookback_start": prior, "signal_date": signal_day, "trade_date": trade_day,
                          "ranking": ranks, "selected": [row["symbol"] for row in ranks[:rule["top_k"]]]})
    return decisions
