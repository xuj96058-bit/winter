import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import tempfile
import unittest
from pathlib import Path

from early_winter.weekly_archive import closed_friday, format_weekly_context, list_reports, load_report, save_report
from early_winter.weekly_editor import publish_edited_article, publish_study
from early_winter.workbench.weekly_export import weekly_html
from early_winter.weekly_workflow import (generate_due, generate_week, saved_news, scheduled_editorial,
                                         set_ai_schedule, set_schedule)


def baseline(week="2026-11-13"):
    return {"week_end":week,"title":"市場週報","markdown":"# 市場週報\n\n原有數據", "evidence":[
            {"id":"W-TEST","label":"樣本","symbol":"X","previous":100,"value":105,"change":5,
             "unit":"USD","change_unit":"%","start_date":"2026-11-06","end_date":week}],
            "themes":[],"opportunities":[],"coverage":{},"packet":{"week_end":week}}


def writer(ref="W-TEST"):
    part = {"heading":"跨市場比較", "analysis":"可比較的證據", "alternative":"成分差異", "review_condition":"檢查下期披露",
            "evidence_ids":[ref]}
    def submit(**kwargs):
        assert kwargs["tool_choice"] == "required"
        return {"calls":[{"name":"publish_weekly_study","arguments":{"title":"本週主文","lead":part,
                         "sections":[part],"opportunities":[]}}]}
    return submit


class WeeklyPublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name)/"weekly.db"

    def test_atomic_idempotency_and_immutable_editions(self):
        r = baseline()
        with ThreadPoolExecutor(4) as pool:
            ids = list(pool.map(lambda _:save_report(r,db_path=self.db),range(8)))
        self.assertEqual(1,len(set(ids)))
        first = load_report(ids[0],db_path=self.db)
        second = publish_study(first,writer=writer(),db_path=self.db)
        third = publish_study(second,focus="追蹤甚麼？",writer=writer(),db_path=self.db)
        self.assertEqual(third["base_report_id"],first["id"])
        self.assertNotIn("weekly_editorial",load_report(first["id"],db_path=self.db))
        self.assertIn("專題研報",third["markdown"])
        self.assertIn("跨市場比較",format_weekly_context(third))
        with self.assertRaises(ValueError):
            publish_study(first,writer=writer("W-BOGUS"),db_path=self.db)
        self.assertEqual(len(list_reports(db_path=self.db)),3)

    def test_unknown_dates_and_later_edits_omitted(self):
        inbox=self.db.parent/"news.db"
        with closing(sqlite3.connect(inbox)) as db, db:
            db.execute("CREATE TABLE articles(id,canonical_url,metadata_json,published_sort,first_seen,updated_at)")
            def add(name,published,updated):
                db.execute("INSERT INTO articles VALUES(?,?,?,?,?,?)",(name,"https://example.com/"+name,
                           json.dumps({"title":name,"summary":"release"}),published,published,updated))
            add("valid","2026-11-10T22:00:00Z","2026-11-12")
            add("future edit","2026-11-11","2026-11-14")
            add("later week","2026-11-14","2026-11-14")
            add("prior week","2026-11-05","2026-11-06")
        self.assertEqual(["valid"],[item["title"] for item in saved_news("2026-11-13",news_db=inbox)])

    def test_desk_article_sources_charts_idempotency_and_independent_followups(self):
        saved = baseline()
        parent = load_report(save_report(saved, db_path=self.db), db_path=self.db)
        source = dict(id="N-1", title="官方說明", summary="本次披露", publisher="發行人",
                      url="https://example.org/release", published_at="2026-11-12")
        figure = dict(title="同期比較", caption="數值按相同時段整理。", unit="%",
                      evidence_ids=["W-TEST"], points=[{"label":"樣本", "value":5}])
        section = dict(heading="投資問題", analysis="基準判斷。\n\n第二自然段。", evidence_ids=["N-1"],
                       charts=[figure])
        article = dict(title="編輯稿", summary="判斷摘要", sections=[section], evidence=[source],
                       coverage_note="這是回溯研究。")
        edition = publish_edited_article(parent, article, db_path=self.db)
        self.assertEqual(publish_edited_article(parent, article, db_path=self.db)["id"], edition["id"])
        self.assertEqual(edition["parent_report_id"], parent["id"])
        self.assertEqual(load_report(parent["id"], db_path=self.db), parent)
        self.assertNotIn("原有數據", edition["markdown"])
        self.assertIn("| 樣本 | 5 |", edition["markdown"])
        self.assertIn("https://example.org/release", edition["markdown"])
        self.assertIn("這是回溯研究", edition["markdown"])
        html = weekly_html(edition).decode()
        self.assertIn('<figure class="desk-chart">', html)
        self.assertIn('href="https://example.org/release"', html)
        self.assertIn("這是回溯研究", html)
        self.assertLess(html.index("判斷摘要"), html.index("第二自然段"))
        self.assertLess(html.index("第二自然段"), html.index("<figure"))
        self.assertIn("同期比較（%）", format_weekly_context(edition))
        self.assertEqual(["N-1", "W-TEST"], sorted(r["id"] for r in edition["evidence"]))
        for bad in [{**article, "sections":[{**section, "evidence_ids":["missing"]}]},
                    {**article, "evidence":[{**source, "published_at":""}]},
                    {**article, "evidence":[{**source, "published_at":"bad-date"}]},
                    {**article, "evidence":[{**source, "published_at":"2026-11-14"}]},
                    {**article, "evidence":[{**source, "id":"W-TEST"}]}]:
            with self.assertRaises(ValueError):
                publish_edited_article(parent, bad, db_path=self.db)
        self.assertEqual(len(list_reports(db_path=self.db)), 2)
        followup = publish_study(edition, writer=writer("N-1"), focus="另一問題", db_path=self.db)
        self.assertEqual(followup["edition_type"], "edited")
        self.assertIn("第二自然段", followup["markdown"])
        self.assertIn("專題研報", followup["markdown"])
        independent = publish_study(parent, writer=writer(), focus="獨立專題", db_path=self.db)
        self.assertNotIn("第二自然段", independent["markdown"])
        self.assertEqual(independent["parent_report_id"], parent["id"])

    def test_model_can_leave_secondary_fields_empty(self):
        def minimal(**kwargs):
            draft = writer()(**kwargs)
            article = draft["calls"][0]["arguments"]
            for block in [article["lead"], *article["sections"]]:
                block.update(alternative="", review_condition="")
            return draft
        data_edition = baseline()
        data_edition["markdown"] = "# 基礎版\n\n## 本週判斷\n\n基礎版概述。\n\n## 數據、範圍與來源\n\n來源口徑"
        parent = load_report(save_report(data_edition, db_path=self.db), db_path=self.db)
        result = publish_study(parent, writer=minimal, db_path=self.db)
        self.assertNotIn("**另一種解釋**", result["markdown"])
        self.assertNotIn("基礎版概述", result["markdown"])
        self.assertIn("來源口徑", result["markdown"])
        self.assertIn("可比較的證據", format_weekly_context(result))

    def test_closed_friday_and_insufficient_week(self):
        self.assertEqual(str(closed_friday(datetime(2026,11,13,23,59,tzinfo=timezone.utc))),"2026-11-06")
        self.assertEqual(str(closed_friday(datetime(2026,11,14,0,0,tzinfo=timezone.utc))),"2026-11-13")
        with self.assertRaises(ValueError):
            generate_week("2026-11-13", db_path=self.db, sources=[], collector=lambda w,**k:{"week_end":w,"observations":[]})
        self.assertEqual(list_reports(db_path=self.db),[])

    def test_weekly_lease_and_explicit_paid_attempt_limits(self):
        now = datetime(2026,11,16,tzinfo=timezone.utc)
        self.assertEqual("disabled",generate_due(db_path=self.db,now=now))
        set_schedule(True,db_path=self.db)
        def generate(week, *, db_path):
            save_report(baseline(week),db_path=db_path)
        self.assertEqual("published",generate_due(db_path=self.db,now=now,generator=generate))
        self.assertEqual("disabled",scheduled_editorial(db_path=self.db,now=now))
        set_ai_schedule(True,.5,db_path=self.db)
        calls=[]
        def broken(*a,**k):
            calls.append(k["max_usd"])
            raise RuntimeError("temporary")
        for _ in range(2):
            self.assertEqual("needs_review",scheduled_editorial(db_path=self.db,now=now,writer=broken,key="test",allow_network=False))
        self.assertEqual(calls,[.5])

