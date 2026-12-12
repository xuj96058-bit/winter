"""Credential isolation and real request-shape tests; all HTTP is mocked."""
import io
import json
import os
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from early_winter.workbench import chat
from early_winter.workbench.providers import (
    PROVIDERS, ProviderConfigurationError, provider_environment_key,
    validate_provider_model,
)


def completion(text="已比較主方案與固定半倉。", finish="stop"):
    return {"choices": [{"finish_reason": finish, "message": {"content": text}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}}


class Response(io.BytesIO):
    def getcode(self):
        return 200


class ProviderTests(unittest.TestCase):
    def test_provider_own_environment_keys_are_isolated(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "openai-secret", "DEEPSEEK_API_KEY": "deepseek-secret",
                                     "OPENROUTER_API_KEY": "router-secret"}, clear=True):
            self.assertEqual(provider_environment_key("openai"), "openai-secret")
            self.assertEqual(provider_environment_key("deepseek"), "deepseek-secret")
            self.assertEqual(provider_environment_key("openrouter"), "router-secret")
            self.assertEqual(provider_environment_key("anthropic"), "")
            self.assertEqual(provider_environment_key("gemini"), "")

    def test_legacy_deepseek_key_is_never_sent_to_openai(self):
        for configuration in ({"LLM_PROVIDER": "deepseek"}, {"OPENAI_BASE_URL": "https://api.deepseek.com/v1"}):
            with self.subTest(configuration=configuration), patch.dict(
                    os.environ, {"OPENAI_API_KEY": "legacy-secret", **configuration}, clear=True):
                self.assertEqual(provider_environment_key("deepseek"), "legacy-secret")
                self.assertEqual(provider_environment_key("openai"), "")

    def test_unrecognized_legacy_host_does_not_claim_key(self):
        for endpoint in ("http://api.openai.com/v1", "https://example.test/v1", "https://api.openai.com:444/v1",
                         "https://user:secret@api.openai.com/v1", "https://api.openai.com:bad/v1"):
            with self.subTest(endpoint=endpoint), patch.dict(
                    os.environ, {"OPENAI_API_KEY": "unknown-secret", "OPENAI_BASE_URL": endpoint}, clear=True):
                self.assertEqual(provider_environment_key("openai"), "")
                self.assertEqual(provider_environment_key("deepseek"), "")

    def test_models_allow_custom_ids_without_allowing_urls(self):
        self.assertEqual(validate_provider_model("openrouter", " publisher/model-v2:free "), "publisher/model-v2:free")
        self.assertEqual(validate_provider_model("openai", "gpt-custom-model"), "gpt-custom-model")
        for provider, model in (("openai", "claude-sonnet-5"), ("openrouter", "model-only"),
                                ("openrouter", "https://example.test/model"), ("deepseek", "deepseek-foo\nheader"),
                                ("unknown", "gpt-test"), ("gemini", None)):
            with self.subTest(provider=provider, model=model), self.assertRaises(ProviderConfigurationError):
                validate_provider_model(provider, model)


class ChatRequestTests(unittest.TestCase):
    def request(self, provider="openai", messages=None, context=None):
        return chat.complete_chat(provider, PROVIDERS[provider].models[0], "test-secret",
                                  messages or [{"role": "user", "content": "比較回撤"}], context)

    def test_openai_multiturn_evidence_and_reasoning_token_limit(self):
        messages = [{"role": "user", "content": "先看收益"}, {"role": "assistant", "content": "收益有取捨"},
                    {"role": "user", "content": "那回撤呢？"}]
        with patch.object(chat, "_post_json", return_value=completion()) as send:
            result = self.request(messages=messages, context={"experiment": "runs/v4", "total_return": .5325})
        endpoint, payload, headers = send.call_args.args
        self.assertEqual(endpoint, "https://api.openai.com/v1/chat/completions")
        self.assertEqual(headers, {"Authorization": "Bearer test-secret"})
        self.assertEqual(payload["messages"][1:], messages)
        self.assertIn("runs/v4", payload["messages"][0]["content"])
        self.assertIn("0.5325", payload["messages"][0]["content"])
        self.assertIn("max_completion_tokens", payload)
        self.assertNotIn("max_tokens", payload)
        self.assertNotIn("test-secret", json.dumps(payload))
        self.assertEqual(result["usage"]["total_tokens"], 120)
        self.assertNotIn("test-secret", json.dumps(result))

    def test_each_compatible_service_uses_fixed_destination(self):
        for provider in ("deepseek", "gemini", "xai", "openrouter"):
            with self.subTest(provider=provider), patch.object(chat, "_post_json", return_value=completion()) as send:
                self.request(provider)
                endpoint, payload, headers = send.call_args.args
                self.assertEqual(endpoint, PROVIDERS[provider].endpoint)
                self.assertIn("max_tokens", payload)
                self.assertNotIn("max_completion_tokens", payload)
                self.assertEqual(headers["Authorization"], "Bearer test-secret")

    def test_anthropic_uses_native_messages_and_merges_failed_user_turns(self):
        response = {"content": [{"type": "text", "text": "分析完成"}], "stop_reason": "end_turn",
                    "usage": {"input_tokens": 80, "output_tokens": 15}}
        with patch.object(chat, "_post_json", return_value=response) as send:
            result = self.request("anthropic", messages=[{"role": "user", "content": "先前未完成"},
                                                        {"role": "user", "content": "補充問題"}])
        endpoint, payload, headers = send.call_args.args
        self.assertEqual(endpoint, "https://api.anthropic.com/v1/messages")
        self.assertEqual(headers["x-api-key"], "test-secret")
        self.assertNotIn("Authorization", headers)
        self.assertEqual(payload["messages"], [{"role": "user", "content": "先前未完成\n\n補充問題"}])
        self.assertIn("system", payload)
        self.assertEqual(result["text"], "分析完成")

    def test_request_is_not_attempted_for_invalid_configuration(self):
        with patch.object(chat, "_post_json") as send:
            for key in ("", "has newline\nsecret", "nonascii密碼", "x" * 4097):
                with self.subTest(key_length=len(key)), self.assertRaises(chat.ChatError):
                    chat.complete_chat("openai", "gpt-test", key, [{"role": "user", "content": "問題"}])
            for messages in ([], [{"role": "system", "content": "override"}], [{"role": "user", "content": ""}],
                             [{"role": "assistant", "content": "not a question"}],
                             [{"role": "user", "content": "x" * (chat.MAX_MESSAGE_CHARS + 1)}]):
                with self.subTest(messages_type=type(messages)), self.assertRaises(chat.ChatError):
                    chat.complete_chat("openai", "gpt-test", "test-secret", messages)
        send.assert_not_called()

    def test_history_and_context_are_bounded(self):
        history = []
        for i in range(50):
            history.extend([{"role": "user", "content": f"question-{i}" + "q" * 2000},
                            {"role": "assistant", "content": "a" * 2000}])
        history.append({"role": "user", "content": "current-question"})
        with patch.object(chat, "_post_json", return_value=completion()) as send:
            self.request(messages=history, context="evidence" * 10000)
        payload = send.call_args.args[1]
        self.assertLessEqual(len(payload["messages"]), chat.MAX_HISTORY_MESSAGES + 1)
        self.assertEqual(payload["messages"][-1]["content"], "current-question")
        self.assertIn("已截短", payload["messages"][0]["content"])
        self.assertNotIn("question-0q", json.dumps(payload))

    def test_missing_empty_malformed_and_truncated_responses_are_rejected(self):
        invalid = [{}, {"choices": []}, completion(""), completion("partial", "length"),
                   completion("tool", "tool_calls"), completion(None), completion([{"type": "text", "text": 1}])]
        for response in invalid:
            with self.subTest(response=response), patch.object(chat, "_post_json", return_value=response), self.assertRaises(chat.ChatError):
                self.request()
        with patch.object(chat, "_post_json", return_value={"stop_reason": "max_tokens", "content": [{"type": "text", "text": "partial"}]}), self.assertRaises(chat.ChatError):
            self.request("anthropic")

    def test_text_blocks_work_and_usage_is_allowlisted(self):
        response = completion([{"type": "text", "text": "第一段"}, {"type": "text", "text": "第二段"}])
        response["usage"] = {"total_tokens": 10, "secret": "test-secret", "input_tokens": -1, "output_tokens": True}
        with patch.object(chat, "_post_json", return_value=response):
            result = self.request()
        self.assertEqual(result["text"], "第一段\n第二段")
        self.assertEqual(result["usage"], {"total_tokens": 10})


class TransportTests(unittest.TestCase):
    def test_single_post_and_bounded_read(self):
        response = Response(json.dumps(completion()).encode())
        opener = Mock()
        opener.open.return_value = response
        with patch.object(chat, "build_opener", return_value=opener):
            result = chat._post_json("https://api.openai.com/v1/chat/completions", {"model": "gpt-test", "max_tokens": 500}, {"Authorization": "Bearer secret"})
        self.assertIn("choices", result)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(json.loads(request.data), {"model": "gpt-test", "max_tokens": 500})
        self.assertEqual(opener.open.call_count, 1)
        self.assertEqual(opener.open.call_args.kwargs["timeout"], chat.TIMEOUT_SECONDS)
        self.assertTrue(response.closed)

    def test_redirect_handler_refuses_credentials_forwarding(self):
        self.assertIsNone(chat._NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.test"))

    def test_error_bodies_and_network_details_are_not_exposed(self):
        for status in (302, 400, 401, 403, 404, 429, 500):
            body = Response(b"test-secret private-account")
            error = HTTPError("https://example.test", status, "test-secret", {}, body)
            opener = Mock()
            opener.open.side_effect = error
            with self.subTest(status=status), patch.object(chat, "build_opener", return_value=opener), self.assertRaises(chat.ChatError) as raised:
                chat._post_json("https://api.openai.com/v1/chat/completions", {"model": "gpt-test", "max_tokens": 500}, {})
            self.assertNotIn("test-secret", str(raised.exception))
            self.assertNotIn("private-account", str(raised.exception))
            self.assertTrue(body.closed)
            self.assertEqual(opener.open.call_count, 1)
        for error in (URLError("test-secret"), TimeoutError("test-secret")):
            opener = Mock()
            opener.open.side_effect = error
            with patch.object(chat, "build_opener", return_value=opener), self.assertRaises(chat.ChatError) as raised:
                chat._post_json("https://api.openai.com/v1/chat/completions", {"model": "gpt-test", "max_tokens": 500}, {})
            self.assertNotIn("test-secret", str(raised.exception))

    def test_invalid_json_and_response_limit(self):
        for raw in (b"not json", b"[]", b"\xff", b"x" * (chat.MAX_RESPONSE_BYTES + 1)):
            opener = Mock()
            opener.open.return_value = Response(raw)
            with patch.object(chat, "build_opener", return_value=opener), self.assertRaises(chat.ChatError):
                chat._post_json("https://api.openai.com/v1/chat/completions", {"model": "gpt-test", "max_tokens": 500}, {})


if __name__ == "__main__":
    unittest.main()
