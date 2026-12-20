"""Small, dependency-free resource snapshots. Run the one compute worker below normal priority."""
from __future__ import annotations

import ctypes
import os
import shutil
import time

from . import store


class _Memory(ctypes.Structure):
    _fields_=[("length",ctypes.c_uint32),("load",ctypes.c_uint32)]+[
        (k,ctypes.c_uint64) for k in ("total","available","page","page_free","virtual","virtual_free","extended")]


def ticks():
    if os.name!="nt":
        return None
    values=[ctypes.c_uint64() for _ in range(3)]
    if not ctypes.windll.kernel32.GetSystemTimes(*(ctypes.byref(x) for x in values)):
        return None
    idle,kernel,user=(v.value for v in values)
    return idle,kernel+user


def inspect(config=None):
    config=config or store.status()["config"]
    folder=store.folder()
    folder.mkdir(parents=True,exist_ok=True)
    free=round(shutil.disk_usage(folder).free/2**30,2)
    ram=cpu=None
    if os.name=="nt":
        memory=_Memory()
        memory.length=ctypes.sizeof(memory)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
            ram=round(memory.available/2**30,2)
        one=ticks()
        time.sleep(.2)
        two=ticks()
        if one and two and two[1]>one[1]:
            cpu=round(max(0.,min(100.,100-100*(two[0]-one[0])/(two[1]-one[1]))),1)
    issues=[]
    if free<config["disk_gb"]:
        issues.append("磁碟可用空間不足")
    if ram is not None and ram<1.5:
        issues.append("可用記憶體低於 1.5 GiB")
    if cpu is not None and cpu>=90:
        issues.append("處理器負載達 90%")
    return dict(free_gb=free,ram_gb=ram,cpu=cpu,ok=not issues,issues=issues,at=store.now())
