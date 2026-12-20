"""Exercise the offline whole-deck path without loading a GPU or a provider."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from early_winter import task_documents as docs
from tests.test_visual_batches import _deck, _pdf
from tests.test_visual_chat import _png, _upload
from winter_agents import visual_chat, visual_local_batches as local


class LocalBatchTests(unittest.TestCase):
    def setUp(self):
        self.store = Path(self.enterContext(tempfile.TemporaryDirectory())) / "knowledge.sqlite3"
        self.offline = self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("offline")))
        self.cloud = self.enterContext(patch("winter_agents.visual_cloud.VisualCloud",
                                             side_effect=AssertionError("no cloud")))
        # The only permitted external CPU worker is the OCR boundary mocked below.
        self.process = self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("no model runner")))
        self.ocr = self.enterContext(patch("early_winter.visual_ocr.ocr_images",
                                           side_effect=lambda images: ["OCR text"] * len(images)))
        self.progress = Mock()

    def tearDown(self):
        self.offline.assert_not_called()
        self.cloud.assert_not_called()
        self.process.assert_not_called()

    def job(self, body, question="請逐頁研讀這份文件", filename="example.pptx", lang="zh-Hant"):
        attachments = docs.prepare([_upload(filename, body)])
        docs.save(self.store, "cid", attachments)
        return dict(id="job-id", conversation_id="cid", question=question,
                    options=dict(visual_files=[attachments[0][1]], output_language=lang, allow_paid=False))

    def test_entire_deck_by_default_without_a_model_runner_or_model_files(self):
        job = self.job(_deck(35), "請閱讀這份簡報")
        self.assertFalse(Path(local.__file__).with_name("visual_model.py").exists())
        with patch("pathlib.Path.open", side_effect=AssertionError("no model files")):
            result = visual_chat.read(job, self.store, self.progress)
        self.assertEqual((result["mode"], result["source_mode"], result["type"]),
                         ("local_batches", "local_visual", "visual_reading"))
        self.assertEqual(result["reader"], "cpu_ocr")
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["image_count"], 35)
        self.assertEqual(result["reading_id"], "job-id")
        self.assertEqual([b["count"] for b in result["plan"]], [8, 8, 8, 8, 3])
        self.assertEqual([link["page"] for b in result["batches"] for link in b["image_links"]],
                         list(range(1, 36)))
        for batch in result["batches"]:
            originals = list(visual_chat.original_images(self.store, "cid", batch["image_links"]))
            self.assertEqual(len(originals), len(batch["image_links"]))
            rows = result["evidence"][batch["start"]:batch["stop"]]
            self.assertEqual(len(rows), len(originals))
            self.assertTrue(all(r["ocr"] == "OCR text" for r in rows))
        self.assertIn("第 35 頁", result["evidence"][-1]["source"])
        self.assertEqual([c.args[0] for c in self.progress.call_args_list if c.args[0] != "visual_ocr"],
                         ["visual_plan"] + ["visual_batch"] * 5)
        self.assertEqual(self.ocr.call_count, 5)
        self.assertEqual(result["ocr"]["recognized"], 35)
        self.assertNotIn("data:image", json.dumps(result))

    def test_explicit_ranges_on_text_slides_preserve_notes_and_need_no_ocr(self):
        for question, first, last in (("read the first 10 slides", 1, 10), ("最後三頁", 19, 21),
                                      ("請看第 2 至 10 頁", 2, 10), ("第九頁", 9, 9)):
            with self.subTest(question=question):
                job = self.job(_deck(21, pictures=0), question, lang="en")
                result = local.read(job, self.store, self.progress)
                self.assertEqual(result["status"], "complete")
                self.assertEqual(result["image_count"], 0)
                self.assertEqual(result["coverage"][0]["pages"], list(range(first, last + 1)))
                self.assertIn(f"Test {last}", result["evidence"][-1]["text"])
                self.assertIn(f"p. {first}", result["evidence"][0]["source"])
        self.ocr.assert_not_called()

    def test_pdf_with_native_text_and_figures_reads_exact_scope_and_reuses_transcripts(self):
        job = self.job(_pdf(34), "read pages 10-32", "example.pdf", "en")
        def render(body, nums):
            return [{"filename": f"image-{n}.png", "data": _png()} for n in nums]
        with patch("early_winter.visual_ocr.render_pdf", side_effect=render):
            result = local.read(job, self.store, self.progress)
            self.assertEqual(local.read(job, self.store, self.progress), result)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["image_count"], 23)
        self.assertEqual(self.ocr.call_count, 3)
        self.assertEqual(result["ocr"]["recognized"], 23)
        self.assertEqual([row["text"] for row in result["evidence"]],
                         [f"Record {n}" for n in range(10, 33)])
        rows = docs.search(self.store, "cid", "OCR text", limit=40)
        self.assertEqual(sorted(r["page"] for r in rows if "OCR" in r["locator"]), list(range(10, 33)))

    def test_no_synthetic_preview_ocr_and_distinct_originals(self):
        job = self.job(_deck(1, pictures=2, overlay=True))
        self.ocr.side_effect = lambda images: ["LeftSignal", "RightSignal"]
        result = local.read(job, self.store, self.progress)
        self.assertEqual(result["image_count"], 3)
        self.assertEqual(result["ocr"]["selected"], 2)
        self.assertEqual(len(self.ocr.call_args.args[0]), 2)
        row, = result["evidence"]
        self.assertIn("圖 1\nLeftSignal", row["ocr"])
        self.assertIn("圖 2\nRightSignal", row["ocr"])
        self.assertTrue(row["images"][-1]["approximate"])
        self.assertEqual([link["ordinal"] for link in result["image_links"]], [1, 2, 0])

    def test_ocr_error_does_not_hide_native_text_or_stop_later_batches(self):
        job = self.job(_deck(19))
        self.ocr.side_effect = [["first"] * 8, ValueError("private file path"), ["last"] * 3]
        result = local.read(job, self.store, self.progress)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["image_count"], 19)
        self.assertEqual(len(result["batches"]), 3)
        self.assertEqual(result["evidence"][0]["ocr"], "first")
        self.assertEqual(result["evidence"][8]["text"], "Test 9")
        self.assertFalse(result["evidence"][8]["ocr"])
        self.assertEqual(result["evidence"][-1]["ocr"], "last")
        self.assertNotIn("private", str(result))

    def test_pdf_renderer_error_preserves_native_text_and_does_not_fake_links(self):
        job = self.job(_pdf(12), "read pages 2-3", "test.pdf")
        with patch("early_winter.visual_ocr.render_pdf", side_effect=ValueError("private file path")):
            result = local.read(job, self.store, self.progress)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["warnings"])
        self.assertEqual([r["text"] for r in result["evidence"]], ["Record 2", "Record 3"])
        self.assertFalse(result["image_links"])
        self.assertNotIn("private", str(result))
        self.ocr.assert_not_called()

    def test_long_passages_select_matching_evidence_beyond_provider_limit_and_index_full_text(self):
        job = self.job(_deck(1, text="內容" * 6000 + " LongNativeSignal"), "LongNativeSignal LongOcrSignal")
        self.ocr.side_effect = lambda _: ["起始" + "文字" * 6000 + " LongOcrSignal"]
        result = local.read(job, self.store, self.progress)
        row, = result["evidence"]
        self.assertTrue(row["excerpt"])
        self.assertIn("LongNativeSignal", row["text"])
        self.assertIn("LongOcrSignal", row["ocr"])
        self.assertTrue(docs.search(self.store, "cid", "起始"))
        self.assertTrue(docs.search(self.store, "cid", "LongNativeSignal"))
        self.assertTrue(docs.search(self.store, "cid", "LongOcrSignal"))

    def test_local_reader_refuses_paid_or_foreign_inputs(self):
        job = self.job(_deck(5))
        for other in (dict(job, conversation_id="other"), dict(job, options=dict(job["options"], visual_cloud=True)),
                      dict(job, options=dict(job["options"], allow_paid=True))):
            with self.assertRaises(ValueError):
                local.read(other, self.store, self.progress)
        self.ocr.assert_not_called()
