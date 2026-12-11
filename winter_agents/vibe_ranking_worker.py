"""Run only Vibe-Trading's published Spearman calculation, offline in its own venv."""
import hashlib
from importlib.metadata import distribution
import json
import sys


VERSION = "0.1.20"
CORE_SHA256 = "7d39b4220b477f3a5de9051b8c19e56dd1ae55fd11c1d276fc5ea4c099a2a940"


def run(rows):
    import pandas as pd

    # Load verified source only, bypassing the agent and package initializers.
    package = distribution("vibe-trading-ai")
    path = package.locate_file("src/factors/factor_analysis_core.py")
    code = path.read_bytes()
    if package.version != VERSION or hashlib.sha256(code).hexdigest() != CORE_SHA256:
        raise RuntimeError("Unsupported Vibe-Trading factor core")
    namespace = {}
    exec(compile(code, str(path), "exec"), namespace)
    scores = pd.DataFrame.from_dict({day: r["scores"] for day, r in rows.items()}, orient="index")
    returns = pd.DataFrame.from_dict({day: r["returns"] for day, r in rows.items()}, orient="index")
    ic = namespace["compute_ic_series"](scores, returns)
    return {"ic": ic.to_dict(), "version": package.version, "core_sha256": CORE_SHA256}


if __name__ == "__main__":
    json.dump(run(json.load(sys.stdin)), sys.stdout, allow_nan=False)
