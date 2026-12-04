# SPDX-License-Identifier: AGPL-3.0-only
"""How fast a drive answers small random reads, for model data read from disk on
demand (Qwen4's n-gram table: llama.cpp reads 16 rows of it per token straight
from the file instead of keeping 11.5 GB in RAM).

One short measurement per drive (about half a second, cached in settings):
random 4 KiB reads from several threads at once, with the operating system's
file cache bypassed, so the number is the drive's and not the RAM's. An NVMe
drive answers 100,000+ such reads a second, a SATA SSD tens of thousands, a
spinning disk one or two hundred.
"""
from __future__ import annotations

import os
import random
import sys
import threading
import time

from accuretta.core.paths import SETTINGS_FILE
from accuretta.core.persistence import load_json
from accuretta.core.persistence import save_json

_BLOCK = 4096
_THREADS = 8
_SECONDS = 0.4
_SETTINGS_KEY = "_storage_read_probe"


def _volume_key(path: str) -> str:
    try:
        return str(os.stat(path).st_dev)
    except OSError:
        return ""


def _reader_windows(path: str):
    """Open `path` unbuffered; returns (read(offset) -> bool, close())."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                             ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    k32.ReadFile.restype = wintypes.BOOL
    k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, wintypes.LPVOID, wintypes.DWORD]
    k32.SetFilePointerEx.restype = wintypes.BOOL
    k32.VirtualAlloc.argtypes = [wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
    k32.VirtualAlloc.restype = wintypes.LPVOID
    k32.VirtualFree.argtypes = [wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    GENERIC_READ, SHARE_RW, OPEN_EXISTING = 0x80000000, 0x3, 3
    NO_BUFFERING, RANDOM_ACCESS = 0x20000000, 0x10000000
    h = k32.CreateFileW(path, GENERIC_READ, SHARE_RW, None, OPEN_EXISTING,
                        NO_BUFFERING | RANDOM_ACCESS, None)
    if h in (None, wintypes.HANDLE(-1).value):
        raise OSError("can't open unbuffered")
    buf = k32.VirtualAlloc(None, _BLOCK, 0x3000, 0x04)      # page-aligned, as unbuffered I/O needs
    got = wintypes.DWORD(0)

    def read(off: int) -> bool:
        return bool(k32.SetFilePointerEx(h, off, None, 0)
                    and k32.ReadFile(h, buf, _BLOCK, ctypes.byref(got), None)) and got.value == _BLOCK

    def close() -> None:
        k32.VirtualFree(buf, 0, 0x8000)
        k32.CloseHandle(h)

    return read, close


def _reader_posix(path: str):
    import mmap

    if sys.platform == "darwin":
        import fcntl
        fd = os.open(path, os.O_RDONLY)
        fcntl.fcntl(fd, 48, 1)                                  # F_NOCACHE
    else:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECT", 0))
        if not getattr(os, "O_DIRECT", 0):
            os.close(fd)
            raise OSError("no direct I/O")
    buf = mmap.mmap(-1, _BLOCK)                                 # page-aligned, as O_DIRECT needs

    def read(off: int) -> bool:
        return os.preadv(fd, [buf], off) == _BLOCK

    def close() -> None:
        buf.close()
        os.close(fd)

    return read, close


def _measure(path: str, seconds: float = _SECONDS, threads: int = _THREADS, rounds: int = 3) -> float:
    """Random 4 KiB reads per second from `path`, file cache bypassed: the
    best of a few short rounds, because anything else reading the drive only
    makes a round slower (seen 2026-12-04: 6,300 reads/s on an NVMe drive that
    does 63,000, the first time a freshly downloaded file was opened). 0.0
    when unbuffered reads aren't possible here."""
    best = 0.0
    for _ in range(max(rounds, 1)):
        best = max(best, _measure_round(path, seconds / max(rounds, 1), threads))
    return best


def _measure_round(path: str, seconds: float, threads: int) -> float:
    size = os.path.getsize(path)
    blocks = size // _BLOCK - 1
    if blocks < 1024:
        return 0.0
    opener = _reader_windows if os.name == "nt" else _reader_posix
    counts = [0] * threads
    failed = []
    stop = time.perf_counter() + seconds

    def work(i: int) -> None:
        rng = random.Random(i * 7919 + int(time.time()))
        try:
            read, close = opener(path)
        except Exception as e:
            failed.append(e)
            return
        try:
            while time.perf_counter() < stop:
                if not read(rng.randrange(blocks) * _BLOCK):
                    failed.append("short read")
                    return
                counts[i] += 1
        finally:
            close()

    start = time.perf_counter()
    pool = [threading.Thread(target=work, args=(i,), daemon=True) for i in range(threads)]
    for t in pool:
        t.start()
    for t in pool:
        t.join(seconds + 30)
    elapsed = max(time.perf_counter() - start, 1e-3)
    # A thread that couldn't read takes nothing away from the others' count,
    # but most must work for the number to mean the drive.
    if len(failed) * 2 > threads or not sum(counts):
        return 0.0
    return sum(counts) / elapsed


def storage_read_iops(path: str) -> float:
    """Random 4 KiB reads per second the drive holding `path` sustains, from
    a cached measurement per drive; 0.0 when it can't be measured."""
    vol = _volume_key(path)
    if not vol:
        return 0.0
    raw = load_json(SETTINGS_FILE, {})
    cached = (raw.get(_SETTINGS_KEY) or {}) if isinstance(raw, dict) else {}
    if isinstance(cached, dict) and isinstance(cached.get(vol), (int, float)) and cached[vol] > 0:
        return float(cached[vol])
    try:
        iops = _measure(path)
    except Exception:
        iops = 0.0
    if iops > 0:
        try:
            # Merge into the raw file (not get_settings()) so a concurrent
            # settings write can't be clobbered.
            raw = load_json(SETTINGS_FILE, {})
            if isinstance(raw, dict):
                probes = raw.get(_SETTINGS_KEY) if isinstance(raw.get(_SETTINGS_KEY), dict) else {}
                probes[vol] = round(iops)
                raw[_SETTINGS_KEY] = probes
                save_json(SETTINGS_FILE, raw)
        except Exception:
            pass
    return iops
