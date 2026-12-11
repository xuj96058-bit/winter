"""Answer ordinary questions on Winter's existing, offline Qwen runtime."""
from __future__ import annotations

import subprocess
import time

from . import vibe_local_model as qwen
from .news_model_context import inference_slot


def _turn(role, text):
    text = text.replace("<|", "‹|").replace("|>", "|›")
    return f"<|im_start|>{role}\n{text}<|im_end|>\n"


def answer(question, output_language="zh-Hant", history=()):
    """Return a conversational answer, or None when the local model is unavailable."""
    if not isinstance(question, str) or not question.strip() or not qwen.status()["available"]:
        return None
    language = "English" if output_language == "en" else "Traditional Chinese (繁體中文)"
    prompt = _turn("system", f"You are Winter's conversational assistant, running locally with {qwen.MODEL_NAME}. "
                   f"Answer the user's question directly in {language}. Keep simple answers short. "
                   "Use an example when it helps. You have no tools in this conversation. "
                   "Do not claim to retrieve live data, execute tasks, or know personal details you were not given.")
    for turn in list(history or ())[-2:]:
        if isinstance(turn, dict) and turn.get("question") and turn.get("answer"):
            prompt += _turn("user", str(turn["question"])[:350]) + _turn("assistant", str(turn["answer"])[:550])
    prompt += _turn("user", question.strip()) + "<|im_start|>assistant\n<think>\n\n</think>\n\n"
    try:
        # A scheduled classification may already occupy this desktop's one GPU slot.
        deadline = time.monotonic() + 25
        while True:
            with inference_slot(qwen) as acquired:
                if acquired:
                    text = qwen._complete_prompt(prompt, max_tokens=640)
                    break
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.5)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if not text or any(marker in text for marker in ("<|im_", "<think>", "</think>")):
        return None
    return text.replace("\r\r\n", "\n").replace("\r\n", "\n")
