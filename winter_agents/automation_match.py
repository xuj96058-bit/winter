"""Match prospective local tickets against completed USD regular-session bars."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
import math
import sqlite3

from . import automation_book as a
from . import macro_paper, ndxbots_intraday_quotes as quotes, vibe_paper_quotes as cal
from . import strategy_paper

MINUTE = timedelta(minutes=1)
FRESH = timedelta(minutes=3)


def _market(symbol, through, at):
    local = at.astimezone(cal.NY)
    day = local.date()
    opening, close = cal.opens(day.isoformat()), macro_paper._closing(day.isoformat())
    chart = macro_paper._macro_chart(symbol, opening, close, "1m")
    bars = quotes._minute_rows(chart, opening, close, min(local, close))
    if not bars or local - a.stamp(bars[-1]["at"]) - MINUTE > FRESH:
        raise ValueError("stale_minute_bar")
    actions = {}
    if through and through < day.isoformat():
        first = date.fromisoformat(cal.following(through))
        _, actions = quotes._daily_reference(symbol, first, day, chart=macro_paper._macro_chart)
    elif not through and chart.get("events",{}).get("splits"):
        raise ValueError("split_on_entry")
    return bars, actions


def _actions(db,b,s,events,day,at):
    if not b["positions"].get(s) or b["actions"].get(s,day) >= day or s in b.get("split_symbols",()):
        return
    for d,row in sorted(events.items()):
        if not b["actions"][s] < d <= day:
            continue
        if row.get("split_ratio",1) != 1:
            b["halt"] = "split_review_required"
            b.setdefault("split_symbols",[]).append(s)
            a.log(db,b,"split:"+s+":"+d,b["halt"],at,symbol=s,session=d,ratio=row["split_ratio"])
            return
        amount = round(b["positions"][s] * row.get("dividend",0),8)
        if amount:
            a.log(db,b,"div:"+s+":"+d,"dividend",at,amount=amount,symbol=s,session=d)
            b["cash"] = round(b["cash"]+amount,8)
        # A later split can interrupt a multi-session catch-up before the loop finishes.
        b["actions"][s] = d
    b["actions"][s] = day


def _protect(db,b,s,bar,at):
    stop = b["stops"].get(s)
    if not stop or not bar["volume"]:
        return
    if stop.get("triggered") or bar["low"] <= stop["loss"]:
        price = bar["open"] if stop.get("triggered") else min(bar["open"],stop["loss"])
        reason = "stop_loss"
        stop["triggered"] = True
    elif bar["high"] >= stop["profit"]:
        price = max(bar["open"],stop["profit"])
        reason = "take_profit"
    else:
        return
    qty = min(b["positions"][s],int(bar["volume"]))
    a.fill(db,b,"exit:"+s+":"+bar["at"],s,-qty,price,10,at,reason=reason,bar=bar["at"])
    for key,o in list(b["pending"].items()):
        if o["symbol"] == s:
            a.finish(db,b,key,"protection_exit",at)


def _news(db,b,key,o,bar,at):
    s, limit = o["symbol"],o["entry_price"]
    buying = o["side"] == "buy"
    if not bar["volume"] or (bar["low"] > limit if buying else bar["high"] < limit):
        return
    if buying:
        price = min(bar["open"],limit)
        if b["halt"] or s in b["positions"] or price <= o["stop_loss"]:
            a.finish(db,b,key,"entry_risk_block",at)
            return
        # Re-price risk at the actual executable price. No margin or pyramiding.
        nav = b["nav"]
        remaining = max(0., nav*.5 - (nav-b["cash"]))
        unit_loss = price - o["stop_loss"] + .001*(price+o["stop_loss"])
        qty = min(o["quantity"], int(bar["volume"]), int(b["cash"]/(price*1.001)),
                  int(remaining/price), int(nav*b["max_position_pct"]/100/price), int(nav*.005/unit_loss))
    else:
        price = max(bar["open"],limit)
        qty = min(o["quantity"], b["positions"].get(s,0), int(bar["volume"]))
    if qty <= 0:
        a.finish(db,b,key,"no_capacity",at)
        return
    a.fill(db,b,key,s,qty if buying else -qty,price,o["commission_bps"],at,reason="news_limit",bar=bar["at"])
    if buying:
        b["actions"][s] = a.stamp(bar["at"]).astimezone(cal.NY).date().isoformat()
        b["stops"][s] = {"loss":o["stop_loss"],"profit":o["take_profit"]}
    elif s in b["positions"] and s in b["stops"] and o.get("stop_loss"):
        if 0 < o["stop_loss"] < price:
            b["stops"][s]["loss"] = max(b["stops"][s]["loss"],o["stop_loss"])
    a.finish(db,b,key,"filled" if qty == o["quantity"] else "partial_remainder_cancelled",at)
    if buying and bar["low"] <= o["stop_loss"]:
        # A limit buy can cross its stop in the same bar. A favourable high may have
        # preceded entry. Budget the volume only once and latch any unfilled stop.
        remaining = int(bar["volume"]) - qty
        if remaining:
            _protect(db,b,s,dict(bar,volume=remaining),at)
        else:
            b["stops"][s]["triggered"] = True
        if s in b["positions"]:
            a.log(db,b,"pending-stop:"+key,"stop_pending",at,symbol=s,bar=bar["at"],
                  quantity=b["positions"][s],reason="volume_exhausted")


def _opening(db,b,prices,at):
    """Freeze simultaneous targets at a common opening NAV. Never use the later close."""
    orders = list(b["pending"].items())
    if not orders:
        return
    opening = a.stamp(orders[0][1]["opening"])
    if at < opening + MINUTE:
        return
    symbols = set(b["positions"]) | {o["symbol"] for _,o in orders}
    if any(not prices.get(s) or a.stamp(prices[s][0][0]["at"]) != opening for s in symbols):
        raise ValueError("opening_quotes_incomplete")
    bars = {s:prices[s][0][0] for s in symbols}
    b["marks"].update({s:bars[s]["open"] for s in b["positions"]})
    a.mark(b)
    opening_nav = b["nav"]
    changes = []
    for key,o in orders:
        s = o["symbol"]
        if (a.stamp(o["opening"]) != opening or a.stamp(o["created"]) >= opening or
                o["version"] != b["version"] or o["target_pct"] > b["max_position_pct"]):
            raise ValueError("invalid_opening_order")
        target = math.floor(opening_nav*o["target_pct"]/100/bars[s]["open"])
        delta = target - b["positions"].get(s,0)
        changes.append((delta>0,s,key,delta,o))
    for buy,s,key,delta,o in sorted(changes):
        if not delta or (buy and b["halt"]):
            a.finish(db,b,key,"risk_block" if delta else "at_target",at)
            continue
        price = bars[s]["open"]*(1+(1 if buy else -1)*o["slippage_bps"]/10000)
        qty = min(abs(delta), int(bars[s]["volume"]))
        if buy:
            qty = min(qty, int(b["cash"]/(price*(1+o["commission_bps"]/10000))),
                      max(0,int(opening_nav*b["max_position_pct"]/100/price)-b["positions"].get(s,0)))
        if not qty:
            a.finish(db,b,key,"no_capacity",at)
            continue
        a.fill(db,b,key,s,qty if buy else -qty,price,o["commission_bps"],at,reason="next_open",bar=bars[s]["at"])
        if buy:
            b["actions"][s] = opening.astimezone(cal.NY).date().isoformat()
        a.finish(db,b,key,"filled" if qty == abs(delta) else "partial_remainder_cancelled",at)


def _review(db,b,at):
    """Seal prior sessions before applying this poll's trades, prices or corporate actions."""
    day = cal.latest(at)
    if b["last_review"] and day <= b["last_review"]:
        return
    prior = b["last_review"] or cal.latest(a.stamp(b["created"]))
    if prior >= day:
        return
    report = a.reconcile(db,b)
    last_change = db.execute("""SELECT stamp FROM journal WHERE account=?
                              AND kind IN ('fill','dividend') ORDER BY seq DESC LIMIT 1""",
                             (b["account"],)).fetchone()
    while prior < day:
        prior = cal.following(prior)
        closing = macro_paper._closing(prior)
        if prior < day or (last_change and a.stamp(last_change[0]) > closing+FRESH):
            outcome, details = "missed_review", {}
        else:
            stale = sorted(s for s in b["positions"] if not b["last_bar"].get(s)
                           or a.stamp(b["last_bar"][s])+MINUTE != closing)
            outcome = "missing_close" if stale else "reconciled"
            pending = sum(a.stamp(o["created"]) <= closing < a.stamp(o["expires_at"])
                          for o in b["pending"].values())
            details = dict(report, stale=stale, pending=pending, halt=b["halt"])
            if stale:
                details["nav"] = None
        a.log(db,b,"day:"+prior,outcome,at,session=prior,**details)
        b["last_review"] = prior


def _trim(db,b,at,workflow):
    from . import news_signal_auto
    allowed = b["enabled"]
    generation = None
    if b["account"] == a.NEWS and b["pending"]:
        from .news_signal_replay import MANAGED_VERSION
        try:
            state = news_signal_auto.status()
        except (sqlite3.Error, OSError, ValueError, TypeError):
            # A missing research service must never suspend protective exits.
            state = {"enabled":False}
        generation = state.get("started_at")
        allowed = allowed and state.get("enabled") is True and b["version"] == MANAGED_VERSION
    for key,o in list(b["pending"].items()):
        if a.stamp(o["expires_at"]) <= at:
            a.finish(db,b,key,"expired",at)
            continue
        if o["source"] == "strategy":
            try:
                grant = strategy_paper.validated_grant(workflow,o["grant_id"])
            except ValueError:
                a.finish(db,b,key,"authorization_invalid",at)
                continue
            if ("strategy:"+grant["account_id"] != b["account"] or grant["version_id"] != b["version"]
                    or o["version"] != b["version"]):
                raise ValueError("wrong_strategy_account")
        if not allowed or (o["source"] == "news" and
                (not generation or o.get("generation") != generation or o.get("version") != b["version"])):
            a.finish(db,b,key,"revoked",at)


def advance(workflow, account, *, market=None):
    with a.connection() as db:
        b = a.read(db,account)
    at = a.now()
    local = at.astimezone(cal.NY)
    day = local.date().isoformat()
    symbols = set(b["positions"]) | {r["symbol"] for r in b["pending"].values()
                                    if a.stamp(r["expires_at"]) > at}
    session = cal.session(local.date()) and cal.opens(day)+MINUTE <= at <= macro_paper._closing(day)+FRESH
    prices, failed = {}, []
    if symbols and session:
        with ThreadPoolExecutor(max_workers=min(6,len(symbols))) as pool:
            tasks = {pool.submit(market or _market,s,b["actions"].get(s),at):s for s in symbols}
            for task in as_completed(tasks):
                s = tasks[task]
                try:
                    prices[s] = task.result()
                except (ValueError, TypeError, KeyError, IndexError, OSError, ArithmeticError, AttributeError):
                    failed.append(s)
    at = a.now()
    with a.connection(write=True,registry=workflow.path if account != a.NEWS else None) as db:
        current = a.read(db,account)
        if current["head"] != b["head"]:
            return ["concurrent_update"]
        b = current
        original_digest = a.digest(a.encode(b))
        _review(db,b,at)
        _trim(db,b,at,workflow)
        for s,(bars,actions) in list(prices.items()):
            if not bars or not timedelta(0) <= at-a.stamp(bars[-1]["at"])-MINUTE <= FRESH:
                failed.append(s)
                del prices[s]
                continue
            _actions(db,b,s,actions,day,at)
        blocked = set(b.get("split_symbols",()))
        if b["halt"] == "split_review_required" and not blocked:
            # Legacy account without an identified split symbol.
            a.save(db,b)
            return [b["halt"]]
        if session and account != a.NEWS and not failed and not blocked:
            _opening(db,b,prices,at)
        ticks = []
        for s,(bars,_) in prices.items():
            if s in blocked:
                continue
            for row in bars:
                start = a.stamp(row["at"])
                if not (cal.opens(day) <= start < macro_paper._closing(day) and timedelta(0) <= at-start-MINUTE <= FRESH):
                    continue
                if (s not in b["last_bar"] or start > a.stamp(b["last_bar"][s])):
                    ticks.append((start,s,row))
        # Existing positions get priority. A missing minute of a held symbol must
        # suspend new entries even for an alphabetically earlier symbol.
        for start,s,row in sorted(ticks,key=lambda v:(v[0],v[1] not in b["positions"],v[1])):
            if s in b["positions"]:
                last = a.stamp(b["last_bar"][s]) if s in b["last_bar"] else None
                expected = (last+MINUTE if last and last >= cal.opens(day) else cal.opens(day))
                if expected < start:
                    a.log(db,b,"gap:"+s+":"+row["at"],"quote_gap",at,symbol=s,expected=a.iso(expected))
                    failed.append(s)
                _protect(db,b,s,row,at)
            if account == a.NEWS:
                for key,o in list(b["pending"].items()):
                    if o["symbol"] != s or not a.stamp(o.get("checked_through",o["created"])) < start < a.stamp(o["expires_at"]):
                        continue
                    # A subsequent poll or restart must not backfill a bar skipped for risk.
                    o["checked_through"] = row["at"]
                    if failed and o["side"] == "buy":
                        a.log(db,b,"skip:"+key+":"+row["at"],"entry_price_gap",at,
                              symbol=s,order=key,bar=row["at"],missing=sorted(set(failed)))
                    else:
                        _news(db,b,key,o,row,at)
            if s in b["positions"]:
                b["marks"][s] = row["close"]
                b["last_bar"][s] = row["at"]
            a.mark(b)
        if a.digest(a.encode(b)) != original_digest:
            a.save(db,b)
        return (["market_gap"] if failed else []) + ([b["halt"]] if b["halt"] else [])


def tick(workflow):
    failures = []
    if not a.path().exists():
        return failures
    with a.connection() as db:
        accounts = [r[0] for r in db.execute("SELECT account FROM books")]
    for account in accounts:
        try:
            failures.extend(account+":"+msg for msg in advance(workflow,account))
        except (ValueError,KeyError,TypeError,OSError,ArithmeticError,sqlite3.Error) as err:
            failures.append(account+":"+type(err).__name__)
    return failures
