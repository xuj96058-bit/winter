"""Amending named research records uses the local registry and preserves every prior edition."""
from datetime import datetime, timezone
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents import a1, department_tools, qqq_study, research_archives, vibe_research_hub as hub
from winter_agents.coordinator import Coordinator
from tests.market_fixtures import qqq_archive


class ResearchRecordChanges(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.private=self.root/"engine/memory_training/private"
        self.private.mkdir(parents=True)
        self.enterContext(patch.object(a1,"INSTALL",self.root))
        self.enterContext(patch.object(a1,"PRIVATE",self.private))
        self.enterContext(patch.object(hub,"DB",self.private/"vibe_research_hub.sqlite3"))
        self.options={"autonomous_research":True,"allow_paid":False,"max_usd":0}

    def command(self,text):
        job=dict(question=text,options=self.options,as_of=datetime.now(timezone.utc).isoformat(),conversation_id="topic")
        action=department_tools.dispatch(text,options=self.options)
        self.assertIsNotNone(action,text)
        return department_tools.run(action,job,lambda *_:None)

    def test_links_an_exact_registry_card_to_verified_archived_qqq_backtest_once(self):
        self.enterContext(qqq_archive())
        original=hub.change_hypothesis("create",title="Weekly dispersion",thesis="Net returns improve",rule="Reject if holdout loses.")
        question="將回測 "+qqq_study.RESULT+" 連結到研究卡「Weekly dispersion」"
        for _ in range(2):
            result=self.command(question)
            self.assertEqual(result["status"],"completed",result["summary"])
            self.assertEqual(result["detail"]["hypothesis_id"],original["hypothesis_id"])
        revisions=hub.records("hypothesis_revision")
        self.assertEqual(len(revisions),2)
        self.assertEqual(revisions[0]["prior"]["run_cards"],[])
        self.assertEqual(revisions[0]["record"]["run_cards"][0]["run_card_path"],"winter:"+qqq_study.RESULT)
        self.assertIsNone(department_tools.dispatch("不要"+question,options=self.options))

    def test_link_scoped_to_a_previous_assistant_card(self):
        self.enterContext(qqq_archive())
        with closing(Coordinator(self.root/"jobs",start_worker=False)) as coordinator:
            cid=coordinator.create_conversation()["id"]
            create=coordinator.submit(cid,"建立研究卡：流動性折價",options=self.options)
            self.assertTrue(coordinator.run_once())
            old=coordinator.get_job(create["id"])["result"]["a1"]
            text="把研究卡「流動性折價」連結到回測 "+qqq_study.RESULT
            link=coordinator.submit(cid,text,options=self.options)
            self.assertTrue(coordinator.run_once())
            result=coordinator.get_job(link["id"])["result"]["a1"]
            self.assertEqual(result["status"],"completed",result)
            self.assertEqual(result["detail"]["hypothesis_id"],old["id"])
            self.assertEqual(result["detail"]["card_job_id"],create["id"])
            outsider=coordinator.create_conversation()["id"]
            other=coordinator.submit(outsider,text,options=self.options)
            self.assertTrue(coordinator.run_once())
            self.assertEqual(coordinator.get_job(other["id"])["result"]["a1"]["status"],"incomplete")

    def test_manual_observation_branches_audit_and_preserves_other_checks(self):
        packet=hub.sample("| Indicator | 2025 Q1 |\n|---|---|\n| Dividend yield | 4.3% |\n| Net margin | 21.0% |","Prior report")
        p,q=packet["sample"]
        first=hub.audit(packet,{q["id"]:dict(value=q["reported_value"],url="https://example.net/issuer",date="2025-04-01")})
        text=f"更新抽查 {first['id']}，抽查點 {p['id']}，來源數值 {p['reported_value']}，日期 2025-04-02，https://example.org/issuer"
        for _ in range(2):
            answer=self.command(text)
            self.assertEqual(answer["status"],"completed",answer)
            self.assertEqual(answer["detail"]["status"],"PASS")
        self.assertEqual(len(hub.records("audit")),2)
        fresh=research_archives.read_archive(self.root,answer["detail"]["archive_id"])["detail"]
        self.assertEqual(fresh["observation_entry"]["input_method"],"user_supplied")
        self.assertEqual(fresh["previous_audit"],first["id"])
        self.assertEqual(fresh["checked"],2)
        self.assertEqual(hub.records("audit")[1]["checked"],1)
        self.assertEqual(self.command(text.replace("2025-04-02","2099-04-02"))["status"],"incomplete")
        self.assertEqual(self.command(text.replace("https://","http://"))["status"],"incomplete")
        self.assertEqual(len(hub.records("audit")),2)

