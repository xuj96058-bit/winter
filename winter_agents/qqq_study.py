"""Read the published fixed-roster QQQ historical supplement for one exact result.

No updater, network access or implicit fallback. Other results have no supplement.
A missing/corrupt source for the bound result must fail closed.
"""
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re

from . import blend_backtest as blend

VERSION = "winter-qqq-six-month-archive-v1"
FILE_SHA = "545677422db1de474a2c1ec979ea4e2d2ae0c3b37313fb5cf3f9913728c9ac82"
RAW_SHA = "2efcd76d200f421cd4fd269d5db2e73250b1835592a32041625df3ed296cf45d"
FILE = Path(__file__).resolve().parents[1] / "data" / "qqq_supplement" / (FILE_SHA + ".json.gz")
RESULT = "BR-59f9be44447fc030fec2d59e48d46d91c420ae476a2a1d43a2f9a86b4131cb6b"
DRAFT = "FD-555adfaae8b1e92b2a925f8ad9a3ebac4cde4ce84ef8839722380b71cc845cdd"
CONFIRMATION = "DC-8553aceb323d2502687821d8a6c0359d335df0958c21b3b1521594319e81d688"
SPEC_SHA = "164a9e304191c7b7a2b5e39878be0e04c3fb317547c23cb629a0e02b00bf7ec5"
SOURCES = dict(holdings="e4f8faeb0a56b56984adf4ef40d9114825c65bf5edebe187c75e5845bd925a55",
               market="00bc1285f1e65d7d52647d53686a99ee34e3bdc5771d3515ce1ada8e33b6d846")
BAD = "QQQ 半年補充研究缺失、已改動，或並非同一策略版本。 / Missing, altered or mismatched six-month QQQ evidence."


def _require(test):
    if not test:
        raise ValueError(BAD)


def load_for(result):
    """Accept a full verified blend result. Do not attach by text, dates or factor names."""
    _require(isinstance(result, dict) and isinstance(result.get("id"), str)
             and re.fullmatch(r"BR-[0-9a-f]{64}", result["id"]))
    if result["id"] != RESULT:
        return None
    _require(result.get("draft_id") == DRAFT and result.get("confirmation_id") == CONFIRMATION
             and result.get("source") == SOURCES and result.get("research_only") is True
             and blend._digest(result.get("spec")) == SPEC_SHA
             and "BR-"+blend._digest({k:v for k,v in result.items() if k!="id"}) == RESULT)
    try:
        raw = FILE.read_bytes()
        _require(sha256(raw).hexdigest() == FILE_SHA)
        payload = gzip.decompress(raw)
        _require(sha256(payload).hexdigest() == RAW_SHA)
        source = json.loads(payload)
    except (OSError, EOFError, UnicodeError) as exc:
        raise ValueError(BAD) from exc
    w = source["windows"]
    _require(len(w)==3 and [p["sessions"] for p in w] == [126,100,89]
             and w[0]["omitted_dates"] == ["2026-06-17"] and w[0]["omitted_count"] == 1695
             and (w[0]["start"],w[0]["end"]) == ("2026-06-03","2026-12-02")
             and set(w[0]["scenarios"]) == {"base","double"}
             and all(set(sc["books"]) == {"blend"} for sc in w[0]["scenarios"].values()))
    binding = dict(version=VERSION, draft_id=DRAFT, result_id=RESULT, confirmation_id=CONFIRMATION,
                   spec_sha256=SPEC_SHA, file_sha256=FILE_SHA, payload_sha256=RAW_SHA)
    return dict(**binding,id="QS-"+blend._digest(binding),research_only=True,trading_authorization=False,
                incomplete=True, membership_basis="fixed_2026-12-01_QQQ_holdings_with_listing_eligibility",
                windows=w[:1], control_windows=w[1:], notes=source["notes"], bounds=source["bounds"],
                checks=source["checks"])

