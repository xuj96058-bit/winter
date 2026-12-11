"""Exercise native upload, retry, and original-image review with synthetic charts."""
from io import BytesIO
import unittest
from unittest.mock import patch

from ui_tests import test_knowledge_ui as existing


def png_bytes(color="blue"):
    from PIL import Image
    output = BytesIO()
    Image.new("RGB", (20, 12), color).save(output, format="PNG")
    return output.getvalue()


@unittest.skipUnless(existing.HAS_UI, "Optional Streamlit dependency is not installed")
class KnowledgeImageUITests(unittest.TestCase):
    setUp = existing.KnowledgeUITests.setUp
    app = existing.KnowledgeUITests.app
    clean = existing.KnowledgeUITests.clean
    button = staticmethod(existing.KnowledgeUITests.button)

    def upload(self, app, images):
        app.file_uploader[0].set_value([(name, data, "image/png") for name, data in images])

    def test_preview_does_not_save_or_call_model_and_preserves_form(self):
        app = self.app(ew_show_import=True, ew_import_mode="個人經驗")
        app.text_input(key="ew_import_title").set_value("分析師圖文案例")
        app.text_area(key="ew_import_experience").set_value("合成原文，與圖一起核對。")
        self.upload(app, [("chart.png", png_bytes())])
        with patch("early_winter.workbench.chat._post_json") as request:
            self.button(app, "預覽圖片").click().run()
        self.clean(app)
        request.assert_not_called()
        self.assertEqual(self.store.list_sources(False), [])
        self.assertEqual(app.text_input(key="ew_import_title").value, "分析師圖文案例")
        self.assertEqual(app.text_area(key="ew_import_experience").value, "合成原文，與圖一起核對。")
        self.assertEqual(app.file_uploader[0].value[0].getvalue(), png_bytes())
        self.assertEqual(len(app.image), 1)

    def test_image_only_import_displays_original_and_resets_next_upload(self):
        app = self.app(ew_show_import=True, ew_import_mode="個人經驗")
        app.text_input(key="ew_import_title").set_value("只有圖的案例")
        self.upload(app, [("first.png", png_bytes()), ("second.png", png_bytes("red"))])
        with patch("early_winter.workbench.chat._post_json") as request:
            self.button(app, "加入知識庫").click().run()
        self.clean(app)
        request.assert_not_called()
        source = self.store.list_sources(False)[0]
        self.assertEqual(source["image_count"], 2)
        self.assertEqual(len(self.store.source_detail(source["id"])["memories"]), 1)
        self.assertEqual(len(app.image), 2)
        self.assertEqual(self.store.source_images(source["id"], include_content=True)[0]["data"], png_bytes())
        app.button(key="ew_add_source").click().run()
        self.clean(app)
        self.assertEqual(app.text_input(key="ew_import_title").value, "")
        self.assertEqual(app.text_area(key="ew_import_experience").value, "")
        self.assertEqual(app.file_uploader[0].value, [])

    def test_excess_images_rejected_without_losing_input_then_retry(self):
        app = self.app(ew_show_import=True, ew_import_mode="個人經驗")
        app.text_input(key="ew_import_title").set_value("保留圖文")
        app.text_area(key="ew_import_experience").set_value("尚未完成的圖文輸入。")
        self.upload(app, [(f"chart-{n}.png", png_bytes()) for n in range(9)])
        self.button(app, "加入知識庫").click().run()
        self.clean(app)
        self.assertTrue(app.error)
        self.assertEqual(self.store.list_sources(False), [])
        self.assertEqual(app.text_input(key="ew_import_title").value, "保留圖文")
        self.assertEqual(app.text_area(key="ew_import_experience").value, "尚未完成的圖文輸入。")
        self.assertEqual(len(app.file_uploader[0].value), 9)
        self.upload(app, [("chart.png", png_bytes())])
        self.button(app, "加入知識庫").click().run()
        self.clean(app)
        self.assertEqual(self.store.list_sources(False)[0]["title"], "保留圖文")

    def test_bad_image_preview_is_rejected_without_exception(self):
        app = self.app(ew_show_import=True, ew_import_mode="個人經驗")
        app.text_input(key="ew_import_title").set_value("損壞的圖")
        self.upload(app, [("broken.png", b"not an image")])
        self.button(app, "預覽圖片").click().run()
        self.clean(app)
        self.assertTrue(app.error)
        self.assertEqual(self.store.list_sources(False), [])
        self.assertEqual(app.file_uploader[0].value[0].getvalue(), b"not an image")

    def test_memory_view_keeps_visual_observations_separate_from_inference(self):
        source = self.store.import_experience("合成作者原文。", "圖文依據",
                                              images=[{"filename": "chart.png", "data": png_bytes()}])
        memory = self.store.source_detail(source["id"])["memories"][0]
        image = self.store.memory_images(memory["id"])[0]
        ticket = self.store.begin_memory_learning(memory["id"])
        self.store.complete_memory_learning(ticket, {
            "summary": "合成觀點", "conditions": "合成條件", "limitations": "合成限制",
            "research_use": "合成研究", "source_quote": "合成作者原文。",
            "image_observations": [{"image_id": image["id"], "observation": "圖中可見藍色區塊。",
                                    "inference": "不能由色塊推斷金融訊號。", "limitations": "沒有座標或時間。"}],
        })
        app = self.app(workspace="記憶追溯", ew_memory_id=memory["id"])
        self.clean(app)
        texts = [item.value for item in app.text]
        self.assertIn("圖中可見藍色區塊。", texts)
        self.assertIn("不能由色塊推斷金融訊號。", texts)
        self.assertIn("沒有座標或時間。", texts)
        self.assertEqual(len(app.image), 1)
        self.assertTrue(any(panel.label == "圖片 1 · chart.png" for panel in app.expander))


if __name__ == "__main__":
    unittest.main()
