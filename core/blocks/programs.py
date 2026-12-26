"""The programs running on this PC (docs/09-exceptions.md RCV-013, SYS-001).

One job: their names, and which of them use the most memory of their own. Linux reads
/proc, Windows a process snapshot; a program the OS does not let us read is left out.
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

PROC = Path("/proc")
_PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096


def program_names(proc: Path | None = None) -> set[str]:
    """Every running program's name, in lower case (Windows: without ``.exe``)."""
    return {name.lower() for name, _ in _programs(proc, memory=False)}


def top_memory(n: int = 3, proc: Path | None = None) -> list[dict[str, Any]]:
    """The ``n`` programs with the most memory of their own (``name``, ``mb``); a program's
    processes (a browser's twenty) are added up."""
    used: Counter[str] = Counter()
    for name, size in _programs(proc, memory=True):
        used[name] += size
    return [{"name": name, "mb": round(size / 2**20)} for name, size in used.most_common(n)
            if size > 0]  # fmt: skip


def _programs(proc: Path | None, memory: bool) -> Iterator[tuple[str, int]]:
    """(name, bytes of its own memory) of every process; 0 bytes when not asked for."""
    if sys.platform == "win32" and proc is None:
        return _from_snapshot(memory)
    return _from_proc(proc or PROC, memory)


def _from_proc(proc: Path, memory: bool) -> Iterator[tuple[str, int]]:
    if not proc.is_dir():
        return
    for pid in os.listdir(proc):
        if not pid.isdigit():
            continue
        try:
            with open(f"{proc}/{pid}/comm", "rb") as f:
                name = f.read().decode(errors="replace").strip()
            pages = 0
            if memory:
                with open(f"{proc}/{pid}/statm", "rb") as f:
                    _, resident, shared = f.read().split()[:3]
                pages = max(0, int(resident) - int(shared))
        except (OSError, ValueError):
            continue  # it ended meanwhile
        yield name, pages * _PAGE


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    from core.blocks.resource_monitor import ProcessMemory

    class _Entry(ctypes.Structure):  # PROCESSENTRY32W
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    # this block's own handle on the DLL: the types set here are nobody else's
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
    _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.K32GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(ProcessMemory), wintypes.DWORD,
    ]  # fmt: skip
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _TH32CS_SNAPPROCESS = 0x2
    _QUERY_LIMITED = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
    _INVALID = ctypes.c_void_p(-1).value

    def _from_snapshot(memory: bool) -> Iterator[tuple[str, int]]:
        snap = _k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if snap in (None, _INVALID):
            return
        try:
            entry = _Entry(dwSize=ctypes.sizeof(_Entry))
            more = _k32.Process32FirstW(snap, ctypes.byref(entry))
            while more:
                name = entry.szExeFile
                name = name[:-4] if name.lower().endswith(".exe") else name
                yield name, _own_memory(entry.th32ProcessID) if memory else 0
                more = _k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            _k32.CloseHandle(snap)

    def _own_memory(pid: int) -> int:
        """Bytes of this process alone, in memory now: its working set also counts what it
        shares, its private bytes also what is not in memory; the smaller is the nearest."""
        handle = _k32.OpenProcess(_QUERY_LIMITED, False, pid)
        if not handle:
            return 0  # a protected program
        try:
            m = ProcessMemory(cb=ctypes.sizeof(ProcessMemory))
            if not _k32.K32GetProcessMemoryInfo(handle, ctypes.byref(m), m.cb):
                return 0
            return int(min(m.WorkingSetSize, m.PagefileUsage))
        finally:
            _k32.CloseHandle(handle)
