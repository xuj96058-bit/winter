import json
import tempfile
import unittest
from pathlib import Path

from early_winter.weekly_archive import load_report, save_report
from early_winter.weekly_article import edited_blocks
from early_winter.weekly_editor import publish_study


def market(ref, symbol, change):
    return dict(id=ref, kind="market", label=symbol, symbol=symbol, unit="USD", metric="close",
                change_unit="%", previous=100, value=100 + change, change=change, asset_class="sector",
                start_date="2025-02-07", end_date="2025-02-14", source="Exchange",
                source_url="https://example.org/quotes/" + symbol)


def paragraph(heading, analysis, refs, charts=()):
    return dict(heading=heading, analysis=analysis, evidence_ids=refs, chart_ids=list(charts),
                alternative="", review_condition="")


class WeeklyEditorArticleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "report.db"
        self.rows = [market("m-fund", "AAA", 2), market("m-index", "BBB", -1),
                     dict(id="n-release", kind="news", title="Issuer guidance", source="Issuer",
                          summary="The issuer maintained guidance.", published_at="2025-02-12",
                          source_url="https://example.org/filing")]
        self.figure = dict(id="pair", evidence_ids=["m-fund", "m-index"], title="兩項收市變動",
                           unit="%", points=[dict(label="AAA", value=2), dict(label="BBB", value=-1)],
                           caption="2025-02-07 至 2025-02-14，兩項報價以美元計。")
        self.baseline = dict(title="市場數據", week_end="2025-02-14", markdown="# 市場數據\n\n基礎版待查問題",
                             themes=[], opportunities=[], evidence=self.rows, coverage={"note": "歷史收市價。"})
        self.investigation = dict(questions=["披露改變了哪項假設？"], findings=[
            dict(title="指引", summary="公司維持指引", evidence_ids=["n-release"])],
            charts=[self.figure], gaps=["缺少逐日盈利預測。"])
        self.sent = []

    def archive(self, **changes):
        ident = save_report({**self.baseline, **changes}, db_path=self.db)
        return load_report(ident, db_path=self.db)

    def writer(self, **request):
        self.sent.append(json.loads(request["messages"][1]["content"]))
        lead = paragraph("維持配置", "公司維持指引，我們暫時沿用原有配置。", ["n-release"])
        analysis = paragraph("市場定價已有分歧", "AAA 本週上升 2%。BBB 本週下跌 1%。",
                             ["m-fund", "m-index"], ["pair"])
        analysis["review_condition"] = "若後續指引下調，將重新評估持倉。"
        return {"calls": [dict(name="publish_weekly_study", arguments=dict(
            title="指引持平，市場定價出現分歧", lead=lead, sections=[analysis], opportunities=[]))]}

    def test_ordinary_edition_selects_archived_chart_and_links_sources_in_order(self):
        parent = self.archive(investigation=self.investigation)
        parent["investigation"]["charts"][0]["points"][0]["value"] = 999
        saved = publish_study(parent, writer=self.writer, db_path=self.db)
        self.assertEqual(self.sent[0]["findings"], self.investigation["findings"])
        self.assertEqual(self.sent[0]["research_gaps"], self.investigation["gaps"])
        self.assertEqual(self.sent[0]["chart_catalog"][0]["points"][0]["value"], 2)
        self.assertEqual(saved["publication_format"], "article-v1")
        self.assertEqual(saved["edition_type"], "analyst")
        blocks = list(edited_blocks(saved))
        index = next(i for i, (kind, _) in enumerate(blocks) if kind == "chart")
        self.assertIn("市場定價已有分歧", str(blocks[2:index]))
        self.assertEqual(blocks[index][1]["points"], self.figure["points"])
        self.assertEqual(saved["markdown"].count("公司維持指引，我們暫時沿用原有配置。"), 1)
        self.assertNotIn("基礎版待查問題", saved["markdown"])
        self.assertNotIn("m-fund", saved["markdown"])
        self.assertIn("[1](https://example.org/filing)", saved["markdown"])
        self.assertIn("若後續指引下調", saved["markdown"])

    def test_scope_and_local_fallback_survive_unsupported_magnitude_and_invented_chart(self):
        parent = self.archive()

        def with_error(**kwargs):
            result = self.writer(**kwargs)
            args = result["calls"][0]["arguments"]
            args["sections"][0]["analysis"] = "AAA 本週上升 65%。BBB 本週下跌 1%。"
            args["sections"][0]["charts"] = [dict(points=[dict(label="AAA", value=65)])]
            args["sections"][0]["chart_ids"] = ["invented"]
            return result

        edition = publish_study(parent, writer=with_error, focus="市場定價改變了嗎？", db_path=self.db)
        self.assertNotIn("weekly_editorial", edition)
        self.assertEqual(self.sent[0]["question"], "市場定價改變了嗎？")
        self.assertIn("專題研報", edition["markdown"])
        self.assertNotIn("65", edition["markdown"])
        self.assertIn("BBB 本週下跌 1%", edition["markdown"])
        self.assertIn("2025-02-07 至 2025-02-14", edition["markdown"])
        self.assertEqual(edition["studies"][0]["omitted_unverified_numeric_sentences"], 1)
        charts = [chart for kind, chart in edited_blocks(edition) if kind == "chart"]
        self.assertEqual([p["value"] for p in charts[0]["points"]], [2, -1])
        self.assertEqual(load_report(parent["id"], db_path=self.db), parent)

    def test_news_only_writer_cannot_create_price_chart(self):
        parent = self.archive(evidence=[self.rows[-1]])

        def news(**kwargs):
            result = self.writer(**kwargs)
            part = result["calls"][0]["arguments"]["sections"][0]
            part.update(analysis="發行人維持業績指引。", evidence_ids=["n-release"], chart_ids=["invented"])
            return result

        edition = publish_study(parent, writer=news, db_path=self.db)
        self.assertFalse(any(kind == "chart" for kind, _ in edited_blocks(edition)))
        self.assertIn("發行人維持業績指引", edition["markdown"])

    def test_computed_comparison_links_each_underlying_document_once(self):
        calculation = dict(id="D-pair", kind="calculation", label="Relative prices", title="Relative prices",
                           summary="同一對收市日。", evidence_ids=["m-fund", "m-index"])
        investigation = {**self.investigation, "charts": [{**self.figure, "evidence_ids": ["D-pair", *calculation["evidence_ids"]]}]}
        parent = self.archive(investigation=investigation, evidence=[*self.rows, calculation])

        def cite_derived(**kwargs):
            result = self.writer(**kwargs)
            result["calls"][0]["arguments"]["sections"][0]["evidence_ids"] = ["D-pair"]
            return result

        edition = publish_study(parent, writer=cite_derived, db_path=self.db)
        section = edition["weekly_editorial"]["sections"][1]
        self.assertEqual(section["charts"][0]["points"], self.figure["points"])
        self.assertEqual(edition["weekly_editorial"]["omitted_unverified_numeric_sentences"], 0)
        notes = edition["markdown"].split("## 資料來源")[1]
        self.assertEqual(notes.count("https://example.org/quotes/"), 2)
        self.assertNotIn("D-pair", edition["markdown"])

    def test_derived_figure_cannot_lend_another_series_or_scenario_its_number(self):
        from early_winter.weekly_claims import checked_prose
        calc = dict(kind="calculation", title="試算", summary="假設盈利不變的情境下，模型價格下降 6%。")
        self.assertEqual(checked_prose("AAA 本週下跌 6%。", [calc, self.rows[0]]), ("", 1))
        self.assertEqual(checked_prose(calc["summary"], [calc, self.rows[0]]), (calc["summary"], 0))

    def test_historical_archive_with_late_availability_excludes_its_calculations_before_writing(self):
        late = dict(self.rows[-1], id="future", published_at="2025-02-13", available_at="2025-02-15")
        receipt = dict(id="D-late", kind="calculation", title="later result", evidence_ids=["future"])
        chart = {**self.figure, "id":"late", "evidence_ids":["D-late","future"]}
        research = {**self.investigation, "charts":[self.figure, chart],
                    "findings":[dict(title="later result", summary="future", evidence_ids=["D-late"])]}
        parent = self.archive(evidence=[*self.rows, late, receipt], investigation=research)
        result = publish_study(parent, writer=self.writer, db_path=self.db)
        packet = self.sent[0]
        self.assertFalse({"future","D-late"} & {r["id"] for r in packet["evidence"]})
        self.assertEqual([c["id"] for c in packet["chart_catalog"]], ["pair"])
        self.assertEqual(packet["findings"], [])
        self.assertNotIn("later result", result["markdown"])
