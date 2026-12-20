"""Public, read-only AKShare worker, executed by the Vibe interpreter."""

import contextlib
import json
import math
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


def code_for(symbol):
    if re.fullmatch(r"\d{4,5}\.HK", symbol) and int(symbol.split(".")[0]):
        return "HK", symbol.split(".")[0].zfill(5)
    raise ValueError("Invalid exchange code")


def collect(symbols, start, end):
    import akshare as ak

    now = datetime.now(ZoneInfo("Asia/Hong_Kong"))
    latest = now.date() - timedelta(days=int(now.hour < 17))
    end = min(date.fromisoformat(end), latest)
    start = date.fromisoformat(start)
    if start > end or not 0 < len(symbols) <= 32:
        raise ValueError("Use a completed trading day and 1 to 32 symbols")
    result = {"akshare": ak.__version__, "start": str(start), "end": str(end), "data": [], "errors": {}}
    blocked = set()
    for raw in dict.fromkeys(symbols):
        market, code = code_for(raw)
        sym = code.lstrip("0").zfill(4) + ".HK"
        errors = []
        for provider in ("sina",) if os.environ.get("WINTER_AK_SINA_ONLY") == "1" else ("sina", "em"):
            if provider in blocked:
                errors.append(provider + " rate limit")
                continue
            try:
                args = dict(symbol=code, period="daily", adjust="")
                if provider == "sina":
                    frame = ak.stock_hk_hist_sina(**args)
                else:
                    args.update(start_date=start.strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d"))
                    frame = ak.stock_hk_hist_em(**args)
                frame = frame.rename(
                    columns={
                        "日期": "date",
                        "开盘": "open",
                        "收盘": "close",
                        "最高": "high",
                        "最低": "low",
                        "成交量": "volume",
                    }
                )
                if "date" not in frame and frame.index.name == "date":
                    frame = frame.reset_index()
                seen = set()
                bars = []
                for row in frame.to_dict("records"):
                    d = date.fromisoformat(str(row["date"])[:10])
                    if not start <= d <= end:
                        continue
                    op, hi, lo, cl, vol = (
                        float(row[k]) for k in ("open", "high", "low", "close", "volume")
                    )
                    if not (
                        all(map(math.isfinite, (op, hi, lo, cl, vol)))
                        and 0 < lo <= min(op, cl) <= max(op, cl) <= hi
                        and vol >= 0
                    ):
                        continue
                    if d in seen:
                        raise ValueError("Duplicate session")
                    seen.add(d)
                    bars.append(
                        dict(
                            symbol=sym,
                            market=market,
                            day=d.isoformat(),
                            open=op,
                            high=hi,
                            low=lo,
                            close=cl,
                            volume=vol,
                            volume_unit="vendor",
                            provider="AKShare/" + provider,
                            currency="HKD",
                        )
                    )
                if not bars:
                    raise ValueError("No complete bars")
                result["data"].extend(bars)
                break
            except Exception as e:
                errors.append(provider + " " + type(e).__name__)
                if "ratelimit" in type(e).__name__.lower() or getattr(
                    getattr(e, "response", None), "status_code", None
                ) in (403, 429):
                    errors.append(provider + " rate limit or denied")
                    blocked.add(provider)
        else:
            result["errors"][sym] = errors
        time.sleep(3.0 if os.getenv("WINTER_AK_BULK") == "1" else 1.2)
    return result


if __name__ == "__main__":
    with contextlib.redirect_stdout(sys.stderr):
        output = collect(sys.argv[3:], sys.argv[1], sys.argv[2])
    print(json.dumps(output, allow_nan=False, ensure_ascii=True))
