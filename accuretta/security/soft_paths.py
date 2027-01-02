# SPDX-License-Identifier: AGPL-3.0-only
"""Path checks for soft approval: temp folders, how deep a path sits under a root, and
whether a delete or write target is a safe one.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import contextvars
import ntpath
import os
import posixpath
import tempfile
from accuretta.core.workspace import _root_is_project
from accuretta.core.workspace import _workspace_roots
from pathlib import Path
from typing import NamedTuple


_SOFT_REAL_LINUX: contextvars.ContextVar[bool] = contextvars.ContextVar("_soft_real_linux", default=False)


class MacScope(NamedTuple):
    """The remote machine a command is judged for: the folders the pairing shares
    (they play the workspace there), its home folder (where its shell starts),
    and what Accuretta started there in the background: program and script
    names, full script paths and process ids. `owners` holds what was looked
    up on the remote machine just before: (key, ((pid, folder, command line), ...))
    for each port listener, pkill pattern or process id the command stops."""
    roots: tuple[str, ...]
    home: str
    started: frozenset = frozenset()
    pids: frozenset = frozenset()
    owners: tuple = ()
    is_windows: bool = False


# Set while a command for the paired Mac is judged (see mac_gate).
_SOFT_MAC: contextvars.ContextVar[MacScope | None] = contextvars.ContextVar("_soft_mac", default=None)


def _posix_depth_under(path: str, root: str) -> int:
    """Path components below root, or -1 when path is not inside root (POSIX paths)."""
    root = root.rstrip("/")
    if path.rstrip("/") == root:
        return 0
    if not path.startswith(root + "/"):
        return -1
    return len([p for p in path[len(root) + 1:].split("/") if p])


# Scratch folders on a Mac, with how deep a path must sit to be inside one
# ($TMPDIR is /var/folders/xx/<id>/T/).
_MAC_TEMP_ROOTS = (("/tmp", 1), ("/private/tmp", 1), ("/var/folders", 4), ("/private/var/folders", 4))


def _mac_target_ok(mac: MacScope, base: str, extra: int, *, delete: bool) -> bool:
    """The PC rules with the Mac's shared folders as the workspace: writes
    anywhere inside them, deletions inside a project folder (two levels down),
    temp folders as scratch. A new plain file straight in the home folder also
    counts as a write: the Mac's shell starts there, as the PC's starts in the
    workspace."""
    for root, need in _MAC_TEMP_ROOTS:
        depth = _posix_depth_under(base, root)
        if depth >= 0 and depth + extra >= need:
            return True
    for root in mac.roots:
        depth = _posix_depth_under(base, root)
        if depth >= 0 and depth + extra >= (2 if delete else 1):
            return True
    if not delete and not extra and mac.home:
        parent, name = posixpath.split(base)
        if parent == mac.home.rstrip("/") and name and not name.startswith("."):
            return True
    return False


def _win_remote_target_ok(mac: MacScope, base: str, extra: int, *, delete: bool) -> bool:
    """Soft path check for a remote Windows machine using its own allowed folders."""
    norm_base = ntpath.normpath(base.replace("/", "\\"))
    if mac.home:
        win_temp = ntpath.normpath(ntpath.join(mac.home, "AppData", "Local", "Temp"))
        depth = _soft_depth_under(norm_base, win_temp)
        if depth >= 0 and depth + extra >= 1:
            return True
    for root in mac.roots:
        norm_root = ntpath.normpath(root.replace("/", "\\"))
        depth = _soft_depth_under(norm_base, norm_root)
        if depth >= 0 and depth + extra >= (2 if delete else 1):
            return True
    if not delete and not extra and mac.home:
        parent, name = ntpath.split(norm_base)
        if os.path.normcase(parent.rstrip("\\")) == os.path.normcase(mac.home.rstrip("\\")) and name and not name.startswith("."):
            return True
    return False


def _soft_temp_roots() -> list[str]:
    roots = {tempfile.gettempdir(), os.environ.get("TEMP") or "", os.environ.get("TMP") or ""}
    return [os.path.normcase(os.path.normpath(r)) for r in roots if r]


def _soft_depth_under(path: str, root: str) -> int:
    """Path components below root, or -1 when path is not inside root."""
    same_drive = os.path.normcase(os.path.splitdrive(path)[0]) == os.path.normcase(os.path.splitdrive(root)[0])
    rel = os.path.relpath(path, root) if same_drive else ".."
    if rel == ".":
        return 0
    if rel.startswith(".."):
        return -1
    return len(Path(rel).parts)


def _soft_target_ok(resolved: tuple[str, str] | None, *, delete: bool) -> bool:
    """Writes: anywhere in the workspace or temp. Deletions: inside a project
    folder (two levels below a workspace root), a single top-level file, or
    inside temp. A wildcard is
    only allowed in the last component; a match-all `*` counts as the folder."""
    if resolved is None:
        return False
    zone, path = resolved
    sep = "/" if zone == "guest" else "\\"
    parts = path.split(sep)
    if any(ch in "".join(parts[:-1]) for ch in "*?["):
        return False
    wildcard = any(ch in parts[-1] for ch in "*?[")
    base = sep.join(parts[:-1]) if wildcard else path
    # `x\*.png` is narrower than its folder; a bare `*` is the whole folder.
    extra = 1 if wildcard and parts[-1] not in ("*", "*.*") else 0
    if zone == "guest":
        mac = _SOFT_MAC.get()
        if mac is not None:
            return _mac_target_ok(mac, base, extra, delete=delete)
        if _SOFT_REAL_LINUX.get():
            # The user's own WSL distro (not Accuretta's sandbox): only /tmp is scratch.
            return base.startswith("/tmp/") and (len([p for p in base.split("/") if p]) + extra) >= 2
        return (len([p for p in base.split("/") if p]) + extra) >= 2
    mac = _SOFT_MAC.get()
    if mac is not None and mac.is_windows:
        return _win_remote_target_ok(mac, base, extra, delete=delete)
    for root in _soft_temp_roots():
        depth = _soft_depth_under(base, root)
        if depth >= 0 and depth + extra >= 1:
            return True
    for root in _workspace_roots():
        depth = _soft_depth_under(base, root)
        if depth < 0:
            continue
        if depth + extra >= (2 if delete else 1):
            return True
        if delete and depth == 1 and not wildcard:
            # One existing file at the top of the workspace is a small loss; a
            # path that isn't there loses nothing; a folder directly inside a
            # workspace folder that is itself a project is part of that project.
            # A top-level folder of a folder of projects is a whole project.
            if os.path.isfile(path) or not os.path.exists(path) or _root_is_project(root):
                return True
        if delete and depth + extra == 1 and wildcard and _root_is_project(root):
            return True
    return False
