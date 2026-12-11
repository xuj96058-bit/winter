from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from winter_agents import daily_news_events, daily_news_exposure, daily_news_retrieval, daily_news_ui


class DailyNewsPageTests(unittest.TestCase):
    def test_save_lists_and_browse_sources_including_revisions(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(daily_news_retrieval, "_DB", folder / "news.sqlite3"))
        self.enterContext(patch.object(daily_news_exposure, "_DB", folder / "news.sqlite3"))
        state = dict(enabled=True, worker_online=True, daily_hour_hk=8, processing={})
        self.enterContext(patch.object(daily_news_ui, "_api", return_value=state))
        current = dict(version_id="current", event_id="event", symbols=["NVDA"], publisher="Issuer",
                       title="Quarterly results", url="https://example.com/earnings", facts=[],
                       published_at="2026-12-01T22:00:00+00:00", available_at="2026-12-02T01:00:00+00:00")
        def events(as_of, **options):
            if options.get("event_id") and not options["latest_only"]:
                return [current, dict(current, version_id="previous")]
            if options.get("symbols") and "NVDA" not in options["symbols"]:
                return []
            return [current]
        self.enterContext(patch.object(daily_news_events, "iter_event_versions", side_effect=events))
        app = AppTest.from_string("from winter_agents.daily_news_ui import show_daily_events\nshow_daily_events()").run()
        self.assertFalse(app.exception)
        app.text_input(key="daily_news_holdings").set_value("AAPL")
        app.text_input(key="daily_news_watchlist").set_value("NVDA")
        next(b for b in app.button if b.label == "儲存代號").click().run()
        self.assertEqual(daily_news_retrieval.settings_symbols(), dict(holdings={"AAPL"}, watchlist={"NVDA"}))
        self.assertTrue(any("AAPL, NVDA" in c.value for c in app.caption))
        app.checkbox(key="daily_news_event_history").set_value(True).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.get("link_button")), 2)
        app.text_input(key="daily_news_event_symbol").set_value("COST").run()
        self.assertTrue(any("暫無" in i.value for i in app.info))
