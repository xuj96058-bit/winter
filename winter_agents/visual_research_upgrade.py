"""Refresh only the presentation layer of open desktop sessions running the prior reader."""
from importlib import reload
import sys
from threading import RLock

_lock = RLock()


def ensure_visual_ui():
    with _lock:
        for name, marker in (("early_winter.task_documents", "VISUAL_TYPES"),
                             ("winter_agents.lab_cloud", "_CloudGate"),
                             ("winter_agents.visual_chat", "CLOUD_SELECTION"),
                             ("winter_agents.visual_upgrade", "CLOUD_TURN"),
                             ("winter_agents.visual_ui", "CLOUD_UI"),
                             ("winter_agents.chat_ui", "VISUAL_RESEARCH")):
            module = sys.modules.get(name)
            if module is not None and not hasattr(module, marker):
                reload(module)


def reading_shortcut():
    ensure_visual_ui()
    from .visual_upgrade import reading_shortcut as shortcut
    shortcut()
