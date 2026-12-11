import json
import sqlite3
import unittest
from unittest.mock import Mock, patch

from winter_agents import a1, report_strategy, strategy_drafts


class DisclosureStrategyDraftTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE jobs (id, conversation_id, route, question, as_of,
                                               report_job_id, routing, result, status)""")
        self.rows = [dict(id=s + "-filing", symbol=s, title=s + " guidance", date="2026-02-19",
                          url=f"https://issuer.example/{s}/earnings", excerpt=s + " raised revenue guidance.")
                     for s in ("NVDA", "AMD")]
        self.ids = [r["id"] for r in self.rows]
        self.signal = {"method": "disclosure_event_study", "symbol": "NVDA", "signal": "營收指引上調 10%",
                       "entry": "公告後下一個交易日開市", "exit": "第5個交易日收市", "evidence_ids": self.ids}
        self.idea = {"instrument": "NVDA", "action": "enter", "direction": "bullish",
                     "entry_condition": "收市價高於前5日最高收市價買入", "invalidation": "收市價低於前5日最低收市價賣出",
                     "key_evidence": self.ids}
        self.options = {"research_model": "gpt-6.2-sol"}
        self.provider = Mock(side_effect=AssertionError("A comparison draft must use the published evidence."))
        self.enterContext(patch("winter_agents.strategy_rules.available_symbols", return_value=["NVDA", "AMD", "SPY"]))

    def save(self, *, hypothesis=None, ideas=(), rows=None, as_of="2026-02-20"):
        evidence = self.rows if rows is None else rows
        report = dict(type="report", status="completed", source_mode="announcement_comparison",
                      title="公告比較", as_of=as_of, summary="兩家公司均上調指引。",
                      evidence=evidence, evidence_ids=[e["id"] for e in evidence],
                      recommendations=list(ideas), hypothesis=hypothesis)
        report["revision_id"] = a1._digest(report)
        report["id"] = "A1-" + report["revision_id"][:20]
        routing = dict(intent="disclosure_comparison", revision=1, comparison_symbols=["NVDA", "AMD"],
                       report_revision_id=report["revision_id"])
        job = dict(id="origin", conversation_id="chat", question="比較兩家公告，有可測想法請擬定策略",
                   report_job_id="origin", routing=routing, as_of=as_of, options=self.options)
        result = dict(a1=report, news=dict(evidence=self.rows))
        self.db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)",
                        ("origin", "chat", "a1", job["question"], job["as_of"], "origin",
                         json.dumps(routing), json.dumps(result), "running"))
        source = report_strategy.context(self.db, job, lambda x: x)
        draft = strategy_drafts.prepare(dict(job, report_context=source), None, api_key="unused",
                                        strategy_assistant=self.provider)
        result["strategy_draft"] = draft
        self.db.execute("UPDATE jobs SET status='completed',result=? WHERE id='origin'", (json.dumps(result),))
        self.provider.assert_not_called()
        return job, result

    def dispatch(self, text, **options):
        return strategy_drafts.dispatch(self.db, "chat", text, "auto", "chat", {**self.options, **options},
                                        report_reference=False, is_control=False, as_of=None)

    def test_exact_report_price_conditions_confirm_and_edit_same_generation(self):
        job, result = self.save(ideas=[self.idea])
        draft = result["strategy_draft"]
        self.assertEqual(draft["status"], "ready")
        self.assertIn("highest(close, 5)", draft["spec"]["entry"]["expr"])
        self.assertEqual(strategy_drafts.confirmable_id(self.db, "chat"), "origin")
        self.assertEqual(self.dispatch("確認回測", confirm_draft_id="origin")["draft_job_id"], "origin")
        edit = self.dispatch("改為每日觀察")
        self.assertEqual((edit["revision"], edit["previous_draft_id"]), (2, "origin"))
        self.assertEqual(report_strategy.bind(self.db, "chat", edit, None, False, None, lambda x: x), "origin")
        self.assertEqual(report_strategy.context(self.db, dict(job, routing=edit), lambda x: x), draft["report_context"])
        self.assertEqual(strategy_drafts.read_draft(self.db, "chat", "origin", with_sources=True)["source_turns"],
                         [job["question"]])
        with self.assertRaises(ValueError):
            strategy_drafts.read_draft(self.db, "other-chat", "origin")

    def test_event_study_records_real_signal_and_pin_both_originals_without_price_proxy(self):
        job, result = self.save(hypothesis=self.signal)
        draft = result["strategy_draft"]
        self.assertEqual((draft["status"], draft["design_status"], draft["spec"]), ("clarify", "awaiting_event_data", None))
        self.assertEqual(draft["research_design"]["exit"], self.signal["exit"])
        self.assertIn("首次公開時間", draft["markdown"])
        self.assertNotIn("均線", draft["markdown"])
        self.assertEqual(draft["report_context"]["evidence_by_symbol"], {"NVDA": [self.ids[0]], "AMD": [self.ids[1]]})
        self.assertIsNone(strategy_drafts.confirmable_id(self.db, "chat"))
        with self.assertRaises(ValueError):
            self.dispatch("確認回測")
        result = json.loads(json.dumps(result))
        result["news"]["evidence"][1]["excerpt"] = "Unreviewed correction"
        self.db.execute("UPDATE jobs SET result=?", (json.dumps(result),))
        with self.assertRaisesRegex(ValueError, "公告來源"):
            report_strategy.context(self.db, job, lambda x: x)

    def test_read_only_lookup_keeps_only_the_exact_current_draft_confirmable(self):
        job, _ = self.save(ideas=[self.idea])
        def lookup(identifier, target):
            self.db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)", (identifier, "chat", "chat", "sources?",
                job["as_of"], None, json.dumps({"intent":"sources", "draft_job_id":target}), "{}", "completed"))
        lookup("show-v1", "origin")
        self.assertEqual(strategy_drafts.confirmable_id(self.db, "chat"), "origin")
        self.assertEqual(self.dispatch("確認回測", confirm_draft_id="origin")["draft_job_id"], "origin")
        edit = self.dispatch("改為每日觀察")
        self.assertEqual(edit["previous_draft_id"], "origin")
        self.db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)", ("v2", "chat", "strategy_draft", "改為每日觀察",
            job["as_of"], "origin", json.dumps(edit), json.dumps({"strategy_draft":{"status":"ready", "as_of": job["as_of"]}}), "completed"))
        lookup("show-historical-v1", "origin")
        self.assertIsNone(strategy_drafts.confirmable_id(self.db, "chat"))
        with self.assertRaises(ValueError):
            self.dispatch("確認回測", confirm_draft_id="origin")
        lookup("show-current-v2", "v2")
        self.assertEqual(strategy_drafts.confirmable_id(self.db, "chat"), "v2")
        self.assertEqual(self.dispatch("確認回測", confirm_draft_id="v2")["draft_job_id"], "v2")

    def test_incomplete_design_question_and_reply_preserve_prior_fields_and_source(self):
        job, result = self.save(hypothesis=dict(self.signal, exit=""))
        previous = result["strategy_draft"]
        self.assertEqual(previous["open_questions"][0]["slot"], "report_event_exit")
        edit = self.dispatch("第10個交易日收市")
        source = previous["report_context"]
        current = strategy_drafts.prepare(dict(job, id="edit", question="第10個交易日收市", routing=edit,
                                               report_context=source), previous, api_key="unused", strategy_assistant=self.provider)
        self.assertEqual(current["design_status"], "awaiting_event_data")
        self.assertEqual(current["research_design"], dict(previous["research_design"], exit="第10個交易日收市"))
        self.assertEqual(current["report_context"], source)
        self.provider.assert_not_called()

    def test_missing_issuer_or_uncited_comparison_never_create_price_rules(self):
        for rows, targets, slot in ((self.rows[:1], self.ids, "report_disclosure"),
                                    (self.rows, self.ids[:1], "report_hypothesis")):
            with self.subTest(slot=slot):
                self.db.execute("DELETE FROM jobs")
                job, result = self.save(ideas=[dict(self.idea, key_evidence=targets)], rows=rows)
                draft = result["strategy_draft"]
                self.assertIsNone(draft["spec"])
                self.assertEqual(draft["open_questions"][0]["slot"], slot)
                self.assertNotIn("均線", draft["markdown"])
                self.db.execute("UPDATE jobs SET routing='{}'")
                self.assertIsNone(strategy_drafts.latest(self.db, "chat"))
                with self.assertRaises(ValueError):
                    strategy_drafts.read_draft(self.db, "chat", job["id"])

    def test_event_design_supports_sample_and_source_without_claiming_unrelated_turns(self):
        job, result = self.save(hypothesis=self.signal)
        draft = result["strategy_draft"]
        source = draft["report_context"]
        self.assertIsNone(self.dispatch("最近工作好忙"))
        self.assertIsNone(self.dispatch("另外想換個話題"))
        for revision, (question, field, expected) in enumerate((
                ("觀察期改為10個交易日", "exit", "第10個交易日收市"),
                ("2020 至 2025", "sample_period", "2020 至 2025"),
                ("SEC EDGAR filings", "data_reference", "SEC EDGAR filings")), 2):
            route = self.dispatch(question)
            self.assertEqual(route["revision"], revision)
            edit = dict(job, id="edit" + str(revision), question=question, routing=route, report_context=source)
            draft = strategy_drafts.prepare(edit, draft, api_key="unused", strategy_assistant=self.provider)
            self.assertEqual(draft["research_design"][field], expected)
            self.assertIsNone(draft["spec"])
            self.assertEqual(draft["report_context"], source)
            self.db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)", (edit["id"], "chat", "strategy_draft",
                            question, job["as_of"], job["id"], json.dumps(route), json.dumps({"strategy_draft":draft}), "completed"))
        self.assertEqual(draft["open_questions"], [])
        self.assertIn("待核對", draft["message"])
        self.assertIsNone(strategy_drafts.confirmable_id(self.db, "chat"))
        self.provider.assert_not_called()

    def test_relative_sample_period_uses_original_report_cutoff_and_preserves_revision(self):
        job, result = self.save(hypothesis=self.signal, as_of="2028-02-29")
        draft = result["strategy_draft"]
        source = draft["report_context"]
        self.assertIsNone(self.dispatch("過去三年公司營收如何？"))
        for question in ("用過去三年", "用過去 3 年", "樣本期間過去三年", "use the last 3 years"):
            with self.subTest(question=question):
                route = self.dispatch(question)
                self.assertEqual((route["previous_draft_id"], route["revision"]), (job["id"], 2))
                current = strategy_drafts.prepare(dict(job, id="edit", question=question, routing=route,
                        as_of="2029-03-01", report_context=source), draft, strategy_assistant=self.provider)
                self.assertEqual(current["research_design"], dict(draft["research_design"],
                        sample_period="2025-02-28 – 2028-02-29"))
                self.assertEqual(current["report_context"], source)
                self.assertIn("2025-02-28 – 2028-02-29", current["markdown"])
        for cutoff in (None, "2028-02-29bad"):
            damaged = dict(source, as_of=cutoff)
            current = strategy_drafts.prepare(dict(job, id="edit", question="用過去三年", routing=route,
                    report_context=damaged), draft, strategy_assistant=self.provider)
            self.assertNotIn("sample_period", current["research_design"])
            self.assertIn("請提供順序正確的樣本起訖日期", current["message"])
            self.assertIn("請核對來源研報的資料截止日", current["markdown"])
        self.provider.assert_not_called()
