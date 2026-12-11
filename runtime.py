"""Resolve all mutable stores and imports against this Winter installation."""
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / "engine"
NEWS_ROOT = ENGINE / "modules" / "news"


def configure(*, preserve_test_env: bool = False):
    preserve = preserve_test_env or os.environ.get("WINTER_ISOLATED_TEST") == "1"
    if not preserve:
        for name in tuple(os.environ):
            if name.startswith("EARLY_WINTER_") and name.endswith(("_DB", "_DIR", "_ROOT", "_PATH", "_PYTHON")):
                os.environ.pop(name)
    defaults = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "NEWS_DATA_DIR": str(NEWS_ROOT / "data"),
        "EARLY_WINTER_WORKBENCH_DB": str(ENGINE / ".local/workbench.sqlite3"),
        "EARLY_WINTER_KNOWLEDGE_DB": str(ENGINE / "memory_training/private/knowledge.db"),
        "EARLY_WINTER_WEEKLY_DB": str(ENGINE / "memory_training/private/weekly_market.sqlite3"),
        "EARLY_WINTER_NDX_DATA_DIR": str(ENGINE / ".local/ndxbots"),
    }
    if preserve:
        for key, value in defaults.items():
            os.environ.setdefault(key, value)
    else:
        os.environ.update(defaults)

    imports = [ROOT, ENGINE / "src", ENGINE / "vendor/ndxbots/src", ENGINE, NEWS_ROOT]
    if (ROOT / "early_winter_news").exists():
        imports = [NEWS_ROOT, *imports[:-1]]
    local = list(map(str, imports))
    sys.path[:] = local + [p for p in sys.path if p not in local]
    os.environ["PYTHONPATH"] = os.pathsep.join(local)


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
