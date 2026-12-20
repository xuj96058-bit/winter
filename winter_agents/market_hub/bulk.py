"""Manual, resumable market-wide supplement. Only US & HK symbols from the public price tables."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from filelock import FileLock

from . import store
from .ak_reader import code_for
from .us_sina import US_CODE


def plan(root, market, end=None):
    if market not in ("US", "HK"):
        raise ValueError("Choose US or HK")
    db = store.catalog(root)
    us = market == "US"
    anchor = "us_current" if us else "hk_daily"
    prices = "us_sina" if us else "ak_daily"
    default = anchor if us or "hk_tencent" not in db["tables"] else "hk_tencent"
    stop = date.fromisoformat(end or db["tables"][default]["end"])
    now = datetime.now(ZoneInfo("America/New_York" if us else "Asia/Hong_Kong"))
    if stop > now.date() - timedelta(days=int(us or now.hour < 17)) or stop.weekday() >= 5:
        raise ValueError("Choose a completed weekday on the local exchange")

    def ref(n):
        return store.sqlfile(store.table_path(root, db["tables"][n]))

    last = {}
    halted = set()
    with store.connect(root) as c:
        if (
            not us
            and "hk_coverage" in db["tables"]
            and stop <= date.fromisoformat(db["tables"][default]["end"])
        ):
            halted = {
                r[0]
                for r in c.execute(
                    f"""select symbol from {ref("hk_coverage")}
                       where event='suspension' and event_date<=? and day<?""",
                    [stop, stop],
                ).fetchall()
            }
        if prices in db["tables"]:
            last = dict(c.execute(f"select symbol,max(day) from {ref(prices)} group by symbol").fetchall())
        members = c.execute(f"select symbol,min(day) from {ref(anchor)} group by 1 order by 1").fetchall()
    pending = []
    for symbol, earliest in members:
        if us and not re.fullmatch(US_CODE, symbol):
            raise ValueError("Unexpected US ticker")
        if not us:
            code_for(symbol)
        if last.get(symbol, date.min) >= stop or earliest > stop or symbol in halted:
            continue
        # Include recent overlapping sessions to handle revisions, without creating pre-listing history.
        start = max(earliest, last.get(symbol, earliest) - timedelta(days=7))
        pending.append(dict(symbol=symbol, first_day=str(start)))
    return dict(
        market=market,
        end=str(stop),
        universe=len(members),
        requested=len(pending),
        excluded_suspended=len(halted),
        items=pending,
    )


def _capture(install, folder, market, items, end):
    python = install / "engine/.venv-vibe/Scripts/python.exe"
    if not python.is_file() or os.getenv("WINTER_ISOLATED_TEST") == "1":
        raise ValueError("Public quote worker unavailable")
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "USERPROFILE",
            "LOCALAPPDATA",
            "APPDATA",
            "PATH",
            "PROGRAMDATA",
        }
    }
    env["WINTER_AK_SINA_ONLY"] = "1"
    env["WINTER_AK_BULK"] = "1"

    def fetch(module, args, n):
        script = Path(__file__).with_name(module + ".py")
        r = subprocess.run(
            [str(python), "-I", "-B", "-X", "utf8", str(script), *args],
            cwd=str(folder),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=75 + n * 40,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if r.returncode or len(r.stdout) > 80_000_000:
            raise ValueError("Download paused. Completed files retained. Retry later.")
        return r.stdout

    if market == "US":
        manifest = folder / "request.json"
        store.write(manifest, store.json_text(items))
        fetch("us_sina", ["--seed", str(manifest), end, str(folder)], len(items))
        packets = []
        missing = {}
        for item in items:
            ticker = item["symbol"]
            file = folder / ("US_" + ticker + ".json")
            if not file.is_file():
                missing[ticker] = "missing"
                continue
            obj = json.loads(file.read_bytes())
            if obj["symbol"] != ticker or obj["end"] != end or obj["first_day"] != item["first_day"]:
                raise ValueError("Unexpected stock history")
            packets.append(obj)
        return packets, missing
    packets = []
    errors = {}
    for i in range(0, len(items), 24):
        group = items[i : i + 24]
        file = folder / f"hk_{i:03}.json"
        codes = [item["symbol"] for item in group]
        start = min(item["first_day"] for item in group)
        if file.is_file():
            obj = json.loads(file.read_bytes())
        else:
            obj = json.loads(fetch("ak_reader", [start, end, *codes], len(group)))
            if "rate limit" in str(obj["errors"]).lower() or "ratelimit" in str(obj["errors"]).lower():
                raise ValueError("Provider rate limit. Retry later.")
            if len(obj["errors"]) >= max(5, len(codes) // 2):
                raise ValueError("Multiple public source failures. Retry later.")
            store.write(file, store.json_text(obj))
        if (
            obj["start"] != start
            or obj["end"] != end
            or {r["symbol"] for r in obj["data"]} | set(obj["errors"]) != set(codes)
        ):
            raise ValueError("HK result does not match this request")
        packets.append(obj)
        errors.update(obj["errors"])
        print(f"HK {i + len(group)}/{len(items)}", flush=True)
    return packets, errors


def sync(root, raw, install, market, end=None, preview=False):
    if type(preview) != bool:
        raise ValueError("Invalid preview flag")
    with FileLock(str(root / "refresh_public.lock"), timeout=1):
        params = plan(root, market, end)
        items = params.pop("items")
        if preview or not items:
            return dict(params, preview=preview, rows=0)
        key = hashlib.sha256(store.json_text(items).encode()).hexdigest()[:16]
        # Resume interrupted pulls. A completed pull may still lack the requested date
        # when a vendor publishes late. Keep its evidence and allow a fresh pull.
        base = raw / "public_updates" / market / (params["end"] + "-" + key)
        folder = base
        seq = 0
        while (folder / "published.json").exists():
            seq += 1
            folder = base.with_name(base.name + "-" + str(seq))
        folder.mkdir(exist_ok=True, parents=True)
        packets, errors = _capture(install, folder, market, items, params["end"])
        if market == "US":
            from .us_recent import compare, publish

            out = publish(root, packets, errors)
            out["review_version"] = compare(root)
        else:
            from .hongkong import checks
            from .updates import ak_import

            out = ak_import(root, packets)
            if "hk_tencent" in store.catalog(root)["tables"] or (raw / "hk_final").is_dir():
                out["review_version"] = checks(root, raw, install)
        remaining = plan(root, market, params["end"])["requested"]
        result = dict(params, **out, pending_at_end=remaining)
        store.write(folder / "published.json", store.json_text(result))
        return result
