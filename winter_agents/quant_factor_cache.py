"""Isolated formula execution and atomic, fingerprinted local checkpoints."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
from subprocess import run, TimeoutExpired
from tempfile import TemporaryDirectory
from uuid import uuid4

from runtime import storage_root
from . import vibe_factor_worker as zoo
from .vibe_bridge import PY

WORKER = Path(__file__).with_name("quant_factor_worker.py")
ROOT = WORKER.parents[1]
PANELS = ("cn", "us", "us_vwap", "us_vwap_broad")


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def digest(value):
    return sha256(canonical(value)).hexdigest()


def _save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the temporary basename independent of long nested Windows paths.
    tmp = path.parent / (uuid4().hex + ".part")
    try:
        tmp.write_bytes(canonical({"sha256": digest(obj), "body": obj}))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def load(path):
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise ValueError("unsafe_factor_checkpoint")
    try:
        row = json.loads(path.read_bytes())
        if digest(row["body"]) == row["sha256"]:
            return row["body"]
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def checkpoint(root, config, key):
    value = load(root / (key + ".json"))
    if (isinstance(value, dict) and value.get("key") == config["key"]
            and value.get("id") == key and value.get("status") in ("computed", "insufficient")):
        return value
    return None


def checkpoint_digest(root):
    # A killed batch may have published new scores before it refreshed its summary.
    files = []
    for p in sorted(root.glob("*.json")):
        if p.is_symlink() or getattr(p, "is_junction", lambda: False)():
            raise ValueError("unsafe_factor_checkpoint")
        if not p.name.startswith("summary-"):
            files.append((p.name, sha256(p.read_bytes()).hexdigest()))
    return digest(files)


def _execute(request):
    if not PY.is_file():
        raise RuntimeError("Vibe environment unavailable")
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "TMP", "TEMP"}}
    with TemporaryDirectory(prefix="winter-factor-lab-") as tmp:
        env.update(HOME=tmp, USERPROFILE=tmp, APPDATA=tmp, LOCALAPPDATA=tmp, OPENBLAS_NUM_THREADS="1",
                   MKL_NUM_THREADS="1", OMP_NUM_THREADS="1", NUMEXPR_NUM_THREADS="1")
        import subprocess
        try:
            result = run([str(PY), "-I", "-B", "-X", "utf8", str(WORKER)], input=canonical(request),
                         cwd=tmp, env=env, capture_output=True, timeout=240,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except TimeoutExpired as err:
            return [json.loads(line) for line in (err.stdout or b"").split(b"\n")[:-1]]
    if result.returncode:
        raise RuntimeError("Vibe worker failed. Verify pinned Vibe installation and inputs.")
    return [json.loads(line) for line in result.stdout.splitlines()]


def prepare(panel="auto", stride=20, output_dir=None, data_dir=None):
    if panel not in ("auto", *PANELS) or type(stride) is not int or not 1 <= stride <= 60:
        raise ValueError("invalid panel or stride")
    data = Path(data_dir or ROOT / "data" / "extended_factors").resolve()
    out = Path(output_dir or storage_root() / "engine" / "memory_training" / "private" / "quant_factor_lab")
    panels = {}
    for name in PANELS if panel == "auto" else [panel]:
        manifest = data / (name + ".json")
        source = data / (name + ".csv.gz")
        if manifest.is_file() and source.is_file():
            checksum = sha256(source.read_bytes()).hexdigest()
            if json.loads(manifest.read_bytes())["sha256"] != checksum:
                raise ValueError("panel_digest_mismatch")
            panels[name] = checksum
    config = dict(panel=panel, stride=stride, panels=panels, version=zoo.VERSION,
                  registry=zoo.SOURCE_TREE_SHA256, worker=sha256(WORKER.read_bytes()).hexdigest(),
                  adapter=sha256(Path(zoo.__file__).read_bytes()).hexdigest())
    key = digest(config)
    for path in (out / key, out, *out.parents):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("unsafe_factor_cache")
    return out / key, dict(config, data_dir=str(data), key=key)


def populate(root, request, *, limit, workers, factor_ids=None):
    catalogue = _execute({"op": "catalog"})[0]
    if len(catalogue) != 478 or len({m["id"] for m in catalogue}) != 478:
        raise RuntimeError("incomplete catalog")
    _save(root / "catalog.json", catalogue)
    pending = [m["id"] for m in catalogue if not checkpoint(root, request, m["id"])]
    if factor_ids is not None:
        if (not isinstance(factor_ids, (set, tuple, list)) or not all(isinstance(k, str) for k in factor_ids)
                or set(factor_ids) - {m["id"] for m in catalogue}):
            raise ValueError("unknown factor")
        pending = [k for k in pending if k in factor_ids]
    pending = pending[:limit]
    size = min(16, max(1, (len(pending) + workers - 1) // workers))
    chunks = [pending[i:i+size] for i in range(0, len(pending), size)]

    def process(ids):
        rows = _execute(dict(request, ids=ids))
        if [row["id"] for row in rows] != ids[:len(rows)]:
            raise RuntimeError("factor response mismatch")
        for row in rows:
            _save(root / (row["id"] + ".json"), dict(row, key=request["key"]))
        if len(rows) != len(ids):
            raise TimeoutError("Vibe batch timed out. Completed checkpoints are saved. Retry a smaller batch.")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(process, chunks))
