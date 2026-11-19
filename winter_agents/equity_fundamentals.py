"""Read dated stock valuation snapshots produced by Winter's fundamentals collector."""
import json
import math
from datetime import datetime
from pathlib import Path

SOURCES = (Path(__file__).resolve().parents[1] / "engine/memory_training/private"
           / "chat_tracking_service/fundamentals/sources")
UNITS = {"forward_pe": "multiple", "eps_revision_30d_fy1_pct": "percent"}


def _timestamp(value):
    if isinstance(value, str):
        try:
            result = datetime.fromisoformat(value)
        except ValueError:
            return None
        if result.utcoffset() is not None:
            return result
    return None


def cached_fundamentals(symbol, cutoff, *, source_dir=SOURCES):
    """Return the latest company-only snapshot whose recorded observations were available."""
    best = None
    latest = None
    for path in source_dir.glob("FND-*.json"):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            continue
        if not isinstance(row, dict) or row.get("asset_type") != "stock" or row.get("scope") != "company":
            continue
        if row.get("id") != path.stem or row.get("entities") != [symbol] or row.get("origin_id") != f"yahoo-finance:{symbol}":
            continue
        acquired = _timestamp(row.get("captured_at"))
        available = _timestamp(row.get("available_at"))
        if not acquired or not available or max(acquired, available) > cutoff:
            continue
        if latest is not None and available <= latest:
            continue
        if not row.get("title") or not str(row.get("url", "")).startswith("https://finance.yahoo.com/"):
            continue
        values = {}
        for item in row.get("observations") or []:
            if not isinstance(item, dict) or item.get("subject") != symbol or item.get("source_id") != path.stem:
                continue
            metric = item.get("metric")
            value = item.get("value")
            if metric not in UNITS or item.get("unit") != UNITS[metric] or type(value) not in (float, int):
                continue
            times = (_timestamp(item.get("as_of")), _timestamp(item.get("available_at")))
            if all(times) and max(times) <= available and math.isfinite(value):
                values[metric] = value
        facts = []
        if "forward_pe" in values:
            facts.append(f"預測市盈率為 {values['forward_pe']:.2f} 倍（供應商估算）")
        if "eps_revision_30d_fy1_pct" in values:
            facts.append(f"下個財年的每股盈利預測較供應商同一快照所列的 30 天前數值變動 "
                         f"{values['eps_revision_30d_fy1_pct']:+.2f}%")
        if facts:
            day = acquired.astimezone(cutoff.tzinfo).date().isoformat()
            latest = available
            best = {"id": path.stem, "title": row["title"], "url": row["url"], "date": day,
                    "available_at": available.isoformat(),
                    "text": f"{day} 取得的 Yahoo Finance 個股估值快照顯示，{symbol} 的" + "，".join(facts) + "。"}
    return best
