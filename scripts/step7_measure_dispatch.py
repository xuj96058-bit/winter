"""Step 7.1: Measure queue_ms, classify_ms, and execution_ms under concurrent conversations."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import runtime
runtime.configure(preserve_test_env=True)

from winter_agents import coordinator_store
from winter_agents.coordinator import Coordinator


def wait_job(coord: Coordinator, job_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = coord.get_job(job_id)
        if job["status"] in ("completed", "failed", "interrupted"):
            with coord._db() as db:
                job["timings"] = coordinator_store.get_timings(db, job_id)
            return job
        time.sleep(0.03)
    raise TimeoutError(job_id)


def run_benchmark(worker_count: int = 1, slow_seconds: float = 0.25) -> dict:
    if worker_count not in (1, 2, 3):
        raise ValueError("Expected one, two or three workers")

    def local_classifier(question, history, key, **kwargs):
        return {"intent": "research", "reason": "offline benchmark", "question": "",
                "reference_job_id": "", "followup": False, "cost_usd": 0.0}

    def slow_a1(task, progress):
        if task["options"].get("research_mode") != "archive":
            return {"type": "research", "title": "Synthetic query", "summary": "Offline result.",
                    "costs": {"estimated_upper_usd": 0.0}}
        time.sleep(slow_seconds)
        return {"type": "research", "title": "Long report", "summary": "Completed report."}

    with tempfile.TemporaryDirectory(prefix="winter-step7-bench-") as tmp:
        coord = Coordinator(Path(tmp), a1_runner=slow_a1, start_worker=True, worker_count=worker_count,
                            intent_classifier=local_classifier)
        try:
            c1 = coord.create_conversation("長研報對話")["id"]
            c2 = coord.create_conversation("並行查詢對話")["id"]
            t0 = time.monotonic()
            j1 = coord.submit(c1, "查看已保存的每週研報", route="a1", options={"allow_paid": False, "research_mode": "archive"})
            # Exercise actual routing and timing code with only an injected classifier and runner.
            j2 = coord.submit(c2, "每次出糧抽兩成一路儲全球大盤，十年後先用，宜家起步夾唔夾？",
                              options={"allow_paid": True, "max_usd": .5}, research_api_key="offline-benchmark")
            j3 = coord.submit(c1, "上一題的資料來源是哪裡？", options={"allow_paid": False})
            done = [wait_job(coord, j["id"]) for j in (j1, j2, j3)]
            if any(job["status"] != "completed" for job in done):
                raise RuntimeError("Benchmark job failed")
            if done[1]["routing"].get("source") != "model" or done[1]["timings"].get("classify_ms") is None:
                raise RuntimeError("Synthetic classifier timing missing")
            return {
                "worker_count": worker_count,
                "synthetic_offline": True,
                "wall_ms": round((time.monotonic() - t0) * 1000.0, 1),
                "jobs": [
                    {"kind": kind, "id": d["id"], "conv": d["conversation_id"], "status": d["status"],
                     "timings": d.get("timings", {})}
                    for kind, d in zip(("slow_archive", "parallel_classified", "same_chat_followup"), done)
                ],
            }
        finally:
            coord.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    args = parser.parse_args(argv)
    print(json.dumps(run_benchmark(worker_count=args.workers), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
