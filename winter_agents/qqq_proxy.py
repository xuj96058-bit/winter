"""Sealed offline index-membership comparison. It cannot issue a trading approval."""
from pathlib import Path
import gzip
import hashlib
import json
from . import blend_backtest, qqq_study

SHA = "3b1c1dd9e7b93cfa5e823133d363b6c6d302b8be900fbe807987e425cc31cd15"
ROOT = Path(__file__).resolve().parents[1] / "data" / "qqq_proxy"


def _hash(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def _require(valid):
    if not valid:
        raise ValueError("歷史成分研究版本或資料指紋不符。 / Historical membership evidence mismatch.")


def load_for(result):
    if result["id"] != qqq_study.RESULT:
        return None
    _require(result.get("draft_id") == qqq_study.DRAFT and result.get("confirmation_id") == qqq_study.CONFIRMATION
             and result.get("research_only") is True and
             "BR-" + blend_backtest._digest({k:v for k,v in result.items() if k != "id"}) == result["id"])
    blob=(ROOT/(SHA+".json.gz")).read_bytes()
    _require(hashlib.sha256(blob).hexdigest() == SHA)
    data=json.loads(gzip.decompress(blob))
    risk=data["proxy_risk"]
    _require(data["result_id"] == result["id"] and data["reference_draft_id"] == result["draft_id"] and
             data["research_only"] is True and data["trading_authorization"] is False and
             risk["trading_authorization"] is False and risk["research_only"] is True and
             risk["evidence_sha256"] == _hash({k:v for k,v in data.items() if k != "proxy_risk"}) and
             risk["id"] == "QPR-"+_hash({k:v for k,v in risk.items() if k != "id"}))
    return data




