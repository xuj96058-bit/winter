"""Retrospective comparisons of *pre-release* earnings consensus.

These dated, later-retrieved documents are distinct from surprise tables and
from live estimates. They never populate the point-in-time store. A date on a
public page is not an intraday publication time or Winter's receipt time.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

from .evidence_market import UNIVERSE

FILENAME = "analyst-consensus.json"
ARCHIVE_SHA = "8708187a14d1b8440e95e2351093bea964a4d89064d3574ff7a2fbe8cd162a3e"


def _utc(stamp):
    if isinstance(stamp, str):
        stamp = datetime.fromisoformat(stamp)
    if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
        raise ValueError("known_at needs an explicit UTC offset")
    return stamp.astimezone(UTC)


def check_source(doc, content):
    """Verify a PDF as bytes, or Tesla IR's selected rendered cells as text.

    Tesla input order: title, date as shown, quarter header, annual header,
    then Total revenues, Gross margin, Operating margin, EPS - GAAP, EPS -
    non-GAAP. Each row starts with the label and its eight printed cells,
    quarter before year. Keep commas, decimal places and percent signs.
    Ignore whitespace and case. This checksum covers only those cells.
    """
    if doc["fingerprint_scope"] == "selected_cells" and isinstance(content, str):
        raw = "".join(content.split()).lower().encode()
    elif doc["fingerprint_scope"] == "pdf_bytes" and isinstance(content, bytes):
        raw = content
    else:
        raise ValueError("expected PDF bytes or rendered cell text")
    return sha256(raw).hexdigest() == doc["source_hash"]


def _validate(packet):
    if (packet["schema"] != "winter.public_consensus.1" or packet["point_in_time_verified"]
            or packet["trade_approved"] or not packet["retrospective_only"]):
        raise ValueError("this archive is retrospective only")
    receipt = _utc(packet["received_at"])
    docs, keys = packet["documents"], set()
    for doc in docs.values():
        url = urlsplit(doc["url"])
        source_receipt = _utc(doc["received_at"])
        if (doc["date_precision"] != "day" or not re.fullmatch("[0-9a-f]{64}", doc["source_hash"])
                or url.scheme != "https" or url.hostname not in {"ir.tesla.com","insight.factset.com"}
                or source_receipt > receipt or date.fromisoformat(doc["published_date"]) >= source_receipt.date()):
            raise ValueError("invalid source or publication date")
    for row in packet["rows"]:
        key = tuple(row[k] for k in ("document","symbol","frequency","period","metric","basis"))
        doc = docs[row["document"]]
        if (key in keys or row["symbol"] not in UNIVERSE or not math.isfinite(row["average"])
                or row["currency"] != (None if row["unit"] == "percent" else "USD")):
            raise ValueError("ambiguous consensus observation")
        keys.add(key)
        pub = date.fromisoformat(doc["published_date"])
        if row["frequency"] == "quarter":
            report = date.fromisoformat(row["reported_date"])
            if (not re.fullmatch(r"20\d{2}Q[1-4]",row["period"]) or report >= receipt.date()
                    or report - pub < timedelta(days=2) or not row["result_url"].startswith("https://")):
                raise ValueError("unproven pre-announcement snapshot")
        elif (row["frequency"] != "year" or row["symbol"] != "TSLA" or row["period"] != "2026"
              or row["reported_date"] or row["result_url"] or pub >= date(2026,12,31)):
            raise ValueError("unverified annual estimate")
        if doc["provider"] == "Tesla IR":
            if (row["symbol"] != "TSLA" or not math.isfinite(row["median"]) or not math.isfinite(row["sd"])
                    or row["sd"] < 0 or not isinstance(row["inputs"],int) or row["inputs"] < 2):
                raise ValueError("invalid issuer statistics")
        elif (doc["provider"] != "FactSet" or row["metric"] != "eps" or row["page"] < 1
              or any(row[k] is not None for k in ("inputs","sd","median"))):
            raise ValueError("unsupported EPS definition")
    if len(keys) != 74 or len(docs) != 11 or len({r["symbol"] for r in packet["rows"]}) != 17:
        raise ValueError("incomplete consensus review")


def load_archive(root, *, known_at=None):
    """Return the complete review only after local collection. Never backdate it."""
    cutoff = datetime.now(UTC) if known_at is None else _utc(known_at)
    root = Path(root).resolve()
    path = root / "data" / "evidence_market" / FILENAME
    if not path.exists():
        return None
    if (path.is_symlink() or not path.resolve().is_relative_to(root)
            or not path.is_file() or path.stat().st_size > 512 * 1024):
        raise ValueError("unsafe archive path")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != ARCHIVE_SHA:
        raise ValueError("consensus archive changed")
    packet = json.loads(raw)
    if cutoff < _utc(packet["received_at"]):
        return None
    _validate(packet)
    return packet


def observations(root, *, symbol=None, known_at=None):
    """Return all dated vintages, never just the last estimate for each period."""
    packet = load_archive(root, known_at=known_at)
    if not packet:
        return []
    selected = []
    for row in packet["rows"]:
        if symbol is not None and row["symbol"] != symbol:
            continue
        source = packet["documents"][row["document"]]
        selected.append({**source, **row, "source_received_at":source["received_at"],
                         "received_at":packet["received_at"], "retrospective_only":True,
                         "point_in_time_verified":False, "trade_approved":False})
    return selected
