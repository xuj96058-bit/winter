"""Dated, archived context for a linked sector ETF. No quotes are fetched."""
from datetime import date, datetime, timezone
from math import fsum

from . import a1, a3


def snapshot(symbol, moment):
    if symbol not in a1.SECTORS or moment.tzinfo is None:
        raise ValueError("Expected a known sector ETF and timezone-aware cutoff")
    now = moment.astimezone(timezone.utc)
    try:
        bars,source=a3._history(symbol,now.date().isoformat(),extra_fields=("volume",))
        capture=datetime.fromisoformat(source["captured_at"].replace("Z","+00:00"))
        if capture.tzinfo is None or capture>moment:
            return dict(symbol=symbol,status="unavailable",reason="archive_not_known_by_cutoff")
        # Conservatively release a US daily close only on the following UTC date.
        dates=sorted(day for day in bars if date.fromisoformat(day)<now.date())
        if len(dates)<21:
            return dict(symbol=symbol,status="unavailable",reason="insufficient_history")
        last=dates[-1]
        bar=bars[last]
        average=fsum(bars[d]["volume"] for d in dates[-21:-1])/20
        age=(now.date()-date.fromisoformat(last)).days
        return dict(symbol=symbol,status="available" if age<=4 else "stale",
                    last_session=last,days_old=age,close=bar["close"],
                    change_5_sessions_pct=100*(bar["close"]/bars[dates[-6]]["close"]-1),
                    volume_to_prior20=bar["volume"]/average if average>0 else None,
                    source_url=source["url"],captured_at=source["captured_at"],sha256=source["sha256"],
                    link_kind="sector_reference",unit="USD")
    except (OSError,ValueError,KeyError,TypeError,IndexError):
        return dict(symbol=symbol,status="unavailable",reason="unverified_price_archive")
