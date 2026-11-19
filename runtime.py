"""Resolve all mutable stores and imports against this Winter installation."""
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / "engine"


def configure():
    for name in tuple(os.environ):
        if name.startswith("EARLY_WINTER_") and name.endswith(("_DB", "_DIR", "_ROOT", "_PATH", "_PYTHON")):
            os.environ.pop(name)
    os.environ.update(
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1",
        NEWS_DATA_DIR=str(ENGINE / "modules/news/data"),
        EARLY_WINTER_WORKBENCH_DB=str(ENGINE / ".local/workbench.sqlite3"),
        EARLY_WINTER_KNOWLEDGE_DB=str(ENGINE / "memory_training/private/knowledge.db"),
        EARLY_WINTER_WEEKLY_DB=str(ENGINE / "memory_training/private/weekly_market.sqlite3"),
        EARLY_WINTER_NDX_DATA_DIR=str(ENGINE / ".local/ndxbots"),
    )
    imports = [ROOT, ENGINE / "src", ENGINE / "vendor/ndxbots/src", ENGINE, ENGINE / "modules/news"]
    local = list(map(str, imports))
    sys.path[:] = local + [p for p in sys.path if p not in local]
    os.environ["PYTHONPATH"] = os.pathsep.join(map(str, imports))


def initialize_local_stores():
    """Create the desktop log directory and the user's own empty research stores."""
    from early_winter.weekly_archive import connection
    from memory_training.knowledge_store import KnowledgeStore

    (ENGINE / ".local").mkdir(parents=True, exist_ok=True)
    private = ENGINE / "memory_training" / "private"
    private.mkdir(parents=True, exist_ok=True)
    KnowledgeStore(private / "knowledge.db")
    with connection(private / "weekly_market.sqlite3"):
        pass
