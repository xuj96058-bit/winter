"""Read one immutable local Market Hub snapshot without opening its write path."""
from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
import re
import threading

import pyarrow.dataset as ds


def iso(value):
    if type(value) is not str or not re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        raise ValueError("請使用 YYYY-MM-DD 交易日期。")
    return date.fromisoformat(value)


def symbol_ok(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Z][A-Z0-9]{0,7}(?:[.-][A-Z0-9]{1,3})?(?:~[0-9]{6})?", value))


def _digest_id(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("數據中心版本識別碼無效。")
    return value


_verified = set()
_lock = threading.Lock()


def _verify(path, stat, expected, tick):
    # Files are content-addressed. Recheck on any file replacement or modification.
    key = (path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino, expected)
    with _lock:
        if key in _verified:
            return
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(8 * 1024 * 1024):
            digest.update(block)
            tick()
    if digest.hexdigest() != expected:
        raise ValueError("數據中心資料表指紋不符。")
    with _lock:
        if len(_verified) >= 96:
            _verified.clear()
        _verified.add(key)


class Snapshot:
    """Bind hashes, receipts and declared dependencies before a filtered read."""

    def __init__(self, root, tick=lambda: None):
        self.root = Path(root).resolve()
        self.tick = tick
        raw = self._inside("catalog.json").read_bytes()
        self.version = hashlib.sha256(raw).hexdigest()
        manifest = json.loads(raw)
        if manifest.get("schema") != 1 or not manifest.get("tables"):
            raise ValueError("請先安裝有效的美股金融數據中心。")
        self.tables = manifest["tables"]
        self.groups = manifest["batches"]
        self.used = {}
        self._receipts = {}

    def _inside(self, *pieces):
        path = self.root.joinpath(*pieces).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("金融數據檔案位置錯誤。")
        return path

    def _receipt(self, group, version):
        if version != self.groups.get(group):
            raise ValueError("數據中心批次不一致。")
        if group not in self._receipts:
            payload = self._inside("receipts", _digest_id(version) + ".json").read_bytes()
            if hashlib.sha256(payload).hexdigest() != version:
                raise ValueError("數據中心來源收據指紋錯誤。")
            receipt = json.loads(payload)
            if receipt.get("group") != group or receipt.get("schema") != 1:
                raise ValueError("數據中心來源收據版本錯誤。")
            for parent, ref in receipt.get("dependencies", {}).items():
                if parent == group or self.groups.get(parent) == ref:
                    continue
                recorded = receipt.get("source_tables", {}).get(parent, {})
                if not recorded or not all(self.tables.get(k, {}).get("sha256") == v for k, v in recorded.items()):
                    raise ValueError(f"資料組 {group} 的上游已更改，請先重新核對。")
            self._receipts[group] = receipt
        return self._receipts[group]

    def path(self, name):
        if name not in self.tables:
            raise ValueError(f"金融數據中心缺少 {name}。")
        entry = self.tables[name]
        batch = self._receipt(entry["group"], entry["version"])
        if batch["tables"].get(name) != {k: v for k, v in entry.items() if k != "version"}:
            raise ValueError(f"{name} 與來源收據不符。")
        key = _digest_id(entry["sha256"])
        path = self._inside("tables", key + ".parquet")
        st = path.stat()
        if not path.is_file() or st.st_size != entry["bytes"]:
            raise ValueError(f"{name} 檔案長度不符。")
        _verify(path, st, key, self.tick)
        self.used[name] = {"sha256": key, "version": entry["version"], "provider": entry.get("provider", "")}
        return path

    def dataset(self, name, cols, lo, hi, *, ids=None, key="symbol", clock="day", extra=None):
        """Filter inside Arrow. Never read a whole symbol panel then slice in Python."""
        if lo > hi or (ids is not None and not len(ids)):
            raise ValueError("資料時段或股票清單無效。")
        f = ds.field(clock)
        condition = (f >= lo) & (f <= hi)
        if ids is not None:
            condition &= ds.field(key).isin(list(ids))
        if extra is not None:
            condition &= extra
        self.tick()
        parquet = ds.dataset(str(self.path(name)), format="parquet")
        return parquet.scanner(
            columns=list(cols), filter=condition, use_threads=False,
            batch_size=65536, batch_readahead=1, fragment_readahead=1,
        )

    def read(self, *args, **kwargs):
        table = self.dataset(*args, **kwargs).to_table()
        return table.to_pandas(use_threads=False, date_as_object=False)

    def missing(self, *names):
        return [name for name in names if name not in self.tables]
