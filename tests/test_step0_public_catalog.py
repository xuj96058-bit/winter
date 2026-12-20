"""Exercise public formula setup without a database, network, or research receipts."""
from pathlib import Path
import gzip
import json
import shutil
import tempfile
import unittest
from unittest.mock import patch

import bootstrap
import runtime
from winter_agents.quant_science import catalog


class PublicCatalogSetup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cache = self.root / "engine/memory_training/private/quant_factor_lab"
        fixture = Path("tests/fixtures/phase7-public-catalog.json.gz")
        self.archive = self.root / fixture
        self.archive.parent.mkdir(parents=True)
        shutil.copyfile(bootstrap.ROOT / fixture, self.archive)
        self.enterContext(patch.object(runtime, "ROOT", self.root))
        catalog.zoo.cache_clear()
        self.addCleanup(catalog.zoo.cache_clear)

    def test_fresh_install_and_restart_use_one_verified_catalog(self):
        self.assertEqual(bootstrap.CATALOG_SHA256, catalog.PIN)
        self.assertTrue(bootstrap.ensure_public_catalog(self.root))
        self.assertEqual(len(catalog.zoo()), 478)
        path, = self.cache.glob("*/catalog.json")
        self.assertEqual(set(json.loads(path.read_bytes())), {"body"})
        self.assertFalse(bootstrap.ensure_public_catalog(self.root))
        self.assertEqual(list(self.cache.glob("*/catalog.json")), [path])

    def test_preserve_matching_local_catalog_and_receipts_without_bundled_file(self):
        path = self.cache / "previous" / "catalog.json"
        path.parent.mkdir(parents=True)
        body = json.loads(gzip.decompress(self.archive.read_bytes()))
        before = json.dumps({"body": body, "other": True}).encode()
        path.write_bytes(before)
        self.archive.unlink()
        self.assertFalse(bootstrap.ensure_public_catalog(self.root))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(self.cache.iterdir()), [path.parent])

    def test_reject_changed_package_before_writing_any_data(self):
        self.archive.write_bytes(gzip.compress(b"[]"))
        with self.assertRaisesRegex(ValueError, "Invalid public factor catalog"):
            bootstrap.ensure_public_catalog(self.root)
        self.assertFalse(self.cache.exists())

    def test_unrelated_or_damaged_cache_is_never_overwritten(self):
        unrelated = self.cache / "previous" / "catalog.json"
        unrelated.parent.mkdir(parents=True)
        unrelated.write_bytes(b"{}")
        self.assertTrue(bootstrap.ensure_public_catalog(self.root))
        self.assertEqual(unrelated.read_bytes(), b"{}")
        self.assertEqual(len(catalog.zoo()), 478)
        public = self.cache / ("public-" + bootstrap.CATALOG_SHA256) / "catalog.json"
        public.write_bytes(b"damaged")
        with self.assertRaisesRegex(ValueError, "needs inspection"):
            bootstrap.ensure_public_catalog(self.root)
        self.assertEqual(public.read_bytes(), b"damaged")
