"""Explicit local replay. Requires a named sealed historical study and a matching code/data receipt."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

import runtime

from ..alpha_lab import protocol, registry, worker
from ..strategy_rsi import journal
from . import contract


def _reserve_count(rid, expected, count):
    if not 0 <= count <= expected and expected:
        raise ValueError("試驗數量超出登記軌跡。")
    with registry.db(True) as con:
        q = con.execute("UPDATE jobs SET trials=? WHERE id=? AND state='running' AND trials=?",
                        (int(count), registry.check_id(rid), int(expected)))
        if q.rowcount != 1:
            raise registry.Stopped()


def submit(key, expected_hash, *, repeat=False):
    if type(repeat) is not bool or not expected_hash:
        raise ValueError("必須核實研究指紋及重播意向。")
    original, plan, digest = contract.check(key, expected_hash)
    win = plan["windows"][key]
    cfg = original["config"]
    title = "Phase 11 · "+win["title"]+" · "+win["first_scored"]+" 至 "+cfg["end"]
    history = []
    with registry.db() as db:
        rows = db.execute("""SELECT id FROM jobs WHERE state='completed' AND
            json_extract(seal,'$.kind')=? AND json_extract(seal,'$.window')=? AND json_extract(seal,'$.plan_sha256')=?
            ORDER BY created""", (contract.KIND, key, digest))
        history = [r[0] for r in rows]
    if history and not repeat:
        raise ValueError("此窗口已有相同的已完成紀錄，請直接查閱或明確選擇重播。")
    return registry.submit(cfg, title, dict(window=key, kind=contract.KIND, engine=plan["engine"],
                            plan_sha256=digest, source=original["id"], repeat_of=history, **contract.LIMITS))


def execute(rid):
    from . import study
    from ..continuous import resources
    sys.addaudithook(worker._offline)
    runtime.configure()
    try:
        with runtime.try_file_lock(registry.folder()/"worker.lock") as owns, journal.research_slot() as free:
            if not owns or not free:
                raise ValueError("本機另有研究正在運行。")
            job = registry.claim(rid)
            seal = json.loads(job["seal"])
            key = seal["window"]
            if seal["kind"] != contract.KIND or key not in contract.WINDOWS:
                raise ValueError("未登記的研究任務。")
            if resources.inspect({"disk_gb":2})["free_gb"] < 2:
                raise ValueError("本機空間少於兩 GiB。")
            last, msg = 0., "核對研究方案及資料版本。"
            def tick():
                nonlocal last
                if time.monotonic()-last >= 1.5:
                    registry.update(rid, "running", msg)
                    last = time.monotonic()
            def stage(p, note):
                nonlocal msg, last
                msg, last = note, time.monotonic()
                registry.update(rid, "running", msg, p)
                if sys.stdout is not None:
                    print(f"{p:.3f} {note}", flush=True)
            original, plan, digest = contract.check(key, seal["plan_sha256"], tick=tick)
            cfg = original["config"]
            if (json.loads(job["config"]) != cfg or seal["engine"] != plan["engine"] or seal["source"] != original["id"]
                    or any(seal.get(k) is not v for k,v in contract.LIMITS.items())):
                raise ValueError("登記配置變動，不能使用其他模型替代。")
            previous = registry.prior_trials(cfg["start"], cfg["end"])
            trial_max = contract.budget(plan["windows"][key])
            signed = dict(id=rid, window=key, config=cfg, previous_runs=seal["repeat_of"], plan=plan,
                          plan_sha256=digest, prior_trials=previous, trial_reservation=trial_max,
                          engine=plan["engine"], **contract.LIMITS)
            signature = registry.register(rid, 1, signed)
            _reserve_count(rid, 0, trial_max)
            result = study.execute(job, plan, original, signed, signature, tick, stage)
            again = contract.check(key, digest, tick=tick)[0]
            if original["signature"] != again["signature"]:
                raise ValueError("歷史紀錄的來源已發生變化。")
            registry.save(rid, 1, result, 0)
            _reserve_count(rid, trial_max, result["gate"]["new_trials"])
            registry.update(rid, "completed", result["verdict"], 1.)
            return rid
    except registry.Stopped:
        try:
            registry.update(rid, "stopped", "已安全停止，保留已使用樣本及試驗預留紀錄。")
        except registry.Stopped:
            pass
        raise
    except Exception as e:
        try:
            registry.update(rid, "failed", "研究未完成。保留登記和原始資料，未發布部分績效。"+type(e).__name__)
        except registry.Stopped:
            pass
        raise


def launch(key, expected_hash, *, repeat=False):
    """A local, manually initiated, one-shot child with no credentials or remote transport."""
    rid = submit(key, expected_hash, repeat=repeat)
    exe = runtime.ROOT/"engine/.venv/Scripts/python.exe"
    env = {k:v for k,v in os.environ.items() if k.lower() in {"systemroot", "windir", "path", "tmp", "temp",
           "userprofile", "homedrive", "homepath", "localappdata", "appdata", "programdata", "comspec",
           "systemdrive", "programfiles", "commonprogramfiles", "username", "computername", "pathext"}}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1", NUMEXPR_MAX_THREADS="1", ARROW_NUM_THREADS="1")
    if os.environ.get("WINTER_ISOLATED_TEST") == "1":
        env.update(WINTER_ISOLATED_TEST="1", WINTER_TEST_ROOT=str(runtime.storage_root()))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    try:
        proc = subprocess.Popen([str(exe), "-B", "-s", "-m", "winter_agents.phase11.run", "--id", rid],
                    cwd=runtime.ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    except OSError:
        registry.update(rid, "failed", "無法啟動本機歷史研究。")
        raise
    def reap():
        if proc.wait():
            try:
                registry.update(rid, "failed", "本機歷史研究沒有完整結案。")
            except registry.Stopped:
                pass
    threading.Thread(target=reap, daemon=True).start()
    return rid


if __name__ == "__main__":
    sys.addaudithook(worker._offline)
    runtime.configure()
    if len(sys.argv) == 3 and sys.argv[1] == "--id":
        rid = registry.check_id(sys.argv[2])
        with registry.db() as con:
            row = con.execute("SELECT seal FROM jobs WHERE id=? AND state='queued'", (rid,)).fetchone()
            if not row or json.loads(row[0]).get("kind") != contract.KIND:
                raise SystemExit("研究未排隊或不是本階段的登記。")
    elif len(sys.argv) == 3 and sys.argv[1] in contract.WINDOWS:
        rid = submit(sys.argv[1], sys.argv[2])
    else:
        raise SystemExit("需要已登記的窗口和方案 SHA-256。")
    print("JOB", rid, flush=True)
    print("DONE", execute(rid), flush=True)
