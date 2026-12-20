"""Offline, long-only news hypothesis and indicative USD risk tickets. Never sends orders."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from functools import lru_cache
import json
import math
import re

from . import custom_pool_data as pool
from . import news_signal_market as market
from . import sector_history_archive as sectors

VERSION = "issuer-reported-growth-atr-v1"
EVENT_TYPES = {"COST": "monthly_net_sales_yoy", "AAPL": "quarterly_revenue_yoy",
               "NVDA": "quarterly_revenue_yoy"}
ATR_PERIOD = 14
STOCK_SNAPSHOT = "00bc1285f1e65d7d52647d53686a99ee34e3bdc5771d3515ce1ada8e33b6d846"
QQQ_SNAPSHOT = "8d258bb64a495df536688a5f64dbbc05d329b602702be87a9e7f40f41ca7226c"
DEFAULT_POLICY = {
    "risk_fraction": 0.005, "stock_cap_fraction": 0.05, "etf_cap_fraction": 0.05,
    "gross_cap_fraction": 0.50, "atr_multiple": 1.5, "reward_multiple": 2.0,
    "cost_bps": 10.0, "max_event_age_hours": 72, "max_price_age_days": 4,
}
# Managed proposals use the existing research gross and loss ceilings. A separate,
# lower single-name ceiling can still be supplied explicitly in the mandate.
MANAGED_POLICY = dict(DEFAULT_POLICY, stock_cap_fraction=DEFAULT_POLICY["gross_cap_fraction"],
                      etf_cap_fraction=DEFAULT_POLICY["gross_cap_fraction"])
CENT = Decimal("0.01")
SYMBOL = re.compile(r"[A-Z]{1,6}(?:-[A-Z])?\Z")


def _sector(symbol):
    raw_manifest = (sectors.SNAPSHOT / "manifest.json").read_bytes()
    if sectors.hash_bytes(raw_manifest) != sectors.MANIFEST_SHA256:
        raise ValueError("invalid_sector_manifest")
    manifest = json.loads(raw_manifest)
    receipt = manifest["files"][symbol]
    raw = (sectors.SNAPSHOT / (symbol + ".json")).read_bytes()
    if sectors.hash_bytes(raw) != receipt["sha256"]:
        raise ValueError("invalid_price_archive")
    bars, checks = sectors.decode(raw, symbol)
    if any(receipt[key] != value for key, value in checks.items()):
        raise ValueError("invalid_price_receipt")
    return bars, manifest, receipt


@lru_cache(maxsize=1)
def _sessions():
    # The frozen issuer calendar has its own checksum and needs no past or future price.
    sessions, _ = pool._calendar()
    return tuple(sessions)


def load_price_history(symbol, *, as_of=None, require_observed=False):
    """Read the frozen historical study or a verified equity vintage for a later decision."""
    if not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol):
        raise ValueError("invalid_symbol")
    unarchived_etf = market.is_equity_etf(symbol) and symbol not in sectors.SYMBOLS and symbol != "QQQ"
    if unarchived_etf and as_of is None:
        raise ValueError("missing_symbol_archive")
    if as_of is not None and market.symbol_pool(symbol):
        cutoff = _timestamp(as_of)
        if (cutoff.date() > market.FROZEN_END + timedelta(days=1)
                or (symbol in sectors.SYMBOLS and require_observed) or unarchived_etf):
            return market.prices_as_of(symbol, cutoff, require_observed=require_observed)
    if symbol in sectors.SYMBOLS:
        bars, manifest, receipt = _sector(symbol)
        for day, numerator, denominator in receipt["splits"]:
            for d, row in bars.items():
                if d < day:
                    for field in ("open", "high", "low", "close"):
                        row[field] *= numerator / denominator
            bars[day]["split_on_session"] = True
        source = dict(symbol=symbol, asset_class="etf", archive="sector_history",
                      manifest_sha256=sectors.MANIFEST_SHA256, sha256=receipt["sha256"],
                      captured_at=manifest["retrieved_utc"])
    else:
        snapshot = QQQ_SNAPSHOT if symbol == "QQQ" else STOCK_SNAPSHOT
        manifest = json.loads(pool._get("manifests", snapshot))
        if symbol not in manifest["files"]:
            raise ValueError("missing_symbol_archive")
        receipt = manifest["files"][symbol]
        sessions, closes = pool._calendar()
        # Passing a pinned receipt makes this existing reader strictly content-addressed/offline.
        daily, _, _, _ = pool._symbol(symbol, sessions, closes, expected=receipt, keep=True)
        valid_dates = sessions[-(len(closes) + receipt["available_warmup"]):]
        bars = {day: daily[day] for day in valid_dates}
        source = dict(symbol=symbol, asset_class="etf" if receipt["type"] == "ETF" else "stock",
                      archive="custom_pool", manifest_sha256=snapshot, sha256=receipt["raw"]["1d"],
                      input_digests=receipt["raw"], captured_at=None)
    for row in bars.values():
        row["symbol"] = symbol
    source.update(start=min(bars), end=max(bars), currency="USD", historical_reconstruction=True,
                  release_rule="US session dated D is used from 00:00 UTC on D+1")
    return bars, source


def _timestamp(value):
    try:
        stamp = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_timestamp") from exc
    if stamp.utcoffset() is None:
        raise ValueError("timezone_required")
    return stamp.astimezone(timezone.utc)


def _number(value):
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ValueError("invalid_number")
    return Decimal(str(value))


def _settings(overrides, *, managed=False):
    overrides = {} if overrides is None else overrides
    if not isinstance(overrides, dict) or overrides.keys() - DEFAULT_POLICY.keys():
        raise ValueError("invalid_risk_policy")
    defaults = MANAGED_POLICY if managed else DEFAULT_POLICY
    settings = {key: _number(value) for key, value in (defaults | overrides).items()}
    for key, value in settings.items():
        if key.endswith("_fraction") and not 0 < value <= 1:
            raise ValueError("invalid_risk_policy")
        if key == "cost_bps":
            if not 0 <= value <= 1000:
                raise ValueError("invalid_risk_policy")
        elif value <= 0:
            raise ValueError("invalid_risk_policy")
    return settings


def _close_window(bars, cutoff, symbol, settings, require_atr):
    rolling = isinstance(bars, market.SessionPrices)
    eligible = (market.eligible_sessions(bars.calendar, cutoff) if rolling else
                [session for session in _sessions() if session < cutoff.date().isoformat()])
    needed = ATR_PERIOD + 1 if require_atr else 1
    if len(eligible) < needed:
        raise ValueError("insufficient_history")
    last = eligible[-1]
    if (cutoff.date() - date.fromisoformat(last)).days > settings["max_price_age_days"]:
        raise ValueError("stale_price")
    # Outside the frozen calendar, the most recent completed market session cannot be verified.
    if not rolling and cutoff.date() > date.fromisoformat(_sessions()[-1]) + timedelta(days=1):
        raise ValueError("outside_verified_calendar")
    rows = []
    for day in eligible[-needed:]:
        if day not in bars:
            raise ValueError("missing_session")
        row = bars[day]
        if row.get("date", day) != day or row.get("symbol", symbol) != symbol:
            raise ValueError("price_identity_mismatch")
        if row.get("split_on_session") and rows:
            raise ValueError("split_in_atr_window")
        lo, hi, close = (_number(row.get(key)) for key in ("low", "high", "close"))
        if not 0 < lo <= close <= hi:
            raise ValueError("invalid_bar")
        rows.append((lo, hi, close))
    if not require_atr:
        return last, rows[-1][2], None
    ranges = [max(hi-lo, abs(hi-previous[2]), abs(lo-previous[2]))
              for previous, (lo, hi, _) in zip(rows, rows[1:])]
    return last, rows[-1][2], sum(ranges) / ATR_PERIOD


def _portfolio(portfolio):
    values = {"cash": 100000.0, "held_shares": 0, "other_exposure": 0.0}
    if portfolio is not None:
        if (not isinstance(portfolio, dict) or "cash" not in portfolio
                or portfolio.keys() - values.keys() - {"related_exposure"}):
            raise ValueError("invalid_portfolio")
        values.update({key: portfolio[key] for key in values if key in portfolio})
    cash = _number(values["cash"])
    held = values["held_shares"]
    others = _number(values["other_exposure"])
    if type(held) is not int or held < 0 or cash < 0 or others < 0:
        raise ValueError("invalid_portfolio")
    return cash, held, others


def reference_close(symbol, bars, as_of):
    """Mark hypothetical holdings using only a verified, already released session in USD."""
    if not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol):
        raise ValueError("invalid_symbol")
    _, close, _ = _close_window(bars, _timestamp(as_of), symbol, _settings(None), False)
    return float(close)


def _stop(price, atr, multiple):
    return (price - atr * multiple).quantize(CENT, rounding=ROUND_FLOOR)


def _strategy_profit_target(price, atr, settings):
    distance = price - _stop(price, atr, settings["atr_multiple"])
    return (price + distance * settings["reward_multiple"]).quantize(CENT, rounding=ROUND_CEILING)


def _buy_capacity(price, stop, asset_class, state, settings):
    cash, held, others = state
    nav = cash + others + held * price
    fee = settings["cost_bps"] / 10000
    loss = price - stop + fee * (price + stop)
    unit_cost = price * (1 + fee)
    limits = {
        "risk_budget": int(nav * settings["risk_fraction"] / loss) - held,
        "single_position": int(nav * settings[asset_class + "_cap_fraction"] / price) - held,
        "gross_exposure": int(max(0, nav * settings["gross_cap_fraction"] - others) / price) - held,
        "cash": int(cash.quantize(CENT, rounding=ROUND_FLOOR) / unit_cost),
    }
    cap = max(0, min(limits.values()))
    return cap, [key for key, value in limits.items() if max(0, value) == cap], loss, unit_cost


def _buy_costs(risk, qty, loss_per_share, unit_cost):
    risk.update(indicative_risk_usd=float(qty * loss_per_share),
                estimated_cash_required=float((qty * unit_cost).quantize(CENT, rounding=ROUND_CEILING)))


def _buy_size(risk, price, atr, symbol, state, settings):
    # Historical v1 receipts keep their original sizing policy and stop.
    stop = _stop(price, atr, settings["atr_multiple"])
    if atr <= 0 or not 0 < stop < price:
        raise ValueError("invalid_stop_distance")
    asset_class = "etf" if market.is_equity_etf(symbol) else "stock"
    qty, binding, loss_per_share, unit_cost = _buy_capacity(price, stop, asset_class, state, settings)
    cash, held, others = state
    risk.update(asset_class=asset_class, atr14=float(atr), risk_budget=float((cash + held * price + others)
                * settings["risk_fraction"]), stop_loss=float(stop), limit_reasons=binding,
                take_profit=float(_strategy_profit_target(price, atr, settings)))
    _buy_costs(risk, qty, loss_per_share, unit_cost)
    return qty


def _managed_size(event, report, risk, price, atr, state, settings, related, as_of):
    from . import news_model_context, news_risk_manager
    from .equity_etfs import exposure_group
    cash, held, others = state
    nav = cash + others + held * price
    side = event["direction"]
    buy = side == "buy"
    asset_class = risk["asset_class"]

    def pct(value):
        return round(float(value * 100 / nav), 4) if nav else 0.0

    if atr is None or atr <= 0:
        raise ValueError("invalid_stop_distance")
    choices = {}
    candidates = []
    exhausted = set()
    # Fixed sizing has one policy stop. It must never switch to a tighter stop
    # simply to admit an otherwise infeasible proposal.
    fixed = news_model_context.provider() is None
    multiples = (str(settings["atr_multiple"]),) if fixed else news_risk_manager.STOP_ATR_MULTIPLES
    for multiple in multiples:
        stop = _stop(price, atr, Decimal(multiple))
        if not 0 < stop < price:
            continue
        if buy:
            cap, limits, loss_per_share, unit_cost = _buy_capacity(price, stop, asset_class, state, settings)
        else:
            cap, limits, loss_per_share, unit_cost = held, ["held_shares"], Decimal(0), Decimal(0)
        if cap == 0:
            exhausted.update(limits)
            continue
        choices[Decimal(multiple)] = (stop, cap, limits, loss_per_share, unit_cost)
        candidates.append(dict(atr_multiple=multiple, stop_price=float(stop), capacity_shares=cap,
                               full_capacity_weight_pct=pct((held + cap if buy else held - cap) * price),
                               loss_per_new_share_usd=float(loss_per_share) if buy else None,
                               capacity_limits=limits))
    if not candidates:
        if not exhausted:
            raise ValueError("invalid_stop_distance")
        risk["limit_reasons"] = sorted(exhausted)
        return 0

    context = dict(symbol=event["symbol"], side=side, asset_class=asset_class, as_of=as_of,
                   sector_etf=report.get("related_etf") or event.get("sector_etf"),
                   exposure_group=exposure_group(event["symbol"]), nav_usd=float(nav),
                   free_cash_usd=float(cash), existing_shares=held, other_exposure_usd=float(others),
                   related_exposure_usd=float(related), related_exposure_pct=pct(related),
                   current_weight_pct=pct(held * price), gross_exposure_pct=pct(others + held * price),
                   maximum_feasible_weight_pct=(max(r["full_capacity_weight_pct"] for r in candidates)
                                                if buy else pct(held * price)),
                   reference_price=float(price), last_session=risk["last_session"], atr14=float(atr),
                   strategy_take_profit=risk["take_profit"], feasible_stops=candidates,
                   position_ceiling_pct=float(100 * settings[asset_class + "_cap_fraction"]),
                   gross_ceiling_pct=float(100 * settings["gross_cap_fraction"]),
                   loss_budget_pct=float(100 * settings["risk_fraction"]),
                   loss_budget_usd=float(nav * settings["risk_fraction"]), evidence_grade=report.get("evidence_grade"))
    if fixed:
        context["policy_atr_multiple"] = multiples[0]
    from .local_trading_desk import dispatch
    receipt = dispatch("Risk", "risk.size_news_position", {
        "symbol": event.get("symbol"), "evidence_id": event.get("evidence_id"), "as_of": as_of,
        "side": context["side"]}, lambda: news_risk_manager.review(report, context))
    risk["manager"] = receipt
    receipt.update(final_weight_pct=context["current_weight_pct"], binding_limits=[])
    if receipt["status"] != "decided":
        raise ValueError("risk_manager_unavailable")
    allocation = receipt.get("capacity_pct")
    multiplier = receipt.get("stop_atr_multiple")
    if (type(allocation) is not int or not 1 <= allocation <= 100 or type(multiplier) not in (int, float)
            or not math.isfinite(multiplier) or Decimal(str(multiplier)) not in choices):
        raise ValueError("risk_manager_unavailable")
    stop, capacity, capacity_limits, loss, cost = choices[Decimal(str(multiplier))]
    requested_shares = Decimal(capacity * allocation) / 100
    qty = max(1, int(requested_shares))
    held_after = held + qty if buy else held - qty
    binding = list(capacity_limits) if qty == capacity else []
    if requested_shares < 1:
        binding.append("minimum_one_share")
    binding.append("manager_target")
    applied_stop = float(stop) if held_after else None
    receipt.update(capacity_shares=capacity, capacity_limits=capacity_limits,
                   requested_weight_pct=pct((held + requested_shares if buy else held - requested_shares) * price),
                   final_weight_pct=pct(held_after * price), binding_limits=binding,
                   stop_loss=applied_stop, stop_applies_to="resulting_long" if held_after else "closed_position")
    risk.update(limit_reasons=binding, stop_loss=applied_stop)
    if buy:
        _buy_costs(risk, qty, loss, cost)
    return qty


def evaluate_event(event, *, as_of, bars, portfolio=None, policy=None, manager=False):
    """Evaluate one event using only reference prices released by its decision time.

    portfolio specifies hypothetical free USD cash, whole shares held in this name and
    the market value of other investments or reservations. related_exposure identifies
    the subset of other investments in the same industry. manager=True invokes the
    risk manager and checks its target against portfolio and stop-loss limits.
    """
    event = event if isinstance(event, dict) else {}
    strategy = dict(version=VERSION, symbol=event.get("symbol"), action="hold", reason="unverified_event")
    risk = dict(status="blocked", reason="unverified_event", quantity=0, entry_price=None,
                stop_loss=None, take_profit=None, position_value=0.0, estimated_cash_required=0.0,
                last_session=None, limit_reasons=[])
    result = dict(mode="historical_intent_only", as_of=None, strategy=strategy, risk=risk)
    try:
        cutoff = _timestamp(as_of)
        result["as_of"] = cutoff.isoformat()
        settings = _settings(policy, managed=manager)
        if manager:
            from . import news_model_context
            if news_model_context.provider() is None:
                # The discretionary manager's larger maximum is not a fixed-size target.
                # Preserve the tighter of each existing fixed and caller-supplied limit.
                defaults = _settings(None)
                for key in ("risk_fraction", "stock_cap_fraction", "etf_cap_fraction", "gross_cap_fraction"):
                    settings[key] = min(settings[key], defaults[key])
                settings["cost_bps"] = max(settings["cost_bps"], defaults["cost_bps"])
        if not isinstance(event.get("evidence_id"), str) or not event["evidence_id"].strip():
            raise ValueError("missing_evidence")
        published = _timestamp(event["published_at"])
        observed = _timestamp(event["available_at"])
        if not published <= observed <= cutoff:
            raise ValueError("evidence_outside_cutoff")
        if event.get("direction") == "hold":
            # An inconclusive article is an intentional abstention even if it has no issuer or number.
            reason = event.get("reason") or "news_rule_abstained"
            strategy["reason"] = reason
            risk.update(status="no_action", reason=reason)
            return result
        if (cutoff - published).total_seconds() > settings["max_event_age_hours"] * 3600:
            raise ValueError("expired_evidence")
        symbol = strategy["symbol"]
        if not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol):
            raise ValueError("invalid_symbol")
        if event.get("event_type") == "weekly_sector_news":
            from . import news_sector_strategy
            if not news_sector_strategy.valid_event(event, cutoff):
                raise ValueError("invalid_weekly_sector_evidence")
            strategy.update(version=event["rule_id"], action=event["direction"], reason=event["reason"])
        elif event.get("event_type") == "issuer_reported_revenue_yoy":
            from . import investment_research
            if not investment_research.valid_event(event, cutoff):
                raise ValueError("invalid_issuer_research_evidence")
            strategy.update(version=event["rule_id"], action=event["direction"], reason=event["reason"])
        elif symbol not in EVENT_TYPES or event.get("event_type") != EVENT_TYPES[symbol]:
            strategy["reason"] = "no_enabled_event_rule"
        else:
            growth = _number(event["observed_pct"])
            expected = "buy" if growth >= 10 else "sell" if growth <= -10 else "hold"
            if event.get("direction") != expected:
                raise ValueError("signal_evidence_mismatch")
            strategy.update(action=expected, reason="issuer_growth_threshold")
        if strategy["action"] == "hold":
            risk.update(status="no_action", reason=strategy["reason"])
            return result
        long_entry = strategy["action"] == "buy"
        state = _portfolio(portfolio)
        if not long_entry and not state[1] and (manager or event.get("event_type") == "weekly_sector_news"):
            risk["reason"] = "no_long_position"
            return result
        last_day, close, atr = _close_window(bars, cutoff, symbol, settings, long_entry or manager)
        # Indications are denominated in tradable US cents, never future opening prices.
        price = close.quantize(CENT, rounding=ROUND_CEILING if long_entry else ROUND_FLOOR)
        if price <= 0:
            raise ValueError("invalid_reference_price")
        risk.update(last_session=last_day, entry_price=float(price))
        if manager:
            risk["asset_class"] = "etf" if market.is_equity_etf(symbol) else "stock"
            risk["atr14"] = float(atr)
            if long_entry:
                nav = state[0] + state[1] * price + state[2]
                risk.update(risk_budget=float(nav * settings["risk_fraction"]),
                            take_profit=float(_strategy_profit_target(price, atr, settings)))
            from . import investment_research
            related = _number((portfolio or {}).get("related_exposure", 0))
            if not 0 <= related <= state[2]:
                raise ValueError("invalid_portfolio")
            report = investment_research.build_report(event, as_of=cutoff)
            strategy["take_profit"] = risk["take_profit"]
            qty = _managed_size(event, report, risk, price, atr, state, settings, related, cutoff.isoformat())
        elif long_entry:
            qty = _buy_size(risk, price, atr, symbol, state, settings)
        else:
            qty = state[1]
        if qty <= 0:
            risk["reason"] = "zero_risk_capacity" if long_entry else "no_long_position"
            return result
        risk.update(status="approved", reason="within_limits" if long_entry else "reduce_existing_long",
                    quantity=qty, position_value=float(qty * price))
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        risk["reason"] = str(exc) if isinstance(exc, ValueError) else "invalid_input"
        if manager and risk["reason"] == "risk_manager_unavailable":
            risk["status"] = "pending"
        if risk["reason"].startswith("risk_manager_") and "manager" in risk:
            risk["limit_reasons"] = [risk["reason"]]
            risk["manager"]["binding_limits"] = [risk["reason"]]
    return result

