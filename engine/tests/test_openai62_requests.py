"""GPT-6.2 wire compatibility using local response fixtures."""
import base64
import hashlib
import json
import unittest
from unittest.mock import patch

from early_winter.workbench import chat, task_model


MODELS = ("gpt-6.2-sol", "gpt-6.2-astra")
MODEL_CASES = [(provider, model if provider == "openai" else f"openai/{model}")
               for provider in ("openai", "openrouter") for model in MODELS]
BASE_URLS = {"openai": "https://api.openai.com/v1", "openrouter": "https://openrouter.ai/api/v1"}
KEY = "fixture-credential-not-for-network"
MESSAGES = [{"role": "user", "content": "分析所附材料。"}]
SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "recommendations": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["text", "recommendations"],
    "additionalProperties": False,
}
TOOLS = [{
    "type": "function", "name": "read_evidence", "description": "Read selected evidence.",
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    "strict": True,
}]


def completion(text):
    return {"choices": [{"finish_reason": "stop", "message": {"content": text}}],
            "usage": {"prompt_tokens": 31, "completion_tokens": 14}}


def response_call(name, arguments, *, encrypted=False):
    output = []
    if encrypted:
        output.append({
            "type": "reasoning", "id": "rs_1", "encrypted_content": "opaque-signed-fixture",
            "summary": [],
        })
    output.append({
        "type": "function_call", "id": "fc_1", "call_id": "call_1", "status": "completed",
        "name": name, "arguments": json.dumps(arguments),
    })
    return {"status": "completed", "output": output}


def image():
    data = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a6uoAAAAASUVORK5CYII="
    )
    return {
        "id": "IMG-1", "data": data, "sha256": hashlib.sha256(data).hexdigest(),
        "media_type": "image/png", "width": 1, "height": 1, "filename": "pixel.png", "ordinal": 1,
    }


class OpenAI62Requests(unittest.TestCase):
    def test_plain_chat_supports_both_new_ids_and_images(self):
        for provider, model in MODEL_CASES:
            with self.subTest(provider=provider, model=model), patch.object(
                chat, "_post_json", return_value=completion("圖表回答"),
            ) as send:
                result = chat.complete_chat(provider, model, KEY, MESSAGES, images=[image()])
                endpoint, payload, headers = send.call_args.args
                self.assertEqual(endpoint, BASE_URLS[provider] + "/chat/completions")
                self.assertEqual(payload["model"], model)
                if provider == "openai":
                    self.assertEqual(payload["reasoning_effort"], "low")
                    self.assertEqual(payload["max_completion_tokens"], chat.MAX_OUTPUT_TOKENS)
                    self.assertNotIn("max_tokens", payload)
                else:
                    self.assertEqual(payload["reasoning"], {"effort": "low", "exclude": True})
                    self.assertEqual(payload["max_tokens"], chat.MAX_OUTPUT_TOKENS)
                    self.assertNotIn("reasoning_effort", payload)
                self.assertTrue(set(payload).isdisjoint({"tools", "temperature", "top_p", "logprobs"}))
                blocks = payload["messages"][-1]["content"]
                self.assertEqual(blocks[0], {"type": "text", "text": MESSAGES[0]["content"]})
                self.assertTrue(blocks[-1]["image_url"]["url"].startswith("data:image/png;base64,"))
                self.assertEqual(headers, {"Authorization": f"Bearer {KEY}"})
                self.assertEqual(result["text"], "圖表回答")
                self.assertEqual(result["usage"]["completion_tokens"], 14)
                self.assertNotIn(KEY, json.dumps(payload))

    def test_structured_vision_chat_uses_responses_and_validates_tool_output(self):
        expected = {"text": "已核對來源。", "recommendations": []}
        provider_response = response_call("submit_investment_response", expected)
        for provider, model in MODEL_CASES:
            with self.subTest(provider=provider, model=model), patch.object(
                chat, "_post_json", return_value=provider_response,
            ) as send:
                result = chat.complete_chat(
                    provider, model, KEY, MESSAGES, images=[image()],
                    structured_schema=SCHEMA, structured_context={},
                )
                endpoint, payload, _ = send.call_args.args
                self.assertEqual(endpoint, BASE_URLS[provider] + "/responses")
                self.assertEqual(payload["model"], model)
                self.assertEqual(payload["reasoning"], {"effort": "low"})
                self.assertFalse(payload["store"])
                self.assertEqual(payload["tools"][0]["parameters"], SCHEMA)
                self.assertTrue(payload["tools"][0]["strict"])
                self.assertEqual(payload["tool_choice"]["name"], "submit_investment_response")
                self.assertTrue(set(payload).isdisjoint({"messages", "temperature", "reasoning_effort", "max_tokens"}))
                self.assertEqual("include" in payload, provider == "openai")
                blocks = payload["input"][-1]["content"]
                self.assertEqual(blocks[0], {"type": "input_text", "text": MESSAGES[0]["content"]})
                self.assertTrue(blocks[-1]["image_url"].startswith("data:image/png;base64,"))
                self.assertEqual(result["structured"], expected)

    def test_research_tool_roundtrip_retains_encrypted_continuation(self):
        final_response = {"status": "completed", "output": [
            {"type": "message", "role": "assistant", "status": "completed",
             "content": [{"type": "output_text", "text": "已讀取資料。"}]},
        ]}
        for provider, model in MODEL_CASES:
            first_response = response_call("read_evidence", {}, encrypted=True)
            with self.subTest(provider=provider, model=model), patch.object(
                chat, "_post_json", side_effect=[first_response, final_response],
            ) as send:
                decision = task_model.step(provider, model, KEY, MESSAGES, TOOLS)
                self.assertEqual(decision["continuation"]["provider"], provider)
                continuation = [*MESSAGES, task_model.assistant_message(decision), {
                    "role": "tool", "tool_call_id": decision["call_id"], "content": "來源 Q1",
                }]
                result = task_model.step(provider, model, KEY, continuation, TOOLS)
                for call in send.call_args_list:
                    endpoint, payload, _ = call.args
                    self.assertEqual(endpoint, BASE_URLS[provider] + "/responses")
                    self.assertEqual(payload["model"], model)
                    self.assertEqual(payload["reasoning"], {"effort": "low"})
                    self.assertEqual(payload["max_output_tokens"], task_model.MAX_OUTPUT_TOKENS)
                    if provider == "openai":
                        self.assertEqual(payload["include"], ["reasoning.encrypted_content"])
                    else:
                        self.assertNotIn("include", payload)
                    self.assertFalse(payload["parallel_tool_calls"])
                    self.assertFalse(payload["store"])
                replay = send.call_args.args[1]["input"]
                self.assertEqual(replay[-3]["encrypted_content"], "opaque-signed-fixture")
                self.assertEqual(replay[-2]["call_id"], "call_1")
                self.assertEqual(replay[-1], {
                    "type": "function_call_output", "call_id": "call_1", "output": "來源 Q1",
                })
                self.assertEqual(result["text"], "已讀取資料。")

    def test_existing_native_chat_payload_retains_its_defaults(self):
        with patch.object(chat, "_post_json", return_value=completion("既有回答")) as send:
            chat.complete_chat("openai", "gpt-6.1-sol", KEY, MESSAGES)
        self.assertNotIn("reasoning_effort", send.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
