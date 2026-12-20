"""User-initiated department lifecycle. A browser rerun never creates a research mandate."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import runtime
from . import store

ENTRY = runtime.ROOT/"run_continuous_research.py"
_RUNKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_NAME = "Winter A3 Research"


def login_command():
    # Use the short base launcher when a long installation path would overflow Windows Startup.
    python = Path(sys.base_prefix)/"pythonw.exe"
    return subprocess.list2cmdline([str(python),"-B",str(ENTRY),"--resume"])


def login_enabled():
    if os.name!="nt" or os.environ.get("WINTER_ISOLATED_TEST")=="1":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,_RUNKEY) as k:
            return winreg.QueryValueEx(k,_NAME)[0]==login_command()
    except OSError:
        return False


def set_login(enabled, *, confirmed=False):
    """Optional Windows Startup Apps entry, installed only on a deliberate control-panel action."""
    if (confirmed is not True or type(enabled) is not bool or os.name!="nt" or
            os.environ.get("WINTER_ISOLATED_TEST")=="1"):
        raise ValueError("只可在正式控制台明確設定 Windows 登入恢復。")
    import winreg
    cmd=login_command()
    if (len(cmd)>259 or not ENTRY.is_file() or not (Path(sys.base_prefix)/"pythonw.exe").is_file()
            or not (runtime.ENGINE/".venv"/"Scripts"/"python.exe").is_file()):
        raise ValueError("登入捷徑路徑無效，仍可由 Winter 啟動時恢復。")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,_RUNKEY,0,winreg.KEY_READ|winreg.KEY_SET_VALUE) as k:
        try:
            previous=winreg.QueryValueEx(k,_NAME)[0]
        except FileNotFoundError:
            previous=None
        if previous and previous!=cmd:
            raise ValueError("已有其他位置的同名啟動項，本次未更改。")
        if enabled:
            winreg.SetValueEx(k,_NAME,0,winreg.REG_SZ,cmd)
        elif previous:
            winreg.DeleteValue(k,_NAME)
    return login_enabled()


def _flags():
    return getattr(subprocess,"CREATE_NO_WINDOW",0)|getattr(subprocess,"BELOW_NORMAL_PRIORITY_CLASS",0)


def _spawn(mode):
    python = runtime.ENGINE/".venv"/"Scripts"/"python.exe"
    if not python.exists():
        python=Path(sys.executable)
    env={k:v for k,v in os.environ.items() if k.lower() in {
        "systemroot","windir","path","tmp","temp","userprofile","homedrive","homepath",
        "localappdata","appdata","programdata","comspec","systemdrive","programfiles","programfiles(x86)",
        "commonprogramfiles","username","computername","pathext"}}
    env.update(PYTHONDONTWRITEBYTECODE="1",PYTHONUTF8="1",OMP_NUM_THREADS="1",OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1",NUMEXPR_MAX_THREADS="1",ARROW_NUM_THREADS="1")
    if os.environ.get("WINTER_ISOLATED_TEST")=="1":
        env.update(WINTER_ISOLATED_TEST="1",WINTER_TEST_ROOT=str(runtime.storage_root()))
    return subprocess.Popen([str(python),"-B",str(ENTRY),mode],cwd=runtime.ROOT,env=env,
                            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                            creationflags=_flags(),close_fds=True)


def ensure():
    if not store.active():
        return False
    where=store.folder()
    where.mkdir(parents=True,exist_ok=True)
    with runtime.try_file_lock(where/"watch.lock") as free:
        if not free:
            return True
    with runtime.try_file_lock(where/"start.lock") as first:
        if first and store.active():
            _spawn("--resume")
    return True


def control(action):
    changed=store.command(action)
    if store.active():
        ensure()
    return changed


def watcher():
    where=store.folder()
    where.mkdir(parents=True,exist_ok=True)
    with runtime.try_file_lock(where/"watch.lock") as acquired:
        if not acquired:
            return
        while store.active():
            child=_spawn("--worker")
            code=child.wait()
            if not store.active():
                break
            if code:
                from . import service
                service.fail(RuntimeError("worker stopped"))
            if code==0:
                # Another process may still hold the worker lock. Never kill it.
                time.sleep(4)
            else:
                time.sleep(8)


def worker():
    from . import service, resources
    with runtime.try_file_lock(store.folder()/"worker.lock") as acquired:
        if not acquired:
            return
        stop=threading.Event()
        def heartbeat():
            while not stop.wait(12):
                try:
                    store.beat(resources.inspect())
                except Exception:
                    continue
        thread=threading.Thread(target=heartbeat,daemon=True,name="A3 research heartbeat")
        store.beat(resources.inspect())
        thread.start()
        try:
            while True:
                state=store.status()
                if state["intent"]=="off" or (state["intent"]=="pause" and state["phase"]!="pausing"):
                    break
                try:
                    service.step()
                except Exception as exc:
                    service.fail(exc)
                state=store.status()
                if state["intent"]=="off" or state["intent"]=="pause" and state["phase"]!="pausing":
                    break
                # Stop and pause are read every two seconds, even across overnight budget waits.
                delay=min(60,max(1.,state["wake"]-store.now()))
                due=time.monotonic()+delay
                while time.monotonic()<due:
                    time.sleep(min(2,max(.05,due-time.monotonic())))
                    current=store.status()
                    if (current["intent"],current["wake"],current["revision"])!=(
                            state["intent"],state["wake"],state["revision"]):
                        break
        finally:
            stop.set()
            thread.join(timeout=3)
            with store.connect(True) as db:
                db.execute("UPDATE cr_control SET pid=0 WHERE pid=?",(os.getpid(),))


def resume_on_boot():
    """A Winter restart only recovers a user's already-running department. No trading dependencies."""
    def recover():
        try:
            ensure()
        except Exception:
            # Unavailable research storage must never block the trading/news services.
            return
    if os.environ.get("WINTER_ISOLATED_TEST")!="1":
        threading.Thread(target=recover,daemon=True,name="Winter A3 startup check").start()
