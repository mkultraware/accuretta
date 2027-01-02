# SPDX-License-Identifier: AGPL-3.0-only
"""Remote Mac helpers: public machine info, allowed folders, and text sent over the wire.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import ntpath
import posixpath
import re
from typing import Any


def _public_remote_machine(row: dict) -> dict:
    remote_os = str(row.get("os") or "macOS")
    transport = str(row.get("transport") or "ssh")
    status = str(row.get("status") or "prepared")
    return {
        "id": row.get("id", ""),
        "label": row.get("label", "Remote device"),
        "hostname": row.get("hostname", ""),
        "dns_name": row.get("dns_name", ""),
        "ip": row.get("ip", ""),
        "os": remote_os,
        "shell": str(row.get("shell") or ("powershell" if remote_os == "Windows" else "posix")),
        "transport": transport,
        "username": row.get("username", ""),
        "allowed_roots": list(row.get("allowed_roots") or []),
        "home": row.get("home", ""),
        "status": status,
        "online": bool(row.get("online", status == "ready")),
        "ephemeral": bool(row.get("ephemeral", False)),
        "autostart": bool(row.get("autostart", False)),
        "last_verified": int(row.get("last_verified") or 0),
        "last_seen": int(row.get("last_seen") or 0),
        "enabled": bool(row.get("enabled", True)),
    }


def _normalize_pairing_roots(value: Any, remote_os: str = "macOS") -> list[str]:
    raw = value if isinstance(value, list) else str(value or "").splitlines()
    is_win = str(remote_os or "").strip().lower() in {"windows", "win", "win32"}
    roots: list[str] = []
    for item in raw:
        root = str(item or "").strip()
        if not root or "\x00" in root or "\n" in root or "\r" in root:
            continue
        if is_win:
            win_root = root.replace("/", "\\")
            if win_root == "~" or win_root.startswith("~\\"):
                norm = "~" if win_root == "~" else "~/" + win_root[2:].replace("\\", "/").strip("/")
            elif re.match(r"^[A-Za-z]:\\", win_root):
                norm = ntpath.normpath(win_root)
            else:
                continue
            if norm not in roots:
                roots.append(norm)
        else:
            root = root.replace("\\", "/")
            if not (root == "~" or root.startswith("~/") or root.startswith("/")):
                continue
            root = posixpath.normpath(root)
            if root not in roots:
                roots.append(root)
        if len(roots) >= 12:
            break
    return roots or ["~/Desktop", "~/Documents", "~/Downloads"]


def _resolved_remote_roots(row: dict) -> list[str]:
    is_win = str(row.get("os") or "").strip().lower() in {"windows", "win", "win32"}
    if is_win:
        verified = [
            ntpath.normpath(str(x).replace("/", "\\"))
            for x in (row.get("resolved_roots") or [])
            if re.match(r"^[A-Za-z]:[\\/]", str(x))
        ]
        if verified:
            return list(dict.fromkeys(verified))
        home = ntpath.normpath(str(row.get("home") or "").replace("/", "\\")) if row.get("home") else ""
        roots = []
        for raw in row.get("allowed_roots") or []:
            value = str(raw or "").strip().replace("/", "\\")
            if value == "~":
                cand = home
            elif value.startswith("~\\"):
                cand = ntpath.join(home, value[2:]) if home else ""
            elif re.match(r"^[A-Za-z]:\\", value):
                cand = value
            else:
                continue
            if not cand:
                continue
            cand = ntpath.normpath(cand)
            if re.match(r"^[A-Za-z]:\\", cand) and cand not in roots:
                roots.append(cand)
        return roots

    verified = [posixpath.normpath(str(x)) for x in (row.get("resolved_roots") or [])
                if str(x).startswith("/")]
    if verified:
        return list(dict.fromkeys(verified))
    home = posixpath.normpath(str(row.get("home") or ""))
    roots = []
    for raw in row.get("allowed_roots") or []:
        value = str(raw or "")
        if value == "~":
            value = home
        elif value.startswith("~/"):
            value = posixpath.join(home, value[2:])
        value = posixpath.normpath(value)
        if value.startswith("/") and value not in roots:
            roots.append(value)
    return roots


def _text_on_wire(text: str, wire_norm: str) -> bool:
    """True when a stored user request is still in the prompt word for word.
    Compares the opening of the stored copy, up to the first redaction or
    elision marker (the stored copy is redacted, the wire is not). Too short a
    prefix to be sure counts as absent, so the copy is kept."""
    if not wire_norm:
        return False
    head = str(text or "")
    for marker in ("[redacted", "...[", "…"):
        cut = head.find(marker)
        if cut >= 0:
            # Redaction rewrites "key: value" as "key=[redacted ...]", so the
            # key itself differs from the wire too: stop before that word.
            head = re.sub(r"\S*$", "", head[:cut])
    head = re.sub(r"\s+", " ", head).strip()[:200]
    return len(head) >= 40 and head in wire_norm
