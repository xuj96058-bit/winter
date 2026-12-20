"""Optional native dependencies: never modify the main workbench's site-packages."""
from importlib import metadata
from pathlib import Path
import sys

from runtime import ENGINE

BUNDLE = ENGINE / "alpha_runtime"
LIBRARIES = ("lightgbm", "xgboost", "scipy", "numpy", "pandas", "pyarrow", "narwhals")


def enable():
    """Called in the isolated worker just before loading the native estimators."""
    if BUNDLE.is_dir() and str(BUNDLE) not in sys.path:
        sys.path.insert(0, str(BUNDLE))


def versions():
    # Read metadata without importing OpenMP in the UI service.
    installed = {}
    if BUNDLE.is_dir():
        for dist in metadata.distributions(path=[str(BUNDLE)]):
            name = (dist.name or "").lower()
            if name in LIBRARIES:
                installed[name] = dist.version
    for name in LIBRARIES:
        if name not in installed:
            try:
                installed[name] = metadata.version(name)
            except metadata.PackageNotFoundError:
                pass
    return installed


def models():
    installed = versions()
    names = ["ridge", "elastic"]
    if "scipy" in installed:
        if "lightgbm" in installed and "narwhals" in installed:
            names.append("lightgbm")
        if "xgboost" in installed:
            names.append("xgboost")
    return names
