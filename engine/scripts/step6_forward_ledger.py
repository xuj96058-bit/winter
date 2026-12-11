"""Step 6.3: Immutable freeze specification & append-only daily forward decision ledger."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import uuid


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
    freeze_path = out_dir / f"freeze_{version_id}.json"
    if freeze_path.exists():
        raise FileExistsError(
            f"Freeze file already exists ({freeze_path}). Open a new version_id and restart observation for any retuning."
        )
    payload = {
        "record_type": "strategy_freeze",
        "version_id": version_id,
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_commit": git_commit,
        "strategy_spec": strategy_spec,
        "benchmark_spec": benchmark_spec,
        "cost_spec": cost_spec,
        "eval_criteria": eval_criteria,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
    payload["freeze_sha256"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    freeze_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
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
    if not simulated_fills and not no_trade_reason:
        raise ValueError("Must provide simulated_fills or an explicit no_trade_reason")
    ledger_jsonl.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "record_id": f"fwd_{uuid.uuid4().hex}",
        "record_type": "correction" if supersedes_record_id else "forward_decision",
        "version_id": version_id,
        "trading_date": trading_date,
        "decision_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "input_sha256": input_sha256,
        "signal": signal,
        "simulated_fills": simulated_fills or [],
        "no_trade_reason": no_trade_reason,
        "supersedes_record_id": supersedes_record_id,
    }
    with ledger_jsonl.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    return record


def read_forward_ledger(ledger_jsonl: Path) -> list[dict]:
    if not ledger_jsonl.is_file():
        return []
    return [json.loads(line) for line in ledger_jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
