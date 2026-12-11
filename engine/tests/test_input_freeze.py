"""Reject data additions/removals that could silently change a frozen replay."""
import json
from pathlib import Path
import tempfile
import unittest

from early_winter.runner import sha256, verify_inputs


class InputFreezeTests(unittest.TestCase):
    def setUp(self):
        # Keep nested fixtures on the same writable filesystem as this project;
        # Windows sandbox-provided TEMP can disallow creation of child folders.
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name)
        self.files = []
        for relative in ("panel/daily.parquet", "factors/daily.parquet", "strategy/scored.parquet",
                         "regime/daily.parquet", "intraday/calendar.parquet"):
            path = self.data / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
            self.files.append({"snapshot_path": relative, "snapshot_sha256": sha256(path)})
        self.write_manifest()

    def write_manifest(self):
        (self.data / "manifest.json").write_text(json.dumps({"files": self.files}), encoding="utf-8")

    def test_valid_snapshot_then_unmanifested_minute_file(self):
        verify_inputs(self.data)
        minute = self.data / "intraday" / "kline" / "US_NEW.parquet"
        minute.parent.mkdir()
        minute.write_bytes(b"untracked quote")
        with self.assertRaisesRegex(ValueError, "Unmanifested"):
            verify_inputs(self.data)

    def test_omitted_required_file_is_rejected(self):
        self.files.pop()
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "omits mandatory"):
            verify_inputs(self.data)

    def test_mutation_is_rejected(self):
        (self.data / "panel" / "daily.parquet").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Input changed"):
            verify_inputs(self.data)

    def test_duplicate_path_is_rejected(self):
        self.files.append(dict(self.files[0]))
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            verify_inputs(self.data)


if __name__ == "__main__":
    unittest.main()
