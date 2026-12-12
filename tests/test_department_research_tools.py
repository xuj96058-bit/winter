from contextlib import closing
from datetime import datetime, timezone
import json
from io import BytesIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from early_winter import department_access, task_documents
from memory_training.knowledge_store import KnowledgeStore
from winter_agents import department_research_tools as rt, department_tools
from winter_agents import a1, research_budget
from winter_agents.coordinator import Coordinator
from winter_agents.department_sources import WorkbenchSources


class DirectResearchTools(unittest.TestCase):
    def attach(self, documents):
        uploads = []
        for name, body in documents:
            file = BytesIO(body)
            file.name = name
            uploads.append(file)
        task_documents.save(self.sources.knowledge_db,self.cid,task_documents.prepare(uploads))

    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.sources = WorkbenchSources(self.folder/"news",self.folder/"research",self.folder/"knowledge.db")
        self.coordinator = Coordinator(self.folder/"state",start_worker=False,workbench_sources=self.sources)
        self.addCleanup(self.coordinator.close)
        self.cid = self.coordinator.create_conversation()["id"]
        self.options = dict(autonomous_research=True,max_usd=0)

    def research(self,text):
        job=self.coordinator.submit(self.cid,text,options=self.options)
        self.assertTrue(self.coordinator.run_once())
        return self.coordinator.get_job(job["id"])

    def test_attachment_and_library_audit_revalidated_on_every_read(self):
        text1="Quasar FY2025 revenue was USD 148 million. Subsidies were extended."
        text2="Quasar FY2025 revenue was USD 157 million. Subsidies were raised."
        library=KnowledgeStore(self.sources.knowledge_db)
        uploaded=library.import_source("Quasar issuer report.txt",text1.encode(),share_pdf=False)
        self.attach([("Quasar analyst note.txt",text2.encode())])
        job=self.research("核對 Quasar 兩份文件的營收數字")
        self.assertEqual(job["status"],"completed",job.get("error"))
        report=job["result"]["a1"]
        self.assertEqual(report.get("tool"),"numeric_review")
        self.assertEqual(report["status"],"completed",report)
        pair,=report["detail"]["candidate_pairs"]
        self.assertEqual(set(pair["values"]),{"148","157"})
        self.assertFalse(pair["same_value"])
        raw=self.folder/"state"/"winter_a5.sqlite3"
        with closing(sqlite3.connect(raw)) as db:
            snapshots=[str(row) for table in ("jobs","messages","stage_notes") for row in db.execute("SELECT * FROM "+table)]
        self.assertNotIn("USD 148 million",str(snapshots))
        self.assertNotIn("USD 157 million",str(snapshots))
        department_access.set_access(self.sources.knowledge_db,uploaded["id"],"private")
        for visible in (self.coordinator.get_job(job["id"]),self.coordinator.list_messages(self.cid)):
            value=json.dumps(visible)
            self.assertNotIn("148 million",value)
            self.assertNotIn("Quasar issuer report",value)
        current=self.coordinator.get_job(job["id"])["result"]["a1"]
        self.assertEqual(current["status"],"incomplete")
        self.assertEqual(current["detail"]["candidate_pairs"],[])
        self.assertIn("157 million",current["markdown"])

    def test_file_summary_and_two_source_comparison_in_one_topic_only(self):
        self.attach(
            [("Aurora report.txt",b"Aurora revenue rose in the third quarter."),
             ("Aurora briefing.txt",b"Aurora revenue declined in the third quarter.")])
        result=self.research("摘要這份附件")["result"]["a1"]
        self.assertIn("Aurora",result["markdown"])
        comp=self.research("比較 Aurora 兩份附件")["result"]["a1"]
        self.assertIn("revenue",comp["detail"]["comparisons"][0]["opposite_direction_candidates"])
        self.cid=self.coordinator.create_conversation()["id"]
        empty=self.research("摘要這份附件")["result"]["a1"]
        self.assertEqual(empty["status"],"incomplete")
        self.assertNotIn("Aurora",str(empty))

    def test_event_window_routes_to_native_calculator_with_asof_bound(self):
        text="事件研究 HON 相對 XLI https://www.sec.gov/Archives/example 2026-06-29T06:41:22-04:00"
        event=dict(id="event-123",title="Filing",url="https://www.sec.gov/Archives/example",
                   asset="HON",benchmark="XLI",asset_sha256="a"*64,benchmark_sha256="b"*64,published_at="2026-06-29T06:41:22-04:00",
                   sessions=["2026-06-29","2026-06-30","2026-07-01"],first_session="2026-06-29",estimation_sessions=40,
                   car_pct=1.1,abnormal_pct=[.3,.2,.6],return_basis="adjusted close")
        with patch("winter_agents.vibe_research_hub.event_symbols",return_value=["HON","XLI"]), \
             patch("winter_agents.vibe_research_hub.study_event",return_value=event) as native:
            action=department_tools.dispatch(text,options=self.options)
            report=department_tools.run(action,dict(as_of="2026-07-02T10:30:00-04:00",options=self.options,question=text),lambda *a:None)
            self.assertEqual(report["status"],"completed",report["summary"])
            self.assertEqual(native.call_args.kwargs["cutoff"],"2026-07-01")
            self.assertEqual(report["evidence"][1]["version"],"a"*64)
            early=department_tools.run(action,dict(as_of="2026-06-01",options=self.options,question=text),lambda *a:None)
            self.assertEqual(early["status"],"incomplete")
            self.assertEqual(native.call_count,1)

    def test_event_timeline_dates_and_research_card(self):
        fields=dict(origin="article_store",version="v",locator="source",excerpt="Issuer update")
        refs=[dict(fields,id="a",title="B",date="2025-11-20",url="https://example.com/b"),
              dict(fields,id="b",title="A",date="2025-11-16",url="https://example.com/a")]
        artifact=rt.run(rt.dispatch("核對多條消息",options=self.options),
                        dict(as_of="2025-11-24",options=self.options,question="核對多條消息",department_input_references=refs),lambda *a:None)
        view=rt.project(artifact,refs)
        self.assertEqual([s["source"] for s in view["detail"]["timeline"]],["b","a"])
        self.assertFalse(rt.project(artifact,[refs[0]])["evidence"])
        card=self.research("建立研究卡：Quasar 營收增速領先板塊")["result"]["a1"]
        self.assertIn("Quasar",card["detail"]["thesis"])
        self.assertIn("反證",card["detail"]["invalidation"])

    def test_weekly_fresh_and_historical_paths_are_distinct(self):
        week=dict(id="versionA",title="Market week",created_at="2025-11-16",week_end="2025-11-14",evidence=[])
        text="生成 2025-11-14 的週報"
        route=rt.dispatch(text,options=self.options)
        with patch("early_winter.weekly_workflow.generate_week",return_value=week) as make, \
             patch("winter_agents.a1.list_editions",return_value=[week]),patch("winter_agents.a1._report",return_value=week), \
             patch("winter_agents.a1._sections",return_value=[]):
            for day in ("2025-11-16",datetime.now(timezone.utc).isoformat()):
                answer=rt.run(route,dict(options=self.options,question=text,as_of=day),lambda *a:None)
                self.assertEqual(answer["status"],"completed",answer)
                self.assertEqual(answer["detail"]["report_id"],"versionA")
            make.assert_called_once()
        self.assertEqual(rt.dispatch("查週報排程",options=self.options)["action"],"weekly_schedule")

    def test_explicit_ai_weekly_uses_normal_a1_budget(self):
        question = "撰寫 2025-11-14 的 AI 週報"
        captured = []
        def writer(task, progress):
            captured.append(task)
            return dict(type="report", summary="Weekly test", evidence=[],
                        costs=dict(estimated_upper_usd=.14))
        self.coordinator._runners["a1"] = writer
        research_budget.set_task_limit(.24,self.folder/"state")
        request = self.coordinator.submit(self.cid,question,options=dict(autonomous_research=True, allow_paid=True))
        self.assertEqual(request["options"]["week_end"],"2025-11-14")
        self.assertEqual(request["options"]["research_mode"],"weekly_research")
        self.assertTrue(self.coordinator.run_once())
        result = self.coordinator.get_job(request["id"])
        self.assertEqual(result["status"],"completed",result.get("error"))
        self.assertEqual(captured[0]["options"]["max_usd"],.24)
        self.assertEqual(result["research_budget"]["charged_upper_usd"],.14)
        self.assertFalse(rt.editorial_week_options(question,self.options,as_of="2025-11-20")["collect_weekly_baseline"])

    def test_missing_current_week_baseline_pinned_before_editorial_write(self):
        date_of_week = "2025-11-14"
        question = "撰寫 2025-11-14 的 AI 週報"
        report = dict(id="sealed-base",title="Baseline",week_end=date_of_week,created_at="2026-11-01",
                      themes=[],evidence=[])
        study = dict(title="Editorial",question=question,output_language="zh-Hant",
                     sections=[dict(heading="Weekly editorial",analysis="Weekly figures",evidence_ids=[])])
        with patch.object(a1,"WEEKLY_DB",self.folder/"weekly.db"), \
             patch("early_winter.weekly_workflow.generate_week",return_value=report) as collect, \
             patch.object(a1,"_paid_report",return_value=(dict(report,id="edition-2",studies=[study]),{})) as write:
            now=datetime.now(timezone.utc).isoformat()
            job=dict(job_id="job-sample",as_of=now,question=question,
                     options=rt.editorial_week_options(question,dict(autonomous_research=True,max_usd=.25),as_of=None))
            outcome=a1.run_report(job,lambda *a:None)
            self.assertEqual(outcome["input_report_id"],report["id"])
            self.assertEqual(write.call_args.args[0]["options"]["report_id"],report["id"])
            collect.assert_called_once()

