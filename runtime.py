"""Resolve all mutable stores and imports against this Winter installation."""
from contextlib import contextmanager
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / "engine"
NEWS_ROOT = ENGINE / "modules" / "news"
_test_storage = None
SERVICE_LOCK = "data/winter-service.lock"


@contextmanager
def try_file_lock(path: Path):
    """Match the news service's non-blocking byte lock. Closing releases the lock."""
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            # NewsService and automatic proposals seed their lock files before
            # locking. Make that write unnecessary while a backup owns byte 0.
            if handle.seek(0, os.SEEK_END) == 0:
                handle.write(b"0")
                handle.flush()
            yield True


def storage_root() -> Path:
    """Separate mutable paths from source imports, including direct unittest runs."""
    global _test_storage
    if os.environ.get("WINTER_ISOLATED_TEST") != "1":
        return ROOT
    if explicit := os.environ.get("WINTER_TEST_ROOT"):
        return Path(explicit).expanduser().resolve()
    if _test_storage is None:
        _test_storage = tempfile.TemporaryDirectory(prefix="winter-isolated-", ignore_cleanup_errors=True)
    path = Path(_test_storage.name).resolve()
    os.environ["WINTER_TEST_ROOT"] = str(path)
    return path


def configure(*, preserve_test_env: bool = False):
    if preserve_test_env:
        os.environ["WINTER_ISOLATED_TEST"] = "1"
    isolated = os.environ.get("WINTER_ISOLATED_TEST") == "1"
    root = storage_root()
    engine = root / "engine"
    if not isolated:
        for name in tuple(os.environ):
            if name.startswith("EARLY_WINTER_") and name.endswith(("_DB", "_DIR", "_ROOT", "_PATH", "_PYTHON")):
                os.environ.pop(name)
    defaults = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "NEWS_DATA_DIR": str(engine / "modules/news/data"),
        "EARLY_WINTER_WORKBENCH_DB": str(engine / ".local/workbench.sqlite3"),
        "EARLY_WINTER_KNOWLEDGE_DB": str(engine / "memory_training/private/knowledge.db"),
        "EARLY_WINTER_WEEKLY_DB": str(engine / "memory_training/private/weekly_market.sqlite3"),
        "EARLY_WINTER_NDX_DATA_DIR": str(engine / ".local/ndxbots"),
    }
    budget = str(root / "data/commander/winter_a5.sqlite3")
    if isolated:
        defaults["WINTER_BUDGET_DB"] = budget
        # Only preserve explicit overrides inside the disposable root.
        for key in defaults:
            if key in os.environ and key.endswith(("_DB", "_DIR")):
                current = Path(os.environ[key]).resolve()
                if current.is_relative_to(root):
                    defaults[key] = str(current)
    os.environ.update(defaults)
    os.environ.setdefault("WINTER_BUDGET_DB", budget)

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

    engine = storage_root() / "engine"
    (engine / ".local").mkdir(parents=True, exist_ok=True)
    private = engine / "memory_training" / "private"
    private.mkdir(parents=True, exist_ok=True)
    KnowledgeStore(private / "knowledge.db")
    with connection(private / "weekly_market.sqlite3"):
        pass
