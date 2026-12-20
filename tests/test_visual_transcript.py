"""Verify image text survives a failed cloud reply, scoped to the original pages."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json

from early_winter import task_documents as docs
from tests.test_visual_chat import _upload
from tests.test_slide_reader import _pptx
from winter_agents import visual_transcript as ocr
from winter_agents.visual_batches import prepare_batches


class TranscriptTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.store = root / "knowledge.db"
        records = docs.prepare([_upload("sample-private.pptx", _pptx())])
        self.cid = "first"
        self.ids = [records[0][1]]
        for cid in (self.cid, "other"):
            docs.save(self.store, cid, records)
        self.net = self.enterContext(patch("socket.socket.connect", side_effect=AssertionError))
        self.engine = self.enterContext(patch("early_winter.visual_ocr.ocr_images",
                          return_value=["买入条件\n卖出条件 sample-private.pptx"]))
        self.job = dict(id="j", conversation_id=self.cid, options=dict(visual_files=self.ids),
                        question="分析第 2 頁", routing=dict(intent="visual_reading"))
        self.groups = prepare_batches(self.store,self.cid,self.ids,self.job["question"])
        self.artifact = dict(mode="cloud", status="blocked", reading_id="j",
                             plan=[dict(coverage=b["coverage"],count=len(b["images"])) for b in self.groups])

    def tearDown(self):
        self.net.assert_not_called()

    def enrich(self):
        return ocr.enrich(self.store,self.cid,self.ids,self.groups,"zh-Hant",lambda *args:None)

    def test_transcript_is_evidence_not_a_paid_retry(self):
        self.assertEqual(self.enrich()["recognized"], 1)
        group = self.groups[0]
        packet = json.loads(group["text"])
        self.assertEqual(packet["ocr"][0], dict(image=1, text="买入条件\n卖出条件 文件 1"))
        self.assertFalse(any(ocr.OLD_EMPTY in w for w in group["warnings"]))
        self.assertEqual(packet["image_order"][0]["source"],"文件 1 · 第 2 頁")
        self.assertNotIn("sample-private", group["text"])
        self.assertEqual(len(group["images"]),1)
        self.assertTrue(any("买入条件" in ref["excerpt"] for ref in docs.search(self.store,self.cid,"买入条件")))
        self.assertFalse(ocr.indexed(self.store,"other",self.ids))
        rows = ocr.visible_transcripts(self.store,self.cid,self.job,self.artifact)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][1:3],(2,1))
        self.assertFalse(ocr.visible_transcripts(self.store,"other",self.job,self.artifact))
        self.assertFalse(ocr.visible_transcripts(self.store,self.cid,dict(self.job,id="other"),self.artifact))
        self.assertFalse(ocr.visible_transcripts(self.store,self.cid,self.job,dict(self.artifact,plan=[])))

    def test_recover_does_not_change_receipt_or_look_at_new_pages(self):
        a = self.artifact
        a.update(receipt=dict(cost_usd=.05262))
        before = json.dumps(a)
        for _ in range(2):
            counts = ocr.recover(self.store,self.cid,self.job,a,lambda *args:None)
            self.assertEqual(counts["recognized"],1)
        self.assertEqual(json.dumps(a),before)
        self.engine.assert_called_once()
        with self.assertRaises(ValueError):
            ocr.recover(self.store,self.cid,dict(self.job,question="第 1 頁"),a,lambda *args:None)
        with self.assertRaises(ValueError):
            ocr.recover(self.store,"other",self.job,a,lambda *args:None)

    def test_large_transcript_excerpt_retain_full_passage(self):
        self.engine.return_value = ["圖中文字 " * 9000]
        self.enrich()
        self.assertLessEqual(len(self.groups[0]["text"].encode()),10000)
        self.assertIn("節錄","".join(self.groups[0]["warnings"]))
        self.assertGreater(len(ocr.visible_transcripts(self.store,self.cid,self.job,self.artifact)[0][-1]),40000)

    def test_failure_keeps_image_and_no_false_transcript(self):
        self.engine.side_effect = ValueError("sensitive worker details")
        counts = self.enrich()
        self.assertEqual(counts["errors"],1)
        self.assertNotIn("sensitive",str(self.groups[0]["warnings"]))
        self.assertEqual(len(self.groups[0]["images"]),1)
        self.assertFalse(ocr.visible_transcripts(self.store,self.cid,self.job,self.artifact))
