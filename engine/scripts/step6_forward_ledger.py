"""Frozen strategy specifications and a locally verifiable forward ledger."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import uuid
from zoneinfo import ZoneInfo


def _now():
    return datetime.now(timezone.utc)


def _freeze_path(directory, version_id):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", version_id):
        raise ValueError("Invalid version_id")
    return directory / f"freeze_{version_id}.json"


def _digest(record):
    raw = json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _read_freeze(directory, version_id):
    path = _freeze_path(directory, version_id)
    if not path.is_file():
        raise ValueError("Freeze this strategy in the ledger directory before recording decisions")
    record = json.loads(path.read_text(encoding="utf-8"))
    digest = record.pop("freeze_sha256", None)
    if digest != _digest(record) or record["version_id"] != version_id:
        raise ValueError("Freeze digest or version mismatch")
    return {**record, "freeze_sha256": digest}


@contextmanager
def _locked(path):
    # Lock the independent sentinel, not the JSONL being read and appended.
    with path.with_name(path.name + ".lock").open("a+b") as guard:
        guard.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(guard.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(guard, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(guard, fcntl.LOCK_UN)


def freeze_strategy_version(
    out_dir: Path,
    *,
    version_id: str,
    strategy_spec: dict,
    benchmark_spec: dict,
    cost_spec: dict,
    eval_criteria: dict,
    git_commit: str,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    freeze_path = _freeze_path(out_dir, version_id)
    if freeze_path.exists():
        raise FileExistsError(
            f"Freeze file already exists ({freeze_path}). Open a new version_id and restart observation for any retuning."
        )
    if not re.fullmatch(r"[0-9a-f]{7,40}", git_commit) or not all(
        isinstance(item, dict) and item for item in (strategy_spec, benchmark_spec, cost_spec, eval_criteria)
    ):
        raise ValueError("Require a commit and nonempty strategy, benchmark, cost and evaluation specifications")
    payload = {
        "record_type": "strategy_freeze",
        "version_id": version_id,
        "frozen_at_utc": _now().isoformat(),
        "git_commit": git_commit,
        "strategy_spec": strategy_spec,
        "benchmark_spec": benchmark_spec,
        "cost_spec": cost_spec,
        "eval_criteria": eval_criteria,
    }
    payload["freeze_sha256"] = _digest(payload)
    with freeze_path.open("x", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    return freeze_path


def append_forward_decision(
    ledger_jsonl: Path,
    *,
    version_id: str,
    trading_date: str,
    input_sha256: str,
    signal: dict,
    simulated_fills: list[dict] | None = None,
    no_trade_reason: str | None = None,
    supersedes_record_id: str | None = None,
) -> dict:
    """Append daily forward decision; corrections append a new record pointing to supersedes_record_id."""
    if simulated_fills is not None and (not isinstance(simulated_fills, list)
                                       or not all(isinstance(fill, dict) and fill for fill in simulated_fills)):
        raise ValueError("Simulated fills must be a list of nonempty objects")
    if no_trade_reason is not None and not isinstance(no_trade_reason, str):
        raise ValueError("No-trade reason must be text")
    if bool(simulated_fills) == bool((no_trade_reason or "").strip()):
        raise ValueError("Provide either simulated fills or an explicit no-trade reason")
    if not re.fullmatch("[0-9a-f]{64}", input_sha256) or not isinstance(signal, dict) or not signal:
        raise ValueError("Require a SHA-256 input digest and a signal")
    day = date.fromisoformat(trading_date)
    if day.isoformat() != trading_date or day.weekday() >= 5:
        raise ValueError("Expected an exchange weekday in YYYY-MM-DD format")
    freeze = _read_freeze(ledger_jsonl.parent, version_id)
    ledger_jsonl.parent.mkdir(parents=True, exist_ok=True)
    with _locked(ledger_jsonl):
        rows = _read_rows(ledger_jsonl)
        now = _now()
        exchange = ZoneInfo("America/New_York")
        frozen = datetime.fromisoformat(freeze["frozen_at_utc"])
        if now < frozen or day < frozen.astimezone(exchange).date():
            raise ValueError("Decision predates freeze")
        prior = [r for r in rows if r["version_id"] == version_id and r["trading_date"] == trading_date]
        if supersedes_record_id is None:
            if prior or day != now.astimezone(exchange).date():
                raise ValueError("An original decision must be new and recorded on today's exchange date")
        elif not prior or prior[-1]["record_id"] != supersedes_record_id:
            raise ValueError("Corrections must supersede the latest decision for this version and day")
        return _append(ledger_jsonl, freeze, now, rows, trading_date, input_sha256, signal,
                       simulated_fills, no_trade_reason, supersedes_record_id)


def _append(ledger_jsonl, freeze, now, rows, trading_date, input_sha256, signal,
            simulated_fills, no_trade_reason, supersedes_record_id):
    record = {
        "record_id": f"fwd_{uuid.uuid4().hex}",
        "record_type": "correction" if supersedes_record_id else "forward_decision",
        "version_id": freeze["version_id"],
        "freeze_sha256": freeze["freeze_sha256"],
        "git_commit": freeze["git_commit"],
        "previous_record_sha256": rows[-1]["record_sha256"] if rows else None,
        "trading_date": trading_date,
        "decision_timestamp_utc": now.isoformat(),
        "input_sha256": input_sha256,
        "signal": signal,
        "simulated_fills": simulated_fills or [],
        "no_trade_reason": no_trade_reason,
        "supersedes_record_id": supersedes_record_id,
    }
    record["record_sha256"] = _digest(record)
    with ledger_jsonl.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return record


def read_forward_ledger(ledger_jsonl: Path, *, expected_head: str | None = None) -> list[dict]:
    rows = []
    if ledger_jsonl.is_file():
        with _locked(ledger_jsonl):
            rows = _read_rows(ledger_jsonl)
    if expected_head is not None and (not rows or rows[-1]["record_sha256"] != expected_head):
        raise ValueError("Ledger head differs from the supplied external digest")
    return rows


def _read_rows(path):
    if not path.is_file():
        return []
    rows = []
    freezes = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            if not line.endswith("\n"):
                raise ValueError("Incomplete ledger entry")
            record = json.loads(line)
            version_id = record["version_id"]
            if version_id not in freezes:
                freezes[version_id] = _read_freeze(path.parent, version_id)
            digest = record.pop("record_sha256", None)
            if (digest != _digest(record)
                    or record["previous_record_sha256"] != (rows[-1]["record_sha256"] if rows else None)
                    or record["freeze_sha256"] != freezes[version_id]["freeze_sha256"]):
                raise ValueError("Ledger record, chain or freeze mismatch")
            rows.append({**record, "record_sha256": digest})
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    freeze = commands.add_parser("freeze")
    freeze.add_argument("--directory", type=Path, required=True)
    freeze.add_argument("--spec", type=Path, required=True)
    append = commands.add_parser("append")
    append.add_argument("--ledger", type=Path, required=True)
    append.add_argument("--decision", type=Path, required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("--ledger", type=Path, required=True)
    verify.add_argument("--expected-head", help="SHA-256 of the last record stored independently")
    args = parser.parse_args(argv)
    if args.action == "freeze":
        spec = json.loads(args.spec.read_text(encoding="utf-8-sig"))
        print(freeze_strategy_version(args.directory, **spec))
    elif args.action == "append":
        decision = json.loads(args.decision.read_text(encoding="utf-8-sig"))
        record = append_forward_decision(args.ledger, **decision)
        print(json.dumps({key: record[key] for key in ("record_id", "record_sha256")}))
    else:
        rows = read_forward_ledger(args.ledger, expected_head=args.expected_head)
        if not rows:
            raise ValueError("No ledger entries found")
        print(json.dumps({"rows": len(rows), "head": rows[-1]["record_sha256"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
