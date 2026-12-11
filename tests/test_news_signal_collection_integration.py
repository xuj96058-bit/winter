"""Offline monitor integration using representative XML fixtures and real archived USD bars."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from requests import Response

from early_winter_news import news_store
from winter_agents import a1, news_signal_replay as replay, vibe_daily as daily, vibe_feed_refresh


# Synthetic issuer release dates and amounts for the test, not archived issuer claims.
_APPLE = b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>Apple Newsroom</title><entry>
<title>Apple reports fourth quarter results</title>
<link href="https://www.apple.com/newsroom/2026/11/apple-reports-fourth-quarter-results/" />
<published>2026-11-04T21:30:00Z</published><updated>2026-11-04T21:30:00Z</updated>
<summary>Apple today announced financial results for its fiscal 2026 fourth quarter ended September 26.
The Company posted quarterly revenue of $114 billion, up 12 percent from the year-ago quarter.</summary>
</entry></feed>"""
_EMPTY = b'<rss version="2.0"><channel><title>Fixture</title></channel></rss>'
_OBSERVED = datetime(2026, 11, 5, 3, 42, 41, tzinfo=timezone.utc)


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return _OBSERVED.astimezone(tz) if tz is not None else _OBSERVED.replace(tzinfo=None)


class ScheduledNewsIntegration(TestCase):
    def test_rss_observation_produces_one_persisted_historical_proposal(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(a1, "PRIVATE", home))
        self.enterContext(patch.object(a1, "ENGINE", home))
        ledger = home / "intents.sqlite3"
        self.enterContext(patch.object(replay, "DB_PATH", ledger))
        self.enterContext(patch.object(daily, "_now", return_value=_OBSERVED))
        self.enterContext(patch.object(vibe_feed_refresh, "datetime", _Clock))
        self.enterContext(patch.object(news_store, "_now", return_value=_OBSERVED.isoformat()))
        clock = self.enterContext(patch.object(replay, "_now", return_value="2026-11-05T00:00:00+00:00"))
        # The collector's requests adapter is the only replaced edge; parse_feed and ingestion run normally.
        fixtures = {url: _APPLE if sid == "apple" else _EMPTY for sid, _, url, _ in vibe_feed_refresh.FEEDS}
        def response_for(url, **_):
            response = Response()
            response.status_code = 200
            response._content = fixtures[url]
            response._content_consumed = True
            return response
        transport = self.enterContext(patch("requests.Session.get", side_effect=response_for))
        daily.set_settings(True, feed_enabled=True, model_enabled=False)
        replay.set_schedule(True)
        clock.return_value = "2026-11-05T03:43:00+00:00"
        daily._tick_once()
        first = replay.schedule_status()
        self.assertIsNone(first["last_error"])
        self.assertEqual(first["last_batch"], _OBSERVED.isoformat())
        run = replay.get_run(first["last_run_id"])
        self.assertEqual((run["scope"], run["counts"]["events"], run["counts"]["intents"]), ("scheduled", 1, 1))
        record = run["records"][0]
        event, risk, intent = record["event"], record["risk"], record["intent"]
        self.assertEqual((event["symbol"], event["event_type"], event["observed_pct"]),
                         ("AAPL", "quarterly_revenue_yoy", 12))
        self.assertEqual(datetime.fromisoformat(event["available_at"]), _OBSERVED)
        self.assertEqual((risk["status"], risk["last_session"]), ("approved", "2026-11-04"))
        self.assertEqual((intent["symbol"], intent["side"], intent["status"]), ("AAPL", "buy", "proposed"))
        self.assertGreater(intent["quantity"], 0)
        self.assertLess(intent["stop_loss"], intent["entry_price"])
        self.assertLess(intent["entry_price"], intent["take_profit"])
        self.assertEqual(record["price_source"]["sha256"], record["price_source"]["input_digests"]["1d"])

        with closing(sqlite3.connect(home / "modules/news/data/news.sqlite3")) as db:
            rows = db.execute("SELECT source_id,version_sha256 FROM winter_vibe_public_news_versions").fetchall()
            self.assertEqual(rows, [("apple", event["source_sha256"])])
        daily._tick_once()
        self.assertEqual(replay.schedule_status()["last_run_id"], first["last_run_id"])
        self.assertEqual(transport.call_count, len(fixtures))
        with closing(sqlite3.connect(ledger)) as db:
            self.assertEqual(db.execute("SELECT id FROM execution_intents").fetchall(), [(intent["id"],)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM replay_runs").fetchone()[0], 1)

