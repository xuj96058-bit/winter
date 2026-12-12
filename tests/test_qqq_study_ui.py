"""Exercise real versioned evidence in a headless Winter session without writing account state."""
import copy
from unittest import TestCase
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from winter_agents import blend_backtest as blend, blend_risk_review as risk
from winter_agents import qqq_lab_store as store
from tests.market_fixtures import qqq_archive


class QqqResearchViews(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(qqq_archive())

    def test_actual_fixed_scope_and_mutation_rejection(self):
        r=blend.load(store.RESULT)
        self.assertIsNone(store.load_for({"id":"different"}))
        self.assertEqual(store.load_for(r)["comparison"]["filtered"]["traded"],21)
        r["spec"]["top_k"] = 4
        with self.assertRaises(ValueError): store.load_for(r)

    def test_selected_supplement_and_lab_no_writes(self):
        with patch.object(risk, "review",side_effect=AssertionError("unexpected review")) as write:
            app=AppTest.from_string(
                "from winter_agents import qqq_study_ui as ui, qqq_lab_store as s, blend_backtest as b\n"
                "r=b.load(s.RESULT)\nui.review_action(r)\nui.choose(r)").run(timeout=20)
            self.assertFalse(app.exception or app.error)
            app.segmented_control[0].set_value("six").run(timeout=20)
            self.assertFalse(app.exception or app.error)
            self.assertEqual(len(app.dataframe),2)
            self.assertIn("-30.45%",str(app.dataframe[0].value))
            app.segmented_control[0].set_value("lab").run(timeout=20)
            self.assertFalse(app.exception or app.error)
            self.assertIn("-0.57%",str(app.dataframe[0].value))
            self.assertEqual(len(app.dataframe[1].value),4)
            write.assert_not_called()

    def test_explicit_risk_action_versions(self):
        saved={"id":"fixture","status":"exceeded","limit_pct":10.,
               "rows":[dict(source=k,start="a",end="b",sessions=2,case="base",return_pct=-10.,
                            drawdown_pct=12.,incomplete=True) for k in ("blend","supplement")]}
        with patch.object(risk,"review",return_value=saved) as write:
            app=AppTest.from_string("from winter_agents import qqq_study_ui as u\nu.review_action({'id':'R-test'})").run(timeout=20)
            write.assert_not_called()
            app.button[0].click().run(timeout=20)
            write.assert_called_once_with("R-test")
            self.assertFalse(app.error or app.exception)
            self.assertEqual(len(set(app.dataframe[0].value.iloc[:,0])),2)

    def test_proxy_real_risk_and_earlier_locked_split(self):
        code=("from winter_agents import qqq_study_ui as ui, qqq_lab_store as s, blend_backtest as b\n"
              "r=b.load(s.RESULT)\nui.choose(r)")
        app=AppTest.from_string(code).run(timeout=20)
        app.segmented_control[0].set_value("proxy").run(timeout=20)
        self.assertFalse(app.exception or app.error)
        self.assertTrue(any("46.33%" in a.value for a in app.warning))
        text=" ".join(str(t.value.to_dict()) for t in app.dataframe)
        for val in ("-30.67%", "-33.30%", "-32.58%", "+0.76%", "-3.25%", "+6.49%"):
            self.assertIn(val,text)
        from winter_agents import qqq_proxy
        observed=qqq_proxy.load_for(blend.load(store.RESULT))["early_coverage"]["train_verified"]
        self.assertTrue(any(str(observed) in a.value for a in app.info))
        self.assertTrue(any("2026-04-06" in a.value for a in app.markdown))

    def test_proxy_missing_day_and_cash_control(self):
        sample=dict(coverage=dict(start="2026-02-03",end="2026-03-04",expected=20,verified=19,missing=1),
                    summary=dict(base_pct=-2,double_pct=-3,eod_dd_pct=4),exact_fund_days=0,
                    days=[dict(date="2026-02-03",symbols=[],status="missing",base=None)],
                    universe_kind="Index membership proxy",notes=["1 missing close"],sources=[],earlier=None)
        code="from winter_agents import qqq_study_ui as u\nu._proxy("+repr(sample)+")"
        app=AppTest.from_string(code).run(timeout=20)
        self.assertFalse(app.error or app.exception)
        self.assertTrue(any("19" in x.value for x in app.caption))
        self.assertIn("-2.00%",str(app.dataframe[0].value))
