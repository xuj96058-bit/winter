"""Load the sealed, offline research report for precisely one confirmed result."""
import hashlib
import json
from pathlib import Path
from . import qqq_lab

ROOT = Path(__file__).resolve().parents[1] / "data" / "qqq_lab"
RESULT = "BR-59f9be44447fc030fec2d59e48d46d91c420ae476a2a1d43a2f9a86b4131cb6b"


def load_for(result):
    if result["id"] != RESULT:
        return None
    from . import blend_backtest as blend
    raw=(ROOT / "fixed_roster.json").read_bytes()
    if ("BR-"+blend._digest({k:v for k,v in result.items() if k!="id"}) != RESULT or
            hashlib.sha256(raw).hexdigest() != "41dba3e36a7f8657991b01a06b5561f7aedc43dfd32da399dbb6d55fa901d809"):
        raise ValueError("Archived Research Lab source or file digest mismatch")
    record = json.loads(raw)
    identity = {k:result[k] for k in ("id","draft_id","confirmation_id")}
    if (record["bound_to"] != identity or record["sha256"] != qqq_lab._hash(
            {k:v for k,v in record.items() if k != "sha256"})):
        raise ValueError("Archived Research Lab identity or seal mismatch")
    study = record["study"]
    if (study["draft_id"] != result["draft_id"] or not study["research_only"] or study["independent_oos"]
            or study["kind"] != "seen_expanding" or study["sha256"] != qqq_lab._hash(
                {k:v for k,v in study.items() if k != "sha256"})):
        raise ValueError("Invalid fixed-roster Research Lab report")
    return study
