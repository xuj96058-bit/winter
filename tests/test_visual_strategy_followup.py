"""An uploaded strategy stays editable without consulting a report or re-uploading the deck."""
import json
from unittest import TestCase
from unittest.mock import patch

from tests import test_visual_ui as ui
from tests.test_visual_batches import _deck
from tests.test_visual_research import reply
from winter_agents import visual_chat, visual_strategy
from winter_agents.visual_draft import _preferences

FIRST = "讀這個ppt，生成策略"
CHANGE = "我想用來做美股市場"
SUMMARY = """## 中樞定位，MACD 背馳示警，分型確認進出
示例為 BTC 現貨、只做多。
- 日線看方向、30 分鐘定交易結構、5 分鐘查背馳。（第 1 頁）
| 一買 | 下跌後底分型確認。 |
| 二買 | 反彈後不破一買低點，出現底分型。 |
| 三買 | 突破前中樞後回踩不破上緣，等底分型與背馳。（第 32–34 頁） |
| 退出 | 同級別頂分型和背馳確認。（第 34 頁） |
"""


class StrategyContinuations(TestCase):
    setUp = ui.VisualUi.setUp
    send = ui.VisualUi.send
    version = 3

    def api(self, path, payload=None, **keys):
        if path == "/api/health":
            return dict(ui.VisualUi.api(self, path), visual_reading=self.version)
        if path == "/api/v1/jobs" and (payload or {})["options"].get("allow_paid") and not payload["options"].get("visual_cloud"):
            self.assertEqual(keys["research_key"], "test-only")
            self.posts.append(payload)
            job = self.commander.submit(**payload, research_api_key=keys["research_key"])
            self.assertTrue(self.commander.run_once())
            return job
        return ui.VisualUi.api(self, path, payload, **keys)

    def _study(self):
        self.enterContext(patch("winter_agents.research_budget.task_limit", return_value=3.0))
        self.app.run()
        def model(endpoint, payload, headers):
            result = reply(endpoint, payload, headers)
            if "text" in payload:
                text = json.dumps({"draft": "美股版。三買只在回踩確認後進場，頂分型退出。"})
            else:
                text = SUMMARY
            result["output"][0]["content"][0]["text"] = text
            return result
        self.cloud = self.enterContext(patch("early_winter.workbench.chat._send_json", side_effect=model))
        self.enterContext(patch("winter_agents.intent._post", side_effect=AssertionError("No external routing")))
        self.app.checkbox[0].check().run()
        self.send("私有簡報.pptx", _deck(35), FIRST)
        self.assertEqual(self.cloud.call_count, 6, self.commander.list_jobs()[0]["result"]["chat"]["summary"])
        self.assertFalse(self.app.checkbox[0].value)
        self.cid = self.app.query_params["conversation"]
        self.source = self.commander.list_jobs(self.cid)[0]
        self.reads = self.ocr.call_count

    def _ask(self, text):
        self.app.chat_input(key="winter_a5_prompt").set_value(text).run()
        self.assertFalse(self.app.exception)
        self.assertFalse(self.app.error)
        job = self.commander.list_jobs(self.cid)[0]
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual(job["route"], "strategy_draft")
        self.assertEqual(set(job["result"]), {"strategy_draft"})
        draft = job["result"]["strategy_draft"]
        self.assertEqual(draft["visual_source_job_id"], self.source["id"])
        self.assertIsNone(draft["spec"])
        self.assertFalse(self.commander.list_messages(self.cid)[-1]["can_confirm"])
        self.assertEqual(self.reads, self.ocr.call_count)
        return draft

    def test_real_composer_local_edit_then_revision(self):
        self._study()
        draft = self._ask(CHANGE)
        for phrase in ("美股", "三買", "MACD", "30 分鐘", "5 分鐘", "1–35", "退出", "32–34", "股票池"):
            self.assertIn(phrase, draft["markdown"])
        self.assertNotIn("BTC", draft["markdown"])
        self.assertNotIn("只做多", draft["markdown"])
        self.assertEqual(draft["preferences"], {"market": "US"})
        self.assertEqual(self.commander.department_results("strategy")[0]["library_draft_id"], draft["draft_job_id"])
        edited = self._ask("AAPL，只做三買，止損 2%，倉位 20%")
        self.assertEqual(edited["previous_draft_id"], draft["draft_job_id"])
        self.assertEqual(edited["preferences"], dict(market="US", universe="AAPL", stop_loss_pct=2., target_pct=20., signal="三"))
        self.assertNotIn("一買", edited["markdown"])
        self.assertNotIn("二買", edited["markdown"])
        self.assertIn("頂分型", edited["markdown"])
        self.assertEqual(self.cloud.call_count, 6)
        with self.assertRaises(ValueError):
            self.commander.submit(self.cid, "確認回測")

    def test_currently_running_v2_gateway_and_recovery_button(self):
        self.version = 2
        self._study()
        def empty_report(job, progress):
            return dict(type="report", summary="Empty archive", status="insufficient_evidence",
                        source_mode="archive", evidence=[])
        self.commander._runners["a1"] = empty_report
        with patch.object(visual_strategy, "dispatch", return_value=None):
            self.commander.submit(self.cid, CHANGE, options=dict(allow_paid=False, autonomous_research=True))
            self.commander.run_once()
        self.app.run()
        self.assertFalse(self.app.exception)
        self.assertTrue(any("美股策略草稿" in m.value for m in self.app.markdown))
        self.assertEqual(len(self.commander.list_jobs(self.cid)), 2)
        self.app.button(key="winter_visual_draft_" + self.source["id"]).click().run()
        self.assertFalse(self.app.error)
        self.assertFalse(self.app.exception)
        self.assertEqual(self.commander.list_jobs(self.cid)[0]["result"]["strategy_draft"]["preferences"]["market"], "US")
        revision = self._ask("請把剛才 PPT 的策略改成港股，只做多")
        self.assertEqual(revision["preferences"], {"market": "HK", "direction": "long"})
        self.assertEqual(revision["markdown"].count(CHANGE), 1)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.cloud.call_count, 6)

    def test_entry_filter_preserves_price_references_and_allows_subsets(self):
        self._study()
        draft = self._ask("美股，只保留二買")
        self.assertIn("反彈後不破一買低點", draft["markdown"])
        self.assertNotIn("下跌後底分型確認", draft["markdown"])
        self.assertNotIn("突破前中樞", draft["markdown"])
        other = self._ask("再加回三買")
        self.assertIn("反彈後不破一買低點", other["markdown"])
        self.assertIn("突破前中樞", other["markdown"])
        self.assertNotIn("下跌後底分型確認", other["markdown"])
        self.assertEqual(other["preferences"], dict(market="US", signal="二三"))
        restored = self._ask("一買、二買和三買都保留")
        self.assertIn("下跌後底分型確認", restored["markdown"])
        self.assertNotIn("signal", restored["preferences"])
        self.assertEqual(self.cloud.call_count, 6)

    def test_current_worker_paid_revision_single_text_request(self):
        self._study()
        self._ask(CHANGE)
        self.app.checkbox[0].check().run()
        draft = self._ask("把剛才 PPT 的策略改成只做三買")
        self.assertIn("美股版。三買", draft["markdown"])
        self.assertGreater(draft["receipt"]["cost_usd"], 0)
        self.assertEqual(self.cloud.call_count, 7)
        payload = self.cloud.call_args.args[1]
        packet = json.loads(payload["input"])
        self.assertEqual(packet["user_requests"], [FIRST.replace("，", ","), CHANGE, "把剛才 PPT 的策略改成只做三買"])
        for phrase in ("私有簡報", "input_image", "OCR-result", "base64"):
            self.assertNotIn(phrase, payload["input"])
        self.assertFalse(self.app.checkbox[0].value)
        with self.commander._db() as db:
            self.assertEqual(list(map(tuple, db.execute("SELECT stage FROM research_stage_budget WHERE job_id=?",
                                                      (draft["draft_job_id"],)))), [("revision_rewrite",)])
        self._ask("只做多")
        self.assertEqual(self.cloud.call_count, 7)

    def test_preserve_new_topic_pins_and_page_lookups(self):
        self._study()
        jobs = {self.source["id"]: self.source}
        files = ui.docs.list_files(self.store, self.cid)
        for question in ("我想用来做美股市场", "改成港股", "請把剛才的策略用於美股", "Apply it to US equities", "美股", "只做三買",
                         "美股 AAPL 和 MSFT", "納斯達克100", "港股 00700.HK"):
            with self.subTest(question):
                self.assertTrue(visual_strategy.selection(jobs, question))
                self.assertEqual(visual_chat.choose_files(question, [], files, jobs), [])
        for question in ("OK", "THANKS!", "分析美股新聞", "今天美股市場如何", "幫我下單", "美股週報", "回測 XLE 相對 SPY 的十日動能",
                         "再看第 9 頁", "解釋這張圖", "美股市場估值", "另一套策略", "查詢美股市場", "我想研究 AAPL 的基本面",
                         "我想問個別的事，幫我寫面試自我介紹", "我想回測 AAPL 且 RSI(14) 低於 30 買入，高於 70 賣出"):
            with self.subTest(question):
                self.assertIsNone(visual_strategy.selection(jobs, question))
        self.assertEqual(visual_chat.choose_files("再看第 9 頁", [], files, jobs), [files[0][0]])
        other = self.commander.create_conversation()["id"]
        with self.assertRaises(ValueError):
            self.commander.submit(other, CHANGE, options=dict(autonomous_research=True, continue_result_id=self.source["id"]))
        with self.commander._db() as db:
            for opts in ({"report_id": "selected"}, {"strategy_pdf": "1"*64}, {"research_mode": "archive"},
                         {"continue_archive_id": "archive"}, {"lab_cloud": True}):
                self.assertIsNone(visual_strategy.dispatch(db, self.cid, CHANGE, "auto", opts))
            self.assertIsNone(visual_strategy.dispatch(db, self.cid, CHANGE, "a1", {}))
            self.assertIsNone(visual_strategy.dispatch(db, other, CHANGE, "auto", {}))
        self.commander.submit(self.cid, "謝謝")
        self.commander.run_once()
        with self.commander._db() as db:
            self.assertIsNone(visual_strategy.dispatch(db, self.cid, CHANGE, "auto", {}))
        draft = self.commander.submit(self.cid, CHANGE, options=dict(autonomous_research=True, continue_result_id=self.source["id"]))
        self.assertEqual(draft["routing"]["visual_source_job_id"], self.source["id"])

    def test_replacement_and_negation(self):
        self.assertEqual(_preferences(["不做一買，只看二買和三買"]), dict(signal="二三"))
        self.assertEqual(_preferences(["只做三買", "加入二買，改成只做第二類買和三買"]), dict(signal="二三"))
        self.assertEqual(_preferences(["只做三買", "一買、二買和三買都保留"]), {})
        self.assertEqual(_preferences(["只保留二买、三买", "去掉二买"]), dict(signal="三"))
        self.assertEqual(_preferences(["只保留二買", "移除所有，取消二買"]), dict(signal=""))
        self.assertEqual(_preferences(["我想做美股，不要再做 BTC"]), {"market": "US"})
        self.assertEqual(_preferences(["美股 AAPL", "改成港股，不要用美股"]), {"market": "HK"})
        self.assertEqual(_preferences(["不要 BTC，用美股", "只做多", "止損 3%", "改為止損 2%"]),
                         dict(market="US", direction="long", stop_loss_pct=2.))
