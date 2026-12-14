"""Independent, local process supervisor for Winter. No broker or model interfaces."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from uuid import uuid4

from runtime import SERVICE_LOCK, try_file_lock
from .ops_supervisor_backup import HK, UTC, atomic_json, backup, within
from .ops_supervisor_health import inspect

POLL = 20
STALE = 90
BACKOFF = (10, 30, 60, 120, 300, 600)


def _now():
    return datetime.now(UTC)


def _read(path):
    try:
        if path.stat().st_size > 256 * 1024:
            return {}
        content = json.loads(path.read_text(encoding="utf-8"))
        return content if isinstance(content, dict) else {}
    except (OSError, ValueError):
        return {}


def _at(root, name):
    return within(root, "data/ops/" + name)


def snapshot(root):
    """Read without starting the service, touching locks or opening account databases."""
    result = dict(mode="offline", observed_at=None, alerts=[], backup={})
    result.update(_read(_at(root, "status.json")))
    try:
        age = (_now() - datetime.fromisoformat(result["observed_at"])).total_seconds()
    except (TypeError, ValueError, OverflowError):
        age = float("inf")
    result["online"] = result["mode"] not in ("offline", "stopped", "failed") and -60 <= age <= STALE
    if result["mode"] not in ("offline", "stopped") and not result["online"]:
        result["alerts"] = [*(result["alerts"] or []), dict(code="supervisor_offline", level="error",
                           message="獨立監察已中斷，請檢查服務。", since=result["observed_at"])]
    result["backup"] = _read(_at(root, "backups/latest.json"))
    return result


def request_stop(root):
    """A stop request is bound to the observed supervisor, never an unrelated PID."""
    status = snapshot(root)
    if not status["online"] or not status.get("session"):
        return False
    atomic_json(_at(root, "stop.json"), {"session": status["session"]})
    return True


def _probe(root, port):
    # Direct loopback only. Never use HTTP proxy settings or follow redirects.
    conn = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", "/api/health", headers={"Connection": "close"})
        response = conn.getresponse()
        if response.status != 200:
            return None
        data = json.loads(response.read(65537))
        if (isinstance(data, dict) and data.get("service") == "winter-commander"
                and data.get("status") == "ready" and data.get("installation") == str(root)
                and isinstance(data.get("forward_workers", {}), dict)):
            return data
    except (HTTPException, OSError, ValueError, RecursionError):
        pass
    finally:
        conn.close()
    return None


def _spawn(code, port, workers):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # stdin is a private lifetime pipe. A supervisor crash closes it automatically.
    return subprocess.Popen(
        [sys.executable, "-I", "-B", str(code / "scripts" / "winter_supervisor.py"),
         "--managed-child", "--port", str(port), "--workers", str(workers)],
        stdin=subprocess.PIPE, cwd=code, creationflags=flags, close_fds=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=os.name != "nt")


def _shutdown(child):
    if child is None:
        return
    if child.stdin:
        child.stdin.close()
    if child.poll() is not None:
        return
    try:
        child.wait(timeout=30)
    except subprocess.TimeoutExpired:
        # A Popen handle, never a PID taken from a file or another server.
        child.terminate()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=10)


def _events(root, records):
    if not records:
        return
    path = _at(root, "alerts.jsonl")
    if path.is_file() and path.stat().st_size >= 2_000_000:
        os.replace(path, _at(root, "alerts.previous.jsonl"))
    with path.open("a", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")


class Supervisor:
    def __init__(self, root, code, port=8766, workers=1):
        self.root = Path(root).resolve()
        self.code = Path(code).resolve()
        self.port, self.workers = port, workers
        self.session = uuid4().hex
        self.start = self.healthy_since = self.retry_at = self.next_backup = None
        self.child = self.future = self.pool = None
        self.mode = "starting"
        self.failures = self.misses = 0
        self.alerts = {}
        self.backup_error = False

    def publish(self, now, issues):
        stamp = now.isoformat()
        records = []
        for key, item in issues.items():
            prior = self.alerts.get(key, {})
            item["since"] = prior.get("since", stamp)
            if item != prior:
                records.append(dict(item, at=stamp, event="opened"))
        for key in self.alerts.keys() - issues.keys():
            records.append(dict(self.alerts[key], at=stamp, event="resolved"))
        _events(self.root, records)
        self.alerts = issues
        status = dict(mode=self.mode, session=self.session, pid=os.getpid(), port=self.port,
                      observed_at=stamp, alerts=sorted(issues.values(), key=lambda a: a["code"]),
                      failures=self.failures, misses=self.misses,
                      child_pid=self.child.pid if self.child else None,
                      retry_at=self.retry_at.isoformat() if self.retry_at else None)
        atomic_json(_at(self.root, "status.json"), status)

    def _failed(self, now):
        _shutdown(self.child)
        self.child = self.start = self.healthy_since = None
        self.failures += 1
        self.misses = 0
        self.mode = "backoff"
        self.retry_at = now + timedelta(seconds=BACKOFF[min(self.failures, len(BACKOFF)) - 1])

    def _backup(self, now, issues):
        if self.future is not None and self.future.done():
            try:
                self.future.result()
            except Exception:
                self.backup_error = True
                self.next_backup = now + timedelta(minutes=15)
            else:
                self.backup_error = False
                self.next_backup = None
            self.future = None
        if self.backup_error:
            issues["backup_failed"] = dict(code="backup_failed", level="error",
                message="自動備份或還原驗證失敗，保留舊備份，15 分鐘後重試。")
        if self.pool is None or self.future is not None or (self.next_backup and now < self.next_backup):
            return
        receipt = _read(_at(self.root, "backups/latest.json"))
        today = now.astimezone(HK).date()
        slot = f"winter-{today.toordinal() % 7}.zip"
        if (receipt.get("day") == today.isoformat() and receipt.get("file") == slot
                and _at(self.root, "backups/" + slot).is_file()):
            return
        self.future = self.pool.submit(backup, self.root, now)

    def step(self, now):
        """One bounded poll. False means a clean exit that should remain stopped."""
        issues = {}
        health = _probe(self.code, self.port)
        if self.child is not None:
            exit_code = self.child.poll()
            if exit_code is not None:
                if exit_code == 0:
                    _shutdown(self.child)
                    self.child = None
                    if health is None:
                        return False
                    self.mode = "observing"
                else:
                    self._failed(now)
        if health is not None:
            self.misses = 0
            self.mode = "managed" if self.child is not None else "observing"
            self.healthy_since = self.healthy_since or now
            if now - self.healthy_since >= timedelta(minutes=5):
                self.failures = 0
            self.retry_at = None
            issues.update(inspect(self.root, now, health))
            self._backup(now, issues)
        elif self.mode == "observing":
            self.misses += 1
            issues["external_unavailable"] = dict(code="external_unavailable", level="error",
                message="已開啟的外部 Winter 暫時無回應，監察器不會終止該程序。")
            if self.misses >= 3:
                with try_file_lock(within(self.root, SERVICE_LOCK)) as free:
                    if free:
                        self.publish(now, issues)
                        return False
        elif self.child is not None:
            self.misses += 1
            self.healthy_since = None
            if self.misses >= 3:
                issues["service_stalled"] = dict(code="service_stalled", level="error",
                    message="Winter 連續三次未回應，將在啟動寬限時間後重啟自有程序。")
                if now - self.start >= timedelta(seconds=120):
                    self._failed(now)
        elif self.retry_at is None or now >= self.retry_at:
            with try_file_lock(within(self.root, SERVICE_LOCK)) as free:
                available = free
            if available:
                try:
                    self.child = _spawn(self.code, self.port, self.workers)
                    self.start, self.retry_at, self.mode = now, None, "starting"
                except OSError:
                    self._failed(now)
            else:
                self.mode = "locked"
                issues["lock_held"] = dict(code="lock_held", level="warning",
                    message="其他服務或離線備份正在使用這個安裝目錄，等待鎖釋放。")
        if self.mode == "backoff":
            issues["restart_pending"] = dict(code="restart_pending", level="error",
                message="Winter 意外停止，已安排延遲重啟。")
        elif self.mode == "starting" and self.failures:
            issues["restart_pending"] = dict(code="restart_pending", level="error",
                message="正在重啟 Winter，等待新的健康回應。")
        self.publish(now, issues)
        return True

    def run(self, stopped=None):
        stopped = stopped or Event()
        _at(self.root, "").mkdir(parents=True, mode=0o700, exist_ok=True)
        with try_file_lock(_at(self.root, "supervisor.lock")) as held:
            if not held:
                return 0
            self.pool = ThreadPoolExecutor(1, thread_name_prefix="winter-backup")
            failed = False
            try:
                while not stopped.is_set():
                    if _read(_at(self.root, "stop.json")).get("session") == self.session:
                        break
                    if not self.step(_now()):
                        break
                    for _ in range(POLL):
                        if stopped.wait(1) or _read(_at(self.root, "stop.json")).get("session") == self.session:
                            break
                        if self.child is not None and self.child.poll() is not None:
                            break
                        if self.retry_at and _now() >= self.retry_at:
                            break
            except KeyboardInterrupt:
                pass
            except Exception:
                failed = True
                raise
            finally:
                self.mode = "failed" if failed else "stopped"
                try:
                    _shutdown(self.child)
                finally:
                    self.child = None
                    self.pool.shutdown(wait=True, cancel_futures=True)
                    issues = dict(self.alerts)
                    if failed:
                        issues["supervisor_error"] = dict(code="supervisor_error", level="error",
                            message="監護程序異常，請核對本機狀態。")
                    self.publish(_now(), issues)
        return 0
