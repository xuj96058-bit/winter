"""One bounded model decision for the research-task executor.

This adapter never executes tools, reads credentials, retries a request, or logs
provider bodies. OpenAI uses stateless Responses with encrypted reasoning replay;
other providers retain their native tool protocols. Only opaque continuation
metadata is retained, never a model's raw reasoning text.
"""
from __future__ import annotations

from copy import deepcopy
import json
import re

from . import chat
from .providers import get_provider, validate_provider_model


SUPPORTED_PROVIDERS = frozenset({"openai", "deepseek", "xai", "anthropic", "gemini", "openrouter"})
MAX_OUTPUT_TOKENS = 4096
MAX_REQUEST_CHARS = 180000
MAX_TEXT_CHARS = 48000
MAX_ARGUMENT_CHARS = 32000
MAX_CONTINUATION_CHARS = 100000
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_ERRORS = {
    "configuration": "研究模型設定無效；請檢查服務商、模型與 API Key。",
    "request_shape": "研究對話或工具規格無效，未發送模型請求。",
    "context_limit": "研究上下文已達本次上限，請縮小任務範圍。",
    "provider_error": "研究模型請求未完成；請檢查連線、額度及模型工具支援。本次沒有自動重試。",
    "response_shape": "模型回覆不符合研究工具協議，未執行任何工具。",
    "truncated": "模型回覆達到上限或尚未完成，未執行不完整的工具要求。",
    "refusal": "模型未接受本次研究要求，未執行任何工具。",
    "multiple_tools": "模型同時提出多個工具要求；本次任務只接受逐步執行，未執行這批要求。",
    "unknown_tool": "模型要求了本任務未提供的工具，未執行此要求。",
    "arguments": "模型工具參數不是有效且有界的 JSON 物件，未執行此要求。",
    "continuation": "模型的工具接續資料不完整或與目前模型不符；未重送先前請求。",
    "credential_content": "研究內容含連線憑證，已停止處理，未保存或執行該內容。",
}


class TaskModelError(chat.ChatError):
    """A fixed public error and numeric usage only; never a remote exception."""

    def __init__(self, code="response_shape", *, usage=None):
        self.code = code if code in _ERRORS else "response_shape"
        self.usage = dict(usage or {})
        super().__init__(_ERRORS[self.code])


def _dump(value, code="request_shape"):
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (ValueError, TypeError, RecursionError):
        raise TaskModelError(code) from None


def _string(value, limit, code="response_shape", *, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise TaskModelError(code)
    return value


def _id(value, code="response_shape"):
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise TaskModelError(code)
    return value


def _unique_pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate key")
        value[key] = item
    return value


def _bad_constant(_):
    raise ValueError("non-finite value")


def _arguments(value):
    if isinstance(value, str):
        if len(value) > MAX_ARGUMENT_CHARS:
            raise TaskModelError("arguments")
        try:
            value = json.loads(value, object_pairs_hook=_unique_pairs, parse_constant=_bad_constant)
        except (ValueError, TypeError, RecursionError):
            raise TaskModelError("arguments") from None
    if not isinstance(value, dict) or len(_dump(value, "arguments")) > MAX_ARGUMENT_CHARS:
        raise TaskModelError("arguments")
    return deepcopy(value)


def _definitions(definitions):
    if not isinstance(definitions, list) or not 1 <= len(definitions) <= 24:
        raise TaskModelError("request_shape")
    clean, names = [], set()
    for item in definitions:
        if not isinstance(item, dict) or item.get("type") != "function":
            raise TaskModelError("request_shape")
        name = item.get("name")
        if not isinstance(name, str) or not _NAME.fullmatch(name) or name in names:
            raise TaskModelError("request_shape")
        parameters = item.get("parameters")
        if not isinstance(parameters, dict) or parameters.get("type") != "object":
            raise TaskModelError("request_shape")
        description = _string(item.get("description"), 6000, "request_shape")
        names.add(name)
        clean.append({"type": "function", "name": name, "description": description,
                      "parameters": deepcopy(parameters), "strict": True})
    _dump(clean)
    return clean, names


def _messages(messages):
    if not isinstance(messages, list) or not 1 <= len(messages) <= 100:
        raise TaskModelError("request_shape")
    clean, pending, seen = [], None, set()
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in {"system", "user", "assistant", "tool"}:
            raise TaskModelError("request_shape")
        role = message["role"]
        content = message.get("content", "")
        if content is None and role == "assistant":
            content = ""
        content = _string(content, MAX_TEXT_CHARS, "request_shape", empty=role == "assistant")
        item = {"role": role, "content": content}
        if pending is not None and role != "tool":
            raise TaskModelError("request_shape")
        if role == "tool":
            if pending is None or message.get("tool_call_id") != pending:
                raise TaskModelError("request_shape")
            item["tool_call_id"], pending = pending, None
        calls = message.get("tool_calls")
        if calls is not None:
            if role != "assistant" or not isinstance(calls, list) or len(calls) != 1:
                raise TaskModelError("request_shape")
            call = calls[0]
            if not isinstance(call, dict) or call.get("type") != "function" or not isinstance(call.get("function"), dict):
                raise TaskModelError("request_shape")
            identifier = _id(call.get("id"), "request_shape")
            function = call["function"]
            if identifier in seen or not isinstance(function.get("name"), str) or not _NAME.fullmatch(function["name"]):
                raise TaskModelError("request_shape")
            arguments = _arguments(function.get("arguments"))
            item["tool_calls"] = [{"id": identifier, "type": "function", "function": {
                "name": function["name"], "arguments": _dump(arguments)}}]
            pending = identifier
            seen.add(identifier)
        if message.get("provider_state") is not None:
            if role != "assistant" or not isinstance(message["provider_state"], dict):
                raise TaskModelError("continuation")
            if len(_dump(message["provider_state"])) > MAX_CONTINUATION_CHARS:
                raise TaskModelError("context_limit")
            item["provider_state"] = deepcopy(message["provider_state"])
        clean.append(item)
    if pending is not None or clean[-1]["role"] not in {"user", "tool"}:
        raise TaskModelError("request_shape")
    return clean


def _state(message, provider, model):
    state = message.get("provider_state")
    if state is not None and (state.get("provider") != provider or state.get("model") != model):
        raise TaskModelError("continuation")
    return state


def _reasoning(item):
    """Retain encrypted protocol data only, discarding summaries/raw reasoning."""
    encrypted = _string(item.get("encrypted_content"), MAX_CONTINUATION_CHARS, "continuation")
    return {"type": "reasoning", "id": _id(item.get("id"), "continuation"),
            "summary": [], "encrypted_content": encrypted}


def _responses_input(messages, model, *, provider_id="openai"):
    result = []
    for message in messages:
        role = message["role"]
        state = _state(message, provider_id, model)
        if role == "tool":
            result.append({"type": "function_call_output", "call_id": message["tool_call_id"], "output": message["content"]})
        elif role == "assistant" and message.get("tool_calls"):
            call = message["tool_calls"][0]
            expected = {"type": "function_call", "call_id": call["id"],
                        "name": call["function"]["name"], "arguments": call["function"]["arguments"]}
            if state is None:
                result.append(expected)
                continue
            items = state.get("items")
            if not isinstance(items, list) or not 1 <= len(items) <= 12:
                raise TaskModelError("continuation")
            calls = 0
            for item in items:
                if not isinstance(item, dict):
                    raise TaskModelError("continuation")
                if item.get("type") == "reasoning":
                    result.append(_reasoning(item))
                elif item.get("type") == "function_call":
                    if (item.get("call_id") != expected["call_id"] or item.get("name") != expected["name"]
                            or _arguments(item.get("arguments")) != _arguments(expected["arguments"])):
                        raise TaskModelError("continuation")
                    saved = dict(expected)
                    if item.get("id"):
                        saved["id"] = _id(item["id"], "continuation")
                    result.append(saved)
                    calls += 1
                else:
                    raise TaskModelError("continuation")
            if calls != 1:
                raise TaskModelError("continuation")
        else:
            result.append({"role": role, "content": message["content"]})
    return result


def _signature(value):
    if not isinstance(value, dict) or not isinstance(value.get("google"), dict):
        return None
    signature = value["google"].get("thought_signature")
    if signature is None:
        return None
    return {"google": {"thought_signature": _string(signature, 50000, "continuation")}}


def _compatible_messages(messages, provider, model):
    result = []
    for message in messages:
        state = _state(message, provider, model)
        row = {key: deepcopy(value) for key, value in message.items() if key != "provider_state"}
        if state is not None:
            if state.get("signature") is not None:
                if not row.get("tool_calls"):
                    raise TaskModelError("continuation")
                signature = _signature(state["signature"])
                if signature is None:
                    raise TaskModelError("continuation")
                row["tool_calls"][0]["extra_content"] = signature
            if state.get("encrypted_reasoning"):
                details = state["encrypted_reasoning"]
                if not isinstance(details, list) or len(details) > 8:
                    raise TaskModelError("continuation")
                row["reasoning_details"] = [_encrypted_detail(value) for value in details]
            if "opaque_details" in state:
                row["reasoning_details"] = _routed_opaque_details(state["opaque_details"])
        result.append(row)
    return result


def _encrypted_detail(item):
    if not isinstance(item, dict) or item.get("type") != "reasoning.encrypted":
        raise TaskModelError("continuation")
    result = {"type": "reasoning.encrypted", "data": _string(item.get("data"), 50000, "continuation")}
    for key in ("id", "format"):
        if item.get(key) is not None:
            result[key] = _string(item[key], 200, "continuation")
    if type(item.get("index")) is int and 0 <= item["index"] <= 100:
        result["index"] = item["index"]
    return result


def _routed_adaptive(model):
    return chat.routed_adaptive_claude(model) or model.startswith("google/gemini-4-")


def _routed_opaque_details(details):
    """OpenRouter requires the entire ordered signature/encrypted sequence on replay."""
    if not isinstance(details, list) or len(details) > 32:
        raise TaskModelError("continuation")
    for item in details:
        if not isinstance(item, dict):
            raise TaskModelError("continuation")
        allowed = {"type", "format", "index", "id"}
        if item.get("type") == "reasoning.encrypted":
            allowed.add("data")
            _string(item.get("data"), MAX_CONTINUATION_CHARS, "continuation")
        elif item.get("type") == "reasoning.text" and item.get("text") == "":
            allowed.update(("text", "signature"))
            _string(item.get("signature"), MAX_CONTINUATION_CHARS, "continuation")
        else:
            raise TaskModelError("continuation")
        if item.keys() - allowed:
            raise TaskModelError("continuation")
        for key in ("format", "id"):
            if item.get(key) is not None:
                _string(item[key], 200, "continuation")
        if item.get("index") is not None and type(item["index"]) is not int:
            raise TaskModelError("continuation")
    return deepcopy(details)


def _anthropic_messages(messages, model):
    system, result = [], []
    for message in messages:
        state = _state(message, "anthropic", model)
        role = message["role"]
        if role == "system":
            if result:
                raise TaskModelError("request_shape")
            system.append(message["content"])
            continue
        blocks = []
        if state is not None:
            if model not in chat.ANTHROPIC_ADAPTIVE_MODELS or not message.get("tool_calls"):
                raise TaskModelError("continuation")
            call = message["tool_calls"][0]
            blocks = state.get("blocks")
            saved = _anthropic_result({"content": blocks, "stop_reason": "tool_use"}, {call["function"]["name"]}, model)
            if saved["call_id"] != call["id"] or saved["arguments"] != _arguments(call["function"]["arguments"]):
                raise TaskModelError("continuation")
        elif role == "tool":
            role = "user"
            blocks.append({"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": message["content"]})
        else:
            if message["content"]:
                blocks.append({"type": "text", "text": message["content"]})
            for call in message.get("tool_calls", []):
                blocks.append({"type": "tool_use", "id": call["id"], "name": call["function"]["name"],
                               "input": _arguments(call["function"]["arguments"])})
        if not blocks:
            raise TaskModelError("request_shape")
        if result and result[-1]["role"] == role:
            result[-1]["content"].extend(blocks)
        else:
            result.append({"role": role, "content": blocks})
    return "\n\n".join(system), result


def _tool_result(name, arguments, identifier, names):
    if not isinstance(name, str) or name not in names:
        raise TaskModelError("unknown_tool")
    return {"kind": "tool", "name": name, "arguments": _arguments(arguments), "call_id": _id(identifier)}


def _responses_result(data, names, model, *, provider_id="openai"):
    if data.get("status") == "incomplete":
        raise TaskModelError("truncated")
    if data.get("status") != "completed" or data.get("error") or data.get("incomplete_details"):
        raise TaskModelError("response_shape")
    output = data.get("output")
    if not isinstance(output, list) or not 1 <= len(output) <= 12:
        raise TaskModelError("response_shape")
    calls, texts, items, missing_reasoning = [], [], [], False
    for item in output:
        if not isinstance(item, dict):
            raise TaskModelError("response_shape")
        kind = item.get("type")
        if item.get("status") in {"incomplete", "in_progress"}:
            raise TaskModelError("truncated")
        if kind == "function_call":
            call = _tool_result(item.get("name"), item.get("arguments"), item.get("call_id"), names)
            calls.append(call)
            saved = {"type": "function_call", "name": call["name"], "call_id": call["call_id"],
                     "arguments": _dump(call["arguments"])}
            if item.get("id"):
                saved["id"] = _id(item["id"])
            items.append(saved)
        elif kind == "reasoning":
            if item.get("encrypted_content"):
                items.append(_reasoning(item))
            else:
                missing_reasoning = True
        elif kind == "message":
            blocks = item.get("content")
            if not isinstance(blocks, list):
                raise TaskModelError("response_shape")
            for block in blocks:
                if not isinstance(block, dict):
                    raise TaskModelError("response_shape")
                if block.get("type") == "refusal":
                    raise TaskModelError("refusal")
                if block.get("type") != "output_text":
                    raise TaskModelError("response_shape")
                texts.append(_string(block.get("text"), MAX_TEXT_CHARS))
        else:
            raise TaskModelError("response_shape")
    if len(calls) > 1:
        raise TaskModelError("multiple_tools")
    if calls:
        if missing_reasoning:
            raise TaskModelError("continuation")
        result = calls[0]
        result["continuation"] = {"provider": provider_id, "model": model, "items": items}
        return result
    return {"kind": "final", "text": _string("\n".join(texts), MAX_TEXT_CHARS)}


def _compatible_result(data, names, provider, model):
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise TaskModelError("response_shape")
    choice = choices[0]
    finish, message = choice.get("finish_reason"), choice.get("message")
    if finish == "length":
        raise TaskModelError("truncated")
    if finish == "content_filter":
        raise TaskModelError("refusal")
    if not isinstance(message, dict) or finish not in {"stop", "tool_calls"}:
        raise TaskModelError("response_shape")
    if message.get("refusal"):
        raise TaskModelError("refusal")
    calls = message.get("tool_calls") or []
    if not isinstance(calls, list):
        raise TaskModelError("response_shape")
    if len(calls) > 1:
        raise TaskModelError("multiple_tools")
    if calls:
        if finish != "tool_calls":
            raise TaskModelError("response_shape")
        call = calls[0]
        if not isinstance(call, dict) or call.get("type") != "function" or not isinstance(call.get("function"), dict):
            raise TaskModelError("response_shape")
        function = call["function"]
        result = _tool_result(function.get("name"), function.get("arguments"), call.get("id"), names)
        state = {"provider": provider, "model": model}
        signature = _signature(call.get("extra_content"))
        if signature is not None:
            state["signature"] = signature
        elif provider == "gemini" and model.startswith("gemini-4-"):
            raise TaskModelError("continuation")
        details = message.get("reasoning_details") or []
        if not isinstance(details, list) or len(details) > 32:
            raise TaskModelError("response_shape")
        if provider == "openrouter" and _routed_adaptive(model):
            if message.get("reasoning") or message.get("reasoning_content"):
                raise TaskModelError("continuation")
            if details:
                state["opaque_details"] = _routed_opaque_details(details)
            elif model.startswith("google/gemini-4-") and signature is None:
                raise TaskModelError("continuation")
        else:
            encrypted = [_encrypted_detail(item) for item in details
                         if isinstance(item, dict) and item.get("type") == "reasoning.encrypted"]
            if encrypted:
                state["encrypted_reasoning"] = encrypted
        # DeepSeek's task protocol deliberately requests non-thinking mode.
        # A thinking response cannot safely continue without persisting its raw
        # reasoning_content, so stop instead of losing required protocol state.
        if provider == "deepseek" and message.get("reasoning_content"):
            raise TaskModelError("continuation")
        if provider == "openrouter" and not state.get("encrypted_reasoning") and (
                message.get("reasoning") or message.get("reasoning_content") or any(
                    isinstance(item, dict) and item.get("type") == "reasoning.text" and item.get("text")
                    for item in details)):
            # Some routed models cannot disable thinking. Their tool protocol
            # requires raw reasoning replay, which this managed transcript does
            # not retain; stop before the requested tool is executed.
            raise TaskModelError("continuation")
        if len(state) > 2:
            result["continuation"] = state
        return result
    if finish != "stop":
        raise TaskModelError("response_shape")
    return {"kind": "final", "text": _string(message.get("content"), MAX_TEXT_CHARS)}


def _anthropic_result(data, names, model):
    finish = data.get("stop_reason")
    if finish in {"max_tokens", "pause_turn", "model_context_window_exceeded"}:
        raise TaskModelError("truncated")
    if finish == "refusal":
        raise TaskModelError("refusal")
    if finish not in {"end_turn", "stop_sequence", "tool_use"}:
        raise TaskModelError("response_shape")
    blocks = data.get("content")
    if not isinstance(blocks, list):
        raise TaskModelError("response_shape")
    calls, texts = [], []
    for block in blocks:
        if not isinstance(block, dict):
            raise TaskModelError("response_shape")
        if block.get("type") == "tool_use":
            calls.append(_tool_result(block.get("name"), block.get("input"), block.get("id"), names))
        elif block.get("type") == "text":
            texts.append(_string(block.get("text"), MAX_TEXT_CHARS))
        elif block.get("type") in {"thinking", "redacted_thinking"}:
            if model not in chat.ANTHROPIC_ADAPTIVE_MODELS:
                raise TaskModelError("continuation")
            if block["type"] == "thinking":
                if set(block) != {"type", "thinking", "signature"} or block["thinking"] != "":
                    raise TaskModelError("continuation")
                _string(block["signature"], MAX_CONTINUATION_CHARS, "continuation")
            else:
                if set(block) != {"type", "data"}:
                    raise TaskModelError("continuation")
                _string(block["data"], MAX_CONTINUATION_CHARS, "continuation")
        else:
            raise TaskModelError("response_shape")
    if len(calls) > 1:
        raise TaskModelError("multiple_tools")
    if calls and finish == "tool_use":
        result = calls[0]
        if model in chat.ANTHROPIC_ADAPTIVE_MODELS:
            # The Messages API verifies signed blocks in the complete original assistant turn.
            result["continuation"] = {"provider": "anthropic", "model": model, "blocks": deepcopy(blocks)}
        return result
    if calls or finish == "tool_use":
        raise TaskModelError("response_shape")
    return {"kind": "final", "text": _string("\n".join(texts), MAX_TEXT_CHARS)}


def step(provider_id, model, api_key, messages, tool_definitions):
    """Perform exactly one model request; callers own budgets and execution."""
    try:
        provider = get_provider(provider_id)
        model = validate_provider_model(provider_id, model)
    except ValueError:
        raise TaskModelError("configuration") from None
    if provider_id not in SUPPORTED_PROVIDERS or not isinstance(api_key, str):
        raise TaskModelError("configuration")
    key = api_key.strip()
    if not key or len(key) > 4096 or any(ord(char) < 33 or ord(char) > 126 for char in key):
        raise TaskModelError("configuration")
    definitions, names = _definitions(tool_definitions)
    history = _messages(messages)
    endpoint = provider.endpoint
    routed_openai_62 = provider_id == "openrouter" and model in chat.ROUTED_OPENAI_GPT_62_MODELS
    use_responses = provider_id == "openai" or routed_openai_62
    if use_responses:
        endpoint = provider.base_url.rstrip("/") + "/responses"
        payload = {"model": model, "input": _responses_input(history, model, provider_id=provider_id),
                   "tools": definitions,
                   "tool_choice": "auto", "parallel_tool_calls": False, "store": False,
                   "max_output_tokens": MAX_OUTPUT_TOKENS}
        # OpenRouter's stateless Responses adapter requests encrypted reasoning itself.
        if provider_id == "openai":
            payload["include"] = ["reasoning.encrypted_content"]
        if routed_openai_62 or model in chat.OPENAI_GPT_62_MODELS:
            payload["reasoning"] = {"effort": "low"}
    elif provider_id == "anthropic":
        system, converted = _anthropic_messages(history, model)
        payload = {"model": model, "system": system, "messages": converted, "max_tokens": MAX_OUTPUT_TOKENS,
                   "thinking": {"type": "disabled"},
                   "tool_choice": {"type": "auto", "disable_parallel_tool_use": True},
                   "tools": [{"name": tool["name"], "description": tool["description"],
                              "input_schema": tool["parameters"]} for tool in definitions]}
        if model in chat.ANTHROPIC_ADAPTIVE_MODELS:
            payload["thinking"] = {"type": "adaptive", "display": "omitted"}
    else:
        payload = {"model": model, "messages": _compatible_messages(history, provider_id, model),
                   "max_tokens": MAX_OUTPUT_TOKENS, "tool_choice": "auto", "parallel_tool_calls": False,
                   "tools": [{"type": "function", "function": {key: tool[key] for key in (
                       "name", "description", "parameters")}} for tool in definitions]}
        if provider_id == "deepseek":
            payload["thinking"] = {"type": "disabled"}
        if provider_id == "openrouter" and not _routed_adaptive(model):
            payload["reasoning"] = {"enabled": False}
    encoded = _dump(payload)
    if len(encoded) > MAX_REQUEST_CHARS:
        raise TaskModelError("context_limit")
    if key in encoded:
        raise TaskModelError("credential_content")
    headers = ({"x-api-key": key, "anthropic-version": "2023-06-01"} if provider_id == "anthropic"
               else {"Authorization": "Bearer " + key})
    try:
        data = chat._post_json(endpoint, payload, headers)
    except (chat.ChatError, OSError, ValueError):
        raise TaskModelError("provider_error") from None
    if not isinstance(data, dict):
        raise TaskModelError("response_shape")
    usage = chat._usage(data)
    try:
        if use_responses:
            result = _responses_result(data, names, model, provider_id=provider_id)
        elif provider_id == "anthropic":
            result = _anthropic_result(data, names, model)
        else:
            result = _compatible_result(data, names, provider_id, model)
        encoded = _dump(result, "response_shape")
        if key in encoded:
            raise TaskModelError("credential_content")
        if len(_dump(result.get("continuation", {}))) > MAX_CONTINUATION_CHARS:
            raise TaskModelError("context_limit")
    except TaskModelError as error:
        error.usage = usage
        raise
    result["usage"] = usage
    return result


def assistant_message(result):
    """Build the canonical transcript entry consumed by the next step."""
    if result.get("kind") == "tool":
        message = {"role": "assistant", "content": "", "tool_calls": [{
            "id": result["call_id"], "type": "function", "function": {
                "name": result["name"], "arguments": _dump(result["arguments"], "arguments")}}]}
    elif result.get("kind") == "final":
        message = {"role": "assistant", "content": result["text"]}
    else:
        raise TaskModelError("response_shape")
    if result.get("continuation") is not None:
        message["provider_state"] = deepcopy(result["continuation"])
    return message
