"""News-only embedding of the upstream agent. Winter owns input, cache and model calls."""
from __future__ import annotations

import hashlib
import json
import re

from .models import Signal

_SIGNAL_TO_SIGN = {"bullish": 1.0, "neutral": 0.0, "bearish": -1.0}


def extract_json(text: str) -> dict:
    """Pull the first JSON object out of an LLM response.

    Tries: ```json fence -> whole string -> first balanced {...} block.
    Raises ValueError if nothing parses.
    """
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        try:
            return json.loads(fence.group(1))
        except json.JSONDecodeError:
            pass

    try:
        return json.loads(text.strip())
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    if start != -1:
        depth = 0
        for i, ch in enumerate(text[start:], start):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start : i + 1])
                    except json.JSONDecodeError:
                        break

    raise ValueError(f"no JSON object found in response: {text[:200]!r}")


def prompt_key(agent: str, model: str, system: str, user: str) -> str:
    """Cache key for one (agent, model, prompt) combination."""
    payload = f"{agent}|{model}|{system}|{user}"
    return hashlib.sha256(payload.encode()).hexdigest()[:24]


class LLMAgent:
    decode_response = staticmethod(extract_json)

    def __init__(self, llm):
        self._llm = llm

    def predict(self, ticker, date, snapshot):
        system = self.get_system_prompt()
        user = snapshot.render()
        key = prompt_key(self.name, self._llm.model, system, user)
        try:
            response = self._llm.complete(system, user)
        except Exception:
            return self._abstain(ticker, date, "completion_failed")
        try:
            parsed = self._parse(response)
        except (ValueError, TypeError, AttributeError):
            return self._abstain(ticker, date, "invalid_response")
        return self._to_signal(ticker, date, parsed, key, snapshot, cached=False)

    def _parse(self, response: str) -> dict:
        """Extract + validate {signal, confidence, reasoning}."""
        data = self.decode_response(response)
        signal = str(data.get("signal", "")).lower()
        if signal not in _SIGNAL_TO_SIGN:
            raise ValueError(f"invalid signal {data.get('signal')!r}")
        confidence = float(data.get("confidence", 0))
        if not 0 <= confidence <= 100:
            raise ValueError(f"confidence out of range: {confidence}")
        parsed = {
            "signal": signal,
            "confidence": confidence,
            "reasoning": str(data.get("reasoning", "")),
        }
        if "provider_metadata" in data:
            if not isinstance(data["provider_metadata"], dict):
                raise ValueError("provider_metadata must be an object")
            parsed["provider_metadata"] = data["provider_metadata"]
        return parsed

    def _to_signal(
        self,
        ticker: str,
        date: str,
        parsed: dict,
        key: str,
        snapshot,
        cached: bool,
    ) -> Signal:
        value = _SIGNAL_TO_SIGN[parsed["signal"]] * parsed["confidence"] / 100.0
        return Signal(
            model_name=self.name,
            ticker=ticker,
            date=date,
            value=value,
            reasoning=parsed["reasoning"],
            metadata={
                "signal": parsed["signal"],
                "confidence": parsed["confidence"],
                "model": self._llm.model,
                "prompt_key": key,
                "snapshot_hash": snapshot.content_hash,
                "cached": cached,
                "abstained": False,
                **({"provider_metadata": parsed["provider_metadata"]}
                   if "provider_metadata" in parsed else {}),
            },
        )

    def _abstain(self, ticker: str, date: str, reason: str) -> Signal:
        return Signal(
            model_name=self.name,
            ticker=ticker,
            date=date,
            value=0.0,
            reasoning=f"abstained: {reason}",
            metadata={"abstained": True, "abstain_reason": reason, "cached": False},
        )
