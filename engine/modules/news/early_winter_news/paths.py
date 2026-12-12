"""Private runtime storage and bundled config for the integrated news application."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def config_dir(root=None):
    return Path(root or ROOT) / "config"


def data_dir(root=None):
    configured = os.environ.get("NEWS_DATA_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(root or ROOT) / "data"


DATA_DIR = data_dir()
