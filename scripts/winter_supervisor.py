"""Run the local Winter supervisor or inspect/recover its verified backup archives."""
import argparse
import _thread
import json
import os
from pathlib import Path
import signal
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import runtime
from winter_agents.ops_supervisor import Supervisor, request_stop, snapshot
from winter_agents.ops_supervisor_backup import backup, restore


def _wait_for_parent(fd):
    if os.name != "nt":
        os.read(fd, 1)
        return
    # A blocking CRT read on stdin holds the descriptor lock while NumPy and
    # other Windows extensions initialize their standard streams. Probe the
    # underlying pipe instead so native imports can run and shutdown is timely.
    import ctypes
    import msvcrt
    from ctypes import wintypes
    from time import sleep
    handle = msvcrt.get_osfhandle(fd)
    peek = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
    peek.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                     wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPDWORD]
    peek.restype = wintypes.BOOL
    pending = wintypes.DWORD()
    while peek(handle, None, 0, None, ctypes.byref(pending), None) and not pending.value:
        sleep(0.3)


def _child(port, workers):
    # Stop the managed server using its normal KeyboardInterrupt shutdown path.
    # A raw pipe read avoids a daemon thread holding a buffered reader on exit.
    fd = sys.stdin.fileno()
    def lifetime():
        try:
            _wait_for_parent(fd)
        finally:
            _thread.interrupt_main()
    threading.Thread(name="winter-supervisor-lifetime", target=lifetime, daemon=True).start()
    try:
        import server
        return server.main(["--background", "--port", str(port), "--workers", str(workers)])
    except KeyboardInterrupt:
        return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--port", type=int, default=8766)
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument("--managed-child", action="store_true", help=argparse.SUPPRESS)
    commands.add_argument("--status", action="store_true", help="Display the last local status")
    commands.add_argument("--stop", action="store_true", help="Ask this installation's supervisor to stop")
    commands.add_argument("--backup-now", action="store_true", help="Run one online backup and trial restore")
    commands.add_argument("--restore", type=Path, help="Verify into a new directory using --out-dir")
    parser.add_argument("--out-dir", type=Path)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("invalid port")
    if bool(args.restore) != bool(args.out_dir):
        parser.error("use --restore and --out-dir together")
    root = runtime.storage_root()
    if args.managed_child:
        return _child(args.port, args.workers)
    if args.status:
        data = snapshot(root)
    elif args.stop:
        data = {"requested": request_stop(root)}
    elif args.backup_now:
        data = backup(root)
    elif args.restore:
        out = args.out_dir.absolute()
        if out.resolve().is_relative_to(root.resolve()) or out.resolve().is_relative_to(ROOT):
            parser.error("restore outside the live installation")
        manifest = restore(args.restore, out)
        data = {"verified": True, "day": manifest["day"], "stores": len(manifest["files"])}
    else:
        stopped = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stopped.set())
        return Supervisor(root, ROOT, args.port, args.workers).run(stopped)
    if sys.stdout:
        print(json.dumps(data, indent=2, ensure_ascii=not sys.stdout.isatty()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
