"""Exact, focused views of an already acquired JSON market snapshot.

Pointers always address ``source['data']`` using RFC 6901. No inference,
network, persistence, market-value rounding, or implicit dot-path conversion.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"), sort_keys=True).encode("utf-8")


def _capacity(value):
    if type(value) is not int or value < 512:
        raise ValueError("evidence_view_invalid_capacity")
    return value


def append_json_pointer(pointer, token):
    """Append an exact object key or array index to an existing JSON pointer."""
    if not isinstance(pointer, str) or (pointer and not pointer.startswith("/")):
        raise ValueError("evidence_invalid_pointer")
    token = str(token).replace("~", "~0").replace("/", "~1")
    return pointer + "/" + token


def resolve_json_pointer(data, pointer):
    """Return an isolated exact JSON value, or a content-free ValueError.

    The empty string selects the root. Dots and percent signs are literal key
    characters; URI fragments and negative/zero-padded array indices are not
    supported. Invalid escapes never silently select a different source field.
    """
    if not isinstance(pointer, str) or (pointer and not pointer.startswith("/")):
        raise ValueError("evidence_invalid_pointer")
    value = data
    for encoded_token in pointer.split("/")[1:] if pointer else ():
        if re.search(r"~(?![01])", encoded_token):
            raise ValueError("evidence_invalid_pointer")
        token = encoded_token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict):
            if token not in value:
                raise ValueError("evidence_pointer_not_found")
            value = value[token]
        elif isinstance(value, list):
            if not re.fullmatch(r"0|[1-9][0-9]*", token) or len(token) > 20:
                raise ValueError("evidence_invalid_array_index")
            index = int(token)
            if index >= len(value):
                raise ValueError("evidence_pointer_not_found")
            value = value[index]
        else:
            raise ValueError("evidence_pointer_not_found")
    return deepcopy(value)


def _kind(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if type(value) in (int, float):
        return "number"
    raise ValueError("evidence_non_json_value")


def _descriptor(pointer, value):
    row = {"pointer": pointer, "type": _kind(value)}
    if isinstance(value, (dict, list, str)):
        row["length"] = len(value)
    return row


_LABEL_FIELDS = ("item", "metric", "name", "title", "symbol", "date", "period", "asOfDate")


def field_locator(data, *, pointer="", max_bytes=6000):
    """Index available keys and table rows without copying their numeric data.

    Each returned pointer is directly readable. Financial row labels and date
    columns expose, for example, ``/rows/7/2026-09-30`` without paging raw JSON.
    Capacity limits index bytes, never the number of facts an agent may retain.
    An incomplete index can be narrowed by asking for a child pointer.
    """
    limit = _capacity(max_bytes)
    value = resolve_json_pointer(data, pointer)
    result = {**_descriptor(pointer, value), "fields": [], "complete": True}
    if len(_encoded(result)) > limit:
        raise ValueError("evidence_view_capacity_too_small")
    if isinstance(value, dict):
        children = ((append_json_pointer(pointer, key), child) for key, child in value.items())
    elif isinstance(value, list):
        children = ((append_json_pointer(pointer, index), child) for index, child in enumerate(value))
    else:
        return result
    selected_children = []
    for child_pointer, child in children:
        row = _descriptor(child_pointer, child)
        result["fields"].append(row)
        if len(_encoded(result)) > limit:
            result["fields"].pop()
            result["complete"] = False
            break
        selected_children.append((child_pointer, child))
    # Enrich after the top-level catalog so a large table cannot hide sibling
    # fields such as currency, statement, or reporting frequency.
    for row, (child_pointer, child) in zip(result["fields"], selected_children):
        if isinstance(child, dict):
            if isinstance(value, list):
                label_key = next((key for key in _LABEL_FIELDS
                                  if key in child and isinstance(child[key], (str, int, float))
                                  and not isinstance(child[key], bool)), None)
                if label_key is not None:
                    row.update(label_field=label_key, label=child[label_key])
                    if len(_encoded(result)) > limit:
                        row.pop("label_field")
                        row.pop("label")
                        result["complete"] = False
            row["keys"] = []
            for key in child:
                row["keys"].append(key)
                if len(_encoded(result)) > limit:
                    row["keys"].pop()
                    result["complete"] = False
                    break
        elif isinstance(child, list):
            row["columns"] = []
            seen = set()
            columns_full = False
            for item in child:
                if not isinstance(item, dict):
                    continue
                for key in item:
                    if key in seen:
                        continue
                    seen.add(key)
                    row["columns"].append(key)
                    if len(_encoded(result)) > limit:
                        row["columns"].pop()
                        result["complete"] = False
                        columns_full = True
                        break
                if columns_full:
                    break
            row["rows"] = []
            for index, item in enumerate(child):
                detail = {"pointer": append_json_pointer(child_pointer, index)}
                if isinstance(item, dict):
                    label_key = next((key for key in _LABEL_FIELDS
                                      if key in item and isinstance(item[key], (str, int, float))
                                      and not isinstance(item[key], bool)), None)
                    if label_key is not None:
                        detail.update(label_field=label_key, label=item[label_key])
                row["rows"].append(detail)
                if len(_encoded(result)) > limit:
                    row["rows"].pop()
                    result["complete"] = False
                    break
    # A final false flag is one byte longer than true in JSON.
    while len(_encoded(result)) > limit and result["fields"]:
        result["fields"].pop()
        result["complete"] = False
    if len(_encoded(result)) > limit:
        raise ValueError("evidence_view_capacity_too_small")
    return result


def read_evidence_fields(source, pointers, *, max_bytes=12000):
    """Read deduplicated exact fields from one immutable source snapshot.

    Large values return ``too_large`` and a narrower field locator instead of
    another huge page. Selected values are never truncated or rounded. When
    the request's combined byte capacity is exhausted, deferred_count reports
    the not-yet-returned paths; the caller may request them separately.
    """
    limit = _capacity(max_bytes)
    if not isinstance(source, dict) or "data" not in source or not isinstance(source.get("id"), str):
        raise ValueError("evidence_invalid_source")
    if not isinstance(pointers, (list, tuple)) or not pointers or any(not isinstance(p, str) for p in pointers):
        raise ValueError("evidence_invalid_pointers")
    unique = list(dict.fromkeys(pointers))
    result = {"evidence_id": source["id"],
              "source_sha256": source.get("sha256") or hashlib.sha256(_encoded(source["data"])).hexdigest(),
              "available_at": source.get("available_at"), "fields": [],
              "requested_count": len(unique), "deferred_count": 0}
    if len(_encoded(result)) > limit:
        raise ValueError("evidence_view_capacity_too_small")
    for index, pointer in enumerate(unique):
        try:
            value = resolve_json_pointer(source["data"], pointer)
            row = {"pointer": pointer, "status": "ok", "type": _kind(value), "value": value}
        except ValueError:
            row = {"pointer": pointer, "status": "invalid_pointer"}
        result["fields"].append(row)
        if len(_encoded(result)) <= limit:
            continue
        result["fields"].pop()
        if row["status"] == "ok":
            if len(_encoded({**result, "fields": [row]})) <= limit:
                result["deferred_count"] = len(unique) - index
                break
            row = {"pointer": pointer, "status": "too_large", "type": _kind(value),
                   "value_bytes": len(_encoded(value)), "instruction": "Select a more precise JSON pointer."}
            result["fields"].append(row)
            if len(_encoded(result)) <= limit:
                room = limit - len(_encoded(result)) - 16
                if room >= 512:
                    row["locator"] = field_locator(source["data"], pointer=pointer, max_bytes=room)
                    if len(_encoded(result)) > limit:
                        row.pop("locator")
                continue
            result["fields"].pop()
        result["deferred_count"] = len(unique) - index
        break
    # Updating the deferred count may add digits at an exact capacity boundary.
    while len(_encoded(result)) > limit and result["fields"]:
        result["fields"].pop()
        result["deferred_count"] += 1
    return result


def merge_evidence_fields(previous, response):
    """Retain all exact focused values, replacing duplicate pointers in place.

    ``previous`` and the return value are response-shaped snapshot views. A
    changed source hash is rejected so field reads from different snapshots
    cannot silently merge. Failed/oversized reads never erase a known value.
    """
    if not isinstance(response, dict) or not isinstance(response.get("fields"), list):
        raise ValueError("evidence_invalid_field_response")
    if previous is not None and (previous.get("evidence_id") != response.get("evidence_id")
                                 or previous.get("source_sha256") != response.get("source_sha256")):
        raise ValueError("evidence_snapshot_changed")
    result = {key: deepcopy(response.get(key)) for key in ("evidence_id", "source_sha256", "available_at")}
    rows = {row["pointer"]: deepcopy(row) for row in (previous or {}).get("fields", []) if row.get("status") == "ok"}
    for row in response["fields"]:
        if row.get("status") == "ok":
            rows[row["pointer"]] = deepcopy(row)
    result["fields"] = list(rows.values())
    return result
