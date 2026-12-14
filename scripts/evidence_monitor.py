"""Run research maintenance alongside an already-open Winter, until its service exits.
New Winter processes start the same worker from server.py and need no helper.
"""
import argparse
from pathlib import Path
import sys
import time
import logging

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import runtime


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--while-open",action="store_true")
    args=parser.parse_args()
    runtime.configure()
    root=runtime.storage_root()
    from winter_agents import evidence_ops as ops
    if not args.while_open:
        return print(ops.snapshot(root))
    if not (root/runtime.SERVICE_LOCK).is_file() or not (ops.home(root)/"queue.sqlite3").is_file():
        return
    with runtime.try_file_lock(ops.home(root)/"legacy-worker.lock") as held:
        if not held:return
        stop=ops.start(root)
        try:
            while True:
                with runtime.try_file_lock(root/runtime.SERVICE_LOCK) as unlocked:
                    if unlocked:return
                try:
                    if not any(j.get("enabled") for j in ops.snapshot(root)["jobs"]):return
                except Exception:
                    logging.warning("Research worker unavailable, retrying")
                time.sleep(45)
        finally:
            stop.set()


if __name__=="__main__":
    main()
