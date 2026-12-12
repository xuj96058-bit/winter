"""Extracted dispatch helpers enforcing code-level routing gates without company-specific hijacking."""
from __future__ import annotations

EXPLICIT_DEPARTMENTS = {"news", "a1", "a3", "a1_a3", "risk", "execution", "chat", "strategy_draft"}


def allow_legacy_special_route(options: dict | None, route_name: str) -> bool:
    """Only allow Costco/QQQ special workflows when explicitly requested by tool/UI, never on general prompts."""
    if not isinstance(options, dict):
        return False
    return options.get("explicit_tool") == route_name


def resolve_explicit_tool(options: dict | None) -> dict | None:
    """When a caller or workflow uniquely specifies a department tool, bypass intent classification."""
    if not isinstance(options, dict):
        return None
    tool = options.get("explicit_department_tool")
    if isinstance(tool, dict) and tool.get("department") and tool.get("action"):
        return {"source": "explicit_tool", "intent": "department_tool", "tool": dict(tool)}
    return None
