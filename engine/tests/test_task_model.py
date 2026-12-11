"""Wire-level tool continuation checks; every model HTTP request is mocked."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from early_winter.workbench import chat, task_model as adapter
from early_winter.workbench.providers import PROVIDERS


TOOLS = [{"type": "function", "name": "search_knowledge", "description": "Search selected evidence.",
          "parameters": {"type": "object", "properties": {"query": {"type": "string"}},
                         "required": ["query"], "additionalProperties": False}, "strict": True}]
MESSAGES = [{"role": "system", "content": "Use the selected research tools."},
            {"role": "user", "content": "研究現金流的反例"}]
KEY = "test-task-key-not-a-real-key"


def response_call(arguments='{"query":"現金流"}', name="search_knowledge", reasoning=False):
    items = []
    if reasoning:
        items.append({"type": "reasoning", "id": "rs_1", "encrypted_content": "opaque-signed-value",
                      "summary": [{"type": "summary_text", "text": "private reasoning must not persist"}]})
    items.append({"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": name,
                  "arguments": arguments, "status": "completed"})
    return {"status": "completed", "output": items,
            "usage": {"input_tokens": 30, "output_tokens": 10, "total_tokens": 40,
                      "provider_metadata": "discard", "unsafe": KEY}}


def response_final(text="已取得相關資料。"):
    return {"status": "completed", "output": [{"type": "message", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text}]}]}


def chat_call():
    return {"choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": None,
            "tool_calls": [{"id": "call_1", "type": "function", "function": {
                "name": "search_knowledge", "arguments": '{"query":"現金流"}'}}]}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25}}


def chat_final():
    return {"choices": [{"finish_reason": "stop", "message": {"content": "已整理來源。"}}]}


class AdapterTests(unittest.TestCase):
    def call(self, data, provider="openai", messages=None, *, model=None):
        with patch.object(chat, "_post_json", return_value=data) as send:
            result = adapter.step(provider, model or PROVIDERS[provider].models[0], KEY,
                                  deepcopy(MESSAGES if messages is None else messages), deepcopy(TOOLS))
        self.assertEqual(send.call_count, 1)
        return result, send.call_args.args

    def test_openai_uses_stateless_responses_and_strict_functions(self):
        result, (endpoint, payload, headers) = self.call(response_call(reasoning=True))
        self.assertEqual(endpoint, "https://api.openai.com/v1/responses")
        self.assertEqual(headers, {"Authorization": "Bearer " + KEY})
        self.assertFalse(payload["store"])
        self.assertFalse(payload["parallel_tool_calls"])
        self.assertEqual(payload["include"], ["reasoning.encrypted_content"])
        self.assertEqual(payload["tools"], TOOLS)
        self.assertEqual(payload["input"], MESSAGES)
        self.assertEqual(result["kind"], "tool")
        self.assertEqual(result["arguments"], {"query": "現金流"})
        self.assertEqual(result["usage"], {"input_tokens": 30, "output_tokens": 10, "total_tokens": 40})
        self.assertNotIn(KEY, json.dumps(result))
        self.assertNotIn("private reasoning", json.dumps(result))

    def test_encrypted_reasoning_and_function_result_survive_next_step(self):
        first, _ = self.call(response_call(reasoning=True))
        messages = [*deepcopy(MESSAGES), adapter.assistant_message(first),
                    {"role": "tool", "tool_call_id": first["call_id"], "content": '{"source_id":"K1"}'}]
        final, (_, payload, _) = self.call(response_final(), messages=messages)
        replay = payload["input"]
        self.assertEqual(replay[2], {"type": "reasoning", "id": "rs_1", "summary": [],
                                     "encrypted_content": "opaque-signed-value"})
        self.assertEqual(replay[3]["call_id"], "call_1")
        self.assertEqual(replay[3]["id"], "fc_1")
        self.assertEqual(replay[4], {"type": "function_call_output", "call_id": "call_1", "output": '{"source_id":"K1"}'})
        self.assertEqual(final["kind"], "final")

    def test_responses_without_reasoning_can_call_tools(self):
        result, _ = self.call(response_call())
        self.assertEqual(result["name"], "search_knowledge")

    def test_missing_encrypted_reasoning_stops_instead_of_discarding_state(self):
        data = response_call(reasoning=True)
        del data["output"][0]["encrypted_content"]
        with self.assertRaises(adapter.TaskModelError) as error:
            self.call(data)
        self.assertEqual(error.exception.code, "continuation")
        self.assertEqual(error.exception.usage["total_tokens"], 40)

    def test_stateless_continuation_cannot_change_provider_model_or_call(self):
        first, _ = self.call(response_call(reasoning=True))
        for mutation in ("model", "call_id", "arguments"):
            with self.subTest(mutation=mutation):
                message = adapter.assistant_message(first)
                if mutation == "model":
                    message["provider_state"]["model"] = "gpt-other"
                elif mutation == "call_id":
                    message["provider_state"]["items"][-1]["call_id"] = "other_call"
                else:
                    message["provider_state"]["items"][-1]["arguments"] = '{"query":"altered"}'
                messages = [*MESSAGES, message, {"role": "tool", "tool_call_id": "call_1", "content": "result"}]
                with patch.object(chat, "_post_json") as send, self.assertRaises(adapter.TaskModelError):
                    adapter.step("openai", PROVIDERS["openai"].models[0], KEY, messages, TOOLS)
                send.assert_not_called()

    def test_bad_arguments_unknown_tools_and_multiple_calls_never_dispatch(self):
        for arguments in ('{"query":NaN}', '{"query":Infinity}', '{"query":"a","query":"b"}',
                          '["query"]', 'not json', '{"query":"' + "x" * 33000 + '"}'):
            with self.subTest(arguments=arguments[:35]), self.assertRaises(adapter.TaskModelError) as error:
                self.call(response_call(arguments=arguments))
            self.assertEqual(error.exception.code, "arguments")
        with self.assertRaises(adapter.TaskModelError) as error:
            self.call(response_call(name="run_shell"))
        self.assertEqual(error.exception.code, "unknown_tool")
        data = response_call()
        data["output"].append(deepcopy(data["output"][0]))
        with self.assertRaises(adapter.TaskModelError) as error:
            self.call(data)
        self.assertEqual(error.exception.code, "multiple_tools")

    def test_responses_truncation_refusal_and_hosted_tools_are_rejected(self):
        cases = [({"status": "incomplete", "output": []}, "truncated"),
                 ({"status": "completed", "output": [{"type": "web_search_call"}]}, "response_shape"),
                 ({"status": "completed", "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}]}, "refusal")]
        for data, code in cases:
            with self.subTest(code=code), self.assertRaises(adapter.TaskModelError) as error:
                self.call(data)
            self.assertEqual(error.exception.code, code)

    def test_compatible_providers_use_fixed_endpoint_and_native_calls(self):
        for provider in ("deepseek", "xai", "gemini", "openrouter"):
            with self.subTest(provider=provider):
                result, (endpoint, payload, _) = self.call(chat_call(), provider)
                self.assertEqual(endpoint, PROVIDERS[provider].endpoint)
                self.assertEqual(result["name"], "search_knowledge")
                self.assertFalse(payload["parallel_tool_calls"])
                self.assertNotIn("strict", payload["tools"][0]["function"])
                if provider == "deepseek":
                    self.assertEqual(payload["thinking"], {"type": "disabled"})
                if provider == "openrouter":
                    self.assertEqual(payload["reasoning"], {"enabled": False})
                messages = [*MESSAGES, adapter.assistant_message(result),
                            {"role": "tool", "tool_call_id": "call_1", "content": "retrieved"}]
                final, (_, followup, _) = self.call(chat_final(), provider, messages)
                self.assertEqual(followup["messages"][-1]["tool_call_id"], "call_1")
                self.assertEqual(final["kind"], "final")

    def test_gemini_opaque_signature_is_replayed_on_the_same_function(self):
        data = chat_call()
        data["choices"][0]["message"]["tool_calls"][0]["extra_content"] = {
            "google": {"thought_signature": "opaque-gemini-signature", "raw_thought": "discard"}}
        result, _ = self.call(data, "gemini")
        messages = [*MESSAGES, adapter.assistant_message(result),
                    {"role": "tool", "tool_call_id": "call_1", "content": "retrieved"}]
        _, (_, payload, _) = self.call(chat_final(), "gemini", messages)
        extra = payload["messages"][-2]["tool_calls"][0]["extra_content"]
        self.assertEqual(extra, {"google": {"thought_signature": "opaque-gemini-signature"}})
        self.assertNotIn("raw_thought", json.dumps(payload))

    def test_openrouter_preserves_only_encrypted_reasoning(self):
        data = chat_call()
        data["choices"][0]["message"]["reasoning_details"] = [
            {"type": "reasoning.text", "text": "raw thought"},
            {"type": "reasoning.encrypted", "data": "opaque", "format": "opaque-v1", "index": 0}]
        result, _ = self.call(data, "openrouter")
        self.assertNotIn("raw thought", json.dumps(result))
        messages = [*MESSAGES, adapter.assistant_message(result),
                    {"role": "tool", "tool_call_id": "call_1", "content": "retrieved"}]
        _, (_, payload, _) = self.call(chat_final(), "openrouter", messages)
        self.assertEqual(payload["messages"][-2]["reasoning_details"], [
            {"type": "reasoning.encrypted", "data": "opaque", "format": "opaque-v1", "index": 0}])

    def test_unexpected_deepseek_thinking_stops_without_persisting_it(self):
        data = chat_call()
        data["choices"][0]["message"]["reasoning_content"] = "private thought"
        with self.assertRaises(adapter.TaskModelError) as error:
            self.call(data, "deepseek")
        self.assertEqual(error.exception.code, "continuation")
        self.assertNotIn("private thought", str(error.exception))

    def test_router_that_requires_plaintext_thinking_is_not_silently_replayed(self):
        data = chat_call()
        data["choices"][0]["message"]["reasoning_details"] = [
            {"type": "reasoning.text", "text": "private thought", "signature": "signature"}]
        with self.assertRaises(adapter.TaskModelError) as error:
            self.call(data, "openrouter")
        self.assertEqual(error.exception.code, "continuation")
        self.assertNotIn("private thought", str(error.exception))

    def test_anthropic_native_tool_result_roundtrip(self):
        data = {"stop_reason": "tool_use", "content": [{"type": "text", "text": "先查來源。"},
                {"type": "tool_use", "id": "toolu_1", "name": "search_knowledge", "input": {"query": "現金流"}}]}
        result, (endpoint, payload, headers) = self.call(data, "anthropic")
        self.assertEqual(endpoint, PROVIDERS["anthropic"].endpoint)
        self.assertEqual(headers, {"x-api-key": KEY, "anthropic-version": "2023-06-01"})
        self.assertEqual(payload["system"], MESSAGES[0]["content"])
        self.assertTrue(payload["tool_choice"]["disable_parallel_tool_use"])
        self.assertEqual(payload["tools"][0]["input_schema"], TOOLS[0]["parameters"])
        messages = [*MESSAGES, adapter.assistant_message(result),
                    {"role": "tool", "tool_call_id": "toolu_1", "content": "retrieved"}]
        final, (_, followup, _) = self.call({"stop_reason": "end_turn", "content": [{"type": "text", "text": "完成。"}]},
                                           "anthropic", messages)
        self.assertEqual(followup["messages"][-2]["content"], [
            {"type": "tool_use", "id": "toolu_1", "name": "search_knowledge", "input": {"query": "現金流"}}])
        self.assertEqual(followup["messages"][-1], {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": "retrieved"}]})
        self.assertEqual(final["text"], "完成。")

    def test_truncated_compatible_and_anthropic_requests_cannot_execute_calls(self):
        data = chat_call()
        data["choices"][0]["finish_reason"] = "length"
        with self.assertRaises(adapter.TaskModelError) as error:
            self.call(data, "deepseek")
        self.assertEqual(error.exception.code, "truncated")
        with self.assertRaises(adapter.TaskModelError) as error:
            self.call({"stop_reason": "max_tokens", "content": []}, "anthropic")
        self.assertEqual(error.exception.code, "truncated")

    def test_claude_adaptive_models_replay_full_signed_turn_with_tool_results(self):
        blocks = [{"type": "thinking", "thinking": "", "signature": "opaque-signature"},
                  {"type": "redacted_thinking", "data": "encrypted"},
                  {"type": "text", "text": "Checking the source."},
                  {"type": "tool_use", "id": "toolu_1", "name": "search_knowledge", "input": {"query": "fact"}}]
        for model in chat.ANTHROPIC_ADAPTIVE_MODELS:
            with self.subTest(model=model):
                first, (_, payload, _) = self.call({"stop_reason": "tool_use", "content": blocks}, "anthropic", model=model)
                self.assertEqual(payload["thinking"], {"type": "adaptive", "display": "omitted"})
                history = [*MESSAGES, adapter.assistant_message(first), {"role": "tool", "tool_call_id": "toolu_1", "content": "ok"}]
                final, (_, replay, _) = self.call({"stop_reason": "end_turn", "content": [blocks[0], {"type": "text", "text": "Done."}]},
                                                  "anthropic", history, model=model)
                self.assertEqual(replay["messages"][-2]["content"], blocks)
                self.assertEqual(final["text"], "Done.")
                history[-2]["provider_state"]["blocks"][-1]["input"]["query"] = "changed"
                with patch.object(chat, "_post_json") as post, self.assertRaises(adapter.TaskModelError):
                    adapter.step("anthropic", model, KEY, history, TOOLS)
                post.assert_not_called()
        blocks[0]["thinking"] = "unexpected plaintext"
        with self.assertRaises(adapter.TaskModelError) as error:
            self.call({"stop_reason": "tool_use", "content": blocks}, "anthropic", model="claude-fable-5-2")
        self.assertEqual(error.exception.code, "continuation")

    def test_adaptive_structured_claude_requires_completed_valid_tool_answer(self):
        schema = {"type": "object", "properties": {"text": {"type": "string", "maxLength": 20}}, "required": ["text"]}
        answer = {"text": "Done."}
        native = {"stop_reason": "tool_use", "content": [{"type": "thinking", "thinking": "", "signature": "opaque"},
                  {"type": "tool_use", "id": "toolu_1", "name": "submit_investment_response", "input": answer}]}
        routed = chat_call()
        routed["choices"][0]["message"]["tool_calls"][0]["function"] = {
            "name": "submit_investment_response", "arguments": json.dumps(answer)}
        for provider, model, data in (("anthropic", "claude-sonnet-5-5", native), ("openrouter", "anthropic/claude-sonnet-5.5", routed)):
            with self.subTest(model=model), patch.object(chat, "_post_json", return_value=data) as send:
                result = chat.complete_chat(provider, model, KEY, MESSAGES[-1:], structured_schema=schema)
                choice = send.call_args.args[1]["tool_choice"]
                self.assertEqual(choice, {"type": "auto", "disable_parallel_tool_use": True} if provider == "anthropic" else "auto")
                self.assertEqual(result["structured"], answer)
        with patch.object(chat, "_post_json", return_value={**native, "stop_reason": "max_tokens"}), self.assertRaises(chat.ChatError):
            chat.complete_chat("anthropic", "claude-sonnet-5-5", KEY, MESSAGES[-1:], structured_schema=schema)

    def test_gemini_four_requires_opaque_signature_for_tools(self):
        for model in ("gemini-4-neon", "gemini-4-carbon", "gemini-4-argon", "gemini-4-hydrogen"):
            with self.subTest(model=model), self.assertRaises(adapter.TaskModelError) as error:
                self.call(chat_call(), "gemini", model=model)
            self.assertEqual(error.exception.code, "continuation")
            data = chat_call()
            signature = {"google": {"thought_signature": "opaque"}}
            data["choices"][0]["message"]["tool_calls"][0]["extra_content"] = signature
            result, (endpoint, _, _) = self.call(data, "gemini", model=model)
            self.assertEqual(endpoint, "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
            history = [*MESSAGES, adapter.assistant_message(result), {"role": "tool", "tool_call_id": "call_1", "content": "ok"}]
            _, (_, replay, _) = self.call(chat_final(), "gemini", history, model=model)
            self.assertEqual(replay["messages"][-2]["tool_calls"][0]["extra_content"], signature)

    def test_routed_adaptive_models_preserve_complete_opaque_sequence(self):
        data = chat_call()
        opaque = [{"type": "reasoning.text", "text": "", "signature": "signed", "index": 0},
                  {"type": "reasoning.encrypted", "data": "ciphertext", "index": 1, "id": None}]
        data["choices"][0]["message"]["reasoning_details"] = opaque
        for model in ("anthropic/claude-opus-5.5", "google/gemini-4-neon"):
            with self.subTest(model=model):
                result, (_, payload, _) = self.call(data, "openrouter", model=model)
                self.assertNotIn("reasoning", payload)
                history = [*MESSAGES, adapter.assistant_message(result), {"role": "tool", "tool_call_id": "call_1", "content": "ok"}]
                _, (_, replay, _) = self.call(chat_final(), "openrouter", history, model=model)
                self.assertEqual(replay["messages"][-2]["reasoning_details"], opaque)
        opaque[0]["text"] = "unexpected plaintext"
        with self.assertRaises(adapter.TaskModelError) as error:
            self.call(data, "openrouter", model="anthropic/claude-opus-5.5")
        self.assertEqual(error.exception.code, "continuation")

    def test_no_requests_for_unpaired_history_or_context_overflow(self):
        for messages in ([*MESSAGES, {"role": "tool", "tool_call_id": "unknown", "content": "fake"}],
                         [{"role": "user", "content": "x" * 49000}],
                         [{"role": "user", "content": KEY}]):
            with (self.subTest(messages=str(messages)[:80]), patch.object(chat, "_post_json") as send,
                  self.assertRaises(adapter.TaskModelError)):
                adapter.step("openai", PROVIDERS["openai"].models[0], KEY, messages, TOOLS)
            send.assert_not_called()

    def test_credential_echo_and_remote_errors_never_escape(self):
        with self.assertRaises(adapter.TaskModelError) as error:
            self.call(response_final("echo " + KEY))
        self.assertEqual(error.exception.code, "credential_content")
        self.assertNotIn(KEY, str(error.exception))
        with (patch.object(chat, "_post_json", side_effect=chat.ChatError("remote body " + KEY)) as send,
              self.assertRaises(adapter.TaskModelError) as error):
            adapter.step("openai", PROVIDERS["openai"].models[0], KEY, MESSAGES, TOOLS)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(error.exception.code, "provider_error")
        self.assertNotIn(KEY, str(error.exception))


if __name__ == "__main__":
    unittest.main()
