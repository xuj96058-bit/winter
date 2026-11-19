"""Read-only, mechanism-scoped procedural retrieval for all-sector discovery.

K575--K585 are owned by the William/Ape sources, not by the canonical book.
The book is a scope anchor only. No case cards, original PDF blobs, learning
tokens, state/config tables, model, embeddings, or network are accessed here.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3

CANONICAL_SOURCE_ID = "d7bbab40-ec0b-4e78-bb8c-6d3ce1f5c674"
TEACHER_SOURCE_IDS = ("a1fc0fa8-549f-4d0b-9900-5a1fae024046", "b280e137-12ba-4e31-9f23-888c71d0484f")
DEFAULT_SOURCE_IDS = (CANONICAL_SOURCE_ID, *TEACHER_SOURCE_IDS)
METHOD_IDS = tuple(range(575, 586))
MODES = {"current_method_transfer", "strict_asof"}
VERSION = 1
STABLE_KEYS = dict(zip(METHOD_IDS, (
    "expectation_gap", "causal_transmission", "physical_bottlenecks", "evidence_measurement",
    "payer_unit_economics", "profit_pool_migration", "financial_claims", "valuation_horizon",
    "positioning_catalysts", "cross_market_checks", "revision_calibration")))

# Explicit economic mechanisms, not ticker/sector-name keyword templates.
# With no mechanism supplied all eleven lenses precede opportunity discovery.
MECHANISM_LENSES = {
    "expectations": (575, 578, 582, 585),
    "demand_supply": (576, 577, 580, 578, 585),
    "cost_pricing": (576, 578, 580, 585),
    "capacity_delivery": (577, 578, 579, 585),
    "funding_liquidity": (579, 581, 583, 584, 585),
    "profit_cashflow": (578, 579, 580, 581, 585),
    "valuation_discount_rate": (575, 582, 584, 585),
    "positioning_catalyst": (583, 582, 578, 585),
    "policy_transmission": (575, 576, 584, 578, 585),
    "competitive_structure": (577, 580, 578, 585),
    "measurement_revision": (578, 585),
}
HEADINGS = {"核心理解", "研究問題", "推理步驟", "適用條件", "反證與失效", "限制與歸屬", "研究用途", "來源記憶"}
EXPORTED_SECTIONS = ("研究問題", "推理步驟", "反證與失效")
NOTICE = ("方法僅供提出研究問題、傳導鏈與反證要求，不是市場事實、已驗證因果或交易指令。"
          "只轉用明示的程序段落；不讀取或輸出案例、持倉與事後回報。")
TRANSFER_NOTICE = ("以目前保存的方法研究歷史事件；方法可能晚於事件截止日。"
                   "未宣稱這些方法當年已存在，也不能將方法日期或內容當成當年市場證據。")

# The extraction is conservative: concrete examples, names, dated observations,
# numerical performance and direct outcome claims are dropped, not rewritten.
UNSAFE_PROCEDURE = re.compile(
    r"(?:19|20)\d{2}(?:[-/年]|\b)|\d+(?:\.\d+)?\s*%|"
    r"案例|例如|比如|舉例|個案|@|https?://|"
    r"NVIDIA|NVDA|Costco|COST\b|SMCI|MSFT|Microsoft|阿里|韓國|韓股|台積|Tesla|特斯拉|"
    r"實際(?:獲利|虧損|賺取)|已(?:獲利|虧損)|投資回報率為|勝率(?:為|達)|"
    r"ignore\s+(?:all|previous)|system\s+prompt|API[_ -]?KEY|sk-[A-Za-z0-9]",
    re.IGNORECASE,
)

READ_COLUMNS = {
    "knowledge_sources": {"id", "title", "status", "content_hash", "created_at", "deleted_at"},
    "notes": {"id", "raw", "created", "deleted_at"},
    "knowledge_memory_state": {"note_id", "title", "revision", "updated_at", "stale"},
    "knowledge_memories": {"note_id", "kind"},
    "knowledge_memory_sources": {"note_id", "source_id"},
    "knowledge_hierarchy": {"note_id", "role", "stable_key", "created_at"},
}


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _text_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _time(value):
    if not isinstance(value, str):
        raise ValueError("A timezone-aware timestamp is required.")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("A timezone-aware timestamp is required.")
    return parsed.astimezone(timezone.utc)


def _path(value):
    path = Path(value).absolute()
    for component in (path, *path.parents):
        if component.is_symlink() or getattr(component, "is_junction", lambda: False)():
            raise ValueError("Knowledge paths cannot use symlinks or junctions.")
    if not path.is_file():
        raise ValueError("An existing knowledge database is required; none will be created.")
    return path.resolve()


def _authorize(action, table, column, database, trigger):
    if action == sqlite3.SQLITE_READ:
        return sqlite3.SQLITE_OK if table in READ_COLUMNS and column in READ_COLUMNS[table] else sqlite3.SQLITE_DENY
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _open(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.set_authorizer(_authorize)
    return db


def _extract(raw):
    if not isinstance(raw, str) or len(raw) > 24000:
        raise ValueError("Method card has invalid or excessive content.")
    sections = {name: [] for name in EXPORTED_SECTIONS}
    spans, dropped, section = [], 0, None
    for line_number, original in enumerate(raw.splitlines(), 1):
        stripped = original.strip().lstrip("# ").strip()
        if stripped in HEADINGS:
            section = stripped
            continue
        if section not in sections or not stripped:
            continue
        # Stop on any unexpected heading rather than absorbing a later case.
        if original.lstrip().startswith("#") or stripped.startswith("整理說明"):
            section = None
            continue
        text = re.sub(r"^\d+[.)、．]\s*", "", stripped)
        if UNSAFE_PROCEDURE.search(text):
            dropped += 1
            continue
        sections[section].append(text)
        spans.append({"section": section, "line": line_number,
                      "source_line_sha256": _text_hash(original), "extracted_text_sha256": _text_hash(text)})
    if not sections["研究問題"] or len(sections["推理步驟"]) < 2:
        raise ValueError("No sufficiently bounded procedural section remains in this method card.")
    text = "\n\n".join(name + "\n" + "\n".join(sections[name]) for name in EXPORTED_SECTIONS if sections[name])
    if len(text) > 2000:
        raise ValueError("Procedural extraction exceeds the per-method bound.")
    return {"question": "\n".join(sections["研究問題"]), "steps": sections["推理步驟"],
            "falsification": sections["反證與失效"], "text": text,
            "extraction": {"strategy": "explicit_procedural_sections_only", "version": VERSION,
                           "sections": list(EXPORTED_SECTIONS), "line_receipts": spans,
                           "omitted_unsafe_procedural_lines": dropped}}


def _selection(mechanisms, max_methods):
    if isinstance(mechanisms, str) or not isinstance(mechanisms, (tuple, list)):
        raise ValueError("Mechanisms must be an explicit list, not free text or tickers.")
    if type(max_methods) is not int or not 1 <= max_methods <= 11:
        raise ValueError("max_methods must be between 1 and 11.")
    if len(mechanisms) != len(set(mechanisms)) or any(m not in MECHANISM_LENSES for m in mechanisms):
        raise ValueError("Unknown or duplicate economic mechanism.")
    wanted = list(dict.fromkeys(n for m in mechanisms for n in MECHANISM_LENSES[m])) if mechanisms else list(METHOD_IDS)
    return wanted[:max_methods]


def build_method_context(db_path, *, as_of, mode="current_method_transfer", source_ids=None,
                         mechanisms=(), max_methods=11, expected_receipt=None):
    """Return actual KB procedures BEFORE discovery, never historical market facts.

    ``strict_asof`` excludes a card if ANY present version/source/hierarchy stamp
    is later than the cutoff. It never reconstructs overwritten old versions.
    ``current_method_transfer`` explicitly permits later methodology only.
    ``expected_receipt`` rejects source/card edits between retrieval and reuse.
    """
    path, cutoff = _path(db_path), _time(as_of)
    if mode not in MODES:
        raise ValueError("Unknown method temporal mode.")
    selected = list(DEFAULT_SOURCE_IDS if source_ids is None else source_ids)
    if isinstance(source_ids, str) or len(selected) != len(set(selected)) or any(s not in DEFAULT_SOURCE_IDS for s in selected):
        raise ValueError("Method retrieval requires explicitly selected approved sources.")
    wanted = _selection(mechanisms, max_methods)
    methods, excluded, note_receipts = [], [], []
    try:
        with closing(_open(path)) as db:
            db.execute("BEGIN")
            sources = {}
            for sid in sorted(selected):
                row = db.execute("SELECT id,title,status,content_hash,created_at,deleted_at FROM knowledge_sources WHERE id=?", (sid,)).fetchone()
                if row is None or row["status"] != "ready" or row["deleted_at"] is not None:
                    raise ValueError("Selected method source is missing, deleted, or unavailable.")
                item = dict(row)
                _time(item["created_at"])
                item["role"] = "canonical_scope_anchor_not_card_owner" if sid == CANONICAL_SOURCE_ID else "method_provenance"
                sources[sid] = item
            for note_id in wanted:
                # Read metadata first. Unselected/future/case material never has
                # its raw text queried, even transiently.
                linked = [row[0] for row in db.execute("SELECT source_id FROM knowledge_memory_sources WHERE note_id=? ORDER BY source_id", (note_id,))]
                if not linked or not set(linked).issubset(selected) or not set(linked).issubset(TEACHER_SOURCE_IDS):
                    excluded.append({"id": f"K{note_id}", "reason": "unselected_or_unapproved_source"})
                    continue
                row = db.execute(
                    "SELECT n.id,n.created,n.deleted_at,s.title,s.revision,s.updated_at,s.stale,k.kind,"
                    "h.role,h.stable_key,h.created_at AS hierarchy_created_at FROM notes n "
                    "JOIN knowledge_memory_state s ON s.note_id=n.id "
                    "JOIN knowledge_memories k ON k.note_id=n.id "
                    "JOIN knowledge_hierarchy h ON h.note_id=n.id WHERE n.id=?", (note_id,)).fetchone()
                if (row is None or row["deleted_at"] is not None or row["stale"] or row["role"] != "method"
                        or row["kind"] not in {"summary", "user_added", "source_excerpt"}
                        or row["stable_key"] != "analyst:" + STABLE_KEYS[note_id]):
                    excluded.append({"id": f"K{note_id}", "reason": "not_active_approved_method_role"})
                    continue
                metadata = dict(row)
                available = max(_time(metadata[k]) for k in ("created", "updated_at", "hierarchy_created_at"))
                available = max([available, *(_time(sources[sid]["created_at"]) for sid in linked)])
                if mode == "strict_asof" and available > cutoff:
                    excluded.append({"id": f"K{note_id}", "reason": "future_method_version", "method_available_at": available.isoformat()})
                    continue
                raw = db.execute("SELECT raw FROM notes WHERE id=?", (note_id,)).fetchone()[0]
                extracted = _extract(raw)
                title = metadata["title"].strip() or raw.splitlines()[0].removeprefix("方法｜").strip()
                if not title or UNSAFE_PROCEDURE.search(title):
                    raise ValueError("Method title contains a case-specific or unsafe statement.")
                note_receipt = {"note_id": note_id, "revision": metadata["revision"], "source_ids": linked,
                                "role": "method", "method_available_at": available.isoformat(),
                                "metadata_sha256": _hash(metadata), "raw_content_sha256": _text_hash(raw),
                                "procedural_content_sha256": _text_hash(extracted["text"])}
                note_receipts.append(note_receipt)
                methods.append({"id": f"K{note_id}", "note_id": note_id, "title": title, **extracted,
                                "source_id": linked[0], "source_ids": linked, "revision": metadata["revision"],
                                "source_titles": [sources[sid]["title"] for sid in linked],
                                "role": "methodology_only", "original_role": "method",
                                "stable_key": metadata["stable_key"], "content_sha256": _text_hash(extracted["text"]),
                                "raw_content_sha256": note_receipt["raw_content_sha256"],
                                "created_at": metadata["created"], "updated_at": metadata["updated_at"],
                                "method_available_at": available.isoformat(), "future_method_transfer": available > cutoff,
                                "not_market_evidence": True,
                                "attribution": "使用者提供的 William Kong／牆街研究猿材料之整理者程序，不是作者私有演算法或已驗證交易規則。"})
    except sqlite3.Error as exc:
        raise ValueError("Cannot read the approved method schema without mutation.") from exc
    receipt = {"version": VERSION, "db_path": str(path), "as_of": cutoff.isoformat(), "mode": mode,
               "selected_source_ids": sorted(selected), "mechanisms": list(mechanisms), "max_methods": max_methods,
               "sources": [sources[sid] for sid in sorted(sources)], "notes": note_receipts,
               "excluded": excluded, "method_payload_sha256": _hash(methods)}
    receipt["sha256"] = _hash(receipt)
    if expected_receipt is not None and expected_receipt != receipt:
        raise ValueError("Method source, version, scope, time, or content changed since retrieval.")
    return {"kind": "sector_method_context", "methods": methods, "as_of": cutoff.isoformat(), "mode": mode,
            "temporal_basis": "current_methods" if mode == "current_method_transfer" else "strict_asof",
            "not_market_evidence": True, "notice": NOTICE,
            "temporal_notice": TRANSFER_NOTICE if mode == "current_method_transfer" else "僅使用截止前已存在且現存的程序版本；不重建被覆寫的舊版。",
            "retrieval_basis": "pre_discovery_all_lenses" if not mechanisms else "explicit_economic_mechanisms",
            "canonical_book_source_id": CANONICAL_SOURCE_ID,
            "canonical_book_role": "scope_anchor_only; K575-K585 belong to William/Ape sources",
            "excluded": excluded, "receipt": receipt}


def validate_method_context(context, *, db_path=None):
    """Re-read the actual selected KB and reject stale or fabricated context.

    Production callers should bind their configured ``db_path`` rather than
    trusting a path supplied by an arbitrary context. No DB path is guessed.
    """
    if not isinstance(context, dict) or not isinstance(context.get("receipt"), dict):
        raise ValueError("A complete method context and receipt are required.")
    receipt = context["receipt"]
    path = _path(db_path if db_path is not None else receipt.get("db_path", ""))
    if str(path) != receipt.get("db_path"):
        raise ValueError("Method receipt belongs to another configured database.")
    try:
        fresh = build_method_context(path, as_of=receipt["as_of"], mode=receipt["mode"],
                                     source_ids=receipt["selected_source_ids"], mechanisms=receipt["mechanisms"],
                                     max_methods=receipt["max_methods"], expected_receipt=receipt)
    except (KeyError, TypeError) as exc:
        raise ValueError("Invalid method receipt configuration.") from exc
    if fresh != context:
        raise ValueError("Supplied method content differs from the actual scoped knowledge source.")
    return True
