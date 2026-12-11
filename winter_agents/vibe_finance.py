"""Local research adapters. The subprocess gets a clean environment and no account context."""
import csv
from datetime import date, datetime, timezone
import io
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile
from . import vibe_bridge

WORKER=Path(__file__).with_name("vibe_finance_worker.py")
KINDS=("risk","options","chain","bond","performance")


def calculate(kind,payload):
    if kind not in KINDS or not isinstance(payload,dict):
        raise ValueError("Unsupported research calculation")
    inputs=json.dumps(dict(kind=kind,payload=payload),allow_nan=False).encode("utf-8")
    if len(inputs)>6_000_000:
        raise ValueError("Input exceeds the 6 MB research limit")
    env=vibe_bridge.environment()
    with tempfile.TemporaryDirectory(dir=env["TEMP"]) as scratch:
        env.update(HOME=scratch,USERPROFILE=scratch,VIBE_TRADING_HOME=scratch)
        try:
            run=subprocess.run([str(vibe_bridge.PY),"-I","-B","-X","utf8",str(WORKER)],
                               input=inputs,capture_output=True,cwd=scratch,env=env,
                               timeout=45 if kind=="chain" else 35,creationflags=vibe_bridge.FLAGS)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("The public source timed out. Retry or import a CSV." if kind=="chain"
                             else "Local Vibe finance calculation timed out") from exc
    if run.returncode or not run.stdout:
        raise RuntimeError("Vibe finance worker unavailable. Check the isolated Vibe installation.")
    result=json.loads(run.stdout.decode("utf-8").splitlines()[-1])
    if not result["ok"]:
        raise ValueError(result["error"])
    return result["result"]


def csv_rows(text):
    if len(text)>6_000_000:
        raise ValueError("CSV exceeds 6 MB")
    reader=csv.DictReader(io.StringIO(text.strip().lstrip("\ufeff")))
    if not reader.fieldnames or len(set(reader.fieldnames))!=len(reader.fieldnames):
        raise ValueError("CSV requires distinct column headers")
    rows=list(reader)
    if any(None in row or any(value is None for value in row.values()) for row in rows):
        raise ValueError("CSV rows do not match the headers")
    return rows


def weights_from(text):
    rows=csv_rows(text)
    weights={r["symbol"].strip().upper():float(r["weight"]) for r in rows}
    if len(weights)!=len(rows): raise ValueError("Duplicate symbol in weights")
    return weights


def archive_risk(weights,observations,*,as_of=None):
    from . import sector_history_archive as history
    if not weights or not set(weights)<=set(history.SYMBOLS) or type(observations) is not int or not 30<=observations<=1997:
        raise ValueError("Choose archived sector ETFs and 30–1997 return observations")
    bars,source=history.load_verified()
    days=sorted(day for day in bars[next(iter(weights))] if as_of is None or day <= as_of)[-observations-1:]
    if len(days) != observations + 1:
        raise ValueError("可用歷史不足指定的觀察日數。 / Insufficient archived history for the requested window.")
    levels={symbol:100. for symbol in weights}
    rows=[dict(date=days[0],**levels)]
    for previous,current in zip(days,days[1:]):
        for symbol in weights:
            bar=bars[symbol][current]
            levels[symbol]*=(bar["close"]+bar["dividend"])/bars[symbol][previous]["close"]
        rows.append(dict(date=current,**levels))
    return dict(weights=weights,closes=rows),source["sha256"]


def manual_chain(text,ticker,source):
    """Import one underlying per snapshot. Keep the source's bid/ask date distinct from retrieval."""
    ticker=ticker.strip().upper().removesuffix(".US")
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,15}",ticker) or not source.strip() or len(source)>200:
        raise ValueError("Provide the underlying and a source label")
    rows=csv_rows(text)
    if not 1<=len(rows)<=5000:
        raise ValueError("Import 1–5000 contracts")
    quotes=[]
    seen=set()
    for row in rows:
        identifier=row["symbol"].upper()
        side=row["side"].lower()
        expiry=date.fromisoformat(row["expiry"]).isoformat()
        strike,bid,ask=(float(row[k]) for k in ("strike","bid","ask"))
        if identifier!=ticker or side not in ("call","put") or not all(map(math.isfinite,(strike,bid,ask))) or not (strike>0 and 0<=bid<=ask):
            raise ValueError("Invalid symbol, option side, strike or bid/ask")
        key=(expiry,side,strike)
        if key in seen: raise ValueError("Duplicate contract in the same snapshot")
        seen.add(key)
        stamp=row.get("quote_time","").strip()
        if stamp:
            dt=datetime.fromisoformat(stamp.replace("Z","+00:00"))
            if "T" not in stamp or dt.tzinfo is None or dt.date()>date.fromisoformat(expiry):
                raise ValueError("Quote time must include its UTC offset and precede or fall on expiry")
        quotes.append(dict(expiry=expiry,side=side,strike=strike,bid=bid,ask=ask,
                           mid_price=(bid+ask)/2,quote_time=stamp or None))
    return dict(source=source.strip(),ticker=ticker,quotes=quotes,acquired_at=None,
                imported_at=datetime.now(timezone.utc).isoformat(),mode="manual")

DEFAULT_OPTIONS=dict(entry_spot=100.,expiry_days=60.,risk_free_rate=.04,volatility=.25,multiplier=100.,
                     commission_rate=0.,strategies=[
                         dict(name="Long call",legs=[dict(option_type="call",strike=100.,qty=1,premium=4.)]),
                         dict(name="Call spread",legs=[dict(option_type="call",strike=100.,qty=1,premium=4.),
                                                      dict(option_type="call",strike=110.,qty=-1,premium=1.)])])
DEFAULT_BOND=dict(face=100.,coupon_rate=.05,ytm=.04,periods=10,frequency=2,market_price=100.)
DEFAULT_PERFORMANCE=dict(currency="USD",valuations=[dict(date="2024-01-01",value=100.),
    dict(date="2024-07-01",value=160.),dict(date="2025-01-01",value=176.)],
    flows=[dict(date="2024-07-01",amount=-50.,kind="contribution")])
