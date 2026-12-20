"""Rebind the research UI on desktop sessions predating the intraday editor."""
from importlib import reload
import sys


def ensure_research_ui():
    from . import visual_upgrade
    with visual_upgrade._lock:
        if visual_upgrade._active:
            return
        for name, marker in (("visual_strategy", "INTRADAY_RESEARCH"),
                             ("visual_draft", "INTRADAY_RESEARCH"),
                             ("visual_cloud", "INTRADAY_RESEARCH"),
                             ("visual_revision_cloud", "INTRADAY_RESEARCH"),
                             ("visual_research", "INTRADAY_RESEARCH"),
                             ("chat_ui", "INTRADAY_RESEARCH"),
                             ("strategy_department_page", "INTRADAY_RESEARCH")):
            mod = sys.modules.get("winter_agents."+name)
            if mod is not None and not getattr(mod,marker,False):
                reload(mod)
