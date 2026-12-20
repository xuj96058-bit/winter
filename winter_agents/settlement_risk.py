"""Read-only check of an existing drawdown limit using previously signed, unpatched daily accounts.

No price reads, fills, jobs, model fitting or extra hypotheses. An incomplete account can
establish a breach before a gap. It cannot prove compliance after the last verified day.
"""
from __future__ import annotations

from datetime import date
import math
import sqlite3
import zlib

from .alpha_lab import protocol, registry
from .alpha_lab.phase10 import artifacts, design
from .settlement_review import core


def _need(value):
    if not value:
        raise ValueError("缺口日期、帳戶或持倉明細無法一致核對。")


def _first_gap(book, report, days):
    """Missing closes and failed sales are different events. The earlier one takes precedence."""
    state = book["matched"]
    _need(type(state) is bool and book["scenario"] == "base" and not book["quality_issues"])
    if state:
        _need(not any(book[k] for k in ("missing_prices", "missing_liquidity", "stale_marks", "unresolved")))
        _need(not report.get("earliest"))
        return None
    missing = report["missing_marks"]
    _need(book["stale_marks"] == report["stale_marks"] == sum(r["count"] for r in missing))
    _need(book["unresolved"] == report["unclosed"])
    _need(all(t["first"] in days and t["last"] in days and t["first"] <= t["last"] and t["count"] > 0
              for t in missing))
    order_days = [t["day"] for t in report["orders"] if
                  {"missing_exit", "missing_liquidity", "missing_entry", "price_basis_mismatch"}.intersection(t["reasons"])]
    _need(len(order_days) == book["missing_prices"] + book["missing_liquidity"])
    first = min(order_days + [r["first"] for r in missing], default=None)
    _need(first in days and first == report["earliest"] and book["drawdown"] is None and book["net"] is None)
    return first


def _measure(rows, days, stop, limit):
    _need(len(days) == len(rows) and len(days) > 0 and 0 < stop <= len(days))
    _need(days == sorted(set(days)) and all(date.fromisoformat(d).isoformat() == d for d in days))
    _need(math.isfinite(limit) and 0 < limit < 1)
    peak = 1.
    high = days[0]
    biggest = 0.
    low = top = breach = None
    series = []
    for day, r in zip(days[:stop], rows[:stop], strict=True):
        _need(day == r["day"] and all(type(r[k]) in (int, float) and math.isfinite(r[k])
                                      for k in ("cash", "nav", "exposure", "audit_error")))
        _need(r["cash"] >= 0 and r["exposure"] >= 0 and r["nav"] > 0 and 0 <= r["audit_error"] <= 1.e-10)
        _need(math.isclose(r["cash"] + r["exposure"], r["nav"], rel_tol=1.e-10, abs_tol=1.e-10))
        if r["nav"] >= peak:
            peak, high = r["nav"], day
        dd = 1. - r["nav"] / peak
        series.append(dd)
        if dd > biggest:
            biggest, top, low = dd, high, day
        if dd > limit + 1.e-12 and breach is None:
            breach = day
    return dict(days=stop, begin=days[0], end=days[stop-1], only_before_gap=stop < len(days),
                drawdown=biggest, peak=top, trough=low, first_above=breach, values=series)


def from_archive(rid, model):
    """The two accounts always use identical dates, even when only one has a gap."""
    q = registry.read(rid)
    _need(q["kind"] == core.KIND and q["version"] == core.VERSION and q["state"] == "completed"
          and q["engine"] == core.engine_hash() and q["post_hoc"] is True and not q.get("validated_by")
          and q["gate"]["passed"] is False and q["research_only"] is True and model in design.METHODS
          and all(q[k] is False for k in ("model_fitting", "promotion_allowed", "cloud",
                                          "independent_release", "execution_authorized")))
    original = registry.read(q["source"])
    _need(original["signature"] == q["source_hash"] and q["days"] == original["days"]
          and q["config"] == original["config"] and q["registration"]["seal"] == core.normalize_plan(
              original, q["registration"]["plan"].encode("utf8")))
    days = original["days"]
    out = q["results"][model]
    books = {}
    gaps = {}
    for arm in "CD":
        book = artifacts.load(original["id"], model, arm)
        ref = original["results"][model]["accounts"][arm]
        _need(original["results"][model]["arm_coverage"][arm] and book["variant"] == arm
              and ref["intent_digest"] == book["intent_digest"]
              and ref["curve_sha256"] == book["curve_sha256"] == protocol.digest(book["daily"])
              and all(ref[k] == book[k] for k in ("net", "drawdown", "stale_marks", "unresolved", "matched")))
        issue = out["problems"][arm].get("base", {})
        if not book["matched"]:
            rec = out["replay"][arm]
            # The replay uses a separate cash path. Compare its signed instructions
            # and exact counts. Only the original curve supplies valuations here.
            proof = rec["cases"]["base"]
            _need(rec["original_verified"] is True and rec["frozen"] is True
                  and rec["intent_digest"] == book["intent_digest"] and proof["prior_verified"] is True
                  and all(proof["before"][k] == book[k] for k in ("stale_marks", "unresolved", "trades",
                                                                 "missing_prices", "missing_liquidity", "fills"))
                  and q["quotes"]["original_prices"] == original["coverage"]["raw_quote"]["digest"])
        gaps[arm] = _first_gap(book, issue, days)
        books[arm] = book
    stop = min((days.index(d) for d in gaps.values() if d is not None), default=len(days))
    limit = protocol.GUARDS["maximum_drawdown"]
    result = {}
    for arm, book in books.items():
        row = _measure(book["daily"], days, stop, limit)
        if stop == len(days):
            _need(math.isclose(row["drawdown"], book["drawdown"], rel_tol=1.e-10, abs_tol=1.e-10))
        result[arm] = dict(row, first_gap=gaps[arm])
    return result


def render(report):
    """Only load signed local ledgers on explicit interaction. Never expose partial profits."""
    import streamlit as st
    from .alpha_lab.phase10.console import table, share
    rid = report["id"]
    model = st.session_state.get("supp_model_" + rid)
    if model not in design.METHODS:
        return
    st.markdown("**原始帳戶有沒有超過最大回撤上限？**")
    st.caption("用原始 C 和 D 共有的完整交易日核對既定風險線。缺口當日和之後不計入，未結案的全期收益仍然留空。")
    if not st.checkbox("從原始明細核對回撤", key="risk_bound_" + rid):
        return
    try:
        data = from_archive(rid, model)
    except (ValueError, OSError, KeyError, TypeError, ArithmeticError, AttributeError, EOFError,
            IndexError, sqlite3.Error, zlib.error):
        st.warning("原帳、日期或核對附件不完整，無法確認風險下限。請保留原研究判定。")
        return
    d = data["D"]
    limit = share(protocol.GUARDS["maximum_drawdown"])
    st.caption(f'兩組都由 {d["begin"]} 計至 {d["end"]}，共 {d["days"]} 日。'
               + ("此段的最大回撤是原路徑全期最大回撤的下限。" if d["only_before_gap"] else "兩組均有完整的全期日終紀錄。"))
    table([{"組別": k, "核對期最大回撤": share(v["drawdown"]), "高位日期": v["peak"] or "—",
            "低位日期": v["trough"] or "—", "首次超過 " + limit: v["first_above"] or "此段未見",
            "首個缺口": v["first_gap"] or "—"} for k,v in data.items()], "核對原帳日終最大回撤及首次超標日期")
    if d["first_above"]:
        st.warning(f'D 於 {d["first_above"]} 首次超過 {limit}，截至核對期末最大回撤已達 {share(d["drawdown"])}。'
                   + ("只補後續行情無法消除這次超標。" if d["only_before_gap"] else "本期未達風險標準。"))
    else:
        st.info("本段未見 D 超過風險線。單靠這項資料不能確認全期通過。")
