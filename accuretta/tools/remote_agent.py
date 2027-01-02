# SPDX-License-Identifier: AGPL-3.0-only
"""Cross-platform remote helper devices (Windows, macOS, Linux) over Tailscale.

A remote laptop runs a small built-in helper script (PowerShell on Windows,
Python 3 on macOS and Linux) that connects outbound to this Accuretta host over
the private Tailscale network using HTTPS/HTTP long-polling. No SSH server,
admin rights, or open inbound port on the laptop is required.

One-off sessions (the default for temporary or borrowed laptops) stay strictly
in memory and vanish as soon as the helper disconnects. Optional background
auto-start saves a hashed bearer token in data/remote/machines.json so the
user's own laptops reconnect automatically after reboot or bridge restart.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import ntpath
import os
import posixpath
import queue
import re
import secrets
import threading
import time
import urllib.parse
import uuid
from typing import Any

from accuretta.core.events import broadcast_event
from accuretta.core.settings import get_settings
from accuretta.tools.remote_helpers import _normalize_pairing_roots
from accuretta.tools.remote_machines import _load_remote_machines
from accuretta.tools.remote_pairing import _save_remote_machines


_JOIN_CODE_TTL_S = 600.0
_MAX_JOIN_CODES = 24
_POLL_WAIT_S = 20.0
_HEARTBEAT_TIMEOUT_S = 50.0
_MAX_JOB_OUTPUT = 240_000
_WRITE_CHUNK_BYTES = 6 * 1024 * 1024
_READ_CHUNK_BYTES = 6 * 1024 * 1024

_VALID_TARGET_OS = {"windows", "macos", "linux", "unix"}

_LOCK = threading.RLock()
_JOIN_CODES: dict[str, dict[str, Any]] = {}
_LIVE_AGENTS: dict[str, dict[str, Any]] = {}


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _normalize_os_name(raw: str) -> str:
    low = str(raw or "").strip().lower()
    if low in {"windows", "win", "win32"}:
        return "Windows"
    if low in {"macos", "darwin", "mac", "osx"}:
        return "macOS"
    if low in {"linux", "unix"}:
        return "Linux"
    return "Linux"


def _clean_label(raw: str, fallback: str) -> str:
    text = re.sub(r"[\r\n\t]+", " ", str(raw or "").strip())[:80]
    return text or str(fallback or "Remote device")[:80]


def _sanitize_base_url(raw: str) -> str:
    text = str(raw or "").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    if any(ch in text for ch in ("'", '"', "\n", "\r", ";", "|", "`", "$", " ")):
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def _prune_locked(now: float | None = None) -> bool:
    """Drop expired join codes and stale agents. Returns True when device state changed."""
    t = time.time() if now is None else now
    expired_codes = [k for k, v in _JOIN_CODES.items() if t - float(v.get("created") or 0) > _JOIN_CODE_TTL_S]
    for code in expired_codes:
        _JOIN_CODES.pop(code, None)

    changed = False
    stale_ids = [
        mid for mid, entry in _LIVE_AGENTS.items()
        if t - float(entry.get("last_seen") or 0) > _HEARTBEAT_TIMEOUT_S
    ]
    for mid in stale_ids:
        entry = _LIVE_AGENTS.pop(mid, None)
        if not entry:
            continue
        changed = True
        for job in list((entry.get("pending") or {}).values()):
            job["result"] = {"ok": False, "error": "The remote device disconnected."}
            job["event"].set()
    return changed


def _saved_agent_by_token_hash_locked(token_hash: str) -> dict[str, Any] | None:
    if not token_hash:
        return None
    for row in _load_remote_machines().get("machines", []):
        if row.get("transport") != "agent" or not row.get("enabled", True):
            continue
        stored = str(row.get("token_hash") or "")
        if stored and hmac.compare_digest(stored, token_hash):
            return dict(row)
    return None


def _live_entry_by_token_locked(token: str) -> tuple[str, dict[str, Any]] | None:
    token_hash = _sha256_hex(token)
    for mid, entry in _LIVE_AGENTS.items():
        stored = str(entry.get("token_hash") or "")
        if stored and hmac.compare_digest(stored, token_hash):
            return mid, entry
    # Saved persistent helper reconnecting after a server restart or laptop reboot.
    saved = _saved_agent_by_token_hash_locked(token_hash)
    if saved:
        mid = str(saved["id"])
        row = dict(saved)
        row["status"] = "ready"
        row["online"] = True
        row["last_seen"] = int(time.time())
        entry = {
            "row": row,
            "token_hash": token_hash,
            "last_seen": time.time(),
            "queue": queue.Queue(),
            "pending": {},
            "disconnect": False,
            "uninstall": False,
        }
        _LIVE_AGENTS[mid] = entry
        try:
            broadcast_event({"type": "remote:update"})
        except Exception:
            pass
        return mid, entry
    return None


def _is_saved_agent_revoked_locked(machine_id: str, token_hash: str) -> bool:
    """True if a persistent agent was removed from machines.json while live."""
    entry = _LIVE_AGENTS.get(machine_id)
    if not entry:
        return True
    if entry["row"].get("ephemeral"):
        return False
    saved = _saved_agent_by_token_hash_locked(token_hash)
    return saved is None or saved.get("id") != machine_id


def create_remote_connect_code(
    target_os: str = "windows",
    label: str = "",
    allowed_roots: Any = None,
    autostart: bool = False,
    base_url: str = "",
) -> dict[str, Any]:
    """Mint a short-lived one-time join code and build the copy-paste command."""
    if not get_settings().get("remote_access_enabled", True):
        return {"ok": False, "error": "Remote tools are disabled in Settings."}
    clean_base = _sanitize_base_url(base_url)
    if not clean_base:
        return {"ok": False, "error": "Could not determine a reachable server address."}

    low_os = str(target_os or "windows").strip().lower()
    if low_os not in _VALID_TARGET_OS:
        low_os = "windows"
    norm_os = _normalize_os_name(low_os)
    script_os = "windows" if norm_os == "Windows" else "unix"
    roots = _normalize_pairing_roots(allowed_roots, remote_os=norm_os)
    safe_label = _clean_label(label, "") if str(label or "").strip() else ""
    code = secrets.token_urlsafe(18)

    with _LOCK:
        _prune_locked()
        while len(_JOIN_CODES) >= _MAX_JOIN_CODES:
            oldest = min(_JOIN_CODES.items(), key=lambda item: float(item[1].get("created") or 0))[0]
            _JOIN_CODES.pop(oldest, None)
        _JOIN_CODES[code] = {
            "created": time.time(),
            "target_os": norm_os,
            "label": safe_label,
            "allowed_roots": roots,
            "autostart": bool(autostart),
            "base_url": clean_base,
        }

    script_url = f"{clean_base}/api/remote/agent/script?code={urllib.parse.quote(code)}&os={script_os}"
    if script_os == "windows":
        command = (
            f"powershell -NoProfile -ExecutionPolicy Bypass -Command "
            f"\"irm '{script_url}' | iex\""
        )
        hint = "Paste in PowerShell on Windows."
    else:
        command = f"curl -fsSL '{script_url}' | python3 -"
        hint = "Paste in Terminal on macOS or Linux."

    return {
        "ok": True,
        "code": code,
        "os": norm_os,
        "script_os": script_os,
        "autostart": bool(autostart),
        "expires_in": int(_JOIN_CODE_TTL_S),
        "command": command,
        "hint": hint,
    }


def render_agent_script(code: str, script_os: str = "windows") -> tuple[str | None, str]:
    """Return the helper script text for a valid unexpired join code."""
    token = str(code or "").strip()
    if not token:
        return None, "Missing connect code."
    with _LOCK:
        _prune_locked()
        info = dict(_JOIN_CODES.get(token) or {})
    if not info:
        return None, "Connect code is invalid or expired. Create a new one in Accuretta."
    base_url = str(info.get("base_url") or "")
    autostart = bool(info.get("autostart"))
    allowed_roots = list(info.get("allowed_roots") or ["~/Desktop", "~/Documents", "~/Downloads"])
    label = str(info.get("label") or "")

    low = str(script_os or "").strip().lower()
    if low == "windows":
        return _render_windows_agent_script(base_url, token, allowed_roots, label, autostart), ""
    return _render_unix_agent_script(base_url, token, allowed_roots, label, autostart), ""


def render_agent_source(bearer_token: str, script_os: str = "windows") -> tuple[str | None, str]:
    """Return a clean background-capable script for an already-registered helper."""
    token = str(bearer_token or "").strip()
    if not token:
        return None, "Missing bearer token."
    with _LOCK:
        found = _live_entry_by_token_locked(token)
    if not found:
        return None, "Device token is invalid or revoked."
    _, entry = found
    row = entry["row"]
    roots = list(row.get("allowed_roots") or ["~/Desktop", "~/Documents", "~/Downloads"])
    label = str(row.get("label") or "")
    low = str(script_os or "").strip().lower()
    if low == "windows" or (low not in {"unix", "macos", "linux"} and row.get("os") == "Windows"):
        return _render_windows_agent_script("", "", roots, label, False), ""
    return _render_unix_agent_script("", "", roots, label, False), ""


def register_agent(payload: dict[str, Any], peer_ip: str = "") -> dict[str, Any]:
    """Redeem a one-time join code and register a live helper device."""
    if not get_settings().get("remote_access_enabled", True):
        return {"ok": False, "error": "Remote tools are disabled in Settings."}
    code = str(payload.get("code") or "").strip()
    if not code:
        return {"ok": False, "error": "Missing connect code."}

    with _LOCK:
        _prune_locked()
        info = _JOIN_CODES.pop(code, None)
    if not info:
        return {"ok": False, "error": "Connect code is invalid or expired."}

    remote_os = _normalize_os_name(str(payload.get("os") or info.get("target_os") or "Linux"))
    hostname = re.sub(r"[\r\n\t]+", " ", str(payload.get("hostname") or "").strip())[:80]
    username = re.sub(r"[\r\n\t]+", " ", str(payload.get("username") or "").strip())[:64]
    home = str(payload.get("home") or "").strip()
    shell = "powershell" if remote_os == "Windows" else str(payload.get("shell") or "posix").strip()[:32]
    allowed_roots = list(info.get("allowed_roots") or ["~/Desktop", "~/Documents", "~/Downloads"])
    raw_resolved = payload.get("resolved_roots") if isinstance(payload.get("resolved_roots"), list) else []
    resolved_roots = _sanitize_resolved_roots(raw_resolved, remote_os, home, allowed_roots)
    autostart = bool(info.get("autostart"))
    label = _clean_label(info.get("label") or payload.get("label") or hostname, f"{remote_os} device")

    machine_id = "agt-" + secrets.token_hex(6)
    raw_token = secrets.token_urlsafe(32)
    token_hash = _sha256_hex(raw_token)
    now = int(time.time())

    row: dict[str, Any] = {
        "id": machine_id,
        "node_id": "",
        "label": label,
        "hostname": hostname or label,
        "dns_name": "",
        "ip": str(peer_ip or ""),
        "os": remote_os,
        "shell": shell,
        "transport": "agent",
        "username": username,
        "allowed_roots": allowed_roots,
        "resolved_roots": resolved_roots,
        "home": home,
        "status": "ready",
        "online": True,
        "enabled": True,
        "ephemeral": not autostart,
        "autostart": autostart,
        "created": now,
        "last_verified": now,
        "last_seen": now,
    }

    with _LOCK:
        if autostart:
            data = _load_remote_machines()
            saved_row = {**row, "token_hash": token_hash}
            data["machines"] = [m for m in data["machines"] if m.get("id") != machine_id]
            data["machines"].append(saved_row)
            _save_remote_machines(data)
        _LIVE_AGENTS[machine_id] = {
            "row": row,
            "token_hash": token_hash,
            "last_seen": time.time(),
            "queue": queue.Queue(),
            "pending": {},
            "disconnect": False,
            "uninstall": False,
        }

    try:
        broadcast_event({"type": "remote:update"})
    except Exception:
        pass

    return {
        "ok": True,
        "machine_id": machine_id,
        "token": raw_token,
        "label": label,
        "os": remote_os,
        "allowed_roots": allowed_roots,
        "resolved_roots": resolved_roots,
        "autostart": autostart,
        "poll_timeout": int(_POLL_WAIT_S),
    }


def _sanitize_resolved_roots(raw_resolved: list[Any], remote_os: str, home: str,
                             allowed_roots: list[str]) -> list[str]:
    clean: list[str] = []
    for item in raw_resolved:
        s = str(item or "").strip()
        if not s or "\x00" in s or "\n" in s or "\r" in s:
            continue
        if remote_os == "Windows":
            norm = ntpath.normpath(s.replace("/", "\\"))
            if re.match(r"^[A-Za-z]:\\", norm) and norm not in clean:
                clean.append(norm)
        else:
            norm = posixpath.normpath(s)
            if norm.startswith("/") and norm not in clean:
                clean.append(norm)
        if len(clean) >= 12:
            break
    if clean:
        return clean
    # Derive from home + allowed_roots when the client sent none.
    for raw in allowed_roots:
        r = str(raw or "").strip()
        if remote_os == "Windows":
            if not home:
                continue
            r_win = r.replace("/", "\\")
            if r_win == "~":
                cand = ntpath.normpath(home)
            elif r_win.startswith("~\\"):
                cand = ntpath.normpath(ntpath.join(home, r_win[2:]))
            elif re.match(r"^[A-Za-z]:\\", r_win):
                cand = ntpath.normpath(r_win)
            else:
                continue
            if cand not in clean:
                clean.append(cand)
        else:
            if not home and not r.startswith("/"):
                continue
            if r == "~":
                cand = posixpath.normpath(home)
            elif r.startswith("~/"):
                cand = posixpath.normpath(posixpath.join(home, r[2:]))
            elif r.startswith("/"):
                cand = posixpath.normpath(r)
            else:
                continue
            if cand not in clean:
                clean.append(cand)
    return clean


def poll_agent_job(bearer_token: str, meta: dict[str, Any] | None = None,
                   wait_s: float = _POLL_WAIT_S) -> tuple[int, dict[str, Any]]:
    """Long-poll for the next job targeting the authenticated remote helper."""
    token = str(bearer_token or "").strip()
    if not token:
        return 401, {"ok": False, "error": "Missing bearer token.", "disconnect": True}
    token_hash = _sha256_hex(token)

    with _LOCK:
        pruned = _prune_locked()
        found = _live_entry_by_token_locked(token)
        if not found:
            if pruned:
                try:
                    broadcast_event({"type": "remote:update"})
                except Exception:
                    pass
            return 401, {"ok": False, "error": "Device token is invalid or revoked.", "disconnect": True}
        mid, entry = found
        if entry.get("disconnect") or _is_saved_agent_revoked_locked(mid, token_hash):
            uninstall = bool(entry.get("uninstall"))
            _LIVE_AGENTS.pop(mid, None)
            try:
                broadcast_event({"type": "remote:update"})
            except Exception:
                pass
            return 200, {"ok": True, "disconnect": True, "uninstall": uninstall, "job": None}
        entry["last_seen"] = time.time()
        entry["row"]["last_seen"] = int(entry["last_seen"])
        entry["row"]["online"] = True
        entry["row"]["status"] = "ready"
        if isinstance(meta, dict):
            # Allow reconnecting persistent agents to refresh home/roots/hostname.
            if meta.get("home") and not entry["row"].get("home"):
                entry["row"]["home"] = str(meta["home"])
            if isinstance(meta.get("resolved_roots"), list) and meta["resolved_roots"]:
                entry["row"]["resolved_roots"] = _sanitize_resolved_roots(
                    meta["resolved_roots"],
                    str(entry["row"].get("os") or "Linux"),
                    str(entry["row"].get("home") or ""),
                    list(entry["row"].get("allowed_roots") or []),
                )
        q: queue.Queue = entry["queue"]

    if pruned:
        try:
            broadcast_event({"type": "remote:update"})
        except Exception:
            pass

    timeout = max(0.05, min(float(wait_s), 25.0))
    try:
        item = q.get(timeout=timeout)
    except queue.Empty:
        with _LOCK:
            cur = _LIVE_AGENTS.get(mid)
            if cur:
                cur["last_seen"] = time.time()
                cur["row"]["last_seen"] = int(cur["last_seen"])
                if cur.get("disconnect"):
                    uninstall = bool(cur.get("uninstall"))
                    _LIVE_AGENTS.pop(mid, None)
                    return 200, {"ok": True, "disconnect": True, "uninstall": uninstall, "job": None}
        return 200, {"ok": True, "job": None}

    if item is None or (isinstance(item, dict) and item.get("_control") == "disconnect"):
        uninstall = bool(isinstance(item, dict) and item.get("uninstall"))
        return 200, {"ok": True, "disconnect": True, "uninstall": uninstall, "job": None}
    return 200, {"ok": True, "job": item}


def submit_agent_result(bearer_token: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Deliver a completed job result from a remote helper back to the waiting tool call."""
    token = str(bearer_token or "").strip()
    if not token:
        return 401, {"ok": False, "error": "Missing bearer token."}
    job_id = str(payload.get("job_id") or "").strip()
    if not job_id:
        return 400, {"ok": False, "error": "job_id is required."}

    with _LOCK:
        found = _live_entry_by_token_locked(token)
        if not found:
            return 401, {"ok": False, "error": "Device token is invalid or revoked."}
        _, entry = found
        entry["last_seen"] = time.time()
        entry["row"]["last_seen"] = int(entry["last_seen"])
        pending = entry["pending"].pop(job_id, None)

    if not pending:
        return 200, {"ok": True, "ignored": True}
    pending["result"] = dict(payload)
    pending["event"].set()
    return 200, {"ok": True}


def disconnect_agent_by_token(bearer_token: str) -> tuple[int, dict[str, Any]]:
    """Graceful disconnect sent by the helper on Ctrl+C or shutdown."""
    token = str(bearer_token or "").strip()
    if not token:
        return 401, {"ok": False, "error": "Missing bearer token."}
    with _LOCK:
        found = _live_entry_by_token_locked(token)
        if not found:
            return 200, {"ok": True}
        mid, entry = found
        _LIVE_AGENTS.pop(mid, None)
        for job in list((entry.get("pending") or {}).values()):
            job["result"] = {"ok": False, "error": "The remote device disconnected."}
            job["event"].set()
    try:
        broadcast_event({"type": "remote:update"})
    except Exception:
        pass
    return 200, {"ok": True}


def disconnect_agent(machine_id: str, *, remove: bool = False) -> dict[str, Any]:
    """Disconnect a live helper and optionally revoke/remove its saved entry."""
    mid = str(machine_id or "").strip()
    found_any = False
    with _LOCK:
        entry = _LIVE_AGENTS.get(mid)
        if entry:
            found_any = True
            entry["disconnect"] = True
            entry["uninstall"] = bool(remove)
            try:
                entry["queue"].put_nowait({"_control": "disconnect", "uninstall": bool(remove)})
            except Exception:
                pass
            for job in list((entry.get("pending") or {}).values()):
                job["result"] = {"ok": False, "error": "The remote device was disconnected."}
                job["event"].set()
            if remove or entry["row"].get("ephemeral"):
                _LIVE_AGENTS.pop(mid, None)
        if remove:
            data = _load_remote_machines()
            before = len(data["machines"])
            data["machines"] = [m for m in data["machines"] if m.get("id") != mid]
            if len(data["machines"]) != before:
                found_any = True
                _save_remote_machines(data)

    if not found_any:
        return {"ok": False, "error": "Device not found."}
    try:
        broadcast_event({"type": "remote:update"})
    except Exception:
        pass
    return {"ok": True}


def live_agent_machine(machine_id: str) -> dict[str, Any] | None:
    """Return a live agent's machine row if currently connected, else None."""
    mid = str(machine_id or "").strip()
    if not mid:
        return None
    with _LOCK:
        pruned = _prune_locked()
        entry = _LIVE_AGENTS.get(mid)
        row = dict(entry["row"]) if entry and not entry.get("disconnect") else None
    if pruned:
        try:
            broadcast_event({"type": "remote:update"})
        except Exception:
            pass
    return row


def list_agent_machines() -> list[dict[str, Any]]:
    """Return live ephemeral agents plus live state overlays for persistent agents."""
    with _LOCK:
        pruned = _prune_locked()
        rows = [
            dict(entry["row"])
            for entry in _LIVE_AGENTS.values()
            if not entry.get("disconnect")
        ]
    if pruned:
        try:
            broadcast_event({"type": "remote:update"})
        except Exception:
            pass
    return rows


def run_agent_job(row: dict[str, Any], action: str, payload: dict[str, Any] | None = None,
                  *, timeout: int | None = None) -> dict[str, Any]:
    """Dispatch one structured job to a connected remote helper and wait for its result."""
    mid = str(row.get("id") or "")
    eff_timeout = max(5, min(int(timeout or get_settings().get("remote_command_timeout") or 120), 3600))
    job_id = uuid.uuid4().hex
    holder: dict[str, Any] = {"event": threading.Event(), "result": None}
    job_body = {
        "job_id": job_id,
        "action": str(action),
        "timeout": eff_timeout,
        **(payload or {}),
    }

    with _LOCK:
        _prune_locked()
        entry = _LIVE_AGENTS.get(mid)
        if not entry or entry.get("disconnect"):
            return {"ok": False, "error": "The remote device is offline. Reconnect the helper and try again."}
        entry["pending"][job_id] = holder
        entry["queue"].put(job_body)

    if not holder["event"].wait(timeout=eff_timeout + 15.0):
        with _LOCK:
            entry = _LIVE_AGENTS.get(mid)
            if entry:
                entry["pending"].pop(job_id, None)
        return {"ok": False, "error": f"Remote action timed out after {eff_timeout}s.", "timed_out": True}

    result = holder.get("result")
    if not isinstance(result, dict):
        return {"ok": False, "error": "The remote device returned an empty response."}
    return result


def agent_write_bytes(row: dict[str, Any], path: str, payload: bytes,
                      expected_sha256: str = "") -> dict[str, Any]:
    """Write arbitrary bytes to a helper device, chunking automatically above 6 MB."""
    total = len(payload)
    if total <= _WRITE_CHUNK_BYTES:
        return run_agent_job(row, "write", {
            "path": path,
            "bytes_b64": base64.b64encode(payload).decode("ascii"),
            "expected_sha256": str(expected_sha256 or "").lower(),
            "final": True,
        }, timeout=max(60, int(total / 250_000) + 30))

    stage_id = uuid.uuid4().hex[:16]
    offset = 0
    chunk_idx = 0
    while offset < total:
        chunk = payload[offset:offset + _WRITE_CHUNK_BYTES]
        offset += len(chunk)
        is_final = offset >= total
        res = run_agent_job(row, "write", {
            "path": path,
            "stage_id": stage_id,
            "chunk_index": chunk_idx,
            "bytes_b64": base64.b64encode(chunk).decode("ascii"),
            "expected_sha256": str(expected_sha256 or "").lower() if is_final else "",
            "final": is_final,
        }, timeout=90)
        if not res.get("ok"):
            return res
        chunk_idx += 1
    return res


def agent_read_all_bytes(row: dict[str, Any], path: str, total_size: int,
                         expected_sha256: str = "") -> dict[str, Any]:
    """Read an entire remote file in bounded chunks and verify size + SHA-256."""
    buf = bytearray()
    offset = 0
    while offset < total_size or total_size == 0:
        length = min(_READ_CHUNK_BYTES, max(1, total_size - offset))
        res = run_agent_job(row, "read", {
            "path": path,
            "offset": offset,
            "length": length,
        }, timeout=90)
        if not res.get("ok"):
            return res
        try:
            chunk = base64.b64decode(str(res.get("bytes_b64") or ""))
        except Exception:
            return {"ok": False, "error": "Remote device sent invalid base64 file data."}
        buf.extend(chunk)
        if total_size == 0 or not chunk:
            break
        offset += len(chunk)
    raw = bytes(buf)
    if len(raw) != total_size or (expected_sha256 and hashlib.sha256(raw).hexdigest() != expected_sha256):
        return {"ok": False, "error": "Transferred bytes failed the size or SHA-256 integrity check."}
    return {"ok": True, "bytes": raw}


def _ps_quote(text: str) -> str:
    return "'" + str(text or "").replace("'", "''") + "'"


def _render_windows_agent_script(base_url: str, code: str, allowed_roots: list[str],
                                 label: str, autostart: bool) -> str:
    roots_json = json.dumps(allowed_roots, ensure_ascii=True)
    # Note: the script is self-contained for Windows PowerShell 5.1+ and supports both
    # one-off foreground runs and optional HKCU background auto-start.
    return f"""# Accuretta remote helper for Windows (PowerShell 5.1+)
param([switch]$Uninstall, [switch]$Background)
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor 3072
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
try {{ [Console]::OutputEncoding = $OutputEncoding }} catch {{}}

$InstallDir = Join-Path $env:LOCALAPPDATA 'AccurettaRemote'
$ConfigPath = Join-Path $InstallDir 'config.json'
$ScriptPath = Join-Path $InstallDir 'agent.ps1'
$RunKey = 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run'
$RunName = 'AccurettaRemote'

function Remove-AccurettaAutostart {{
  try {{ Remove-ItemProperty -Path $RunKey -Name $RunName -ErrorAction SilentlyContinue }} catch {{}}
  try {{ if (Test-Path $InstallDir) {{ Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction SilentlyContinue }} }} catch {{}}
}}

if ($Uninstall) {{
  Remove-AccurettaAutostart
  Write-Host 'Accuretta remote helper removed.'
  exit 0
}}

$Server = {_ps_quote(base_url)}
$JoinCode = {_ps_quote(code)}
$DefaultRoots = ConvertFrom-Json {_ps_quote(roots_json)}
$PreferredLabel = {_ps_quote(label)}
$WantAutostart = {'$true' if autostart else '$false'}

function Invoke-ApiJson([string]$Path, $Body, [string]$Token = '', [int]$TimeoutSec = 35) {{
  $uri = "$Server$Path"
  $json = ConvertTo-Json -InputObject $Body -Depth 10 -Compress
  $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
  $headers = @{{ 'Accept' = 'application/json' }}
  if ($Token) {{ $headers['Authorization'] = "Bearer $Token" }}
  return Invoke-RestMethod -Uri $uri -Method Post -Headers $headers -Body $bytes -ContentType 'application/json; charset=utf-8' -TimeoutSec $TimeoutSec
}}

function Expand-WinPath([string]$Raw) {{
  $s = ''
  if ($null -ne $Raw) {{ $s = ([string]$Raw).Trim() }}
  if (-not $s) {{ throw 'Path is required.' }}
  $s = $s -replace '/', '\\'
  if ($s -eq '~') {{ $s = $env:USERPROFILE }}
  elseif ($s.StartsWith('~\\')) {{ $s = Join-Path $env:USERPROFILE $s.Substring(2) }}
  return [System.IO.Path]::GetFullPath($s)
}}

function Test-HasReparseAncestor([string]$FullPath) {{
  $cur = $FullPath
  while ($cur -and $cur.Length -gt 3) {{
    if (Test-Path -LiteralPath $cur) {{
      $item = Get-Item -LiteralPath $cur -Force -ErrorAction SilentlyContinue
      if ($item -and (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {{
        return $true
      }}
    }}
    $parent = Split-Path -Path $cur -Parent
    if (-not $parent -or $parent -eq $cur) {{ break }}
    $cur = $parent
  }}
  return $false
}}

function Resolve-AllowedRoots($Roots) {{
  $out = @()
  foreach ($r in $Roots) {{
    try {{
      $full = Expand-WinPath ([string]$r)
      if ($full -match '^[A-Za-z]:\\\\' -and ($out -notcontains $full)) {{ $out += $full }}
    }} catch {{}}
  }}
  if ($out.Count -eq 0) {{
    foreach ($d in @('Desktop', 'Documents', 'Downloads')) {{
      $out += (Join-Path $env:USERPROFILE $d)
    }}
  }}
  return ,@($out)
}}

function Resolve-SafePath([string]$Raw, [string[]]$AllowedRoots, [switch]$MustBeDir) {{
  $full = Expand-WinPath $Raw
  if (-not ($full -match '^[A-Za-z]:\\\\')) {{ throw 'Use an absolute Windows path or a path starting with ~/.' }}
  if (-not $MustBeDir -and (Test-Path -LiteralPath $full)) {{
    $leaf = Get-Item -LiteralPath $full -Force -ErrorAction SilentlyContinue
    if ($leaf -and (($leaf.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {{
      throw 'Refused a symbolic link or junction file.'
    }}
  }}
  if (Test-HasReparseAncestor $full) {{
    throw 'Refused a path traversing a symbolic link or junction.'
  }}
  $ok = $false
  foreach ($root in $AllowedRoots) {{
    $rNorm = $root.TrimEnd('\\')
    if ($full.Equals($rNorm, [StringComparison]::OrdinalIgnoreCase) -or $full.StartsWith($rNorm + '\\', [StringComparison]::OrdinalIgnoreCase)) {{
      $ok = $true
      break
    }}
  }}
  if (-not $ok) {{ throw 'Path is outside this device''s allowed folders.' }}
  if ($MustBeDir -and -not (Test-Path -LiteralPath $full -PathType Container)) {{
    throw 'Directory not found.'
  }}
  return $full
}}

function Get-Sha256Hex([string]$FilePath) {{
  return (Get-FileHash -LiteralPath $FilePath -Algorithm SHA256).Hash.ToLowerInvariant()
}}

function Invoke-ShellJob([string]$Command, [int]$TimeoutSec) {{
  $preamble = '$OutputEncoding = [Text.UTF8Encoding]::new($false); try {{ [Console]::OutputEncoding = $OutputEncoding }} catch {{}}; '
  $enc = [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($preamble + $Command))
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = 'powershell.exe'
  $psi.Arguments = "-NoProfile -NonInteractive -EncodedCommand $enc"
  $psi.WorkingDirectory = $env:USERPROFILE
  $psi.UseShellExecute = $false
  $psi.CreateNoWindow = $true
  $psi.RedirectStandardOutput = $true
  $psi.RedirectStandardError = $true
  $psi.StandardOutputEncoding = [System.Text.UTF8Encoding]::new($false)
  $psi.StandardErrorEncoding = [System.Text.UTF8Encoding]::new($false)
  $proc = New-Object System.Diagnostics.Process
  $proc.StartInfo = $psi
  [void]$proc.Start()
  $outTask = $proc.StandardOutput.ReadToEndAsync()
  $errTask = $proc.StandardError.ReadToEndAsync()
  $exited = $proc.WaitForExit([Math]::Max(1000, $TimeoutSec * 1000))
  if (-not $exited) {{
    try {{ $proc.Kill() }} catch {{}}
    return @{{ ok = $false; exit = -1; timed_out = $true; error = "Remote command timed out after ${{TimeoutSec}}s."; stdout = ''; stderr = '' }}
  }}
  $stdout = $outTask.GetAwaiter().GetResult()
  $stderr = $errTask.GetAwaiter().GetResult()
  $cap = {_MAX_JOB_OUTPUT}
  if ($stdout.Length -gt $cap) {{ $stdout = $stdout.Substring(0, $cap) }}
  if ($stderr.Length -gt 40000) {{ $stderr = $stderr.Substring(0, 40000) }}
  return @{{ ok = ($proc.ExitCode -eq 0); exit = $proc.ExitCode; stdout = $stdout; stderr = $stderr }}
}}

function Invoke-StopLookup($Keys) {{
  $found = @{{}}
  $allProcs = $null
  foreach ($k in $Keys) {{
    $parts = ([string]$k) -split ':', 2
    if ($parts.Count -lt 2) {{ continue }}
    $kind = $parts[0]; $val = $parts[1]
    $rows = @()
    if ($kind -eq 'port' -and $val -match '^\\d+$') {{
      $conns = Get-NetTCPConnection -LocalPort ([int]$val) -State Listen -ErrorAction SilentlyContinue
      foreach ($c in $conns) {{
        $p = Get-CimInstance Win32_Process -Filter "ProcessId = $($c.OwningProcess)" -ErrorAction SilentlyContinue
        if ($p) {{
          $cmdText = if ($p.CommandLine) {{ [string]$p.CommandLine }} else {{ [string]$p.Name }}
          $rows += ,@([int]$p.ProcessId, '', $cmdText)
        }}
      }}
    }} elseif ($kind -eq 'pid' -and $val -match '^\\d+$') {{
      $p = Get-CimInstance Win32_Process -Filter "ProcessId = $([int]$val)" -ErrorAction SilentlyContinue
      if ($p) {{
        $cmdText = if ($p.CommandLine) {{ [string]$p.CommandLine }} else {{ [string]$p.Name }}
        $rows += ,@([int]$p.ProcessId, '', $cmdText)
      }}
    }} elseif ($kind -in @('n', 'f', 'x') -and $val) {{
      if ($null -eq $allProcs) {{ $allProcs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue }}
      foreach ($p in $allProcs) {{
        $hay = if ($kind -eq 'f') {{ [string]$p.CommandLine }} else {{ [string]$p.Name }}
        if ($hay -and $hay.IndexOf($val, [StringComparison]::OrdinalIgnoreCase) -ge 0) {{
          $cmdText = if ($p.CommandLine) {{ [string]$p.CommandLine }} else {{ [string]$p.Name }}
          $rows += ,@([int]$p.ProcessId, '', $cmdText)
        }}
      }}
    }}
    $found[[string]$k] = $rows
  }}
  return @{{ ok = $true; owners = $found }}
}}

function Invoke-AgentJob($Job, [string[]]$AllowedRoots) {{
  $action = [string]$Job.action
  $timeout = if ($Job.timeout) {{ [int]$Job.timeout }} else {{ 120 }}
  try {{
    if ($action -eq 'shell') {{
      return Invoke-ShellJob ([string]$Job.command) $timeout
    }} elseif ($action -eq 'list') {{
      $dir = Resolve-SafePath ([string]$Job.path) $AllowedRoots -MustBeDir
      $items = Get-ChildItem -LiteralPath $dir -Force -ErrorAction Stop | Sort-Object Name
      $lines = @()
      foreach ($it in $items) {{
        $tag = if ($it.PSIsContainer) {{ 'd' }} else {{ '-' }}
        $sz = if ($it.PSIsContainer) {{ 0 }} else {{ $it.Length }}
        $ts = $it.LastWriteTime.ToString('yyyy-MM-dd HH:mm')
        $lines += "$tag $sz $ts $($it.Name)"
      }}
      return @{{ ok = $true; path = $dir; stdout = ($lines -join "`n") }}
    }} elseif ($action -eq 'stat') {{
      $p = Resolve-SafePath ([string]$Job.path) $AllowedRoots
      if (Test-Path -LiteralPath $p -PathType Leaf) {{
        $fi = Get-Item -LiteralPath $p -Force
        return @{{ ok = $true; exists = $true; is_file = $true; path = $p; size = [int64]$fi.Length; sha256 = (Get-Sha256Hex $p) }}
      }} elseif (Test-Path -LiteralPath $p -PathType Container) {{
        return @{{ ok = $true; exists = $true; is_file = $false; path = $p; size = 0; sha256 = '' }}
      }} else {{
        $parent = Split-Path -Path $p -Parent
        if (-not (Test-Path -LiteralPath $parent -PathType Container)) {{
          return @{{ ok = $false; error = 'Parent directory does not exist.' }}
        }}
        return @{{ ok = $true; exists = $false; is_file = $false; path = $p; size = 0; sha256 = '' }}
      }}
    }} elseif ($action -eq 'read') {{
      $p = Resolve-SafePath ([string]$Job.path) $AllowedRoots
      if (-not (Test-Path -LiteralPath $p -PathType Leaf)) {{
        return @{{ ok = $false; error = 'Remote file not found.' }}
      }}
      $offset = [int64]($Job.offset)
      $length = [int]($Job.length)
      $fi = Get-Item -LiteralPath $p -Force
      $sha = Get-Sha256Hex $p
      $fs = [System.IO.File]::Open($p, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
      try {{
        if ($offset -gt 0) {{ [void]$fs.Seek($offset, [System.IO.SeekOrigin]::Begin) }}
        $toRead = [int][Math]::Min([int64]$length, [Math]::Max([int64]0, $fi.Length - $offset))
        $buf = New-Object byte[] $toRead
        $readTotal = 0
        while ($readTotal -lt $toRead) {{
          $n = $fs.Read($buf, $readTotal, $toRead - $readTotal)
          if ($n -le 0) {{ break }}
          $readTotal += $n
        }}
        if ($readTotal -lt $toRead) {{
          $trim = New-Object byte[] $readTotal
          [Array]::Copy($buf, $trim, $readTotal)
          $buf = $trim
        }}
      }} finally {{ $fs.Dispose() }}
      return @{{ ok = $true; path = $p; size = [int64]$fi.Length; sha256 = $sha; bytes_b64 = [Convert]::ToBase64String($buf) }}
    }} elseif ($action -eq 'write') {{
      $p = Resolve-SafePath ([string]$Job.path) $AllowedRoots
      $parent = Split-Path -Path $p -Parent
      if (-not (Test-Path -LiteralPath $parent -PathType Container)) {{
        return @{{ ok = $false; error = 'Parent directory does not exist.' }}
      }}
      $rawBytes = [Convert]::FromBase64String([string]$Job.bytes_b64)
      $stageId = [string]$Job.stage_id
      $isFinal = ($Job.final -ne $false)
      $tmp = if ($stageId) {{ "$p.accuretta.$stageId.part" }} else {{ "$p.accuretta.$PID.tmp" }}
      if ($stageId -and ([int]$Job.chunk_index -gt 0)) {{
        $fs = [System.IO.File]::Open($tmp, [System.IO.FileMode]::Append, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
        try {{ $fs.Write($rawBytes, 0, $rawBytes.Length) }} finally {{ $fs.Dispose() }}
      }} else {{
        [System.IO.File]::WriteAllBytes($tmp, $rawBytes)
      }}
      if (-not $isFinal) {{
        return @{{ ok = $true; staged = $true }}
      }}
      $expected = ([string]$Job.expected_sha256).ToLowerInvariant()
      if ($expected -and (Test-Path -LiteralPath $p -PathType Leaf)) {{
        $curSha = Get-Sha256Hex $p
        if ($curSha -ne $expected) {{
          Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
          return @{{ ok = $false; stale = $true; error = 'The remote file changed since it was read. Read it again before overwriting it.' }}
        }}
      }}
      Move-Item -LiteralPath $tmp -Destination $p -Force
      return @{{ ok = $true; path = $p }}
    }} elseif ($action -eq 'stop_lookup') {{
      return Invoke-StopLookup $Job.keys
    }}
    return @{{ ok = $false; error = "Unknown remote action: $action" }}
  }} catch {{
    return @{{ ok = $false; error = $_.Exception.Message }}
  }}
}}

$Token = ''
$MachineId = ''
$Label = $PreferredLabel
$ResolvedRoots = Resolve-AllowedRoots $DefaultRoots

if ($Background -and (Test-Path -LiteralPath $ConfigPath)) {{
  $cfg = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
  $Server = [string]$cfg.server
  $Token = [string]$cfg.token
  $MachineId = [string]$cfg.machine_id
  $Label = [string]$cfg.label
  $ResolvedRoots = Resolve-AllowedRoots $cfg.allowed_roots
}} else {{
  $regBody = @{{
    code = $JoinCode
    hostname = $env:COMPUTERNAME
    username = $env:USERNAME
    os = 'Windows'
    shell = 'powershell'
    home = $env:USERPROFILE
    label = $PreferredLabel
    resolved_roots = $ResolvedRoots
  }}
  $reg = Invoke-ApiJson '/api/remote/agent/register' $regBody
  if (-not $reg.ok) {{
    $regErr = if ($reg.error) {{ [string]$reg.error }} else {{ 'Registration failed.' }}
    throw $regErr
  }}
  $Token = [string]$reg.token
  $MachineId = [string]$reg.machine_id
  $Label = [string]$reg.label
  $ResolvedRoots = @(Resolve-AllowedRoots $reg.resolved_roots)
  if ($WantAutostart -and -not $Background) {{
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    $cfgObj = @{{ server = $Server; machine_id = $MachineId; token = $Token; label = $Label; allowed_roots = @($ResolvedRoots) }}
    [System.IO.File]::WriteAllText($ConfigPath, (ConvertTo-Json $cfgObj -Depth 6), [System.Text.UTF8Encoding]::new($false))
    $srcHeaders = @{{ 'Authorization' = "Bearer $Token" }}
    $selfText = Invoke-RestMethod -Uri "$Server/api/remote/agent/source?os=windows" -Method Get -Headers $srcHeaders -TimeoutSec 20
    if ($selfText) {{
      [System.IO.File]::WriteAllText($ScriptPath, [string]$selfText, [System.Text.UTF8Encoding]::new($false))
      try {{ & icacls.exe $ConfigPath /inheritance:r /grant:r "$($env:USERNAME):(F)" | Out-Null }} catch {{}}
      $runCmd = "powershell.exe -WindowStyle Hidden -NoProfile -ExecutionPolicy Bypass -File `"$ScriptPath`" -Background"
      Set-ItemProperty -Path $RunKey -Name $RunName -Value $runCmd
      Start-Process -FilePath 'powershell.exe' -ArgumentList @('-WindowStyle', 'Hidden', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $ScriptPath, '-Background') -WindowStyle Hidden
      Write-Host "Accuretta remote helper installed for $Label and running in the background. You can close this window."
      exit 0
    }}
  }}
}}

if (-not $Background) {{
  Write-Host "Connected to Accuretta as $Label. Keep this window open while using this device; press Ctrl+C to disconnect."
}}

try {{
  while ($true) {{
    try {{
      $poll = Invoke-ApiJson '/api/remote/agent/poll' @{{ home = $env:USERPROFILE; resolved_roots = $ResolvedRoots }} $Token 40
      if ($poll.disconnect) {{
        if ($poll.uninstall) {{ Remove-AccurettaAutostart }}
        break
      }}
      if ($poll.job) {{
        $job = $poll.job
        $res = Invoke-AgentJob $job $ResolvedRoots
        $res['job_id'] = [string]$job.job_id
        [void](Invoke-ApiJson '/api/remote/agent/result' $res $Token 60)
      }}
    }} catch [System.Net.WebException] {{
      $resp = $_.Exception.Response
      if ($resp -and ([int]$resp.StatusCode -eq 401)) {{ break }}
      Start-Sleep -Seconds 3
    }} catch {{
      Start-Sleep -Seconds 3
    }}
  }}
}} finally {{
  if ($Token -and -not $Background) {{
    try {{ [void](Invoke-ApiJson '/api/remote/agent/disconnect' @{{}} $Token 5) }} catch {{}}
  }}
}}
"""


def _render_unix_agent_script(base_url: str, code: str, allowed_roots: list[str],
                              label: str, autostart: bool) -> str:
    # Self-contained Python 3 stdlib helper for macOS and Linux.
    cfg_literal = json.dumps({
        "server": base_url,
        "code": code,
        "allowed_roots": allowed_roots,
        "label": label,
        "autostart": bool(autostart),
        "max_output": _MAX_JOB_OUTPUT,
    }, ensure_ascii=True)
    return f"""#!/usr/bin/env python3
\"\"\"Accuretta remote helper for macOS and Linux (Python 3 stdlib only).\"\"\"
import base64
import getpass
import hashlib
import json
import os
import posixpath
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BOOT = {cfg_literal}
IS_MAC = sys.platform == "darwin"
OS_NAME = "macOS" if IS_MAC else "Linux"
INSTALL_DIR = (
    Path.home() / "Library" / "Application Support" / "AccurettaRemote"
    if IS_MAC else Path.home() / ".local" / "share" / "accuretta-remote"
)
CONFIG_PATH = INSTALL_DIR / "config.json"
SCRIPT_PATH = INSTALL_DIR / "agent.py"
MAC_PLIST = Path.home() / "Library" / "LaunchAgents" / "com.accuretta.remote.plist"
LINUX_UNIT = Path.home() / ".config" / "systemd" / "user" / "accuretta-remote.service"


def remove_autostart():
    if IS_MAC:
        try:
            subprocess.run(["launchctl", "unload", "-w", str(MAC_PLIST)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except Exception:
            pass
        try:
            MAC_PLIST.unlink(missing_ok=True)
        except Exception:
            pass
    else:
        try:
            subprocess.run(["systemctl", "--user", "disable", "--now", "accuretta-remote.service"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except Exception:
            pass
        try:
            LINUX_UNIT.unlink(missing_ok=True)
        except Exception:
            pass
    shutil.rmtree(INSTALL_DIR, ignore_errors=True)


def api_post(server, path, body, token="", timeout=40):
    data = json.dumps(body).encode("utf-8")
    headers = {{"Content-Type": "application/json", "Accept": "application/json"}}
    if token:
        headers["Authorization"] = f"Bearer {{token}}"
    req = urllib.request.Request(f"{{server}}{{path}}", data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def resolve_roots(roots):
    home = os.path.realpath(os.path.expanduser("~"))
    out = []
    for raw in roots or []:
        s = str(raw or "").strip()
        if not s:
            continue
        if s == "~":
            cand = home
        elif s.startswith("~/"):
            cand = posixpath.join(home, s[2:])
        elif s.startswith("/"):
            cand = s
        else:
            continue
        real = os.path.realpath(cand)
        if real.startswith("/") and real not in out:
            out.append(real)
    if not out:
        out = [os.path.realpath(posixpath.join(home, d)) for d in ("Desktop", "Documents", "Downloads")]
    return out


def resolve_safe_path(raw, allowed_roots, must_be_dir=False):
    home = os.path.realpath(os.path.expanduser("~"))
    s = str(raw or "").strip()
    if not s:
        raise ValueError("Path is required.")
    if s == "~":
        s = home
    elif s.startswith("~/"):
        s = posixpath.join(home, s[2:])
    norm = posixpath.normpath(s)
    if not norm.startswith("/"):
        raise ValueError("Use an absolute path or a path beginning with ~/.")
    if not must_be_dir and os.path.islink(norm):
        raise ValueError("Refused a symbolic-link file. Choose the real file inside an allowed folder.")
    if must_be_dir:
        if not os.path.isdir(norm):
            raise ValueError("Directory not found.")
        resolved = os.path.realpath(norm)
    else:
        parent = posixpath.dirname(norm)
        base = posixpath.basename(norm)
        if not os.path.isdir(parent):
            raise ValueError("Parent directory does not exist.")
        resolved = posixpath.normpath(posixpath.join(os.path.realpath(parent), base))
    if not any(resolved == r or resolved.startswith(r.rstrip("/") + "/") for r in allowed_roots):
        raise ValueError("That path is outside this device's allowed folders.")
    return resolved


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def run_shell(command, timeout_s):
    shell_bin = "/bin/zsh" if (IS_MAC and os.path.isfile("/bin/zsh")) else (
        "/bin/bash" if os.path.isfile("/bin/bash") else "/bin/sh"
    )
    home = os.path.realpath(os.path.expanduser("~"))
    proc = subprocess.Popen(
        [shell_bin, "-c", command],
        cwd=home,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=max(1, int(timeout_s)))
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            proc.kill()
        proc.communicate()
        return {{"ok": False, "exit": -1, "timed_out": True,
                "error": f"Remote command timed out after {{timeout_s}}s.", "stdout": "", "stderr": ""}}
    cap = int(BOOT.get("max_output") or 240000)
    return {{
        "ok": proc.returncode == 0,
        "exit": proc.returncode,
        "stdout": (out or b"")[:cap].decode("utf-8", "replace"),
        "stderr": (err or b"")[:40000].decode("utf-8", "replace"),
    }}


def run_job(job, allowed_roots):
    action = str(job.get("action") or "")
    timeout_s = int(job.get("timeout") or 120)
    try:
        if action == "shell":
            return run_shell(str(job.get("command") or ""), timeout_s)
        if action == "list":
            d = resolve_safe_path(job.get("path") or "~/Desktop", allowed_roots, must_be_dir=True)
            lines = []
            for name in sorted(os.listdir(d)):
                full = posixpath.join(d, name)
                try:
                    st = os.lstat(full)
                    tag = "d" if stat.S_ISDIR(st.st_mode) else ("l" if stat.S_ISLNK(st.st_mode) else "-")
                    ts = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
                    lines.append(f"{{tag}} {{st.st_size}} {{ts}} {{name}}")
                except OSError:
                    lines.append(f"? 0 - {{name}}")
            return {{"ok": True, "path": d, "stdout": "\\n".join(lines)}}
        if action == "stat":
            p = resolve_safe_path(job.get("path") or "", allowed_roots)
            if os.path.isfile(p):
                st = os.stat(p)
                return {{"ok": True, "exists": True, "is_file": True, "path": p,
                        "size": st.st_size, "sha256": sha256_file(p)}}
            if os.path.isdir(p):
                return {{"ok": True, "exists": True, "is_file": False, "path": p, "size": 0, "sha256": ""}}
            return {{"ok": True, "exists": False, "is_file": False, "path": p, "size": 0, "sha256": ""}}
        if action == "read":
            p = resolve_safe_path(job.get("path") or "", allowed_roots)
            if not os.path.isfile(p):
                return {{"ok": False, "error": "Remote file not found."}}
            offset = max(0, int(job.get("offset") or 0))
            length = max(1, int(job.get("length") or 65536))
            size = os.path.getsize(p)
            sha = sha256_file(p)
            with open(p, "rb") as f:
                if offset:
                    f.seek(offset)
                raw = f.read(length)
            return {{"ok": True, "path": p, "size": size, "sha256": sha,
                    "bytes_b64": base64.b64encode(raw).decode("ascii")}}
        if action == "write":
            p = resolve_safe_path(job.get("path") or "", allowed_roots)
            raw = base64.b64decode(str(job.get("bytes_b64") or ""))
            stage_id = str(job.get("stage_id") or "")
            is_final = job.get("final", True) is not False
            tmp = f"{{p}}.accuretta.{{stage_id}}.part" if stage_id else f"{{p}}.accuretta.{{os.getpid()}}.tmp"
            mode = "ab" if (stage_id and int(job.get("chunk_index") or 0) > 0) else "wb"
            with open(tmp, mode) as f:
                f.write(raw)
            if not is_final:
                return {{"ok": True, "staged": True}}
            expected = str(job.get("expected_sha256") or "").lower()
            if expected and os.path.isfile(p):
                if sha256_file(p) != expected:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
                    return {{"ok": False, "stale": True,
                            "error": "The remote file changed since it was read. Read it again before overwriting it."}}
            if os.path.isfile(p):
                try:
                    os.chmod(tmp, stat.S_IMODE(os.stat(p).st_mode))
                except OSError:
                    pass
            os.replace(tmp, p)
            return {{"ok": True, "path": p}}
        if action == "stop_lookup":
            script = str(job.get("script") or "")
            res = run_shell(script, 15)
            return {{"ok": res.get("ok", False), "stdout": res.get("stdout", "")}}
        return {{"ok": False, "error": f"Unknown remote action: {{action}}"}}
    except Exception as exc:
        return {{"ok": False, "error": str(exc)}}


def install_autostart(server, machine_id, token, label, allowed_roots):
    INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps({{
        "server": server, "machine_id": machine_id, "token": token,
        "label": label, "allowed_roots": allowed_roots,
    }}), encoding="utf-8")
    os.chmod(CONFIG_PATH, 0o600)
    req = urllib.request.Request(
        f"{{server}}/api/remote/agent/source?os=unix",
        headers={{"Authorization": f"Bearer {{token}}"}},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        src = resp.read().decode("utf-8")
    SCRIPT_PATH.write_text(src, encoding="utf-8")
    os.chmod(SCRIPT_PATH, 0o700)
    py = sys.executable or "python3"
    if IS_MAC:
        MAC_PLIST.parent.mkdir(parents=True, exist_ok=True)
        plist = (
            '<?xml version="1.0" encoding="UTF-8"?>\\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\\n'
            '<plist version="1.0"><dict>\\n'
            '<key>Label</key><string>com.accuretta.remote</string>\\n'
            '<key>ProgramArguments</key><array>'
            f'<string>{{py}}</string><string>{{SCRIPT_PATH}}</string><string>--background</string>'
            '</array>\\n'
            '<key>RunAtLoad</key><true/>\\n'
            '<key>KeepAlive</key><true/>\\n'
            '</dict></plist>\\n'
        )
        MAC_PLIST.write_text(plist, encoding="utf-8")
        subprocess.run(["launchctl", "unload", str(MAC_PLIST)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["launchctl", "load", "-w", str(MAC_PLIST)], check=False)
    else:
        LINUX_UNIT.parent.mkdir(parents=True, exist_ok=True)
        unit = (
            "[Unit]\\nDescription=Accuretta Remote Helper\\nAfter=network-online.target\\n\\n"
            "[Service]\\n"
            f"ExecStart={{shlex.quote(py)}} {{shlex.quote(str(SCRIPT_PATH))}} --background\\n"
            "Restart=always\\nRestartSec=5\\n\\n"
            "[Install]\\nWantedBy=default.target\\n"
        )
        LINUX_UNIT.write_text(unit, encoding="utf-8")
        r = subprocess.run(["systemctl", "--user", "daemon-reload"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0:
            subprocess.run(["systemctl", "--user", "enable", "--now", "accuretta-remote.service"], check=False)
        else:
            subprocess.Popen([py, str(SCRIPT_PATH), "--background"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)


def main():
    if "--uninstall" in sys.argv:
        remove_autostart()
        print("Accuretta remote helper removed.")
        return
    background = "--background" in sys.argv
    home = os.path.realpath(os.path.expanduser("~"))
    if background and CONFIG_PATH.is_file():
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        server = str(cfg["server"])
        token = str(cfg["token"])
        label = str(cfg.get("label") or socket.gethostname())
        allowed_roots = resolve_roots(cfg.get("allowed_roots"))
    else:
        server = str(BOOT["server"])
        allowed_roots = resolve_roots(BOOT.get("allowed_roots"))
        reg = api_post(server, "/api/remote/agent/register", {{
            "code": BOOT["code"],
            "hostname": socket.gethostname(),
            "username": getpass.getuser(),
            "os": OS_NAME,
            "shell": "zsh" if IS_MAC else "bash",
            "home": home,
            "label": BOOT.get("label") or "",
            "resolved_roots": allowed_roots,
        }}, timeout=20)
        if not reg.get("ok"):
            sys.stderr.write(str(reg.get("error") or "Registration failed.") + "\\n")
            sys.exit(1)
        token = str(reg["token"])
        machine_id = str(reg["machine_id"])
        label = str(reg.get("label") or socket.gethostname())
        allowed_roots = resolve_roots(reg.get("resolved_roots") or allowed_roots)
        if BOOT.get("autostart") and not background:
            try:
                install_autostart(server, machine_id, token, label, allowed_roots)
                print(f"Accuretta remote helper installed for {{label}} and running in the background. You can close this window.")
                return
            except Exception as exc:
                sys.stderr.write(f"Could not set up auto-start ({{exc}}). Running in foreground instead.\\n")

    stopping = [False]
    def _stop(_sig, _frame):
        stopping[0] = True
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    if not background:
        print(f"Connected to Accuretta as {{label}}. Keep this window open while using this device; press Ctrl+C to disconnect.", flush=True)

    try:
        while not stopping[0]:
            try:
                poll = api_post(server, "/api/remote/agent/poll",
                                {{"home": home, "resolved_roots": allowed_roots}}, token=token, timeout=40)
                if poll.get("disconnect"):
                    if poll.get("uninstall"):
                        remove_autostart()
                    break
                job = poll.get("job")
                if job:
                    res = run_job(job, allowed_roots)
                    res["job_id"] = str(job.get("job_id") or "")
                    api_post(server, "/api/remote/agent/result", res, token=token, timeout=60)
            except urllib.error.HTTPError as err:
                if err.code == 401:
                    break
                time.sleep(3)
            except Exception:
                if stopping[0]:
                    break
                time.sleep(3)
    finally:
        if token and not background:
            try:
                api_post(server, "/api/remote/agent/disconnect", {{}}, token=token, timeout=5)
            except Exception:
                pass


if __name__ == "__main__":
    main()
"""
