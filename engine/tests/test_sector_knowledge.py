"""Time/source boundary and actual-card provenance for pre-discovery methods."""
from copy import deepcopy
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from early_winter.sector_knowledge import (
    CANONICAL_SOURCE_ID, DEFAULT_SOURCE_IDS, METHOD_IDS, STABLE_KEYS,
    TEACHER_SOURCE_IDS, _open, build_method_context, validate_method_context,
)

ASOF = "2022-06-01T00:00:00Z"
FUTURE = "2026-11-02T12:00:00+00:00"
PAST = "2021-12-01T12:00:00+00:00"


class SectorKnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="sector-knowledge-")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "knowledge.db"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE knowledge_sources(id TEXT PRIMARY KEY,title TEXT,status TEXT,content_hash TEXT,created_at TEXT,deleted_at TEXT);
                CREATE TABLE notes(id INTEGER PRIMARY KEY,raw TEXT,created TEXT,deleted_at TEXT);
                CREATE TABLE knowledge_memory_state(note_id INTEGER,title TEXT,revision INTEGER,updated_at TEXT,stale INTEGER);
                CREATE TABLE knowledge_memories(note_id INTEGER,kind TEXT);
                CREATE TABLE knowledge_memory_sources(note_id INTEGER,source_id TEXT);
                CREATE TABLE knowledge_hierarchy(note_id INTEGER,role TEXT,stable_key TEXT,created_at TEXT);
                CREATE TABLE knowledge_memory_learning(note_id INTEGER,token TEXT);
                CREATE TABLE private_settings(secret TEXT);
            """)
            for sid in DEFAULT_SOURCE_IDS:
                title = "Canonical research book" if sid == CANONICAL_SOURCE_ID else "William Kong" if sid == TEACHER_SOURCE_IDS[0] else "牆街研究猿"
                db.execute("INSERT INTO knowledge_sources VALUES(?,?,?,?,?,NULL)", (sid, title, "ready", "hash-" + sid, FUTURE))
            for note_id in METHOD_IDS:
                raw = (f"方法｜研究程序{note_id}\n\n核心理解\n2026年 NVIDIA 上漲99%，成功案例不得進入程序。\n\n"
                       f"研究問題\n這個變化如何透過成本與需求影響現金流？\n\n推理步驟\n"
                       "1. 固定資料截止與研究期限，核對資訊來源。\n"
                       "2. 比較同單位同期間的需求與成本證據，列出替代解釋。\n"
                       "3. 例如2026年SMCI大幅上漲，這個例子不能轉用。\n\n"
                       "反證與失效\n若新增供給抵銷需求變化，原假設應重新檢查。\n\n"
                       "研究用途\n2026年Costco案例取得99%回報，禁止讀出。\n\n來源記憶\n#999\n")
                db.execute("INSERT INTO notes VALUES(?,?,?,NULL)", (note_id, raw, FUTURE))
                db.execute("INSERT INTO knowledge_memory_state VALUES(?,?,1,?,0)", (note_id, f"研究程序{note_id}", FUTURE))
                db.execute("INSERT INTO knowledge_memories VALUES(?,?)", (note_id, "summary"))
                db.execute("INSERT INTO knowledge_hierarchy VALUES(?,?,?,?)", (note_id, "method", "analyst:" + STABLE_KEYS[note_id], FUTURE))
                for sid in TEACHER_SOURCE_IDS:
                    db.execute("INSERT INTO knowledge_memory_sources VALUES(?,?)", (note_id, sid))
            db.execute("INSERT INTO notes VALUES(999,?,?,NULL)", ("2026 case: FORBIDDEN_CASE_OUTCOME", FUTURE))
            db.execute("INSERT INTO knowledge_memory_learning VALUES(575,'FORBIDDEN_SECRET')")
            db.execute("INSERT INTO private_settings VALUES('FORBIDDEN_SETTING')")

    def build(self, **kwargs):
        return build_method_context(self.path, as_of=ASOF, **kwargs)

    def test_current_transfer_uses_actual_procedure_and_truthful_ownership(self):
        context = self.build()
        self.assertEqual(len(context["methods"]), 11)
        first = context["methods"][0]
        self.assertEqual(first["id"], "K575")
        self.assertIn("成本與需求", first["question"])
        self.assertEqual(len(first["steps"]), 2)
        self.assertEqual(first["source_ids"], sorted(TEACHER_SOURCE_IDS))
        self.assertNotEqual(first["source_id"], CANONICAL_SOURCE_ID)
        self.assertTrue(first["future_method_transfer"])
        self.assertTrue(first["not_market_evidence"])
        self.assertEqual(first["role"], "methodology_only")
        self.assertEqual(context["temporal_basis"], "current_methods")
        exported = "\n".join(m["text"] for m in context["methods"])
        for forbidden in ("NVIDIA", "SMCI", "Costco", "2026", "99%", "FORBIDDEN"):
            self.assertNotIn(forbidden, exported)
        self.assertTrue(validate_method_context(context, db_path=self.path))

    def test_strict_asof_excludes_future_methods_without_changing_dates(self):
        context = self.build(mode="strict_asof")
        self.assertEqual(context["methods"], [])
        self.assertEqual(len(context["excluded"]), 11)
        self.assertTrue(all(x["reason"] == "future_method_version" for x in context["excluded"]))
        self.assertTrue(all(x["method_available_at"].startswith("2026") for x in context["excluded"]))
        self.assertTrue(validate_method_context(context, db_path=self.path))

    def test_strict_asof_accepts_only_existing_version_and_uses_source_clock(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE notes SET created=? WHERE id BETWEEN 575 AND 585", (PAST,))
            db.execute("UPDATE knowledge_memory_state SET updated_at=?", (PAST,))
            db.execute("UPDATE knowledge_hierarchy SET created_at=?", (PAST,))
        self.assertFalse(self.build(mode="strict_asof")["methods"])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE knowledge_sources SET created_at=? WHERE id IN (?,?)", (PAST, *TEACHER_SOURCE_IDS))
        context = self.build(mode="strict_asof")
        self.assertEqual(len(context["methods"]), 11)
        self.assertTrue(all(not m["future_method_transfer"] for m in context["methods"]))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE knowledge_memory_state SET revision=2,updated_at=? WHERE note_id=575", (FUTURE,))
        self.assertNotIn("K575", [m["id"] for m in self.build(mode="strict_asof")["methods"]])

    def test_unselected_source_never_becomes_a_method(self):
        context = self.build(source_ids=[CANONICAL_SOURCE_ID])
        self.assertEqual(context["methods"], [])
        self.assertTrue(all(e["reason"] == "unselected_or_unapproved_source" for e in context["excluded"]))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE knowledge_sources SET content_hash='unselected-change' WHERE id=?", (TEACHER_SOURCE_IDS[0],))
            db.execute("UPDATE notes SET raw='changed unselected case' WHERE id=575")
        self.assertTrue(validate_method_context(context, db_path=self.path))
        with self.assertRaises(ValueError):
            self.build(source_ids=["unapproved-source"])

    def test_modified_selected_content_or_source_revokes_context(self):
        context = self.build()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE notes SET raw=replace(raw,?,?) WHERE id=575", ("這個變化如何透過成本與需求影響現金流？", "新增供給何時才能真正交付？"))
        with self.assertRaises(ValueError):
            validate_method_context(context, db_path=self.path)
        changed = self.build()
        self.assertEqual(changed["methods"][0]["question"], "新增供給何時才能真正交付？")
        self.assertNotEqual(context["methods"][0]["content_sha256"], changed["methods"][0]["content_sha256"])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE knowledge_sources SET content_hash='modified' WHERE id=?", (TEACHER_SOURCE_IDS[0],))
        with self.assertRaises(ValueError):
            self.build(expected_receipt=changed["receipt"])

    def test_modified_revision_role_or_stale_state_revokes_context(self):
        for statement in ("UPDATE knowledge_memory_state SET revision=2 WHERE note_id=575",
                          "UPDATE knowledge_hierarchy SET role='case' WHERE note_id=575",
                          "UPDATE knowledge_memory_state SET stale=1 WHERE note_id=575"):
            context = self.build()
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute(statement)
            with self.assertRaises(ValueError):
                validate_method_context(context, db_path=self.path)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE knowledge_memory_state SET revision=1,stale=0 WHERE note_id=575")
                db.execute("UPDATE knowledge_hierarchy SET role='method' WHERE note_id=575")

    def test_forged_text_or_receipt_cannot_supply_unread_content(self):
        context = self.build()
        forged = deepcopy(context)
        forged["methods"][0]["text"] = "2026 winning trade outcome"
        with self.assertRaises(ValueError):
            validate_method_context(forged, db_path=self.path)
        forged = deepcopy(context)
        forged["mode"] = "strict_asof"
        with self.assertRaises(ValueError):
            validate_method_context(forged, db_path=self.path)
        forged = deepcopy(context)
        forged["receipt"]["selected_source_ids"] = [CANONICAL_SOURCE_ID]
        with self.assertRaises(ValueError):
            validate_method_context(forged, db_path=self.path)

    def test_explicit_mechanism_routing_not_stock_keyword_templates(self):
        supply = self.build(mechanisms=["capacity_delivery"])
        credit = self.build(mechanisms=["funding_liquidity"])
        self.assertIn("K577", [m["id"] for m in supply["methods"]])
        self.assertNotIn("K583", [m["id"] for m in supply["methods"]])
        self.assertIn("K583", [m["id"] for m in credit["methods"]])
        self.assertEqual(supply["retrieval_basis"], "explicit_economic_mechanisms")
        with self.assertRaises(ValueError):
            self.build(mechanisms=["MSFT"])
        with self.assertRaises(ValueError):
            self.build(mechanisms="capacity_delivery")

    def test_readonly_no_schema_adoption_secret_reads_or_source_mutation(self):
        before = self.path.read_bytes()
        before_stat = self.path.stat().st_mtime_ns
        self.build()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.path.stat().st_mtime_ns, before_stat)
        self.assertEqual(set(Path(self.temp.name).iterdir()), {self.path})
        db = _open(self.path.resolve())
        self.addCleanup(db.close)
        for statement in ("UPDATE notes SET raw='changed' WHERE id=575",
                          "SELECT token FROM knowledge_memory_learning",
                          "SELECT secret FROM private_settings"):
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute(statement)

    def test_missing_database_not_created_and_other_path_rejected(self):
        missing = Path(self.temp.name) / "missing.db"
        with self.assertRaises(ValueError):
            build_method_context(missing, as_of=ASOF)
        self.assertFalse(missing.exists())
        other = Path(self.temp.name) / "other.db"
        other.write_bytes(self.path.read_bytes())
        with self.assertRaises(ValueError):
            validate_method_context(self.build(), db_path=other)

    def test_case_role_and_nonprocedural_note_are_not_exported(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE knowledge_hierarchy SET role='case' WHERE note_id=575")
        self.assertNotIn("K575", [m["id"] for m in self.build()["methods"]])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE notes SET raw='2026年成功案例，沒有程序段落' WHERE id=576")
        with self.assertRaises(ValueError):
            self.build()

    def test_naive_clock_unknown_mode_and_excessive_limits_rejected(self):
        with self.assertRaises(ValueError):
            build_method_context(self.path, as_of="2022-01-01")
        for kwargs in ({"mode": "all_history"}, {"max_methods": 12}, {"max_methods": 0}, {"max_methods": True}):
            with self.assertRaises(ValueError):
                self.build(**kwargs)


if __name__ == "__main__":
    unittest.main()
