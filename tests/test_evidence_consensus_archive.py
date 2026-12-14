from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from winter_agents import evidence_consensus_archive as archive


class SourceTests(unittest.TestCase):
    def test_text_and_pdf_scope_distinct(self):
        model = dict(fingerprint_scope="selected_cells",source_hash=hashlib.sha256(b"value1.00%").hexdigest())
        self.assertTrue(archive.check_source(model, "Value 1.00%"))
        self.assertFalse(archive.check_source(model, "Value 100%"))
        with self.assertRaises(ValueError):
            archive.check_source(model, b"value1.00%")
        model["fingerprint_scope"] = "pdf_bytes"
        self.assertTrue(archive.check_source(model,b"value1.00%"))
        self.assertFalse(archive.check_source(model,b"value1.00%\n"))

    def test_optional_file_corruption_and_timezone(self):
        with TemporaryDirectory() as tmp:
            self.assertEqual(archive.observations(tmp),[])
            with self.assertRaises(ValueError):
                archive.load_archive(tmp,known_at="2026-12-13T19:00:00")
            folder = Path(tmp)/"data/evidence_market"
            folder.mkdir(parents=True)
            (folder/archive.FILENAME).write_bytes(b"{}")
            with self.assertRaises(ValueError):
                archive.load_archive(tmp)


def fixture():
    folder = Path(__file__).resolve().parent.parent
    for base in (folder/"data/evidence_market",folder.parent/"data/evidence_market",
                 folder.parent/"pit-consensus/release"):
        if (base/archive.FILENAME).is_file():
            return base/archive.FILENAME


@unittest.skipUnless(fixture(),"optional historic consensus not installed")
class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        folder = self.root/"data/evidence_market"
        folder.mkdir(parents=True)
        self.file = folder/archive.FILENAME
        shutil.copyfile(fixture(),self.file)
        self.packet = json.loads(self.file.read_bytes())
        self.received = datetime.fromisoformat(self.packet["received_at"])

    def test_gate_and_stable_archive(self):
        original = self.file.read_bytes()
        for cutoff in ("2026-10-20T23:00:00Z", self.received-timedelta(microseconds=1)):
            self.assertIsNone(archive.load_archive(self.root,known_at=cutoff))
            self.assertFalse(archive.observations(self.root,known_at=cutoff))
        rows = archive.observations(self.root,known_at=self.received)
        self.assertEqual(len(rows),74)
        self.assertEqual(len({r["symbol"] for r in rows}),17)
        self.assertEqual(sum(r["frequency"]=="quarter" for r in rows),54)
        self.assertEqual(sum(r["provider"]=="FactSet" for r in rows),34)
        for r in rows:
            self.assertTrue(r["retrospective_only"])
            self.assertFalse(r["point_in_time_verified"] or r["trade_approved"])
            self.assertEqual(r["date_precision"],"day")
            if r["frequency"]=="quarter":
                self.assertLess(r["published_date"],r["reported_date"])
            else:
                self.assertIsNone(r["reported_date"])
        self.assertEqual(original,self.file.read_bytes())

    def test_annual_vintages_and_quarterly_basis(self):
        rows = archive.observations(self.root,symbol="TSLA",known_at=self.received)
        actual = [r for r in rows if r["period"]=="2026" and r["basis"]=="GAAP"]
        self.assertEqual([r["average"] for r in actual],[1.47,1.10,1.25,.90])
        q2 = {r["basis"]:r for r in rows if r["period"]=="2026Q2"}
        self.assertEqual(q2["GAAP"]["average"],.36)
        self.assertEqual(q2["non-GAAP"]["average"],.55)
        self.assertEqual(q2["non-GAAP"]["inputs"],21)
        self.assertEqual(q2["GAAP"]["inputs"],23)
        self.assertEqual(q2["issuer total revenues"]["unit"],"million")
        self.assertIsNone(q2["issuer gross margin"]["currency"])

    def test_factset_fiscal_period_and_missing_basis(self):
        rows = archive.observations(self.root,symbol="NVDA",known_at=self.received)
        sample = next(r for r in rows if r["provider_period"]=="2025Q3")
        self.assertEqual((sample["period"],sample["average"],sample["reported_date"]),("2026Q3",1.24,"2025-11-19"))
        self.assertIn("unspecified",sample["basis"])
        self.assertIsNone(sample["inputs"])
        self.assertEqual(sample["page"],11)

    def test_reject_delayed_or_duplicate_forecasts(self):
        row = self.packet["rows"][0]
        actual = row["reported_date"]
        row["reported_date"] = self.packet["documents"][row["document"]]["published_date"]
        with self.assertRaises(ValueError):
            archive._validate(self.packet)
        row["reported_date"] = actual
        self.packet["rows"][1] = row
        with self.assertRaises(ValueError):
            archive._validate(self.packet)
