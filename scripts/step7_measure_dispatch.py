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
    def slow_a1(task, progress):
        time.sleep(slow_seconds)
        return {"type": "research", "title": "Long report", "summary": "Completed report."}

    with tempfile.TemporaryDirectory(prefix="winter-step7-bench-") as tmp:
        coord = Coordinator(Path(tmp), a1_runner=slow_a1, start_worker=True, worker_count=worker_count)
        try:
            c1 = coord.create_conversation("長研報對話")["id"]
            c2 = coord.create_conversation("並行查詢對話")["id"]
            t0 = time.monotonic()
            j1 = coord.submit(c1, "查看已保存的每週研報", route="a1", options={"allow_paid": False, "research_mode": "archive"})
            j2 = coord.submit(c2, "你可以聯絡新聞 Agent 嗎？", options={"allow_paid": False})
            j3 = coord.submit(c1, "上一題的資料來源是哪裡？", options={"allow_paid": False})
            done = [wait_job(coord, j["id"]) for j in (j1, j2, j3)]
            return {
                "worker_count": worker_count,
                "wall_ms": round((time.monotonic() - t0) * 1000.0, 1),
                "jobs": [
                    {"id": d["id"], "conv": d["conversation_id"], "status": d["status"], "timings": d.get("timings", {})}
                    for d in done
                ],
            }
        finally:
            coord.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args(argv)
    print(json.dumps(run_benchmark(worker_count=args.workers), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
