"""Pure, content-free diagnostics for an investment conclusion submission.

Source references remain a hard gate. Method bookkeeping is advisory: the
presence or absence of a method name does not establish investment merit.
These helpers do not read sources, change a submission, write files or call a
model. The caller still owns schema, revocation and economic-evidence checks.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import hashlib
import json
import re


_EVIDENCE_ID = re.compile(r"E[0-9]{1,20}\Z", re.ASCII)
_REFERENCE_FIELD = re.compile(
    r"(?:evidence_ids|recommendations\[[0-9]+\]\.key_evidence|applied_skills\[[0-9]+\]\.evidence_ids)\Z",
    re.ASCII,
)
_METHOD_ID = re.compile(r"[a-z][a-z0-9-]{0,79}\Z", re.ASCII)


def _evidence_id(value):
    return isinstance(value, str) and _EVIDENCE_ID.fullmatch(value) is not None


def _ordered_ids(values):
    return sorted({value for value in values if _evidence_id(value)}, key=lambda value: (int(value[1:]), value))


def _reference_fields(submission):
    """Yield only fixed schema paths; model-supplied field names are never used."""
    body = submission if isinstance(submission, Mapping) else {}
    yield "evidence_ids", body.get("evidence_ids", [])
    for collection, field in (("recommendations", "key_evidence"), ("applied_skills", "evidence_ids")):
        rows = body.get(collection, [])
        # Full object shape validation belongs to the existing tool schema.
        if not isinstance(rows, (list, tuple)):
            continue
        for index, row in enumerate(rows):
            if isinstance(row, Mapping):
                yield f"{collection}[{index}].{field}", row.get(field, [])


def reference_diagnostics(submission, evidence):
    """Check every supplied reference field, collecting all repairable errors.

    Call after normal tool-schema validation. Invalid reference values are
    counted rather than echoed: a malformed ID could contain private prose or
    a credential. Only canonical-looking E+digits IDs are included in output.
    """
    evidence = evidence if isinstance(evidence, Mapping) else {}
    known_ids = _ordered_ids(evidence)
    known = set(known_ids)
    fields, issues = [], []
    for field, values in _reference_fields(submission):
        values = list(values) if isinstance(values, (list, tuple)) else [values]
        ids = _ordered_ids(values)
        invalid_count = sum(not _evidence_id(value) for value in values)
        unknown = [identifier for identifier in ids if identifier not in known]
        row = {"field": field, "ids": ids, "reference_count": len(values),
               "unknown_ids": unknown, "invalid_id_count": invalid_count}
        fields.append(row)
        if unknown or invalid_count:
            issues.append({key: deepcopy(row[key]) for key in
                           ("field", "unknown_ids", "invalid_id_count")})
    return {"valid": not issues, "known_ids": known_ids, "fields": fields, "issues": issues,
            "reference_count": sum(row["reference_count"] for row in fields),
            "invalid_id_count": sum(row["invalid_id_count"] for row in fields),
            "unknown_ids": _ordered_ids(identifier for row in issues for identifier in row["unknown_ids"])}


def _safe_error_details(diagnostics):
    """Re-allowlist externally visible fields even for direct error construction."""
    diagnostics = diagnostics if isinstance(diagnostics, Mapping) else {}
    known = diagnostics.get("known_ids", [])
    known = known if isinstance(known, (list, tuple, set)) else []
    issues = []
    raw_issues = diagnostics.get("issues", [])
    for row in raw_issues if isinstance(raw_issues, (list, tuple)) else []:
        if not isinstance(row, Mapping):
            continue
        field = row.get("field")
        if not isinstance(field, str) or _REFERENCE_FIELD.fullmatch(field) is None:
            continue
        unknown = row.get("unknown_ids", [])
        unknown = unknown if isinstance(unknown, (list, tuple, set)) else []
        invalid_count = row.get("invalid_id_count", 0)
        invalid_count = invalid_count if type(invalid_count) is int and invalid_count >= 0 else 0
        issues.append({"field": field, "unknown_ids": _ordered_ids(unknown),
                       "invalid_id_count": invalid_count})
    return {"field": issues[0]["field"] if issues else "evidence_ids",
            "issues": issues, "known_ids": _ordered_ids(known),
            "unknown_ids": _ordered_ids(identifier for row in issues for identifier in row["unknown_ids"]),
            "invalid_id_count": sum(row["invalid_id_count"] for row in issues)}


class SubmissionValidationError(ValueError):
    """A fixed error code plus safe field/ID diagnostics, without draft prose."""
    code = "unknown_market_evidence"

    def __init__(self, diagnostics):
        super().__init__(self.code)
        self._details = _safe_error_details(diagnostics)

    @property
    def safe_details(self):
        return deepcopy(self._details)

    def to_tool_result(self):
        return {"status": "tool_error", "code": self.code, **self.safe_details,
                "instruction": "修正issues所列欄位，只引用known_ids中的實際證據。非標準引用值未回顯；請從證據目錄重新選取。不能宣稱提交已成功。"}


def validate_submission_references(submission, evidence):
    """Fail once with every invalid citation field, before method bookkeeping."""
    diagnostics = reference_diagnostics(submission, evidence)
    if not diagnostics["valid"]:
        raise SubmissionValidationError(diagnostics)
    return diagnostics


class SubmissionSchemaError(ValueError):
    """Identify a rejected field without retaining the submitted text or its keys."""

    code = "invalid_conclusion_schema"

    def __init__(self, field, schema, reason):
        super().__init__(self.code)
        self.field = field
        self.reason = reason
        self.expected = {key: schema[key] for key in (
            "type", "minLength", "maxLength", "maxItems", "minimum", "maximum"
        ) if key in schema}

    def to_tool_result(self):
        return {"status": "tool_error", "code": self.code, "field": self.field,
                "reason": self.reason, "expected": dict(self.expected),
                "instruction": "按工具定義修正指定欄位的類型、內容或長度；保留已核對的引用。"}


def validate_submission_shape(submission, schema):
    """Apply the normal tool validator, locating errors using only schema-owned paths."""
    from .workbench.task_tools import _validate

    def check(value, spec, path):
        try:
            _validate(value, spec)
            return
        except ValueError:
            pass

        if spec["type"] == "object" and isinstance(value, dict):
            for key, child in spec["properties"].items():
                field = f"{path}.{key}" if path else key
                if key not in value:
                    raise SubmissionSchemaError(field, child, "missing_field")
            if set(value) != set(spec["properties"]):
                raise SubmissionSchemaError(path or "$", spec, "unexpected_field")
            for key, child in spec["properties"].items():
                check(value[key], child, f"{path}.{key}" if path else key)
        elif spec["type"] == "array" and isinstance(value, list):
            if len(value) > spec.get("maxItems", 24):
                raise SubmissionSchemaError(path or "$", spec, "too_many_items")
            for index, item in enumerate(value):
                check(item, spec["items"], f"{path}[{index}]")
        reason = "enum" if "enum" in spec else "invalid_value"
        raise SubmissionSchemaError(path or "$", spec, reason)

    check(submission, schema, "")


def method_warnings(submission, evidence, *, tool_skills, known_skill_ids, loaded_skill_ids=()):
    """Return advisory method bookkeeping warnings; never reject a conclusion.

    Known skill IDs must come from the trusted catalog, not the model. Mapping
    an evidence tool to a method is a relevance hint, not a requirement that
    every cited background source activate another procedure.
    """
    body = submission if isinstance(submission, Mapping) else {}
    evidence = evidence if isinstance(evidence, Mapping) else {}
    allowed = {identifier for identifier in known_skill_ids
               if isinstance(identifier, str) and _METHOD_ID.fullmatch(identifier)}
    loaded = {identifier for identifier in loaded_skill_ids
              if isinstance(identifier, str) and identifier in allowed}
    rows = body.get("applied_skills", [])
    rows = rows if isinstance(rows, (list, tuple)) else []
    applied, unknown_count, empty = set(), 0, set()
    for row in rows:
        identifier = row.get("skill_id") if isinstance(row, Mapping) else None
        if not isinstance(identifier, str) or identifier not in allowed:
            unknown_count += 1
            continue
        applied.add(identifier)
        refs = row.get("evidence_ids", [])
        if not isinstance(refs, (list, tuple)) or not any(_evidence_id(ref) and ref in evidence for ref in refs):
            empty.add(identifier)
    diagnostics = reference_diagnostics(body, evidence)
    cited = {identifier for row in diagnostics["fields"] for identifier in row["ids"] if identifier in evidence}
    relevant = {}
    for identifier in cited:
        source = evidence[identifier]
        tool = source.get("tool") if isinstance(source, Mapping) else None
        skill = tool_skills.get(tool) if isinstance(tool, str) and isinstance(tool_skills, Mapping) else None
        if isinstance(skill, str) and skill in allowed:
            relevant.setdefault(skill, set()).add(identifier)
    warnings = []
    missing = set(relevant) - applied
    if missing:
        warnings.append({"code": "applicable_methods_not_recorded", "skill_ids": sorted(missing),
                         "evidence_ids": _ordered_ids(eid for skill in missing for eid in relevant[skill])})
    if applied - loaded:
        warnings.append({"code": "method_application_not_in_loaded_context", "skill_ids": sorted(applied - loaded)})
    if empty:
        warnings.append({"code": "method_application_without_evidence", "skill_ids": sorted(empty)})
    if unknown_count:
        warnings.append({"code": "unrecognized_method_id", "count": unknown_count})
    return warnings


def safe_submission_audit(submission, evidence):
    """Return reconstructable reference diagnostics, counts and a draft hash.

    The hash identifies the rejected draft without retaining its answer,
    method findings, memory excerpts, private prose or malformed ID strings.
    """
    diagnostics = reference_diagnostics(submission, evidence)
    try:
        encoded = json.dumps(submission, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
    except (TypeError, ValueError, OverflowError, RecursionError):
        digest = None
    body = submission if isinstance(submission, Mapping) else {}
    return {"version": 1, "submission_sha256": digest, "references_valid": diagnostics["valid"],
            "reference_fields": deepcopy(diagnostics["fields"]),
            "reference_issues": deepcopy(diagnostics["issues"]), "known_evidence_ids": diagnostics["known_ids"],
            "reference_count": diagnostics["reference_count"],
            "recommendation_count": len(body["recommendations"]) if isinstance(body.get("recommendations"), (list, tuple)) else 0,
            "method_application_count": len(body["applied_skills"]) if isinstance(body.get("applied_skills"), (list, tuple)) else 0}
