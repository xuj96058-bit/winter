"""Standard-library, read-only query bridge for every Winter research agent."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2]
PYTHON = INSTALL / "engine/.venv-market/Scripts/python.exe"
WORKER = INSTALL / "scripts/market_hub.py"


def data_dir():
    from runtime import storage_root

    return storage_root() / "data/market_hub"


def inventory():
    path = data_dir() / "catalog.json"
    if not path.is_file():
        return {"schema": 1, "tables": {}, "batches": {}}
    data = json.loads(path.read_bytes())
    if data.get("schema") != 1 or not isinstance(data.get("tables"), dict):
        raise ValueError("Unsupported data catalog")
    return data


def status():
    sec = os.getenv("SEC_USER_AGENT", "").strip()
    isolated = os.getenv("WINTER_ISOLATED_TEST") == "1"
    return {
        "worker": PYTHON.is_file() and WORKER.is_file(),
        "online": not isolated,
        "akshare": not isolated and (INSTALL / "engine/.venv-vibe/Scripts/python.exe").is_file(),
        "alpaca": bool(not isolated and os.getenv("APCA_API_KEY_ID") and os.getenv("APCA_API_SECRET_KEY")),
        "edgar": bool(
            not isolated
            and sec.isascii()
            and sec.isprintable()
            and len(sec) <= 240
            and re.search(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", sec)
        ),
    }


def _call(task, params, timeout):
    if not PYTHON.is_file() or not WORKER.is_file():
        raise ValueError("Winter 需要金融數據中心的獨立環境。 / Market data worker unavailable.")
    if not isinstance(params, dict):
        raise ValueError("Use a query object")
    request = json.dumps(params, ensure_ascii=True, allow_nan=False).encode()
    if len(request) > 32768:
        raise ValueError("Request too large")
    safe = {
        "SYSTEMROOT",
        "WINDIR",
        "PATH",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "TEMP",
        "TMP",
        "PROGRAMDATA",
        "WINTER_ISOLATED_TEST",
        "WINTER_TEST_ROOT",
    }
    if task == "alpaca":
        safe.update({"APCA_API_KEY_ID", "APCA_API_SECRET_KEY"})
    if task == "edgar":
        safe.add("SEC_USER_AGENT")
    root = data_dir()
    env = {k: v for k, v in os.environ.items() if k.upper() in safe}
    if env.get("WINTER_ISOLATED_TEST") == "1":
        if task not in ("query", "verify", "lab", "profile"):
            raise ValueError("Offline fixture mode")
        env["WINTER_TEST_ROOT"] = str(root.parents[1])
    try:
        result = subprocess.run(
            [str(PYTHON), "-I", "-B", "-X", "utf8", str(WORKER), task, "--stdin"],
            input=request,
            env=env,
            capture_output=True,
            cwd=str(INSTALL),
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise ValueError("查詢逾時，請縮短時間範圍。 / Data request timed out.") from None
    if not result.stdout or len(result.stdout) > 96 * 1024 * 1024:
        raise ValueError("無法讀取查詢結果。 / No usable response.")
    try:
        obj = json.loads(result.stdout)
    except (UnicodeError, ValueError):
        raise ValueError("Data worker returned an invalid response.") from None
    if result.returncode or not obj.get("ok"):
        raise ValueError(obj.get("error", "Market data operation failed")[:300])
    return obj["result"]


def query(table, **filters):
    """Receive rows, version hashes, basis, time filters and truncation status. Offline."""
    from . import unified

    if isinstance(table, str) and table in unified.EXTRA:
        return unified.query(table, **filters)
    return _call("query", dict(table=table, **filters), 60)


def profile():
    return _call("profile", {}, 90)


def lab_panel(symbols, interval, start, end, issue_ids=None, *, paired=False):
    """Bind the complete historical ID before querying. Never fall back to a reused ticker."""
    issue_ids = {} if issue_ids is None else issue_ids
    if not isinstance(issue_ids, dict) or set(issue_ids) - set(symbols):
        raise ValueError("Historical identity must refer to a selected security")
    for code, issue in issue_ids.items():
        if not isinstance(issue, str) or not re.fullmatch(re.escape(code) + r"~[0-9]{6}", issue):
            raise ValueError("Expected an exact issuer ID such as SNDK~201605")
    mapping = {s: issue_ids.get(s, s) for s in symbols}
    result = _call(
        "lab",
        dict(symbols=list(mapping.values()), interval=interval, start=start, end=end, paired=paired),
        100,
    )
    if not issue_ids:
        return result
    return {
        "raw": {s: result["raw"][i] for s, i in mapping.items()},
        "sources": {s: dict(result["sources"][i], symbol=s, issue_id=i) for s, i in mapping.items()},
    }


def membership_csv(symbols, roster, start, end):
    """Convert inclusive candidate membership into lab's end-exclusive windows."""
    from datetime import date, timedelta

    from .members_meta import ENDS, STARTS

    if roster not in {"auto:NDX", "th:NDX", "auto:SPX", "th:SPX"}:
        raise ValueError("選擇 auto:NDX、th:NDX、auto:SPX 或 th:SPX。")
    source, idx = roster.split(":")
    if not start or not end or start < STARTS[idx] or end > ENDS[source]:
        raise ValueError("請指定在成分股資料涵蓋範圍內的起訖日期。")
    data = query("index_intervals", provider=source, index=idx, end=end, cutoff=end, limit=10000)
    if data["truncated"]:
        raise ValueError("不完整的成分股清單。")
    text = ["symbol,start_date,end_date"]
    seen = set()
    for r in data["rows"]:
        code = r["symbol"].replace(".", "-")
        if code in symbols and r["valid_to"] >= start:
            seen.add(code)
            first = max(r["day"], start)
            last = date.fromisoformat(min(r["valid_to"], end)) + timedelta(days=1)
            text.append(",".join([code, first, str(last)]))
    if set(symbols) != seen:
        raise ValueError("部分股票在指定期間沒有成分紀錄，請核對選擇的指數及代號。")
    return "\n".join(text) + "\n", data["inputs"]["index_intervals"]["version"]


def refresh(task, **params):
    """Only invoked by an explicit, local owner action. Never used by the question dispatcher."""
    if task not in ("akshare", "sina_us", "tencent_hk", "local", "alpaca", "edgar", "verify"):
        raise ValueError("Unsupported data update")
    return _call(task, params, 1250 if task in ("akshare", "sina_us", "tencent_hk") else 240)
