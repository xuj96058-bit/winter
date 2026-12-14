import runtime as _winter_runtime
_winter_runtime.configure(preserve_test_env=True)

from datetime import datetime, timezone
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from early_winter_news import delivery_settings, news_store
from early_winter_news.notifications import (activate_feed_subscriptions, feed_subscriptions, format_notification,
                                              load_notification_config, process_pending, save_feed_subscriptions)
from early_winter_news.scheduler import list_schedules, run_due
from early_winter_news.telegram_source import load_config
from winter_agents import a1, vibe_paper_risk


def page(render):
    at = AppTest.from_string(
        f"from winter_agents.news_risk_department_pages import {render}\n{render}()", default_timeout=60
    ).run()
    if at.exception:
        raise AssertionError(at.exception[0].message)
    return at


class DepartmentPages(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(a1, "PRIVATE", self.root))
        env = {"WINTER_TEST_ROOT": str(self.root), "NEWS_DATA_DIR": str(self.root),
               "TELEGRAM_CHAT_ID": "", "TELEGRAM_NOTIFY_CHAT_ID": "",
               "TELEGRAM_NOTIFY_ENABLED": "1", "TELEGRAM_BOT_TOKEN": "12345:" + "a"*22,
               "TELEGRAM_NOTIFY_BOT_TOKEN": "67890:" + "b"*22}
        self.enterContext(patch.dict(os.environ, env))
        self.news_store = news_store.NewsStore
        self.enterContext(patch.object(news_store, "NewsStore", lambda: self.news_store(self.root / "news.sqlite3")))

    def test_owner_saves_defaults_and_review_reads_them_without_touching_a_frozen_review(self):
        at = page("show_risk_department")
        at.number_input(key="vp_limit_max_drawdown_pct_default").set_value(4.5)
        at.button[0].click().run()
        self.assertFalse(at.exception)
        self.assertEqual(page("show_risk_department").number_input(key="vp_limit_max_drawdown_pct_default").value, 4.5)
        self.assertEqual(vibe_paper_risk.assess({})["limits"]["max_drawdown_pct"], 4.5)
        self.assertEqual(vibe_paper_risk.assess({}, vibe_paper_risk.DEFAULT_LIMITS)["limits"]["max_drawdown_pct"], 10)
        with self.assertRaises(ValueError):
            vibe_paper_risk.save_default_limits(vibe_paper_risk.DEFAULT_LIMITS, vibe_paper_risk.DEFAULT_LIMITS)

    def test_daily_reset_scenario_and_invalid_input_clear_results(self):
        at = page("show_risk_department")
        at.segmented_control(key="risk_department_section").set_value("etf").run()
        at.text_input(key="etf_weights").set_value("30，10")
        at.text_input(key="etf_multiples").set_value("2,-1")
        at.text_input(key="etf_path").set_value("-5,5").run()
        self.assertFalse(at.exception)
        self.assertEqual([m.value for m in at.metric],["50.0000%","70.0000%","-0.2500%","-0.3250%"])
        at.text_input(key="etf_weights").set_value("100,30").run()
        self.assertTrue(at.error)
        self.assertFalse(at.metric)

    def test_source_schedule_drives_the_existing_collector(self):
        at = page("show_news_department")
        source = at.selectbox(key="news_department_source").value
        at.checkbox[0].set_value(True)
        at.number_input[0].set_value(145)
        at.button[0].click().run()
        self.assertFalse(at.exception)
        with self.news_store(self.root / "news.sqlite3") as store:
            row, = list_schedules(store)
            self.assertEqual((row["source_id"], row["interval_minutes"], row["enabled"]), (source, 145, True))
            collected = []
            def collect(_store, identifier, _options):
                collected.append(identifier)
                return {"sources": [{"id": identifier, "status": "empty", "added": 0}]}
            run_due(store, runner=collect)
            self.assertEqual(collected, [source])

    def test_saved_channel_ids_and_hong_kong_delivery_window_are_used_by_workers(self):
        at = page("show_news_department")
        at.segmented_control(key="news_department_section").set_value("telegram").run()
        at.text_input(key="nd_source_chat").set_value("-1000000001234")
        at.text_input(key="nd_destination_chat").set_value("-1000000005678")
        at.selectbox(key="nd_delivery_mode").set_value("window")
        at.button[0].click().run()
        self.assertFalse(at.exception)
        at.multiselect(key="nd_feed_push").set_value(["bbc_business"])
        next(b for b in at.button if b.label == "儲存推送來源").click().run()
        self.assertFalse(at.exception)
        with self.news_store(self.root / "news.sqlite3") as store:
            self.assertEqual(feed_subscriptions(store.connection), ["bbc_business"])
        self.assertEqual((load_config().chat_id, load_notification_config().destination_chat_id),
                         (-1000000001234, -1000000005678))
        saved = delivery_settings.current()
        self.assertTrue(delivery_settings.within_delivery_hours(saved, datetime(2026, 1, 1, 0, 30, tzinfo=timezone.utc)))
        self.assertFalse(delivery_settings.within_delivery_hours(saved, datetime(2026, 1, 1, 1, 0, tzinfo=timezone.utc)))
        overnight = dict(saved, start=23*60, end=30)
        self.assertTrue(delivery_settings.within_delivery_hours(overnight, datetime(2026,1,1,16,15,tzinfo=timezone.utc)))
        self.assertFalse(delivery_settings.within_delivery_hours(overnight, datetime(2026,1,1,14,0,tzinfo=timezone.utc)))
        with self.assertRaises(ValueError):
            delivery_settings.save(saved["source"], saved["source"], "window", 1, 2, expected=saved)

    def test_opted_in_feed_queues_new_articles_once_and_unsubscribing_stops_delivery(self):
        from unittest.mock import Mock
        from early_winter_news.notifications import NotificationConfig
        config = NotificationConfig("12345:" + "a"*22, -1000000005678)
        old = dict(source_id="bbc_business", source_name="BBC Business", title="Archived news", url="https://example.test/old")
        new = dict(old, title="Current news", url="https://example.test/new")
        other = dict(old, source_id="cnbc_top", title="Another item", url="https://example.test/other")
        with self.news_store(self.root / "news.sqlite3") as store:
            db = store.connection
            store.ingest([old])
            save_feed_subscriptions(db, ["bbc_business"], allowed=["bbc_business"], expected=[])
            activate_feed_subscriptions(db, config)
            store.ingest([dict(old, title="Archived news edited"), new, new, other])
            rows = list(db.execute("SELECT source,payload_json FROM notification_outbox"))
            self.assertEqual(len(rows), 1)
            self.assertIn("BBC Business", format_notification(rows[0][0], json.loads(rows[0][1]))["text"])
            client = Mock(cooldown_remaining=0)
            client.deliver.return_value = {"message_id": 42, "kind": "text"}
            self.assertEqual(process_pending(db, config, client=client)["sent"], 1)
            store.ingest([new])
            self.assertEqual(process_pending(db, config, client=client)["sent"], 0)
            store.ingest([dict(new, title="Queued before opting out", url="https://example.test/end")])
            save_feed_subscriptions(db, [], allowed=["bbc_business"], expected=feed_subscriptions(db))
            self.assertEqual(process_pending(db, config, client=client)["sent"], 0)

    def test_opt_in_upgrades_the_legacy_outbox_with_queued_messages_intact(self):
        from early_winter_news.notifications import NotificationConfig, configure_route, enqueue_notification
        config = NotificationConfig("12345:" + "a"*22, -1000000005678)
        with self.news_store(self.root / "legacy.sqlite3") as store:
            db = store.connection
            schemas = [tuple(r) for r in db.execute("SELECT name,sql FROM sqlite_master WHERE name IN ('notification_routes','notification_outbox')")]
            for table, definition in schemas:
                db.execute(f"DROP TABLE {table}")
                db.execute(definition.replace(" OR source GLOB 'feed:*'", ""))
            configure_route(db, "investat", config)
            with db:
                enqueue_notification(db, "investat", "legacy-id", {"title": "Existing alert"}, is_new=True)
            prior = dict(db.execute("SELECT * FROM notification_outbox").fetchone())
            save_feed_subscriptions(db, ["bbc_business"], allowed=["bbc_business"], expected=[])
            activate_feed_subscriptions(db, config)
            self.assertEqual(dict(db.execute("SELECT * FROM notification_outbox").fetchone()), prior)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM notification_routes WHERE enabled=1").fetchone()[0], 2)

    def test_worker_applies_delivery_schedule_before_claiming_pending_news(self):
        from early_winter_news import news_service
        from early_winter_news.notifications import NotificationConfig
        config = NotificationConfig("12345:" + "a"*22, -1000000005678)
        for mode, should_deliver in (("paused", False), ("immediate", True)):
            with self.subTest(mode=mode), ExitStack() as scope:
                stop = Event()
                service = news_service.NewsService(self.root, config, stop_event=stop)
                scope.enter_context(patch.object(stop, "wait", side_effect=lambda _: stop.set()))
                scope.enter_context(patch.object(delivery_settings, "current", return_value={"mode": mode}))
                dispatch = scope.enter_context(patch.object(news_service, "process_pending", return_value={}))
                scope.enter_context(patch.object(news_service, "notification_status", return_value={}))
                service.sender_loop()
                self.assertEqual(dispatch.called, should_deliver)

    def test_start_and_stop_collection_worker_with_empty_isolated_schedule(self):
        from time import monotonic, sleep
        from early_winter_news.news_service import read_status, request_stop, service_running
        from winter_agents.news_risk_department_pages import _start_news
        settings = delivery_settings.save("", "", "paused", 480, 540, expected=delivery_settings.current())
        try:
            _start_news(settings, False, "", "")
            self.assertTrue(service_running())
        finally:
            request_stop()
            deadline = monotonic() + 12
            while service_running() and monotonic() < deadline:
                sleep(0.1)
        self.assertFalse(service_running())
        self.assertIsNone(read_status()["destination_chat_id"])
