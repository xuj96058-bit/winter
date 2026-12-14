"""Run a batch of pinned formula IDs in Winter's isolated Vibe environment."""
from __future__ import annotations

from hashlib import sha256
import gzip
import importlib.util
import io
import json
from pathlib import Path
import sys
import warnings


def _engine():
    spec = importlib.util.spec_from_file_location("zoo", Path(__file__).with_name("vibe_factor_worker.py"))
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    return engine


def _panel(name, config):
    import numpy as np
    import pandas as pd

    blob = (Path(config["data_dir"]) / (name + ".csv.gz")).read_bytes()
    if sha256(blob).hexdigest() != config["panels"][name]:
        raise ValueError("panel_changed")
    with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
        raw = stream.read(12_000_001)
    if len(raw) > 12_000_000:
        raise ValueError("panel_too_large")
    frame = pd.read_csv(io.BytesIO(raw), dtype=str, keep_default_na=False)
    for col in ("date", "available_on"):
        if not frame[col].str.fullmatch(r"\d{4}-\d{2}-\d{2}").all():
            raise ValueError("invalid_dates")
        pd.to_datetime(frame[col], format="%Y-%m-%d", errors="raise")
    if (frame.empty or frame.duplicated(["date", "symbol"]).any()
            or not frame.symbol.str.fullmatch(r"[A-Za-z0-9^][A-Za-z0-9.^_-]{0,23}").all()
            or (frame.available_on > frame.date).any()
            or not frame.source.str.strip().str.len().between(1, 500).all()):
        raise ValueError("invalid_observations")
    days, symbols = sorted(frame.date.unique()), sorted(frame.symbol.unique())
    if len(days) > 10000 or len(symbols) > 150 or len(days) * len(symbols) > 320000:
        raise ValueError("panel_too_large")
    fields = {}
    for key in set(frame) - {"date", "available_on", "symbol", "source"}:
        values = frame[key].replace("", np.nan)
        if key != "sector":
            values = pd.to_numeric(values, errors="raise")
            if (np.isinf(values).any() or
                    key in {"close", "open", "high", "low", "vwap", "benchmark_close"} and (values <= 0).any() or
                    key in {"amount", "volume"} and (values < 0).any()):
                raise ValueError("invalid_field")
        frame[key] = values
        fields[key] = frame.pivot(index="date", columns="symbol", values=key).reindex(
            index=days, columns=symbols).to_numpy().tolist()
    return days, symbols, fields


def _select(meta, request):
    panel = request["panel"]
    if panel == "auto":
        panel = ("cn" if "equity_us" not in meta["universe"] else
                 "us" if meta["zoo"] == "fundamental" else "us_vwap_broad")
    return panel


def run(request):
    engine = _engine()
    hashes = engine._verify()
    registry = engine._registry(extended=True)
    if request.get("op") == "catalog":
        return [engine._metadata(registry, key, hashes) for key in registry.list()]
    panels = {}
    for key in request["ids"]:
        meta = engine._metadata(registry, key, hashes)
        name = _select(meta, request)
        row = dict(id=key, panel=name, status="insufficient")
        related = "equity_cn" if name == "cn" else "equity_us"
        if name not in request["panels"]:
            row.update(reason="panel_unavailable")
        elif related not in meta["universe"] or "1d" not in {x.lower() for x in meta["frequency"]}:
            row.update(reason="outside_declared_universe")
        elif key in ("gtja191_149", "gtja191_181", "gtja191_182"):
            # Native versions substitute row means even when benchmark_close is provided.
            row.update(reason="unverified_benchmark_proxy")
        else:
            if name not in panels:
                try:
                    panels[name] = _panel(name, request)
                except Exception:
                    panels[name] = None
            data = panels[name]
            if data is None:
                row.update(reason="invalid_panel")
            else:
                dates, symbols, fields = data
                required = engine.required_fields(meta)
                points = [i for i in range(0, len(dates)-1, request["stride"])
                          if i + 1 >= meta["min_warmup_bars"]]
                if required - fields.keys():
                    row.update(reason="missing_inputs", missing=sorted(required - fields.keys()))
                elif not points or len(points) > engine.MAX_SIGNALS:
                    row.update(reason="insufficient_history")
                else:
                    try:
                        values = engine._compute(registry, dict(op="extended", id=key, dates=dates,
                            symbols=symbols, panel={k: fields[k] for k in sorted(required)}, points=points))
                        row.update(status="computed", points=points, values=values, symbols=symbols,
                                   dates=[dates[i] for i in points])
                    except Exception as exc:
                        row.update(reason="formula_error", error_type=type(exc).__name__)
        print(json.dumps(row, allow_nan=False, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    warnings.simplefilter("ignore")
    result = run(json.load(sys.stdin))
    if result is not None:
        print(json.dumps(result, allow_nan=False))
