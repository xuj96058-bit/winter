"""Original images reach the model; visual evidence remains traceable and bounded."""
import base64
from contextlib import closing
from copy import deepcopy
import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from early_winter.workbench import book_learning, chat, knowledge_learning as learning, vision
from memory_training.knowledge_store import KnowledgeStore
from PIL import Image


_png_buffer = BytesIO()
Image.new("RGB", (1, 1), color="white").save(_png_buffer, format="PNG")
PNG = _png_buffer.getvalue()


def image(ident="image-one", ordinal=1):
    return {"id": ident, "ordinal": ordinal, "filename": "chart.png", "media_type": "image/png",
            "width": 1, "height": 1, "sha256": hashlib.sha256(PNG).hexdigest(), "data": PNG}


def body(text="原文條件", images=None):
    result = {"summary": "圖文共同顯示有待驗證的觀點。", "conditions": "需要原文描述的情境。",
              "limitations": "不能從一張圖證明策略有效。", "research_use": "核對圖表資料及後續結果。",
              "source_quote": text}
    if images:
        result["image_observations"] = [
            {"image_id": item["id"], "observation": "只能確認一個像素，沒有可讀圖表。",
             "inference": "無法由此圖推論行情。", "limitations": "缺少座標、時間週期與可讀標註。"}
            for item in images]
    return result


def response(value):
    return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(value)}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 70}}


class VisionTransportTests(unittest.TestCase):
    def test_original_bytes_are_high_detail_content_parts_and_not_text(self):
        attached = image()
        attached.update(memory_id=17, source_id="source-one")
        for provider, model in (("openai", "gpt-6.1-sol"), ("openrouter", "openai/gpt-6.1-sol")):
            with self.subTest(provider=provider), patch.object(chat, "_post_json", return_value=response(body())) as post:
                _, metadata = learning.request_json(provider, model, "test-secret", "圖文分析", {
                    "text": "原文條件", "images": vision.image_manifest([attached])}, images=[attached])
            payload = post.call_args.args[1]
            self.assertEqual(payload["model"], model)
            blocks = payload["messages"][-1]["content"]
            encoded = blocks[-1]["image_url"]
            self.assertEqual(encoded["detail"], "high")
            prefix, data = encoded["url"].split(",", 1)
            self.assertEqual(prefix, "data:image/png;base64")
            self.assertEqual(base64.b64decode(data), PNG)
            text_blocks = "\n".join(b["text"] for b in blocks if b["type"] == "text")
            self.assertNotIn(base64.b64encode(PNG).decode(), text_blocks)
            self.assertIn('"memory_id": 17', text_blocks)
            self.assertIn('"source_id": "source-one"', text_blocks)
            self.assertEqual(metadata["image_ids"], [attached["id"]])
            self.assertNotIn("test-secret", json.dumps([payload, metadata]))
            self.assertNotIn("base64", json.dumps(metadata))

    def test_text_request_unchanged_and_unrestricted_by_vision_model_list(self):
        with patch.object(chat, "_post_json", return_value=response(body())) as post:
            learning.request_json("deepseek", "deepseek-chat", "test-secret", "文字分析", {"text": "原文條件"})
        content = post.call_args.args[1]["messages"][-1]["content"]
        self.assertIsInstance(content, str)
        self.assertIn("原文條件", content)

    def test_unsupported_model_never_drops_images_or_sends_request(self):
        for provider, model in (("deepseek", "deepseek-chat"), ("openai", "gpt-test"),
                                ("anthropic", "claude-test")):
            with self.subTest(provider=provider), patch.object(chat, "_post_json") as post:
                with self.assertRaisesRegex(chat.ChatError, "此來源包含圖片"):
                    learning.request_json(provider, model, "test-secret", "分析", {}, images=[image()])
                post.assert_not_called()

    def test_missing_corrupt_oversized_or_duplicate_attachments_fail_before_request(self):
        variants = [[], []]
        variants[0] = [dict(image(), data=b"")]
        variants[1] = [dict(image(), sha256="changed")]
        variants.extend([[dict(image(), media_type="text/html")],
                         [dict(image(), width=25_000_001)],
                         [image(), image()],
                         [image(str(i), i + 1) for i in range(9)]])
        for images in variants:
            with self.subTest(images=len(images)), patch.object(chat, "_post_json") as post:
                with self.assertRaises(chat.ChatError):
                    learning.request_json("openai", "gpt-6.1-sol", "test-secret", "分析", {}, images=images)
                post.assert_not_called()
        with patch.object(vision, "MAX_TOTAL_IMAGE_BYTES", len(PNG)), patch.object(chat, "_post_json") as post:
            with self.assertRaisesRegex(chat.ChatError, "總大小"):
                learning.request_json("openai", "gpt-6.1-sol", "test-secret", "分析", {},
                                      images=[image(), image("second", 2)])
            post.assert_not_called()

class ImageUnderstandingTests(unittest.TestCase):
    def test_every_original_image_requires_one_valid_evidence_entry(self):
        images = [image(), image("second", 2)]
        value = body(images=images)
        self.assertIs(learning.validate_understanding(value, "原文條件", images=images), value)
        invalid = []
        missing = deepcopy(value)
        missing["image_observations"].pop()
        invalid.append(missing)
        foreign = deepcopy(value)
        foreign["image_observations"][1]["image_id"] = "not-supplied"
        invalid.append(foreign)
        duplicate = deepcopy(value)
        duplicate["image_observations"][1]["image_id"] = images[0]["id"]
        invalid.append(duplicate)
        malformed = deepcopy(value)
        malformed["image_observations"][0]["image_id"] = [images[0]["id"]]
        invalid.append(malformed)
        blank = deepcopy(value)
        blank["image_observations"][0]["limitations"] = ""
        invalid.append(blank)
        invented_quote = deepcopy(value)
        invented_quote["source_quote"] = "圖中的數字不是文字原文"
        invalid.append(invented_quote)
        for candidate in invalid:
            with self.subTest(candidate=candidate), self.assertRaises(chat.ChatError):
                learning.validate_understanding(candidate, "原文條件", images=images)

    def test_text_only_schema_cannot_smuggle_unprovided_image_observations(self):
        with self.assertRaises(chat.ChatError):
            learning.validate_understanding(body(images=[image()]), "原文條件")


class ImageLearningIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="image-learning-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.store = KnowledgeStore(Path(self.temp.name) / "knowledge.db")
        self.source = self.store.import_experience("原文條件", title="分析師圖文",
                                                   images=[{"filename": "chart.png", "data": PNG}])
        self.note = self.store.source_detail(self.source["id"])["memories"][0]

    def test_saved_image_and_visual_findings_reach_learning_and_source_summary(self):
        received = []
        def model(provider, model, key, instruction, data, **kwargs):
            received.append((data, kwargs))
            if "text" in data:
                self.assertEqual(kwargs["images"][0]["data"], PNG)
                self.assertNotIn("data", data["images"][0])
                return body(data["text"], kwargs["images"]), {}
            understanding = data["items"][0]["understanding"]
            self.assertEqual(understanding["image_observations"][0]["inference"], "無法由此圖推論行情。")
            return {"summary": "原圖未提供可讀分析。", "themes": [{"title": "圖片證據", "text": "保留讀圖限制。",
                     "memory_ids": [self.note["id"]]}], "limitations": "尚無交易證據。"}, {}
        with patch.object(learning, "request_json", side_effect=model):
            result = learning.learn_memory(self.store, self.note["id"], "openai", "gpt-6.1-sol", "test-secret")
        self.assertIsNone(result["error"])
        self.assertTrue(result["summary_updated"])
        self.assertEqual(len(received), 2)
        self.assertEqual(received[1][1], {})
        saved = self.store.memory_detail(self.note["id"])["memory"]["learning"]
        self.assertEqual(saved["status"], "ready")
        self.assertEqual(len(saved["body"]["image_observations"]), 1)
        self.assertNotIn("base64", json.dumps(saved))
        self.assertNotIn("test-secret", json.dumps(saved))

    def test_missing_image_observations_cannot_be_published_as_complete(self):
        with patch.object(learning, "request_json", return_value=(body(), {})) as request:
            result = learning.learn_memory(self.store, self.note["id"], "openai", "gpt-6.1-sol", "test-secret")
        self.assertIsNotNone(result["error"])
        self.assertEqual(request.call_count, 1)
        self.assertEqual(self.store.memory_detail(self.note["id"])["memory"]["learning"]["status"], "error")

    def test_image_source_deleted_in_flight_cannot_publish_understanding(self):
        def delayed(provider, model, key, instruction, data, **kwargs):
            value = body(data["text"], kwargs["images"])
            self.store.delete_source(self.source["id"])
            return value, {}
        with patch.object(learning, "request_json", side_effect=delayed) as request:
            result = learning.learn_memory(self.store, self.note["id"], "openai", "gpt-6.1-sol", "test-secret")
        self.assertIsNotNone(result["error"])
        self.assertEqual(request.call_count, 1)
        self.assertEqual(self.store.list_memories(), [])

    def test_whole_source_worker_forwards_original_images_without_persisting_request(self):
        requests = []
        def model(provider, model, key, instruction, data, **kwargs):
            requests.append((data, kwargs))
            if "text" in data:
                self.assertEqual(kwargs["images"][0]["data"], PNG)
                return body(data["text"], kwargs["images"]), {"usage": {"total_tokens": 10}}
            return {"summary": "原圖無可讀圖表。", "themes": [{"title": "圖文觀察", "text": "須補充圖表。",
                     "memory_ids": [self.note["id"]]}], "limitations": "沒有價格或座標。"}, {}
        result = book_learning.start_learning(self.store, self.source["id"], "openai", "gpt-6.1-sol",
                                              "test-secret", requester=model, background=False)
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(result["calls_reserved"], 2)
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[1][1], {})
        with closing(self.store._open()) as db:
            ledgers = json.dumps({table: [dict(row) for row in db.execute("SELECT * FROM " + table)]
                                 for table in ("knowledge_book_learning", "knowledge_book_learning_calls",
                                               "knowledge_book_learning_tickets")})
        self.assertNotIn(base64.b64encode(PNG).decode(), ledgers)
        self.assertNotIn("test-secret", ledgers)

    def test_image_only_source_uses_neutral_marker_without_fake_author_quote(self):
        source = self.store.import_experience("", title="只有圖表",
                                               images=[{"filename": "chart.png", "data": PNG}])
        note = self.store.source_detail(source["id"])["memories"][0]
        supplied = []
        def model(provider, model, key, instruction, data, **kwargs):
            supplied.append(data)
            return body(data["text"], kwargs["images"]), {}
        learned = learning._learn_one(self.store, note["id"], "openai", "gpt-6.1-sol", "test-secret", requester=model)
        self.assertIn("並非作者原文", supplied[0]["text"])
        self.assertEqual(learned["learning"]["status"], "ready")
        self.assertEqual(len(learned["learning"]["body"]["image_observations"]), 1)


if __name__ == "__main__":
    unittest.main()
