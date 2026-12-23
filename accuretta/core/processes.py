# SPDX-License-Identifier: AGPL-3.0-only
"""Running processes on this PC: start times, parents, names, program paths, command
lines, working folders, listening ports.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import ctypes
import ipaddress
import os


def _process_table() -> dict[int, tuple[int, str]]:
    """{pid: (parent pid, image name lower-case without .exe)}. {} when it
    can't be told."""
    table: dict[int, tuple[int, str]] = {}
    try:
        if os.name == "nt":
            from ctypes import wintypes

            class _Entry(ctypes.Structure):
                _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                            ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                            ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                            ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                            ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]
            k32 = ctypes.windll.kernel32
            k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            snap = k32.CreateToolhelp32Snapshot(0x2, 0)
            if not snap or snap == wintypes.HANDLE(-1).value:
                return {}
            try:
                entry = _Entry()
                entry.dwSize = ctypes.sizeof(_Entry)
                ok = k32.Process32FirstW(snap, ctypes.byref(entry))
                while ok:
                    name = str(entry.szExeFile or "").lower()
                    table[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID),
                                                       name[:-4] if name.endswith(".exe") else name)
                    ok = k32.Process32NextW(snap, ctypes.byref(entry))
            finally:
                k32.CloseHandle(snap)
        else:
            for pid in os.listdir("/proc"):
                if not pid.isdigit():
                    continue
                try:
                    with open(f"/proc/{pid}/stat", "r") as f:
                        raw = f.read()
                    name = raw[raw.find("(") + 1:raw.rfind(")")].lower()
                    table[int(pid)] = (int(raw.rsplit(")", 1)[1].split()[1]), name)
                except (OSError, ValueError, IndexError):
                    continue
    except Exception:
        return {}
    return table


def _proc_image_path(pid: int) -> str:
    """Full path of a running process's program, or "" when it can't be read."""
    try:
        if os.name == "nt":
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                       wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k32.OpenProcess(0x1000, False, int(pid))
            if not h:
                return ""
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(1024)
                if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    return buf.value
            finally:
                k32.CloseHandle(h)
            return ""
        return os.readlink(f"/proc/{int(pid)}/exe")
    except Exception:
        return ""


def _process_parent_map() -> dict[int, int]:
    """{pid: parent pid} for every running process. {} when it can't be told."""
    parents: dict[int, int] = {}
    try:
        if os.name == "nt":
            from ctypes import wintypes

            class _Entry(ctypes.Structure):
                _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                            ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                            ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                            ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                            ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]
            k32 = ctypes.windll.kernel32
            k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            snap = k32.CreateToolhelp32Snapshot(0x2, 0)         # TH32CS_SNAPPROCESS
            if not snap or snap == wintypes.HANDLE(-1).value:
                return {}
            try:
                entry = _Entry()
                entry.dwSize = ctypes.sizeof(_Entry)
                ok = k32.Process32FirstW(snap, ctypes.byref(entry))
                while ok:
                    parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
                    ok = k32.Process32NextW(snap, ctypes.byref(entry))
            finally:
                k32.CloseHandle(snap)
        else:
            for name in os.listdir("/proc"):
                if not name.isdigit():
                    continue
                try:
                    with open(f"/proc/{name}/stat", "r") as f:
                        ppid = int(f.read().rsplit(")", 1)[1].split()[1])
                except (OSError, ValueError, IndexError):
                    continue
                parents[int(name)] = ppid
    except Exception:
        return {}
    return parents


def _proc_create_time(pid: int) -> float | None:
    """When the running process `pid` started (epoch seconds), or None if it's gone."""
    try:
        if os.name == "nt":
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(ctypes.c_uint64)] * 4
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k32.OpenProcess(0x1000, False, int(pid))         # QUERY_LIMITED_INFORMATION
            if not h:
                return None
            try:
                code = wintypes.DWORD(0)
                if k32.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != 259:
                    return None                                  # exited (not STILL_ACTIVE)
                created, ended, kernel, user = (ctypes.c_uint64() for _ in range(4))
                if not k32.GetProcessTimes(h, ctypes.byref(created), ctypes.byref(ended),
                                           ctypes.byref(kernel), ctypes.byref(user)):
                    return None
                return created.value / 1e7 - 11644473600.0       # FILETIME -> epoch
            finally:
                k32.CloseHandle(h)
        with open(f"/proc/{int(pid)}/stat", "r") as f:
            ticks = int(f.read().rsplit(")", 1)[1].split()[19])
        with open("/proc/stat", "r") as f:
            boot = next(int(line.split()[1]) for line in f if line.startswith("btime "))
        return boot + ticks / os.sysconf("SC_CLK_TCK")
    except Exception:
        return None


def _tcp_listeners() -> list[tuple[str, int, int]]:
    """(address, port, pid) of every TCP socket that accepts connections."""
    out: list[tuple[str, int, int]] = []
    try:
        if os.name == "nt":
            from ctypes import wintypes
            fn = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
            fn.restype = wintypes.DWORD
            fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                           wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
            # AF_INET rows are MIB_TCPROW_OWNER_PID (24 bytes), AF_INET6 rows
            # MIB_TCP6ROW_OWNER_PID (56); class 3 = TCP_TABLE_OWNER_PID_LISTENER.
            for family, row_size in ((2, 24), (23, 56)):
                size = wintypes.DWORD(0)
                fn(None, ctypes.byref(size), False, family, 3, 0)
                raw = b""
                for _ in range(4):
                    buf = ctypes.create_string_buffer(size.value + 4096)
                    size.value = len(buf)
                    rc = fn(buf, ctypes.byref(size), False, family, 3, 0)
                    if rc == 0:
                        raw = buf.raw
                        break
                    if rc != 122:                                # ERROR_INSUFFICIENT_BUFFER
                        break
                count = int.from_bytes(raw[:4], "little") if raw else 0
                for i in range(count):
                    row = raw[4 + i * row_size: 4 + (i + 1) * row_size]
                    if len(row) < row_size:
                        break
                    if family == 2:
                        addr, port, pid = row[4:8], row[8:10], row[20:24]
                    else:
                        addr, port, pid = row[0:16], row[20:22], row[52:56]
                    pid_n = int.from_bytes(pid, "little")
                    if pid_n:
                        out.append((str(ipaddress.ip_address(addr)), int.from_bytes(port, "big"), pid_n))
        else:
            import psutil                                        # optional off Windows
            for c in psutil.net_connections(kind="tcp"):
                if c.status == "LISTEN" and c.pid and c.laddr:
                    out.append((str(c.laddr.ip), int(c.laddr.port), int(c.pid)))
    except Exception:
        return out
    return out


def _address_scope(address: str) -> str:
    """"pc" (only this PC can connect), "all" (every network it is on) or "one"
    (one of its own addresses)."""
    try:
        ip = ipaddress.ip_address(str(address or "").split("%")[0])
    except ValueError:
        return "all"
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return "pc" if ip.is_loopback else "all" if ip.is_unspecified else "one"


def _local_listeners() -> list[tuple[int, int]]:
    """(port, pid) of every TCP socket listening on loopback or on all addresses."""
    return [(port, pid) for address, port, pid in _tcp_listeners() if _address_scope(address) != "one"]


def _proc_command_line(pid: int) -> str:
    """The command a running process was started with, or "" when it can't be read."""
    try:
        if os.name != "nt":
            with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
                return f.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
        from ctypes import wintypes
        k32, ntdll = _process_query_api()
        h = k32.OpenProcess(0x1000, False, int(pid))             # QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            size = wintypes.ULONG(0)
            ntdll.NtQueryInformationProcess(h, 60, None, 0, ctypes.byref(size))      # command line
            if not 0 < size.value < 1_000_000:
                return ""
            buf = ctypes.create_string_buffer(size.value)
            if ntdll.NtQueryInformationProcess(h, 60, buf, size, ctypes.byref(size)) != 0:
                return ""
            head = 2 * ctypes.sizeof(ctypes.c_void_p)            # a UNICODE_STRING, then its text
            length = int.from_bytes(buf.raw[:2], "little")
            return buf.raw[head:head + length].decode("utf-16-le", "replace").strip()
        finally:
            k32.CloseHandle(h)
    except Exception:
        return ""


def _proc_cwd(pid: int) -> str:
    """The folder a running process works in, or "" when it can't be read."""
    try:
        if os.name != "nt":
            return os.readlink(f"/proc/{int(pid)}/cwd")
        if ctypes.sizeof(ctypes.c_void_p) != 8:
            return ""
        k32, ntdll = _process_query_api()
        h = k32.OpenProcess(0x0410, False, int(pid))             # QUERY_INFORMATION | VM_READ
        if not h:
            return ""
        try:
            def read(address: int, size: int) -> bytes:
                buf, got = ctypes.create_string_buffer(size), ctypes.c_size_t()
                ok = k32.ReadProcessMemory(h, ctypes.c_void_p(address), buf, size, ctypes.byref(got))
                return buf.raw if ok and got.value == size else b""

            basic = ctypes.create_string_buffer(48)              # PROCESS_BASIC_INFORMATION
            if ntdll.NtQueryInformationProcess(h, 0, basic, 48, None) != 0:
                return ""
            peb = int.from_bytes(basic.raw[8:16], "little")
            params = int.from_bytes(read(peb + 0x20, 8), "little") if peb else 0
            folder = read(params + 0x38, 16) if params else b""  # CurrentDirectory, a UNICODE_STRING
            length, where = int.from_bytes(folder[:2], "little"), int.from_bytes(folder[8:16], "little")
            if not where or not 0 < length <= 65_534:
                return ""
            path = read(where, length).decode("utf-16-le", "replace").rstrip("\0")
            return os.path.normpath(path) if os.path.isdir(path) else ""
        finally:
            k32.CloseHandle(h)
    except Exception:
        return ""


def _process_query_api():
    """kernel32 and ntdll with the few calls the two readers above use."""
    from ctypes import wintypes
    k32, ntdll = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("ntdll")
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                      ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
    return k32, ntdll
