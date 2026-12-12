"""Step 5 regression tests: entity mapping, news sources, crowding caveat gating, OpenCC, Claude tokens, Telegram 3500, KB QA eval."""
from __future__ import annotations

import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import runtime
runtime.configure(preserve_test_env=True)

from early_winter_news.analyzer import map_entities_to_tickers
from early_winter_news.llm_providers import resolve_claude_max_tokens
from early_winter_news.notification_language import convert_display_text, prepare_payload
from early_winter_news.notifications import SHORT_LIMIT, format_notification
from early_winter_news.research_quality import is_crowding_or_leverage_topic
from early_winter_news.research_workflow import _body
from scripts.step5_kb_qa_eval import evaluate_cases

ROOT = Path(__file__).resolve().parents[1]


class TestStep5Fixes(unittest.TestCase):
    def test_entity_mapping_three_fixed_cases(self):
        self.assertEqual(map_entities_to_tickers(["Fed 宣布議息"]), {"Fed宣布議息": "TLT"})
        self.assertEqual(map_entities_to_tickers(["FedEx 公布業績"]), {})
        self.assertEqual(map_entities_to_tickers(["經濟出現復甦徵象"]), {})

    def test_news_sources_pboc_disabled_and_finra_https(self):
        sources = {
            s["id"]: s
            for s in json.loads((ROOT / "engine/modules/news/config/news_sources.json").read_text(encoding="utf-8"))
        }
        self.assertIs(sources["pboc"].get("enabled"), False)
        self.assertTrue(sources["finra_news"]["url"].startswith("https://"))
        self.assertTrue(sources["finra_notices"]["url"].startswith("https://"))

    def test_crowding_note_gated_by_topic_and_omitted_on_unrelated_report(self):
        self.assertTrue(is_crowding_or_leverage_topic("行業擁擠度與美股槓桿集中度"))
        self.assertFalse(is_crowding_or_leverage_topic("NVIDIA 第三季財報與毛利率展望"))
        src = [{
            "id": "S1", "title": "NVDA Q3", "url": "https://example.invalid/nvda",
            "publisher": "IR", "published_at": "2026-11-18", "retrieved_at": "2026-11-18",
            "source_type": "official", "content_scope": "full_text", "content": "Revenue rose.",
            "content_truncated": False, "origins": [],
        }]
        unrelated = _body("NVIDIA 財報分析", None, src, "2026-12-11", stage="writer_saved", warnings=[],
                          research_brief={"profile": {"key": "generic", "label": "一般主題研究"}, "requirements": [], "missing_required": [], "observations": [], "comparisons": [], "warnings": []})
        related = _body("行業擁擠度與槓桿研究", None, src, "2026-12-11", stage="writer_saved", warnings=[],
                        research_brief={"profile": {"key": "crowding_leverage", "label": "擁擠交易與槓桿研究"}, "requirements": [], "missing_required": [], "observations": [], "comparisons": [], "warnings": []})
        self.assertNotIn("交易擁擠度", unrelated)
        self.assertIn("交易擁擠度", related)

    def test_opencc_preserves_quotes_urls_and_tickers(self):
        src = '市场看好 US.NVDA，原文「复苏迹象明显」见 https://example.com/a?x=1'
        out = convert_display_text(src)
        self.assertIn("市場看好 US.NVDA", out)
        self.assertIn("「复苏迹象明显」", out)
        self.assertIn("https://example.com/a?x=1", out)
        raw = {"text": src, "segments": [[src, "https://example.com/复苏"]]}
        prepared = prepare_payload(raw)
        self.assertEqual(prepared["text"], out)
        self.assertEqual(prepared["segments"], [[out, "https://example.com/复苏"]])
        self.assertEqual(raw["text"], src)

    def test_claude_long_report_tokens(self):
        self.assertEqual(resolve_claude_max_tokens("claude-sonnet-5", long_report=True), 16000)
        self.assertEqual(resolve_claude_max_tokens("claude-haiku-4-5", long_report=True), 4096)
        self.assertEqual(resolve_claude_max_tokens("claude-sonnet-5", long_report=True, budget_cap_tokens=8000), 8000)

    def test_telegram_threshold_3500_cjk_emoji_boundary_and_txt_fallback(self):
        self.assertEqual(SHORT_LIMIT, 3500)
        base = {
            "title": "測試標題",
            "source_name": "RTHK",
            "published_at": "2026-12-11T08:00:00+08:00",
            "url": "",
            "summary": "摘要",
            "content_scope": "full_text",
        }
        short_out = format_notification("feed:rthk_finance", {**base, "text": "中A😀" * 500})
        self.assertEqual(short_out["kind"], "text")
        long_out = format_notification("feed:rthk_finance", {**base, "text": "中A😀" * 1200})
        self.assertEqual(long_out["kind"], "document")
        self.assertTrue(long_out["filename"].endswith(".txt"))
        with patch.dict(os.environ, {"WINTER_TELEGRAM_TEXT_LIMIT": "1024"}):
            custom = format_notification("feed:rthk_finance", {**base, "text": "中A😀" * 500})
            self.assertEqual(custom["kind"], "document")

    def test_kb_qa_eval_separates_retrieval_and_abstention(self):
        cases = [
            {"id": "q1", "question": "What is Winter's default port?", "answerable": True, "gold_source_ids": ["doc1"]},
            {"id": "q2", "question": "What is tomorrow's S&P 500 close?", "answerable": False, "gold_source_ids": []},
        ]
        report = evaluate_cases(
            cases,
            retriever_fn=lambda q: [{"source_id": "doc1", "text": "Port 8766"}] if "port" in q.lower() else [],
            answer_fn=lambda q, ctx: "8766" if ctx else "資料不足，無法回答。",
        )
        self.assertEqual(report["retrieval_recall"], 1.0)
        self.assertEqual(report["abstention_accuracy"], 1.0)
        self.assertTrue(all(c["failure_reason"] is None for c in report["cases"]))


if __name__ == "__main__":
    unittest.main()
