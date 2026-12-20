"""Exercise per-tab cloud status without using accounts, keys or services outside the test."""
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest
from early_winter.workbench import settings
from winter_agents import macro_connection_ui as connection


def reply(body, status=200):
    response = Mock(status=status)
    response.read.return_value = json.dumps(body).encode()
    return response


class MacroConnectionDiagnostics(unittest.TestCase):
    def setUp(self):
        self.http = self.enterContext(patch.object(connection, "HTTPConnection"))
        self.client = self.http.return_value
        self.enterContext(patch.object(connection, "BASE", "http://127.0.0.1:8766"))
        self.enterContext(patch.object(settings, "provider_environment_key", return_value=""))
        self.rows = self.enterContext(patch.object(connection.desk, "realtime_records", return_value=[
            {"strategy_kind": "macro", "state": "active"}]))
        self.clock = self.enterContext(patch.object(connection, "monotonic", return_value=100))
        self.identity = dict(service="winter-commander", installation=str(Path(connection.__file__).resolve().parents[1]),
                             forward_workers={"macro_research": {"online": True}})
        self.page = AppTest.from_string(
            "from winter_agents.macro_connection_ui import sync_connection, show_connection\n"
            "sync_connection()\nshow_connection()", default_timeout=20)
        self.page.session_state["lang"] = "English"
        self.page.session_state["ai_provider"] = "openai"
        self.page.session_state["ai_model"] = "gpt-6.2-sol"
        self.page.session_state["macro_paid_allowed"] = True
        self.fixture = "example-credential-unusable"

    def render(self):
        self.page.run()
        self.assertFalse(self.page.exception)
        messages = "\n".join(el.value for elements in (self.page.caption, self.page.warning) for el in elements)
        self.assertNotIn(self.fixture, messages)
        return messages

    def test_missing_key_and_unsupported_provider_and_model(self):
        messages = self.render()
        self.assertIn("OpenAI · gpt-6.2-sol · Key missing", messages)
        self.assertIn("Enter an OpenAI API key", messages)
        self.page.session_state["ai_provider"] = "xai"
        self.page.session_state["ai_model"] = "grok-4.7"
        self.page.session_state["ai_api_key"] = self.fixture
        self.assertIn("Select OpenAI", self.render())
        self.page.session_state["ai_provider"] = "openai"
        self.page.session_state["ai_model"] = "gpt-6.2-astra"
        messages = self.render()
        self.assertIn("gpt-6.2-astra · Key present", messages)
        self.assertIn("Select gpt-6.1-sol or gpt-6.2-sol", messages)
        self.page.session_state["ai_model"] = "自訂模型 ID"
        self.page.session_state["ai_custom_model"] = self.fixture
        self.assertIn("Custom model (unsupported)", self.render())
        self.assertNotIn(self.fixture, str(self.page.session_state["macro_cloud_settings"]))
        self.http.assert_not_called()

    def test_uninitialized_or_removed_provider_never_reuses_a_key(self):
        self.page.session_state["ai_api_key"] = self.fixture
        del self.page.session_state["ai_provider"]
        for provider in (None, "", "retired-provider"):
            with self.subTest(provider=provider):
                if provider is not None:
                    self.page.session_state["ai_provider"] = provider
                self.assertIn("No provider selected", self.render())
                self.assertEqual(self.page.session_state["macro_cloud_settings"][1:], (None, False, "provider"))
                self.http.assert_not_called()

    def test_active_schedule_and_key_do_not_grant_permission(self):
        del self.page.session_state["macro_paid_allowed"]
        self.page.session_state["ai_api_key"] = self.fixture
        self.assertIn("Paid research in this tab is off", self.render())
        self.http.assert_not_called()

    def test_background_mandate_is_independent_of_this_tab(self):
        del self.page.session_state["macro_paid_allowed"]
        with patch("winter_agents.background_mandate.status",
                   return_value=dict(state="authorized",model="gpt-6.2-sol",permanent=True,until=None)):
            messages = self.render()
        self.assertIn("Authorized until revoked", messages)
        self.assertNotIn("Paid research in this tab is off",messages)
        self.http.assert_not_called()

    def test_health_and_registration_acknowledgements_and_revoke(self):
        self.page.session_state["ai_api_key"] = self.fixture
        self.client.getresponse.side_effect = [reply(self.identity), reply({"ok": True})]
        self.assertIn("acknowledged this tab", self.render())
        method, path, body, headers = self.client.request.call_args.args
        self.assertEqual((method, path), ("POST", "/api/v1/macro/connection"))
        self.assertEqual(json.loads(body)["model"], "gpt-6.2-sol")
        self.assertEqual(headers["X-Winter-Research-Key"], self.fixture)
        self.assertNotIn(self.fixture, body)
        self.render()
        self.assertEqual(self.http.call_count, 1)
        self.clock.return_value = 160
        self.client.getresponse.side_effect = [reply(self.identity), reply({"ok": False})]
        self.assertIn("yet to acknowledge", self.render())
        self.clock.return_value = 220
        self.client.getresponse.side_effect = [reply(self.identity), reply({"ok": True})]
        self.assertIn("acknowledged this tab", self.render())
        self.page.session_state["ai_api_key"] = ""
        self.client.getresponse.side_effect = [reply(self.identity), reply({"ok": True})]
        self.assertIn("Key missing", self.render())
        self.assertNotIn("X-Winter-Research-Key", self.client.request.call_args.args[3])
        self.assertNotIn("macro_cloud_registration", self.page.session_state)
        self.assertNotIn("macro_cloud_session", self.page.session_state)

    def test_investat_only_does_not_confirm_cloud_or_transmit_custom_model(self):
        self.page.session_state["ew_news_investat_token"] = "test-news-only"
        self.page.session_state["ai_model"] = "自訂模型 ID"
        self.page.session_state["ai_custom_model"] = self.fixture
        self.client.getresponse.side_effect = [reply(self.identity), reply({"ok": True})]
        messages = self.render()
        self.assertNotIn("acknowledged this tab", messages)
        self.assertIn("Select gpt-6.1-sol", messages)
        _, _, body, headers = self.client.request.call_args.args
        self.assertNotIn(self.fixture, body)
        self.assertNotIn("X-Winter-Research-Key", headers)
        self.assertIn("X-Winter-Investat-Token", headers)

    def test_news_token_in_model_field_is_not_registered_for_research(self):
        self.page.session_state["ai_api_key"] = "ift_mock_news"
        self.assertIn("model key field contains an Investat", self.render())
        self.http.assert_not_called()
        self.page.session_state["ai_api_key"] = self.fixture
        self.page.session_state["ew_news_investat_token"] = self.fixture
        self.client.getresponse.side_effect = [reply(self.identity), reply({"ok": True})]
        self.assertIn("model key field contains an Investat", self.render())
        self.assertNotIn("X-Winter-Research-Key", self.client.request.call_args.args[3])

    def test_department_status_reads_latest_reason_time_and_reports(self):
        from winter_agents import macro_agent_ui
        self.page = AppTest.from_string(
            "from winter_agents.macro_agent_ui import _department_progress\n"
            "_department_progress('test-account', 'active')", default_timeout=20)
        self.page.session_state["lang"] = "English"
        self.enterContext(patch.object(macro_agent_ui.macro_worker, "news_status", return_value={}))
        latest = self.enterContext(patch.object(macro_agent_ui.macro_research, "status", return_value={
            "state": "waiting_cloud", "reason": "awaiting_winter_session", "reports": []}))
        self.assertIn("Waiting for valid background access or a tab connection", self.render())
        latest.return_value = dict(state="waiting_cloud", reason="provider_http_401",
                                   updated_at="2026-12-07T11:03:00+00:00", next_at="2026-12-07T11:08:00+00:00",
                                   reports=[{"created_at": "2026-12-07T11:02:00+00:00", "idea": {"symbol": "TLT"}}])
        messages = self.render()
        self.assertIn("OpenAI rejected", messages)
        self.assertIn("2026-12-07 19:03", messages)
        self.assertIn("2026-12-07 19:08", messages)
        self.assertIn("TLT", self.page.expander[0].label)

    def test_model_settings_shows_current_selection_alongside_previous_request(self):
        from winter_agents import macro_research
        self.rows.return_value = [dict(id="test-account", agent_name="Macro paper", strategy_kind="macro", state="active")]
        self.enterContext(patch.object(macro_research, "status", return_value={
            "state": "waiting_cloud", "reason": "provider_http_401", "model": "gpt-6.1-sol",
            "updated_at": "2026-12-07T11:00:00+00:00", "next_at": "2026-12-07T11:05:00+00:00",
            "reports": [dict(reason="provider_http_401", authentication_error="invalid_api_key")]}))
        self.page = AppTest.from_string(
            "from winter_agents.macro_connection_ui import sync_connection\n"
            "from winter_agents.workbench_settings_ui import show_settings\n"
            "sync_connection()\nshow_settings(None, None, 'openai', 'gpt-6.2-sol', '', False)", default_timeout=20)
        self.page.session_state["lang"] = "English"
        self.page.session_state["ai_provider"] = "openai"
        self.page.session_state["ai_model"] = "gpt-6.2-sol"
        self.page.session_state["ai_api_key"] = self.fixture
        self.page.session_state["macro_paid_allowed"] = True
        self.client.getresponse.side_effect = [reply(self.identity), reply({"ok": True})]
        messages = self.render()
        self.assertIn("OpenAI · gpt-6.2-sol · Key present", messages)
        self.assertIn("Last macro research request (Hong Kong time) · 2026-12-07 19:00 · gpt-6.1-sol", messages)
        self.assertIn("OpenAI returned 401 (invalid_api_key)", messages)
        self.assertIn("Next check (Hong Kong time) · 2026-12-07 19:05", messages)

    def test_invalid_identity_offline_worker_unreachable_commander_and_unconfirmed_post(self):
        self.page.session_state["ai_api_key"] = self.fixture
        for responses, expected, calls in (
                ([reply(dict(self.identity, installation="different"))], "installation differs", 1),
                ([reply(dict(self.identity, forward_workers={}))], "worker is offline", 1),
                ([ConnectionRefusedError(self.fixture)], "health check failed", 1),
                ([reply(self.identity), reply({"error": self.fixture}, status=400)], "yet to acknowledge", 2),
                ([reply(self.identity), reply({"unknown": self.fixture})], "yet to acknowledge", 2)):
            with self.subTest(expected=expected):
                self.clock.return_value += 60
                self.client.reset_mock()
                self.client.getresponse.side_effect = responses
                messages = self.render()
                self.assertIn(expected, messages)
                self.assertEqual(self.client.request.call_count, calls)

    def test_off_loopback_and_inactive_agent(self):
        self.page.session_state["ai_api_key"] = self.fixture
        self.rows.return_value = [{"strategy_kind": "macro", "state": "paused"}]
        self.assertIn("Waiting for the local macro worker", self.render())
        self.rows.return_value[0]["state"] = "active"
        with patch.object(connection, "BASE", "http://example.test:8766"):
            self.assertIn("127.0.0.1 Commander address", self.render())
        self.http.assert_not_called()
