from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from early_winter.department_access import set_access
from memory_training.knowledge_store import KnowledgeStore
from winter_agents import a1, research_archives as archives


class SavedResearchArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.private = self.root / "engine/memory_training/private"
        self.private.mkdir(parents=True)

    def test_empty_catalogue_does_not_initialize_any_store(self):
        before = set(self.root.rglob("*"))
        self.assertEqual(archives.list_archives(self.root), [])
        for value in ("../../private","weekly-0","ledger-ff","bad-7070",None):
            self.assertIsNone(archives.read_archive(self.root,value))
        self.assertEqual(before,set(self.root.rglob("*")))

    def test_dated_brief_and_exact_immutable_identity(self):
        doc = dict(day="2024-06-10",as_of="2024-06-10T16:00:00Z",status="completed",
                   evidence=[dict(id="EV-1",title="Source",url="https://example.org/research?token=abc&view=2")])
        rid = "VN-"+a1._digest(doc)
        path = self.private / "vibe_daily.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE briefs(id PRIMARY KEY,day,cutoff,created,evidence)")
            db.execute("INSERT INTO briefs VALUES(?,?,?,?,?)",
                       (rid,doc["day"],doc["as_of"],"2024-06-10T16:15:00Z",json.dumps(doc)))
        digest = sha256(path.read_bytes()).digest()
        entry, = archives.list_archives(self.root)
        full = archives.read_archive(self.root,entry["id"])
        self.assertEqual(entry["revision"],rid)
        self.assertEqual(full["evidence"][0]["url"],"https://example.org/research?view=2")
        self.assertEqual(full["detail"]["day"],doc["day"])
        self.assertIsNone(archives.read_archive(self.root,entry["id"],cutoff="2024-06-10T16:14:00Z"))
        self.assertEqual(sha256(path.read_bytes()).digest(),digest)

    def test_restricting_dependency_hides_saved_report_in_other_topics(self):
        library = KnowledgeStore(self.private/"knowledge.db")
        source = library.import_source("fieldnotes.txt", b"Relevant prior observation")
        folder = self.root / "engine/modules/news/data"
        folder.mkdir(parents=True)
        path = folder / "research_reports.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE research_reports(id,as_of,metadata_json,sources_json)")
            db.execute("CREATE TABLE research_revisions(id,report_id,version,title,created_at,body)")
            db.execute("INSERT INTO research_reports VALUES ('memo','2024-06-10','{}',?)",
                       (json.dumps([{"source_id":source["id"],"title":"Source"}]),))
            for i in (1,2):
                db.execute("INSERT INTO research_revisions VALUES (?,'memo',?,'Quarterly notes',?,?)",
                           ("v"+str(i),i,f"2024-06-1{i}T14:00:00Z",f"Revision {i} body"))
        rows = archives.list_archives(self.root)
        self.assertEqual({r["revision"] for r in rows},{"v1","v2"})
        for row in rows:
            self.assertIn(row["revision"][-1], archives.read_archive(self.root,row["id"])["detail"]["markdown"])
        set_access(library.path,source["id"],"conversation",conversation_id="topic-a")
        self.assertEqual(archives.list_archives(self.root),[])
        self.assertIsNone(archives.read_archive(self.root,rows[0]["id"],conversation_id="topic-b"))
        self.assertIsNotNone(archives.read_archive(self.root,rows[0]["id"],conversation_id="topic-a"))
        library.delete_source(source["id"])
        self.assertEqual(archives.list_archives(self.root,conversation_id="topic-a"),[])

    def test_number_audit_respects_its_original_report_and_sanitizes_sources(self):
        folder = self.root/"engine/modules/news/data"
        folder.mkdir(parents=True)
        source = KnowledgeStore(self.private/"knowledge.db").import_source("Private issuer notes.txt",b"Original text")
        with closing(sqlite3.connect(folder/"research_reports.db")) as db, db:
            db.execute("CREATE TABLE research_reports(id,as_of,metadata_json,sources_json)")
            db.execute("CREATE TABLE research_revisions(id,report_id,version,title,created_at,body)")
            db.execute("INSERT INTO research_reports VALUES('r','2024-05-01','{}',?)",(json.dumps([source["id"]]),))
            db.execute("INSERT INTO research_revisions VALUES('v1','r',1,'Issuer','2024-05-01T20:00:00Z','Body')")
        doc=dict(packet=dict(title="Issuer audit",source_id="research-report:r:v1"),checked=1,sampled=1,status="checked",
                 checks=[dict(label="Revenue",fetched_source="https://example.org/table?token=secret&year=2024")])
        raw=json.dumps(doc,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        with closing(sqlite3.connect(self.private/"vibe_research_hub.sqlite3")) as db,db:
            db.execute("CREATE TABLE records(id,kind,created,payload)")
            db.execute("INSERT INTO records VALUES(?,'audit','2024-05-02T14:00:00Z',?)",("audit-"+sha256(raw.encode()).hexdigest(),raw))
        audit=next(row for row in archives.list_archives(self.root) if row["id"].startswith("audit-"))
        self.assertNotIn("secret",str(archives.read_archive(self.root,audit["id"])))
        set_access(self.private/"knowledge.db",source["id"],"private")
        self.assertNotIn(audit,archives.list_archives(self.root))
        self.assertIsNone(archives.read_archive(self.root,audit["id"]))

    def test_replay_and_forward_account_terms_and_real_broker_cutoff(self):
        prev=dict(id="preview1",symbol="ABC",side="buy",shares=2,limit_price=12.5,approved_at="2025-01-02",outcome="filled")
        day=dict(date="2025-01-03",nav=1010,cash=990,holdings={"ABC":2},order_previews=[prev],
                 fills=[dict(order_id="preview1",symbol="ABC",price=12.45,shares=2)])
        account=archives._ledger(dict(account=dict(capital=1000,nav=1010,last_day=day["date"],holdings=day["holdings"]),
                  journal=[day],pending=dict(orders=[dict(prev,id="preview2",approved_at=None)]),
                  mode="forward_paper",authorized_at="2025-01-01"))
        self.assertEqual(account["nav_path"],[{"date":day["date"],"nav":1010,"cash":990}])
        self.assertEqual(account["journal"][0]["order_previews"][0]["approved_at"],"2025-01-02")
        self.assertEqual(account["fills"][0]["order_id"],"preview1")
        self.assertIsNone(account["pending_orders"][0]["approved_at"])
        folder=self.root/"data/commander"
        folder.mkdir(parents=True)
        plan=dict(id="c",account="sim-account",code="US.ABC",status="FILLED_ALL",host="internal-host",port=19,
                  prepared_at="2025-01-01T12:00:00Z",submitted_at="2025-01-03T12:00:00Z",reconciled_at="2025-01-04T12:00:00Z",
                  filled_qty=2,average_fill=12.45,broker_position=2,expected_position=2,position_verified=True,confirmed_preview="P1",
                  order_preview=dict(id="P1",created_at="2025-01-03T11:00:00Z",terms=dict(qty=2,host="internal-host",limit_price=12.5)))
        with closing(sqlite3.connect(folder/"departments.sqlite3")) as db,db:
            db.execute("CREATE TABLE paper_cycles(id,status,signal_date,version_id,record)")
            db.execute("INSERT INTO paper_cycles VALUES('c','FILLED_ALL','2025-01-01','v',?)",(json.dumps(plan),))
        item,=archives.list_archives(self.root)
        self.assertIsNone(archives.read_archive(self.root,item["id"],cutoff="2025-01-03T18:00:00Z"))
        receipt=archives.read_archive(self.root,item["id"])["detail"]
        self.assertTrue(receipt["position_verified"])
        self.assertEqual(receipt["average_fill"],12.45)
        self.assertNotIn("internal-host",str(receipt))
