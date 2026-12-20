"""Streamlit navigation and research consent must be separate."""
from unittest.mock import patch
from streamlit.testing.v1 import AppTest

from tests.test_continuous_research import Fixture
from winter_agents.continuous import store
from winter_agents.quant_science import views,papers,catalog


class ScienceUI(Fixture):
    def open(self):
        return AppTest.from_string("from winter_agents.continuous.ui import show\nshow(standalone=True)",default_timeout=25).run()

    def good(self,app):
        self.assertFalse(app.exception,[x.value for x in app.exception])
        self.assertFalse(app.error,[x.value for x in app.error])

    def test_browsing_all_pages_never_starts_or_downloads(self):
        with patch.object(papers,"_fetch",side_effect=AssertionError("network")):
            app=self.open()
            app.pills(key="cr_page").set_value("science").run()
            self.good(app)
            for page in views.PAGES:
                app.segmented_control(key="qs_view").set_value(page).run()
                self.good(app)
                if page=="數學模型庫":
                    for group in ("風險與驗證","因子目錄","原生模型"):
                        app.segmented_control(key="qs_catalog").set_value(group).run()
                        self.good(app)
                    self.assertTrue(any(len(t.value)==len(catalog.DEFS) for t in app.dataframe))
        self.assertEqual(store.status()["intent"],"off")
        self.send.assert_not_called()

    def test_search_authorization_does_not_enable_other_apis(self):
        app=self.open()
        app.pills(key="cr_page").set_value("settings").run()
        app.checkbox(key="cr_papers").set_value(True)
        app.checkbox(key="cr_zoo").set_value(False)
        app.button(key="cr_save").click().run()
        self.good(app)
        now=store.status()
        c=now["config"]
        self.assertTrue(c["paper_search"])
        self.assertFalse(c["zoo_enabled"] or c["cloud"] or c["network"] or now["grant_id"])
        self.assertFalse(store.active())

    def test_same_family_filters_and_legacy_alias_keep_valid_detail(self):
        app=self.open()
        app.pills(key="cr_page").set_value("science").run()
        app.segmented_control(key="qs_view").set_value("數學模型庫").run()
        self.good(app)
        app.text_input(key="qs_find").set_value("qlib158_sump").run()
        self.good(app)
        self.assertEqual(len(app.dataframe[0].value),5)
        app.selectbox(key="qs_detail").select_index(4).run()
        self.good(app)
        self.assertTrue(any("60 日上升金額佔比" in t.value for t in app.text))
        app.text_input(key="qs_find").set_value("上涨强度 10日").run()
        self.good(app)
        self.assertEqual(set(app.dataframe[0].value["代號"]),{"qlib158_sump10","qlib158_vsump10"})
        app.text_input(key="qs_find").set_value("qlib158_sump10").run()
        self.good(app)
        self.assertEqual(list(app.dataframe[0].value["代號"]),["qlib158_sump10"])
        versions=app.dataframe[1].value
        self.assertEqual(list(versions["窗口（日）"]),[5,10,20,30,60])
        self.assertEqual(list(versions["最少日數"]),[6,11,21,31,61])
        self.assertTrue(any("10 日上升金額佔比" in t.value for t in app.text))
        app.text_input(key="qs_find").set_value("總資產回報率(roa)").run()
        self.good(app)
        self.assertEqual(list(app.dataframe[0].value["代號"]),["fund_roa"])
        self.assertTrue(any("缺少 fund:roa" in t.value for t in app.text))
        self.assertTrue(any("股" in t.value and "計算方式" in t.value for t in app.text))
        app.text_input(key="qs_find").set_value("source_sha256").run()
        self.good(app)
        self.assertFalse(app.dataframe)
        self.assertFalse(store.active())
        self.send.assert_not_called()

    def test_find_guide_text_and_sources_without_searching_field_names_or_digests(self):
        row=dict(scope="trend",uid="7f6c9b015",version="80d6b9b3",guide={"measure":"比較中位數"},
                 aliases=["舊稱"],sources=["文獻"],records=[dict(title="舊研究",papers=["ABC-2"])])
        for query in ("趨勢","比較中位數","舊稱","文獻","舊研究","abc-2"):
            self.assertTrue(views._matches(row,query))
        for query in ("7f6c9b015","80d6b9b3","scope","measure","aliases","sources","records","papers"):
            self.assertFalse(views._matches(row,query))
