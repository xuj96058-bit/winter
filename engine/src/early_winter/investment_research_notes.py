"""Ephemeral, source-anchored research state; never a store of verified truth.

Only ``checkpoint()`` is intended for persistence. Notes and annotations are
short agent-authored summaries, not evidence or a private reasoning transcript.
JSON pointers are relative to an evidence record's ``data`` object.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re

from .investment_evidence_views import resolve_json_pointer


KINDS = ("inference", "assumption", "gap", "resolution")
IMPACTS = ("direction", "valuation", "execution", "timing")
DECISIONS = ("verify", "proxy", "narrow_scope", "reduce_conviction", "conditional", "view_change")
STATUSES = ("open", "resolved")


class ResearchNoteError(ValueError):
    """Safe error code, without the rejected source, text, or value."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_dump(value).encode("utf-8")).hexdigest()


def _size(value):
    return len(_dump(value).encode("utf-8"))


def _capacity(value):
    if type(value) is not int or value < 512:
        raise ResearchNoteError("research_notes_invalid_capacity")
    return value


def _text(value, *, limit, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise ResearchNoteError("research_note_invalid_text")
    return value.strip()


def _strings(values):
    if not isinstance(values, (list, tuple)):
        raise ResearchNoteError("research_note_invalid_list")
    # No aggregate item quota: capacity belongs to the runtime context budget.
    return list(dict.fromkeys(_text(value, limit=100) for value in values))


def _enum(value, options):
    if not isinstance(value, str) or value not in options:
        raise ResearchNoteError("research_note_invalid_choice")
    return value


def _escape(token):
    return str(token).replace("~", "~0").replace("/", "~1")


def _source_labels(data, pointer):
    """Preserve labels actually present at the closest enclosing source node."""
    segments = pointer.split("/")[1:] if pointer else []
    parents = ["/" + "/".join(segments[:size]) if size else ""
               for size in range(len(segments))]
    if not parents:
        parents = [""]
    labels = {}
    names = {"currency": ("currency",), "period": ("period", "quarter", "earnings_date", "date"),
             "basis": ("methodology", "basis"), "metric": ("item",),
             "frequency": ("freq", "frequency"), "statement": ("statement",),
             "instrument": ("symbol",)}
    for parent in reversed(parents):
        node = resolve_json_pointer(data, parent)
        if not isinstance(node, dict):
            continue
        for name, keys in names.items():
            if name in labels:
                continue
            for key in keys:
                value = node.get(key)
                if value is not None and isinstance(value, (str, int, float, bool)):
                    labels[name] = {"value": value, "pointer": parent + "/" + _escape(key),
                                    "location": "value"}
                    break
    if segments:
        key = segments[-1].replace("~1", "/").replace("~0", "~")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", key):
            labels["period"] = {"value": key, "pointer": pointer, "location": "key"}
    return labels


def _text_schema(limit, *, empty=False):
    return {"type": "string", "minLength": 0 if empty else 1, "maxLength": limit}


def _array_schema():
    return {"type": "array", "items": _text_schema(100)}


def _object_schema(properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def _fact_schema():
    return _object_schema({
        "evidence_id": _text_schema(100),
        "pointer": {**_text_schema(2000, empty=True), "description":
                    "Exact RFC6901 JSON pointer relative to evidence.data; e.g. /rows/0/2026-09-30. Select a scalar, not a whole table."},
        "label": _text_schema(160, empty=True),
        "period": _text_schema(120, empty=True), "basis": _text_schema(160, empty=True),
        "currency": _text_schema(40, empty=True), "instruments": _array_schema(),
    })


def _note_schema():
    return _object_schema({
        "kind": {"type": "string", "enum": list(KINDS)}, "text": _text_schema(1200),
        "evidence_ids": _array_schema(), "fact_ids": _array_schema(), "instruments": _array_schema(),
        "impact": {"type": "string", "enum": list(IMPACTS)},
        "status": {"type": "string", "enum": list(STATUSES)},
        "decision": {"type": "string", "enum": list(DECISIONS)},
        "supersedes": {**_array_schema(), "description":
                       "Existing note IDs handled or replaced by this note; retained as resolved with a link. Resolved means handled, not independently verified."},
    })


def research_notes_definition():
    """One batched tool avoids spending a model turn on each anchored scalar."""
    return {"type": "function", "name": "record_research_notes", "strict": True,
            "description": "保存簡短研究狀態：facts直接由既有證據JSON位置取值；notes區分推論、假設、缺口及解決。只寫結果與下一步，不寫完整思考過程。period/basis/currency補充文字只是agent註記。resolved表示疑點已處置，並不證明猜測為真。",
            "parameters": _object_schema({
                "facts": {"type": "array", "items": _fact_schema()},
                "notes": {"type": "array", "items": _note_schema()},
            })}


def research_note_definitions():
    """Optional individual tools; prefer ``research_notes_definition`` in a loop."""
    return [{"type": "function", "name": name, "strict": True,
             "description": description, "parameters": schema}
            for name, description, schema in (
                ("record_research_fact", "從證據中的精確JSON位置保存數值及原始口徑；註記不是來源事實。", _fact_schema()),
                ("record_research_note", "保存簡短推論、假設、缺口或解決，並連結來源和被替代筆記。", _note_schema()))]


class ResearchNotes:
    """In-memory ledger with immutable source values and explicit note lineage.

    ``evidence`` is the runtime's live ID->source mapping. Nothing here writes
    files. A resolution records how a doubt was handled; it never upgrades an
    assumption or inference into a source fact.
    """

    def __init__(self, evidence):
        self.evidence = evidence
        self._facts, self._notes = {}, {}
        self._fact_keys, self._note_keys = {}, {}

    def _source(self, evidence_id):
        identifier = _text(evidence_id, limit=100)
        source = self.evidence.get(identifier)
        if not isinstance(source, dict) or "data" not in source:
            raise ResearchNoteError("research_note_unknown_evidence")
        return source

    def record_fact(self, evidence_id, pointer, *, label="", period="", basis="", currency="", instruments=()):
        evidence_id = _text(evidence_id, limit=100)
        source = self._source(evidence_id)
        if not isinstance(pointer, str) or len(pointer) > 2000:
            raise ResearchNoteError("research_fact_invalid_pointer")
        try:
            value = resolve_json_pointer(source["data"], pointer)
            source_labels = _source_labels(source["data"], pointer)
        except (ValueError, KeyError, IndexError, TypeError):
            raise ResearchNoteError("research_fact_invalid_pointer") from None
        if isinstance(value, (dict, list)):
            raise ResearchNoteError("research_fact_requires_scalar")
        if isinstance(value, str) and len(value) > 4000:
            raise ResearchNoteError("research_fact_value_too_large")
        try:
            source_hash = _hash(source["data"])
        except (TypeError, ValueError):
            raise ResearchNoteError("research_fact_non_json_value") from None
        annotations = {key: content for key, content in {
            "label": _text(label, limit=160, empty=True),
            "period": _text(period, limit=120, empty=True),
            "basis": _text(basis, limit=160, empty=True),
            "currency": _text(currency, limit=40, empty=True),
        }.items() if content}
        row = {"kind": "source_fact", "evidence_id": evidence_id, "pointer": pointer,
               "value": deepcopy(value), "origin": "source_value", "source_sha256": source_hash,
               "source_tool": source.get("tool", ""), "available_at": source.get("available_at"),
               "content_scope": source.get("content_scope", ""), "source_labels": source_labels,
               "agent_annotations": annotations, "instruments": _strings(instruments)}
        key = _hash(row)
        if key in self._fact_keys:
            return deepcopy(self._facts[self._fact_keys[key]])
        row = {"id": "F" + str(len(self._facts) + 1), **row}
        self._facts[row["id"]] = row
        self._fact_keys[key] = row["id"]
        return deepcopy(row)

    def record_note(self, kind, text, *, evidence_ids=(), fact_ids=(), instruments=(),
                    impact="direction", status="open", decision="verify", supersedes=()):
        kind, status = _enum(kind, KINDS), _enum(status, STATUSES)
        evidence_ids, fact_ids, supersedes = map(_strings, (evidence_ids, fact_ids, supersedes))
        for identifier in evidence_ids:
            self._source(identifier)
        if any(identifier not in self._facts for identifier in fact_ids):
            raise ResearchNoteError("research_note_unknown_fact")
        if any(identifier not in self._notes for identifier in supersedes):
            raise ResearchNoteError("research_note_unknown_predecessor")
        if kind == "resolution" and status != "resolved":
            raise ResearchNoteError("research_note_resolution_requires_resolved_status")
        if status == "resolved" and decision == "verify" and not (evidence_ids or fact_ids):
            raise ResearchNoteError("research_note_verification_requires_source")
        evidence_ids = list(dict.fromkeys([*evidence_ids,
            *(self._facts[identifier]["evidence_id"] for identifier in fact_ids)]))
        row = {"kind": kind, "text": _text(text, limit=1200), "origin": "agent_annotation",
               "evidence_ids": evidence_ids, "fact_ids": fact_ids, "instruments": _strings(instruments),
               "impact": _enum(impact, IMPACTS), "status": status,
               "decision": _enum(decision, DECISIONS), "supersedes": supersedes}
        key = _hash(row)
        if key in self._note_keys:
            return deepcopy(self._notes[self._note_keys[key]])
        row = {"id": "N" + str(len(self._notes) + 1), **row, "resolved_by": []}
        self._notes[row["id"]] = row
        self._note_keys[key] = row["id"]
        for identifier in supersedes:
            previous = self._notes[identifier]
            previous["status"] = "resolved"
            previous["resolved_by"].append(row["id"])
        return deepcopy(row)

    def record(self, *, facts, notes):
        """Atomically apply a batch; invalid entries leave the ledger unchanged."""
        if not isinstance(facts, list) or not isinstance(notes, list):
            raise ResearchNoteError("research_note_invalid_list")
        before = self.fingerprint()
        saved = deepcopy((self._facts, self._notes, self._fact_keys, self._note_keys))
        try:
            result_facts = [self.record_fact(**fact) for fact in facts]
            result_notes = [self.record_note(**note) for note in notes]
        except Exception as exc:
            self._facts, self._notes, self._fact_keys, self._note_keys = saved
            if isinstance(exc, ResearchNoteError):
                raise
            if isinstance(exc, (TypeError, KeyError, ValueError)):
                raise ResearchNoteError("research_note_invalid_arguments") from None
            raise
        return {"status": "recorded" if self.fingerprint() != before else "unchanged",
                "facts": result_facts,
                "notes": [deepcopy(self._notes[row["id"]]) for row in result_notes]}

    def context(self, max_bytes=None, preferred_ids=()):
        """Return exact records within actual UTF-8 capacity, without count caps.

        Handled predecessor notes may be represented by their resolution links.
        Deferred records remain in memory and are accessible with ``read``;
        omission must never be interpreted as a newly discovered research gap.
        """
        preferred = _strings(preferred_ids)
        all_rows = {**self._facts, **self._notes}
        if any(identifier not in all_rows for identifier in preferred):
            raise ResearchNoteError("research_note_unknown_record")
        if max_bytes is None:
            return {"facts": deepcopy(list(self._facts.values())), "notes": deepcopy(list(self._notes.values())),
                    "notice": "Source values are traceable to tool snapshots, not independently verified truth. Agent annotations, assumptions and inferences remain annotations. Resolved means a doubt was handled; follow resolved_by instead of treating it as open again."}
        limit = _capacity(max_bytes)
        chosen_facts, chosen_notes = {}, {}

        def payload(facts, notes):
            missing = [identifier for identifier in all_rows if identifier not in facts and identifier not in notes]
            preferred_missing = sum(identifier not in facts and
                (identifier not in notes or notes[identifier].get("compact", False)) for identifier in preferred)
            return {"facts": list(facts.values()), "notes": list(notes.values()),
                    "deferred": {"fact_count": len(self._facts) - len(facts),
                                 "note_count": len(self._notes) - len(notes),
                                 "open_warning_count": sum(self._notes[identifier]["status"] == "open"
                                     and self._notes[identifier]["kind"] in {"gap", "assumption"}
                                     for identifier in missing if identifier in self._notes),
                                 "preferred_count": preferred_missing,
                                 "ids": [], "ids_complete": not missing and not preferred_missing},
                    "compacted_note_count": sum(bool(row.get("compact")) for row in notes.values()),
                    "notice": "Deferred records are saved, not new gaps. read(ids) returns originals; read([]) indexes IDs. Compact resolved notes retain lineage. Annotations/resolutions are not verified facts."}

        result = payload(chosen_facts, chosen_notes)
        if _size(result) > limit:
            raise ResearchNoteError("research_notes_capacity_too_small")

        # Explicit reads take precedence, including original text of archived
        # notes. They are never silently replaced by a compact status summary.
        for identifier in preferred:
            trial_facts, trial_notes = dict(chosen_facts), dict(chosen_notes)
            (trial_facts if identifier in self._facts else trial_notes)[identifier] = all_rows[identifier]
            if _size(payload(trial_facts, trial_notes)) <= limit:
                chosen_facts, chosen_notes = trial_facts, trial_notes

        def compact(row):
            if row["status"] == "resolved" and row["resolved_by"]:
                return {key: deepcopy(row[key]) for key in
                        ("id", "kind", "status", "supersedes", "resolved_by")} | {"compact": True}
            return row

        def priority(row):
            if row["status"] == "open" and row["kind"] in {"gap", "assumption"}:
                return 0
            if row["kind"] == "resolution" and not row["resolved_by"]:
                return 1
            if row["status"] == "open":
                return 2
            return 3

        ordered_notes = sorted(enumerate(self._notes.values()), key=lambda item: (priority(item[1]), -item[0]))
        for _, row in ordered_notes:
            identifier = row["id"]
            if identifier in chosen_notes:
                continue
            selected = compact(row)
            # Include predecessor status links with a resolution when they fit.
            predecessors = {old: compact(self._notes[old]) for old in row["supersedes"]
                            if old not in chosen_notes}
            trial = {**chosen_notes, **predecessors, identifier: selected}
            if _size(payload(chosen_facts, trial)) <= limit:
                chosen_notes = trial
            else:
                trial = {**chosen_notes, identifier: selected}
                if _size(payload(chosen_facts, trial)) <= limit:
                    chosen_notes = trial

        referenced = {identifier for row in chosen_notes.values() for identifier in row.get("fact_ids", [])}
        ordered_facts = sorted(enumerate(self._facts.values()),
            key=lambda item: (item[1]["id"] not in referenced, -item[0]))
        for _, row in ordered_facts:
            trial = {**chosen_facts, row["id"]: row}
            if _size(payload(trial, chosen_notes)) <= limit:
                chosen_facts = trial

        result = payload(chosen_facts, chosen_notes)
        missing = list(dict.fromkeys([
            *(identifier for identifier in preferred if identifier not in chosen_facts and
              (identifier not in chosen_notes or chosen_notes[identifier].get("compact", False))),
            *(identifier for identifier in all_rows if identifier not in chosen_facts and identifier not in chosen_notes)]))
        result["deferred"]["ids_complete"] = not missing
        for identifier in missing:
            result["deferred"]["ids"].append(identifier)
            if _size(result) > limit:
                result["deferred"]["ids"].pop()
                break
        result["deferred"]["ids_complete"] = len(result["deferred"]["ids"]) == len(missing)
        # False is one byte longer than true; payload reserves false for missing IDs.
        return deepcopy(result)

    def read(self, ids, *, max_bytes=None, offset=0):
        """Read exact records, or page a safe ID index when ``ids`` is empty.

        A record larger than the byte budget is deferred intact. Callers can
        narrow the requested IDs or supply a larger real capacity; no source
        scalar or note text is truncated to pretend it was delivered.
        """
        identifiers = _strings(ids)
        all_rows = {**self._facts, **self._notes}
        if any(identifier not in all_rows for identifier in identifiers):
            raise ResearchNoteError("research_note_unknown_record")
        if type(offset) is not int or offset < 0:
            raise ResearchNoteError("research_notes_invalid_offset")
        mode = "records" if identifiers else "index"
        requested = identifiers or list(all_rows)
        if offset > len(requested):
            raise ResearchNoteError("research_notes_invalid_offset")
        rows = []
        for identifier in requested[offset:]:
            row = all_rows[identifier]
            rows.append(row if mode == "records" else {
                key: row[key] for key in ("id", "kind", "status", "impact") if key in row})
        result = {"mode": mode, "records": [], "offset": offset,
                  "requested_count": len(requested), "deferred_count": len(rows),
                  "next_offset": offset if rows else None, "larger_budget_required": False}
        if max_bytes is None:
            return {**result, "records": deepcopy(rows), "deferred_count": 0, "next_offset": None}
        limit = _capacity(max_bytes)
        if _size(result) > limit:
            raise ResearchNoteError("research_notes_capacity_too_small")
        for row in rows:
            trial = {**result, "records": [*result["records"], row]}
            trial["deferred_count"] = len(rows) - len(trial["records"])
            trial["next_offset"] = offset + len(trial["records"]) if trial["deferred_count"] else None
            if _size(trial) > limit:
                break
            result = trial
        result["larger_budget_required"] = bool(rows and not result["records"])
        return deepcopy(result)

    def fingerprint(self):
        return _hash({"version": 1, "facts": self._facts, "notes": self._notes})

    def checkpoint(self):
        """Only hashes/counts; never persist note text, assumptions or fact values."""
        return {"version": 1, "fact_count": len(self._facts), "note_count": len(self._notes),
                "open_note_count": sum(note["status"] == "open" for note in self._notes.values()),
                "resolved_note_count": sum(note["status"] == "resolved" for note in self._notes.values()),
                "fingerprint": self.fingerprint()}
