"""The ranking panel is opt-in and its cached report belongs to a single scenario."""
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import vibe_ranking


class RankingUI(unittest.TestCase):
    def test_run_switch_and_failed_refresh(self):
        report = dict(version="0.1.20", rule={"rank_direction": "strongest"}, excluded_signal="2026-02-13",
                      ic_mean=0.8, ic_count=1, ic_positive=1, wins=1, mean_spread=0.05, periods=[
                          dict(signal="2026-02-06", start="2026-02-09", end="2026-02-17",
                               selected=["XLB"], selected_return=0.06, other_return=0.01, spread=0.05, ic=0.8)])
        script = """
import streamlit as st
from winter_agents.vibe_ranking_ui import show_ranking
name = st.selectbox("Scenario", ["a", "b"])
show_ranking({}, key=name)
"""
        with patch.object(vibe_ranking, "analyze", side_effect=[report, ValueError("Archive changed")]) as job:
            app = AppTest.from_string(script, default_timeout=20).run()
            job.assert_not_called()
            app.button(key="a").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.metric), 4)
            self.assertEqual(app.metric[0].value, "+0.800")
            self.assertEqual(app.dataframe[0].value.iloc[0]["IC"], "+0.800")
            app.selectbox[0].select("b").run()
            self.assertFalse(app.metric)
            app.selectbox[0].select("a").run()
            self.assertTrue(app.metric)
            app.button(key="a").click().run()
            self.assertFalse(app.exception)
            self.assertTrue(app.error)
            self.assertFalse(app.metric)
