"""Public AKShare/Sina US daily prices, isolated from data, paper and API environments."""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

US_CODE = r"[A-Z]{1,6}(?:-[A-Z])?"


def quote_history(ak, code, start, stop):
    if not re.fullmatch(US_CODE, code) or start > stop or start < date(1990, 1, 1):
        raise ValueError("Invalid ID or date range")
    vendor = code.replace("-", ".")
    frame = ak.stock_us_hist_sina(symbol=vendor, period="daily", adjust="")
    bars = []
    rejected = []
    seen = set()
    for r in frame.to_dict("records"):
        day = date.fromisoformat(str(r["date"])[:10])
        if not start <= day <= stop:
            continue
        if day in seen:
            raise ValueError("Duplicate trading day")
        seen.add(day)
        op, hi, lo, cl, vol = (float(r[k]) for k in ("open", "high", "low", "close", "volume"))
        if not (
            day.weekday() < 5
            and all(map(math.isfinite, (op, hi, lo, cl, vol)))
            and 0 < lo <= min(op, cl) <= max(op, cl) <= hi
            and vol > 0
        ):
            rejected.append(str(day))
            continue
        bars.append([str(day), op, hi, lo, cl, vol])
    if not bars:
        raise ValueError("No complete observations")
    bars.sort()
    return dict(
        symbol=code,
        vendor_code=vendor,
        first_day=str(start),
        end=str(stop),
        akshare=ak.__version__,
        received_at=datetime.now(UTC).isoformat(timespec="seconds"),
        bars=bars,
        rejected=rejected,
    )


def collect(items, end, folder=None):
    if os.getenv("WINTER_ISOLATED_TEST") == "1":
        raise ValueError("No network in tests")
    if not 1 <= len(items) <= (800 if folder else 32):
        raise ValueError("Invalid number of tickers")
    if end >= datetime.now(ZoneInfo("America/New_York")).date():
        raise ValueError("US daily data requires a prior New York date")
    if folder:
        folder.mkdir(exist_ok=True, parents=True)
    import akshare as ak

    data = []
    errors = {}
    failed = 0
    for i, item in enumerate(items, 1):
        code = item["symbol"]
        if not re.fullmatch(US_CODE, code):
            raise ValueError("Unsupported ticker")
        path = folder / ("US_" + code + ".json") if folder else None
        if path and path.is_file():
            prior = json.loads(path.read_bytes())
            if (
                prior["symbol"] != code
                or prior["end"] != str(end)
                or prior["first_day"] != item["first_day"]
            ):
                raise ValueError("Mixed collection windows")
            continue
        try:
            with contextlib.redirect_stdout(sys.stderr):
                packet = quote_history(ak, code, date.fromisoformat(item["first_day"]), end)
            if path:
                content = json.dumps(packet, ensure_ascii=True, allow_nan=False)
                with path.open("x", encoding="utf-8") as f:
                    f.write(content)
                if i <= 6 or i % 10 == 0 or i == len(items) or packet["bars"][-1][0] != str(end):
                    print(
                        i,
                        code,
                        len(packet["bars"]),
                        packet["bars"][-1][0],
                        "bad",
                        len(packet["rejected"]),
                        flush=True,
                    )
            else:
                data.append(packet)
            failed = 0
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (403, 429) or "ratelimit" in type(exc).__name__.lower():
                raise ValueError("Rate limited. Collection paused.") from None
            errors[code] = type(exc).__name__
            failed += 1
            if path:
                print("unavailable", code, errors[code], flush=True)
            if failed >= 4:
                raise ValueError("Four consecutive failures. Collection paused.") from None
        if i < len(items):
            time.sleep(2.8)
    return dict(data=data, errors=errors)


if __name__ == "__main__":
    if sys.argv[1] == "--seed":
        out = collect(
            json.loads(Path(sys.argv[2]).read_bytes()), date.fromisoformat(sys.argv[3]), Path(sys.argv[4])
        )
    else:
        with contextlib.redirect_stdout(sys.stderr):
            out = collect(
                [dict(symbol=k, first_day=sys.argv[1]) for k in sys.argv[3:]],
                date.fromisoformat(sys.argv[2]),
            )
    print(json.dumps(out, ensure_ascii=True, allow_nan=False))
