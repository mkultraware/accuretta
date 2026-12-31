# SPDX-License-Identifier: AGPL-3.0-only
"""Commands that would kill Accuretta or destroy its own files.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import ast
import fnmatch
import os
import re
import sys
from accuretta.core.endpoints import PORT
from accuretta.core.paths import ROOT
from accuretta.security.shell_text import _command_words
from accuretta.security.shell_writes import likely_paths
from accuretta.security.shell_writes import written_paths
from accuretta.security.soft_patterns import _SOFT_CODE_DELETE_RES
from accuretta.security.soft_patterns import _SOFT_CODE_WRITE_RES
from pathlib import Path


_BRIDGE_PID = os.getpid()


# The running server's own code is bridge.py plus the accuretta package next
# to it (most of the server moved there). Both are taken from the app folder,
# not from __file__, so moving this code into a module can't change what it
# protects.
_BRIDGE_FILE_ABS = ""
_SERVER_PACKAGE_ABS = ""
try:
    _BRIDGE_FILE_ABS = str((ROOT / "bridge.py").resolve()).lower()
    _SERVER_PACKAGE_ABS = str((ROOT / "accuretta").resolve()).lower()
except Exception:
    _BRIDGE_FILE_ABS = _SERVER_PACKAGE_ABS = ""


def is_bridge_self_path(path: str) -> bool:
    """True if `path` is the running server's own code: bridge.py, or the
    accuretta package folder or anything in it."""
    if not path or not _BRIDGE_FILE_ABS:
        return False
    try:
        p = str(Path(path).resolve()).lower()
    except Exception:
        return False
    if p == _BRIDGE_FILE_ABS:
        return True
    pkg = _SERVER_PACKAGE_ABS
    return bool(pkg) and (p == pkg or p.startswith(pkg + os.sep))


# Patterns matched against the raw PowerShell command string.
_PROT_BRIDGE_FILE_RE = re.compile(r"\bbridge\.py\b", re.IGNORECASE)


_PROT_DESTROY_FILE_RE = re.compile(
    r"\b(remove-item|del|erase|rd|rmdir|move-item|out-file|set-content|add-content|"
    r"clear-content|new-item\s+-force)\b",
    re.IGNORECASE,
)


_PROT_KILL_VERB_RE = re.compile(
    r"\b(stop-process|taskkill|tskill|kill)\b",
    re.IGNORECASE,
)


_PROT_PORT_RE = re.compile(r"(?<!\d)8787(?!\d)")


_DESTROYS_BRIDGE = "command would overwrite or delete bridge.py"
_DESTROYS_CODE = ("command would overwrite or delete the code of the running Accuretta "
                  "(bridge.py or the accuretta folder); work in a copy of the project instead")


def _may_touch_running_code(path: str, kind: str = "write") -> bool:
    """Changing `path` (wildcards allowed) could reach the running server's code: the
    code itself, a folder that holds it, or a pattern that matches it. Deleting
    Python's own cache files changes no code."""
    drive, rest = os.path.splitdrive(path)
    parts = rest.split(os.sep)
    if kind == "delete" and ("__pycache__" in parts or parts[-1].lower().endswith(".pyc")):
        return False
    wild = next((i for i, part in enumerate(parts) if re.search(r"[*?\[\]]", part)), len(parts))
    fixed = drive + (os.sep.join(parts[:wild]) or os.sep)
    try:
        if not _BRIDGE_FILE_ABS or not os.path.exists(drive + os.sep):
            return True
        folder = os.path.realpath(fixed).lower()
    except (OSError, ValueError):
        return True
    if is_bridge_self_path(folder):
        return True
    home = os.path.dirname(_BRIDGE_FILE_ABS)
    if not Path(home).is_relative_to(folder):
        return False
    if folder != home or wild == len(parts):
        return True
    pattern = parts[wild].lower()
    return any(fnmatch.fnmatchcase(name, pattern) for name in ("bridge.py", "accuretta"))


def _changes_only_other_files(cmd: str, cwd: str | None) -> bool:
    """Every file the command deletes or writes is known, and none is the running code."""
    if not cwd:
        return False
    paths = written_paths(cmd, cwd, _PROT_DESTROY_FILE_RE)
    return paths is not None and not any(_may_touch_running_code(*p) for p in paths)


def _changes_running_code(cmd: str, cwd: str | None) -> bool:
    """The command plainly deletes or overwrites the running code (`rm bridge.py`,
    `rm accuretta -Recurse`). Copying and moving files there asks the user instead."""
    return bool(cwd) and any(kind != "place" and _may_touch_running_code(path, kind)
                             for path, kind in likely_paths(cmd, cwd))


def bridge_code_threat(code: str, cwd: str | None = None) -> str | None:
    """bridge_self_threat for Python source. Python's own `del` drops a name, not a
    file; delete words count when a string holds them (a command the script runs)."""
    reason = bridge_self_threat(code)
    if reason != _DESTROYS_BRIDGE or not cwd:
        return reason
    try:
        nodes = list(ast.walk(ast.parse(code)))
    except (SyntaxError, ValueError, RecursionError):
        return reason
    strings = [n.value if isinstance(n.value, str) else n.value.decode("latin-1") for n in nodes
               if isinstance(n, ast.Constant) and isinstance(n.value, (str, bytes))]
    if any(_PROT_DESTROY_FILE_RE.search(s) for s in strings):
        return reason
    if not (_SOFT_CODE_WRITE_RES["python"].search(code) or _SOFT_CODE_DELETE_RES["python"].search(code)):
        return None
    named = [s for s in strings if _PROT_BRIDGE_FILE_RE.search(s)]
    if "chdir" in code and not all(os.path.isabs(s) for s in named):
        return reason
    return reason if any(_may_touch_running_code(os.path.normpath(os.path.join(cwd, s))) for s in named) else None


def bridge_self_threat(cmd: str, cwd: str | None = None) -> str | None:
    """Return a refusal reason if `cmd` would kill or corrupt the bridge.
    Pattern-only check — runs before approval so even an approved Stop-Process
    against our PID gets refused. Returns None if the command is safe.
    Reads the command words (quoted data such as a commit message is not a
    command) and also refuses killing every process of Accuretta's own
    program by name (`Get-Process python | Stop-Process`, `taskkill /IM
    python.exe`), which takes Accuretta down with it.
    `cwd` is the folder a PowerShell command starts in. With it, a command that names
    bridge.py passes when every file it changes is known to be another one (a copy of
    the project, a log), and any command that plainly deletes or overwrites the running
    code is refused (`rm accuretta -Recurse`); without it the words alone decide."""
    if not cmd:
        return None
    raw_cmd = cmd
    cmd = _command_words(cmd) or cmd
    for pattern in _SELF_KILL_RES:
        if pattern.search(cmd):
            return ("command stops every process of Accuretta's own program by name, "
                    "which would stop Accuretta too; target the exact PID instead")
    if not cmd.strip():
        cmd = raw_cmd

    # Direct PID reference + a kill verb.
    if str(_BRIDGE_PID) in cmd and _PROT_KILL_VERB_RE.search(cmd):
        # Avoid false positives: the PID has to appear as a standalone token,
        # not as a substring of some unrelated number.
        if re.search(rf"(?<!\d){_BRIDGE_PID}(?!\d)", cmd):
            return f"command targets the bridge's own process (pid {_BRIDGE_PID})"

    # bridge.py + a destructive file verb.
    if (_PROT_BRIDGE_FILE_RE.search(cmd) and _PROT_DESTROY_FILE_RE.search(cmd)
            and not _changes_only_other_files(raw_cmd, cwd)):
        return _DESTROYS_BRIDGE
    if _changes_running_code(raw_cmd, cwd):
        return _DESTROYS_CODE

    # Port 8787 + a kill verb. `Get-NetTCPConnection -LocalPort 8787` on its
    # own is fine (read-only); only refuse when paired with a process killer.
    if _PROT_PORT_RE.search(cmd) and _PROT_KILL_VERB_RE.search(cmd):
        return f"command would kill the bridge's listener (port {PORT})"

    return None


def _bridge_image_names_re() -> str:
    stem = Path(sys.executable).stem.lower()
    return r"(?:python[\w.]*|py)" if stem.startswith("python") or stem == "py" else re.escape(stem)


_SELF_KILL_RES = [re.compile(p, re.IGNORECASE) for p in (
    rf"\b(?:stop-process|spps|kill)\b[^\n;|]*-name\s+[\"']?(?:{_bridge_image_names_re()})?\*?(?:\.exe)?[\"']?(?=[\s,;|)]|$)",
    rf"\b(?:get-process|gps)\b[^\n;|]*?(?:-name\s+)?[\"']?(?:{_bridge_image_names_re()})\*?[\"']?(?=[\s,;|)]|$)"
    rf"[^\n;|]*\|\s*(?:stop-process|spps|kill)\b",
    rf"\btaskkill(?:\.exe)?\b[^\n;|&]*\s/im\s+[\"']?(?:{_bridge_image_names_re()})\*?(?:\.exe)?[\"']?(?=[\s;|&]|$)",
    rf"\b(?:pkill|killall)\b[^\n;|&]*\b(?:{_bridge_image_names_re()})\b",
    rf"\bwmic\b[^\n;|&]*name\s*=\s*[\"']?(?:{_bridge_image_names_re()})\.exe[\"']?[^\n;|&]*\b(?:delete|terminate)\b",
)]
