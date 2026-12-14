"""Formatting and native controls shared by the dashboard panels."""
from datetime import datetime, timedelta, timezone
from html import escape

import streamlit as st
from . import ceo_links

HK = timezone(timedelta(hours=8))


def when(value, short=False):
    if value:
        try:
            dt = datetime.fromisoformat(value)
            if dt.utcoffset() is not None:
                return dt.astimezone(HK).strftime("%H:%M" if short else "%m/%d %H:%M")
        except (ValueError, TypeError, OverflowError):
            pass
    return "—"


def usd(value, signed=False, precise=False):
    if value is None:
        return "—"
    sign = "−" if value < 0 else "+" if signed and value > 0 else ""
    places = 4 if precise and round(value, 2) != round(value, 4) else 2
    if 0 < abs(value) < 10 ** (-places):
        return sign + ("<$0.0001" if precise else "<$0.01")
    return sign + "$" + f"{abs(value):,.{places}f}"


def n(value):
    return f"{value:,}" if value is not None else "—"


def pct(num, den, signed=False):
    if num is None or den is None or den <= 0:
        return "—"
    return ("+" if signed and num > 0 else "") + f"{100*num/den:,.2f}%"


def tone(value):
    return "" if not value else "positive" if value > 0 else "negative"


def icon(name):
    return f'<span class="ew-snow" aria-hidden="true">{name}</span>'


def head(title, hint=""):
    st.html(f'<div class="ceo-title"><strong role="heading" aria-level="2">{escape(title)}</strong>'
            f'<span>{escape(hint)}</span></div>')


def jump(target, key, label, *, item=None, **props):
    if st.button(label, key="ceo-" + key, **props):
        ceo_links.go(target, item)
        # A fragment rerun alone cannot replace the surrounding app or its sidebar.
        st.rerun()
