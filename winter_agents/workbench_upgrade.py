"""Bridge pre-dashboard Streamlit processes without restarting open sessions.

When the last tab disconnects Streamlit evicts the main script's bytecode, but
imported Python modules may stay resident for the lifetime of the process.
Keep the migration local to UI modules and run it before binding app imports.
"""
from importlib import reload
from inspect import isfunction, signature
import sys
from threading import RLock

_lock = RLock()
_NAV = "early_winter.workbench.navigation"
_PRESENTATION = "early_winter.workbench.presentation"
_CHAT = "winter_agents.chat_ui"


def ensure_dashboard_ui():
    """Rebind only UI dependencies that predate the installed page contract."""
    with _lock:
        nav = sys.modules.get(_NAV)
        style = sys.modules.get(_PRESENTATION)
        chat = sys.modules.get(_CHAT)
        old_nav = nav is not None and not hasattr(nav, "DASHBOARD")
        old_style = style is not None and not hasattr(style, "welcome_banner")
        if old_style:
            language = sys.modules.get("early_winter.workbench.i18n")
            if language is not None:
                reload(language)
        if old_nav:
            reload(nav)
        if old_style:
            reload(style)
        commander = getattr(chat, "show_commander", None)
        if isfunction(commander) and "toolbar" not in signature(commander).parameters:
            reload(chat)
        links = sys.modules.get("winter_agents.ceo_links")
        if links is not None and nav is not None and getattr(links, "MAIN_VIEWS", None) is not nav.MAIN_VIEWS:
            reload(links)
