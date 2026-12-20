"""Versioned Parquet store. One atomic snapshot for each published group of tables."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import duckdb
from filelock import FileLock

from .acquire import digest


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def json_text(value):
    return json.dumps(
        value, default=str, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )


def sqlfile(path):
    return "'" + Path(path).as_posix().replace("'", "''") + "'"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex[:8] + ".tmp")
    try:
        with temp.open("w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(6):
            try:
                temp.replace(path)
                return
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.08)
    finally:
        temp.unlink(missing_ok=True)


def catalog(root, known_at=None):
    path = root / "catalog.json"
    if not path.is_file():
        return {"schema": 1, "tables": {}, "batches": {}}
    data = json.loads(path.read_bytes())
    if data["schema"] != 1:
        raise ValueError("Unsupported catalog version")
    if known_at is not None:
        if known_at.tzinfo is None:
            raise ValueError("Timezone required")
        visited = set()
        while datetime.fromisoformat(data["updated_at"]) > known_at:
            version = data.get("prior_snapshot")
            if not version:
                raise ValueError("No snapshot received by this cutoff")
            if not re.fullmatch("[a-f0-9]{64}", version) or version in visited:
                raise ValueError("Invalid snapshot pointer")
            visited.add(version)
            content = (root / "history" / (version + ".json")).read_bytes()
            if hashlib.sha256(content).hexdigest() != version:
                raise ValueError("Snapshot digest mismatch")
            data = json.loads(content)
            if data.get("schema") != 1 or not data.get("updated_at"):
                raise ValueError("Invalid previous catalog")
    return data


def changed_inputs(root, db):
    """A derived batch may outlive a later manual refresh of its parent group."""
    changes = {}
    for group, version in db["batches"].items():
        if not re.fullmatch("[0-9a-f]{64}", version):
            raise ValueError("Invalid receipt ID")
        payload = (root / "receipts" / (version + ".json")).read_bytes()
        if hashlib.sha256(payload).hexdigest() != version:
            raise ValueError("Receipt hash mismatch")
        receipt = json.loads(payload)
        parents = receipt.get("dependencies", {})
        # A merge legitimately consumes its own previous version. Only other groups
        # can make a published derived table stale.
        for parent, expected in parents.items():
            if group == parent or db["batches"].get(parent) == expected:
                continue
            tracked = receipt.get("source_tables", {}).get(parent, {})
            if tracked and all(db["tables"].get(k, {}).get("sha256") == v for k, v in tracked.items()):
                continue
            changes.setdefault(group, []).append(parent)
    return changes


def table_path(root, item):
    key = item["sha256"]
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("Invalid table hash")
    p = root / "tables" / f"{key}.parquet"
    if (
        not p.is_file()
        or not p.resolve().is_relative_to(root.resolve())
        or p.stat().st_size != item["bytes"]
    ):
        raise ValueError("Table missing or size mismatch")
    return p


def connect(root):
    scratch = root / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    c = duckdb.connect(
        ":memory:",
        config={
            "threads": 3,
            "memory_limit": "1300MB",
            "temp_directory": str(scratch / uuid.uuid4().hex[:8]),
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
            "allow_unsigned_extensions": False,
            "preserve_insertion_order": False,
        },
    )
    return c


class Store:
    """Build out of view. Failures never update the live catalog. Input handles are read-only."""

    def __init__(self, root, group):
        self.root = Path(root)
        self.group = group
        self.pending = {}
        self.inputs = []
        self.audit = {}
        self.conn = connect(self.root)
        self.created = now()
        (self.root / "tables").mkdir(parents=True, exist_ok=True)
        self.snapshot = catalog(self.root)
        self.initial = self.snapshot["batches"]
        self.dependencies = {}
        self.source_tables = {}
        self.baseline = self.initial.get(group)
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.conn.close()

    def source(self, path, label, expected=None, git=False):
        path = Path(path)
        if not path.is_file():
            raise ValueError("Missing file " + path.name)
        sha = digest(path)
        if expected and (digest(path, True) if git else sha) != expected:
            raise ValueError("Source hash mismatch " + path.name)
        self.inputs.append(dict(file=path.name, source=label, bytes=path.stat().st_size, sha256=sha))
        return sqlfile(path)

    def ref(self, name):
        item = self.pending.get(name) or self.snapshot["tables"][name]
        if "version" in item:
            self.dependencies[item["group"]] = item["version"]
            self.source_tables.setdefault(item["group"], {})[name] = item["sha256"]
        return "read_parquet(" + sqlfile(table_path(self.root, item)) + ")"

    def add(self, name, sql, *, provider, basis, key="symbol", require=True):
        if not re.fullmatch("[a-z][a-z0-9_]{0,42}", name) or name in self.pending:
            raise ValueError("Invalid table name")
        c = self.conn
        tmp = self.root / "tables" / (uuid.uuid4().hex + ".part")
        try:
            c.execute(
                f"COPY ({sql}) TO {sqlfile(tmp)} (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 65536)"
            )
            scan = f"read_parquet({sqlfile(tmp)})"
            fields = {v[0]: v[1] for v in c.execute("DESCRIBE SELECT * FROM " + scan).fetchall()}
            if fields.get("day") != "DATE" or fields.get("available_on") != "DATE" or key not in fields:
                raise ValueError("Required fields for " + name)
            count, lo, hi, bad = c.execute(f"""select count(*),min(day),max(day),
                count(*) filter (where day is null or available_on is null or "{key}" is null)
                from {scan}""").fetchall()[0]
            if bad or (require and not count):
                raise ValueError(f"Invalid rows in {name}: empty={not count}, missing keys={bad}")
            sha = digest(tmp)
            dest = tmp.with_name(sha + ".parquet")
            if not dest.exists():
                tmp.replace(dest)
            elif digest(dest) != sha:
                raise ValueError("Stored parquet differs from its fingerprint")
            self.pending[name] = dict(
                group=self.group,
                key=key,
                provider=provider,
                basis=basis,
                fields=fields,
                rows=count,
                start=str(lo or ""),
                end=str(hi or ""),
                sha256=sha,
                bytes=dest.stat().st_size,
                recorded_at=self.created,
                execution_approved=False,
            )
            print(f"{name}: {count:,} rows  {lo} ... {hi}", flush=True)
        finally:
            tmp.unlink(missing_ok=True)

    def publish(self):
        if not self.pending or self.committed:
            raise ValueError("Nothing to publish")
        receipt = {
            "schema": 1,
            "group": self.group,
            "created": self.created,
            "finished": now(),
            "tables": self.pending,
            "inputs": self.inputs,
            "audit": self.audit,
            "dependencies": self.dependencies,
            "source_tables": self.source_tables,
            "previous": self.baseline,
        }
        payload = json_text(receipt)
        version = hashlib.sha256(payload.encode()).hexdigest()
        with FileLock(str(self.root / "publish.lock"), timeout=30):
            obj = catalog(self.root)
            if any(obj["batches"].get(k) != v for k, v in self.dependencies.items()):
                raise ValueError("Input changed during build, retry")
            if obj["batches"].get(self.group) != self.baseline:
                raise ValueError("Concurrent update, retry")
            for name in self.pending:
                if obj["tables"].get(name, {}).get("group", self.group) != self.group:
                    raise ValueError("Table owner mismatch")
            write(self.root / "receipts" / (version + ".json"), payload)
            if obj["batches"]:
                previous = json_text(obj)
                prior = hashlib.sha256(previous.encode()).hexdigest()
                write(self.root / "history" / (prior + ".json"), previous)
                obj["prior_snapshot"] = prior
            obj["batches"][self.group] = version
            obj["tables"] = {k: v for k, v in obj["tables"].items() if v["group"] != self.group}
            obj["tables"].update({k: dict(v, version=version) for k, v in self.pending.items()})
            obj["updated_at"] = datetime.now(UTC).isoformat(timespec="microseconds")
            write(self.root / "catalog.json", json_text(obj))
        self.committed = True
        return version


def verify(root, full=True):
    checked = {}
    db = catalog(root)
    if not db["tables"]:
        raise ValueError("No tables")
    with connect(root) as c:
        for group, batch in db["batches"].items():
            if not re.fullmatch("[0-9a-f]{64}", batch):
                raise ValueError("Invalid receipt ID")
            file = root / "receipts" / (batch + ".json")
            if digest(file) != batch:
                raise ValueError("Receipt hash mismatch")
            receipt = json.loads(file.read_bytes())
            if receipt["group"] != group:
                raise ValueError("Receipt group mismatch")
            for name, item in receipt["tables"].items():
                if db["tables"].get(name) != dict(item, version=batch):
                    raise ValueError("Receipt mismatch " + name)
                path = table_path(root, item)
                if full and digest(path) != item["sha256"]:
                    raise ValueError("Parquet hash mismatch " + name)
                n = c.execute("select count(*) from read_parquet(" + sqlfile(path) + ")").fetchone()[0]
                if n != item["rows"]:
                    raise ValueError("Count mismatch " + name)
                checked[name] = n
    if checked.keys() != db["tables"].keys():
        raise ValueError("Unknown catalog entries")
    return checked
