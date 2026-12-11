"""Run the one-off historical GPT news comparison with the current Winter session key."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import time


ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "data/news_h1_2025"
OUTPUT = ROOT / "data/news_h1_2025_gpt_sol"
MODEL = "gpt-6.2-sol"


def read_json(path):
    return json.loads(path.read_bytes())


def job_status():
    record = OUTPUT / "job.json"
    return read_json(record) if record.is_file() else {}


def launch(api_key):
    if not api_key or "\n" in api_key or "\r" in api_key:
        raise ValueError("Session credential is missing or invalid")
    python = ROOT / "engine/.venv/Scripts/python.exe"
    child = subprocess.Popen(
        [str(python), "-B", "-X", "utf8", str(Path(__file__).resolve())],
        cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        child.stdin.write(api_key.encode("utf-8"))
    finally:
        child.stdin.close()


@contextmanager
def _run_lock():
    import msvcrt
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with (OUTPUT / "worker.lock").open("a+b") as lock:
        if not lock.tell():
            lock.write(b"1")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def _record(status, **details):
    target = OUTPUT / "job.json"
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(dict(status=status, model=MODEL, at=time(), **details),
                               ensure_ascii=False), encoding="utf-8")
    temp.replace(target)


def _run(api_key):
    baseline = read_json(INPUT / "news_result.json")
    fp = baseline["fingerprint"]
    for name in ("market.json", "corpus.json"):
        if sha256((INPUT/name).read_bytes()).hexdigest() != fp["sha256"][name]:
            raise ValueError("Input differs from the verified Qwen reference: " + name)
    if fp["capital"] != 100000 or fp["period"] != ["2025-01-01", "2025-06-30"]:
        raise ValueError("Unexpected reference account or dates")
    from winter_agents.sol_news_model import SolNewsModel
    from winter_agents.news_halfyear_replay import run
    from winter_agents.local_replay_result import publish
    adapter = SolNewsModel(api_key, OUTPUT)
    result = run(INPUT, provider=adapter, output_dir=OUTPUT, policy=fp["policy"], resume=True)
    account = publish("news", result)
    _record("completed", trace_id=result["trace_id"], account=account, usage=adapter.summary())


def main():
    api_key = sys.stdin.buffer.read(8192).decode("utf-8").strip()
    if not api_key:
        return 2
    sys.path.insert(0, str(ROOT))
    import runtime
    runtime.configure()
    with _run_lock() as acquired:
        if not acquired or job_status().get("status") == "completed":
            return 0
        _record("running", pid=os.getpid())
        try:
            _run(api_key)
        except Exception as exc:
            message = str(exc).replace(api_key, "[redacted]")
            message = re.sub(r"sk-[A-Za-z0-9_-]+", "[redacted]", message)
            _record("failed", error_type=type(exc).__name__, error=message[:350])
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
