"""Explicit, foreground-only AC power guard. No login registration, restart or paper execution."""
import argparse
from contextlib import closing
import ctypes
from datetime import datetime, timedelta, timezone
import os
import sqlite3
import time

if __name__ == "__main__":
    import runtime
    runtime.configure()
from . import macro_coverage as coverage
from . import vibe_paper_desk as desk, vibe_paper_quotes as cal


class _Power(ctypes.Structure):
    _fields_ = [(name,ctypes.c_ubyte) for name in ("ac","flag","charge","saver")] + [
        ("seconds",ctypes.c_uint32),("lifetime",ctypes.c_uint32)]


def ac():
    if os.name != "nt":
        return False
    power = _Power()
    status = ctypes.WinDLL("kernel32",use_last_error=True).GetSystemPowerStatus
    status.argtypes = [ctypes.POINTER(_Power)]
    status.restype = ctypes.c_int
    return bool(status(ctypes.byref(power)) and power.ac == 1 and not power.saver)


def hold(enable):
    set_state = ctypes.WinDLL("kernel32", use_last_error=True).SetThreadExecutionState
    set_state.argtypes = [ctypes.c_uint32]
    set_state.restype = ctypes.c_uint32
    if not set_state(0x80000001 if enable else 0x80000000):
        raise OSError("Windows 未接受暫時防休眠要求。")


def accounts(now):
    path = desk._db()
    if not path.is_file():
        return []
    rows = []
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True,timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"realtime_accounts","desks"} <= tables:
            return []
        for key, body, digest in db.execute("""SELECT d.id,d.body,d.digest FROM desks d
                            JOIN realtime_accounts r ON d.id=r.desk_id"""):
            rec = desk._unpack((body,digest))
            if (rec.get("id")==key and rec.get("state")=="active" and rec.get("mode")=="forward_paper"
                    and not rec.get("deleted_at") and rec.get("strategy_kind")=="macro"):
                rows.append(coverage.warnings(db,key,now,tables,rec))
    return rows


def window(now):
    day = coverage._at(now).astimezone(cal.NY).date()
    if not cal.session(day):
        return None
    start, close, _ = coverage._span(day.isoformat())
    end = close + timedelta(minutes=20)
    return end if start - timedelta(minutes=30) <= now < end else None


def watch(enabled=False, *, clock=lambda: datetime.now(timezone.utc), sleep=time.sleep, output=print):
    now = clock()
    end = window(now)
    if not end:
        output("目前不在美股開市前半小時至收市後二十分鐘的時段內。")
        return "outside"
    active = accounts(now)
    if not active:
        output("沒有啟用中的宏觀模擬帳戶。")
        return "inactive"
    output(f"紐約時間 {now.astimezone(cal.NY):%Y-%m-%d %H:%M}，本次最晚 {end:%H:%M} 結束。")
    if not enabled:
        output("只讀檢查，未申請防休眠。")
        for alerts in active:
            for _, message in alerts:
                output(message)
        return "status"
    if not ac():
        output("未核實交流供電或正在節電，已退出。")
        return "battery"
    output("僅暫時阻止系統因閒置而休眠，不啟動交易或服務。可隨時按 Ctrl+C 結束。")
    hold(True)
    try:
        last, status = now, None
        while now < end:
            if now < last or window(now)!=end or not ac():
                return "power_or_time"
            if not active:
                return "inactive"
            warnings = [message for items in active for _,message in items]
            if status != warnings or now-last >= timedelta(minutes=10):
                output(f"{now.astimezone(cal.NY):%H:%M:%S}  " + (" · ".join(warnings) or "當下未見超時警示，仍需核對收市紀錄。"))
                status, last = warnings, now
            sleep(min(30,(end-now).total_seconds()))
            now = clock()
            if now < end:
                active = accounts(now)
        return "closed"
    finally:
        hold(False)
        output("本次暫時防休眠已解除。")


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep-awake", action="store_true")
    try:
        watch(parser.parse_args().keep_awake)
    except KeyboardInterrupt:
        print("已停止。")
