"""Offline Alpha Zoo worker. Requests can select a bundled ID, never code or paths."""
from hashlib import sha256
from importlib.metadata import distribution
import json
import sys


VERSION = "0.1.20"
SOURCE_TREE_SHA256 = "44874128a5897ea28836674af6e74f92c732fd78b73a8b2b04a7ffd1c9b2089b"
FIELDS = frozenset({"open", "high", "low", "close", "volume", "returns"})
MAX_ROWS = 10_000
# Evaluate all stocks together for formulas that rank across the universe.
# Keep the original total bound per field even for wider daily panels.
MAX_SYMBOLS = 150
MAX_CELLS = 32 * MAX_ROWS
MAX_SIGNALS = 1000


def required_fields(meta):
    fields = set(meta["columns_required"]) | set(meta["extras_required"])
    if meta["requires_sector"]:
        fields.add("sector")
    # These implementations substitute a row mean for the benchmark.
    if meta["id"] in ("gtja191_075", "gtja191_149", "gtja191_181", "gtja191_182"):
        fields.add("benchmark_close")
    return fields


def missing_inputs(meta):
    return sorted(required_fields(meta) - FIELDS)


def _verify():
    dist = distribution("vibe-trading-ai")
    if dist.version != VERSION:
        raise ValueError("Unsupported Vibe-Trading version")
    root = dist.locate_file("src")
    paths = [root / "__init__.py"]
    for folder in ("factors", "config"):
        paths.extend((root / folder).rglob("*.py"))
    hashes = {p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest() for p in paths}
    manifest = "".join(f"{p}:{hashes[p]}\n" for p in sorted(hashes))
    if sha256(manifest.encode()).hexdigest() != SOURCE_TREE_SHA256:
        raise ValueError("Alpha Zoo source verification failed")
    return hashes


def _metadata(registry, key, hashes):
    alpha = registry.get(key)
    module_file = alpha.module_path.removeprefix("src.").replace(".", "/") + ".py"
    name_zh = next((s.split(":", 1)[-1].strip()
                    for s in registry.get_source(key).splitlines()[:15] if s.startswith("# 中文名称:")), "")
    return dict(alpha.meta, zoo=alpha.zoo, source_sha256=hashes[module_file], name_zh=name_zh)


def _compute(registry, request):
    import numpy as np
    import pandas as pd

    key = request["id"]
    meta = registry.get(key).meta
    extended = request.get("op") == "extended"
    if (not extended and missing_inputs(meta)) or required_fields(meta) != set(request["panel"]):
        raise ValueError("Missing or unsupported fields")
    dates, symbols = request["dates"], request["symbols"]
    if not (0 < len(dates) <= MAX_ROWS and 0 < len(symbols) <= MAX_SYMBOLS
            and len(dates) * len(symbols) <= MAX_CELLS):
        raise ValueError("Invalid panel dimensions")
    index = pd.DatetimeIndex(dates)
    panel = {k: pd.DataFrame(rows, index=index, columns=symbols, dtype=object if k == "sector" else float)
             for k, rows in request["panel"].items()}
    for name, frame in panel.items():
        if name == "sector" and extended:
            if not all(isinstance(x, str) and 0 < len(x) <= 80 for x in frame.stack().tolist()):
                raise ValueError("Invalid industry group")
        elif (np.isinf(frame.to_numpy()).any() if extended else not np.isfinite(frame.to_numpy()).all()):
            raise ValueError("Invalid panel values")

    def calculate(size):
        # Truncate BEFORE calling a factor. Even a global mean or a backward
        # fill inside a formula then cannot see bars later than this signal.
        prefix = {k: f.iloc[:size].copy() for k, f in panel.items()}
        if extended and key.startswith("gtja191_"):
            # Uploaded volume is shares and amount is full trading currency.
            # The GTJA registry expects Tushare's lots and thousands. Its
            # VWAP helper accepts an observed price when explicitly provided.
            if "amount" in prefix and "volume" in prefix:
                shares = prefix["volume"]
                prefix["vwap"] = prefix["amount"].div(shares.where(shares > 0))
            if "volume" in prefix:
                prefix["volume"] = prefix["volume"] / 100
            if "amount" in prefix:
                prefix["amount"] = prefix["amount"] / 1000
        if extended and key == "gtja191_075":
            # The bundled 075 hard-codes a mean of constituent prices. Use
            # the published formula with the supplied observed benchmark.
            close, op, market = (prefix[k] for k in ("close", "open", "benchmark_close"))
            known = market.notna() & market.shift().notna() & close.notna() & op.notna()
            down = market < market.shift()
            denominator = down.where(known).astype(float).rolling(50).sum()
            numerator = ((close > op) & down).where(known).astype(float).rolling(50).sum()
            return numerator.div(denominator.where(denominator != 0))
        return registry.compute(key, prefix)

    points = request["points"]
    if points is None:
        result = calculate(len(index))
    else:
        if not (0 < len(points) <= MAX_SIGNALS and points == sorted(set(points))
                and 0 <= points[0] <= points[-1] < len(index)):
            raise ValueError("Invalid signal dates")
        values = [calculate(i + 1).iloc[-1].to_numpy() if i + 1 >= meta["min_warmup_bars"]
                  else [float("nan")] * len(symbols) for i in points]
        result = pd.DataFrame(values, index=index[points], columns=symbols)
    return result.astype(object).where(result.notna(), None).values.tolist()


def _registry(*, extended=False):
    import numpy as np
    import pandas as pd
    from src.factors.registry import Registry

    class SignalRegistry(Registry):
        @staticmethod
        def _validate_output(alpha_id, result, panel):
            # Registry.compute still applies its dependency and warmup masks.
            # Its default >95% NaN filter would reject the first valid
            # 252-session score with 251 leading NaNs. Preserve missing scores
            # and require the caller to check each selected signal individually.
            ref = next(iter(panel.values()))
            if (not isinstance(result, pd.DataFrame) or not result.index.equals(ref.index)
                    or not result.columns.equals(ref.columns)):
                raise ValueError("Invalid output labels")
            result = result.astype(float)
            if np.isinf(result.to_numpy()).any():
                if extended:
                    # A power can overflow for one historical price move.
                    # That stock and date have no usable score.
                    return result.replace([np.inf, -np.inf], np.nan)
                raise ValueError("Infinite factor output")
            return result

    registry = SignalRegistry()
    if registry.health()["failed"] or len(registry.list()) != 478:
        raise ValueError("Incomplete Alpha Zoo registry")
    return registry


def run(request):
    hashes = _verify()
    registry = _registry(extended=request.get("op") == "extended")
    if request == {"op": "catalog"}:
        return [_metadata(registry, k, hashes) for k in registry.list()]
    if request.get("op") in {"compute", "extended"}:
        return _compute(registry, request)
    raise ValueError("Unknown operation")


if __name__ == "__main__":
    json.dump(run(json.load(sys.stdin)), sys.stdout, allow_nan=False)
