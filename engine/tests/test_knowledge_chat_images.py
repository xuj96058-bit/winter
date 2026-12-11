"""Original visual evidence in retrieval and chat, without network requests."""
import base64
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from PIL import Image
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench import chat
from early_winter.workbench.knowledge_chat import (
    build_knowledge_context, load_knowledge_images, save_book_chat_message,
)


def png(color):
    output = BytesIO()
    Image.new("RGB", (24, 16), color).save(output, format="PNG")
    return output.getvalue()


class KnowledgeChatImageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.store = KnowledgeStore(Path(self.temp.name) / "knowledge.db")

    def source(self, color="blue", count=1, text="合成案例：觀察成交量。"):
        return self.store.import_experience(text, title="測試圖表",
            images=[{"filename": f"chart-{i}.png", "data": png(color)} for i in range(count)])

    def test_visual_question_retrieves_original_bytes_without_text_keyword_match(self):
        source = self.source(text="")
        context = build_knowledge_context(self.store, [source["id"]], "這張圖怎樣理解？")
        self.assertEqual(context["memories"][0]["image_count"], 1)
        encoded_context = json.dumps(context, ensure_ascii=False)
        self.assertNotIn("base64", encoded_context)
        images = load_knowledge_images(self.store, context)
        self.assertEqual(images[0]["data"], png("blue"))
        self.assertEqual(images[0]["memory_id"], context["memories"][0]["memory_id"])

    def test_only_selected_source_images_are_sent_and_deletion_revokes_context(self):
        a, b = self.source(), self.source("red")
        context = build_knowledge_context(self.store, [a["id"]], "圖表")
        images = load_knowledge_images(self.store, context)
        self.assertEqual({item["source_id"] for item in images}, {a["id"]})
        self.assertNotIn(png("red"), [item["data"] for item in images])
        self.store.delete_source(a["id"])
        with self.assertRaises(ValueError):
            load_knowledge_images(self.store, context)
        self.assertEqual(len(self.store.source_images(b["id"])), 1)

    def test_visual_observations_are_searchable_without_replacing_original_text(self):
        source = self.source(text="原文沒有提及細節。")
        note = self.store.source_detail(source["id"])["memories"][0]
        ticket = self.store.begin_memory_learning(note["id"])
        self.store.complete_memory_learning(ticket, {
            "summary": "一則圖表案例", "conditions": "限定原圖時段", "limitations": "不代表因果",
            "research_use": "比對其他時段", "source_quote": note["text"],
            "image_observations": [{"image_id": ticket["images"][0]["id"],
                "observation": "成交量背離", "inference": "需要其他證據", "limitations": "非即時行情"}],
        })
        context = build_knowledge_context(self.store, [source["id"]], "成交量背離")
        self.assertEqual(context["memories"][0]["text"], note["text"])
        self.assertEqual(context["memories"][0]["understanding"]["image_observations"][0]["observation"], "成交量背離")
        self.assertTrue(load_knowledge_images(self.store, context))

    def test_chat_sends_real_image_blocks_and_persistence_keeps_no_base64(self):
        source = self.source()
        context = build_knowledge_context(self.store, [source["id"]], "圖表")
        images = load_knowledge_images(self.store, context)
        result = {"choices": [{"finish_reason": "stop", "message": {"content": "合成圖表已分析"}}]}
        with patch.object(chat, "_post_json", return_value=result) as request:
            response = chat.complete_chat("openai", "gpt-6.1-sol", "test-placeholder",
                [{"role": "user", "content": "圖表"}], context, images=images)
        blocks = request.call_args.args[1]["messages"][-1]["content"]
        image_block = next(block for block in blocks if block["type"] == "image_url")
        self.assertEqual(base64.b64decode(image_block["image_url"]["url"].split(",", 1)[1]), images[0]["data"])
        self.assertEqual(image_block["image_url"]["detail"], "high")
        self.assertIn("memory_id", blocks[1]["text"])
        save_book_chat_message(self.store, context["snapshot"], response["text"])
        with closing(self.store._open()) as db:
            logged = " ".join(row[0] for row in db.execute("SELECT body FROM runs"))
        self.assertNotIn(base64.b64encode(images[0]["data"]).decode(), logged)
        self.assertNotIn("test-placeholder", logged)

    def test_image_count_limit_is_explicit_and_unsupported_model_makes_no_request(self):
        a, b = self.source(count=8), self.source("red")
        context = build_knowledge_context(self.store, [a["id"], b["id"]], "圖表")
        with self.assertRaisesRegex(ValueError, "八張"):
            load_knowledge_images(self.store, context)
        one = build_knowledge_context(self.store, [b["id"]], "圖表")
        with patch.object(chat, "_post_json") as request:
            with self.assertRaises(chat.ChatError):
                chat.complete_chat("deepseek", "deepseek-v4-pro", "test-placeholder",
                    [{"role": "user", "content": "圖表"}], one,
                    images=load_knowledge_images(self.store, one))
            request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
