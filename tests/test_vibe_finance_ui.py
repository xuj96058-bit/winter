from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from winter_agents import vibe_finance as finance, vibe_exposure as exposure


def app(fn,module="vibe_finance_ui"):
    return AppTest.from_string(f"from winter_agents.{module} import {fn}\n{fn}()",default_timeout=80).run()


class FinanceViews(TestCase):
    def check(self,a):
        self.assertFalse(a.exception or a.error or a.warning,[x.value for x in (*a.exception,*a.error,*a.warning)])

    def test_risk_and_bond(self):
        a=app("show_risk"); a.button[0].click().run();self.check(a)
        self.assertIn("99%",a.dataframe[0].value.iloc[:,0].tolist())
        a.segmented_control[0].set_value("bond").run()
        a.button[0].click().run();self.check(a)
        self.assertAlmostEqual(a.dataframe[0].value.iloc[0,0],104.4913,places=4)

    def test_option_comparison_and_chain(self):
        a=app("show_options");a.button[0].click().run();self.check(a)
        self.assertIn("700",str(a.dataframe[0].value.to_dict()))
        a.segmented_control[0].set_value("chain").run()
        a.radio[0].set_value("manual").run();a.button[0].click().run();self.check(a)
        self.assertEqual(len(a.dataframe[0].value),3)
        from datetime import date
        a.number_input(key="vfmath_chain_spot").set_value(350.)
        a.date_input(key="vfmath_quote_day").set_value(date(2026,12,3)).run()
        a.button(key="vfmath_import_quotes").click().run();self.check(a)
        self.assertEqual(a.number_input(key="vfmath_opt_spot").value,350.)
        self.assertIn("Spread,call,355.0,-1,3.3",a.text_area(key="vfmath_opt_legs").value)
        a.button[0].click().run();self.check(a)

    def test_performance_and_exposure(self):
        a=app("show_performance");a.button[0].click().run();self.check(a)
        self.assertIn("21.00%",str(a.dataframe[0].value.to_dict()))
        with TemporaryDirectory() as tmp, patch.object(exposure,"DB",Path(tmp)/"exposure.sqlite"):
            exposure.capture_qqq()
            b=app("show_exposure","vibe_exposure_ui");b.button[0].click().run();self.check(b)
            self.assertAlmostEqual(sum(b.dataframe[1].value.iloc[:,3]),float(b.dataframe[0].value.iloc[0,0].strip("%")),places=3)
            self.assertEqual(exposure.history("EXP"),[])
            b.checkbox[0].check();b.button[0].click().run()
            b.segmented_control[0].set_value("history").run();self.check(b)
            self.assertEqual(len(exposure.history("EXP")),1)
