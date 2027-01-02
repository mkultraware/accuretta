# SPDX-License-Identifier: AGPL-3.0-only
"""Soft mode for the paired Mac: the reasons to ask before a command or a file
change there, judged by the same rules as on the PC.

The pairing's shared folders (Desktop, Documents, Downloads by default) play
the workspace: writes inside them run, deletions inside a project folder run,
a whole shared folder or anything outside asks. Stopping a program runs when
Accuretta started it there (it remembers what it put in the background on
each Mac while the app runs). Mac-only reasons (keychain passwords, login
items, settings, AppleScript) ask too. Hard refusals (sudo, erasing disks,
turning off protections) stay in remote_tools.
"""
from __future__ import annotations

import ntpath
import posixpath
import re
import shlex
import threading
from accuretta.security.shell_text import _shell_code_view
from accuretta.security.soft_commands import _soft_command_concerns
from accuretta.security.soft_commands import _soft_split_commands
from accuretta.security.soft_paths import MacScope
from accuretta.security.soft_paths import _SOFT_MAC
from accuretta.security.stop_concerns import mac_stop_lookups
from accuretta.security.user_words import _concern_category


# Approval kinds for the paired Mac.
MAC_KINDS = {"remote_shell", "remote_file_write", "remote_file_copy"}


# What Accuretta started in the background on each Mac (by machine id).
_MAC_STARTED: dict[str, dict[str, set]] = {}


_MAC_STARTED_LOCK = threading.Lock()


_MAC_STARTED_MAX = 300


# Mac reasons to ask that the PC rules don't cover, matched on the command
# words (quoted text is data, not commands).
_MAC_ASK_RES = tuple((re.compile(p, re.IGNORECASE), label) for p, label in (
    (r"\bsecurity\s+(?:find-(?:generic|internet)-password|dump-keychain|export|unlock-keychain)\b",
     "reads saved passwords from the Mac keychain"),
    (r"\bcrontab\b(?!\s+-l\b)", "changes scheduled tasks on the Mac"),
    (r"\blaunchctl\s+(?:load|unload|bootstrap|bootout|enable|disable|submit|remove)\b",
     "changes programs that start by themselves on the Mac"),
    (r"\bosascript\b", "runs AppleScript, which can control apps on the Mac"),
    (r"\bdefaults\s+(?:write|delete|import|rename)\b", "changes Mac settings (defaults)"),
    (r"\b(?:reboot|halt)\b|\bpmset\b[^;&|\n]*\b(?:sleepnow|restart|shutdown)\b",
     "shuts down or restarts the Mac"),
    (r"\bnetworksetup\s+-set", "changes network settings on the Mac"),
    (r"\bdscl\b[^;&|\n]*\s-(?:create|delete|passwd|change|append)\b", "changes Mac user accounts"),
))

_WIN_REMOTE_ASK_RES = tuple((re.compile(p, re.IGNORECASE), label) for p, label in (
    (r"\breg(?:\.exe)?\s+(?:add|delete|import|restore)\b", "changes the Windows registry on the remote device"),
    (r"\b(?:Set-ItemProperty|New-ItemProperty|Remove-ItemProperty)\b[^;&|\n]*(?:HKLM:|HKCU:|Registry::)",
     "changes the Windows registry on the remote device"),
    (r"\bschtasks(?:\.exe)?\s+/(?:create|delete|change)\b", "changes scheduled tasks on the remote Windows device"),
    (r"\b(?:New-Service|Set-Service|sc(?:\.exe)?\s+(?:create|delete|config))\b",
     "changes Windows services on the remote device"),
    (r"\bnet(?:\.exe)?\s+user\b", "changes Windows user accounts on the remote device"),
    (r"\bcmdkey(?:\.exe)?\b", "accesses saved Windows credentials on the remote device"),
    (r"\b(?:Stop-Computer|Restart-Computer|shutdown(?:\.exe)?\s+/[sr])\b",
     "shuts down or restarts the remote Windows device"),
))

_LINUX_REMOTE_ASK_RES = tuple((re.compile(p, re.IGNORECASE), label) for p, label in (
    (r"\bcrontab\b(?!\s+-l\b)", "changes scheduled tasks on the remote Linux device"),
    (r"\bsystemctl\s+(?:enable|disable|mask|unmask|start|stop|restart|reload)\b",
     "changes system services on the remote Linux device"),
    (r"\b(?:ufw|iptables|nft)\b", "changes firewall rules on the remote Linux device"),
    (r"\b(?:useradd|usermod|userdel|passwd)\b", "changes user accounts on the remote Linux device"),
    (r"\b(?:reboot|halt|poweroff|shutdown)\b", "shuts down or restarts the remote Linux device"),
))


_INTERPRETERS = re.compile(r"python[\d.]*|node|ruby|perl|php|deno|bun|bash|sh|zsh")


_LEAD_WORDS = {"nohup", "exec", "time", "command", "env"}


def mac_scope(details: dict) -> MacScope:
    """The remote machine a request is for, from its approval details."""
    machine = str(details.get("machine") or "")
    is_win = str(details.get("remote_os") or "").strip().lower() in {"windows", "win", "win32"}
    if is_win:
        roots = tuple(
            ntpath.normpath(str(r).replace("/", "\\"))
            for r in (details.get("mac_roots") or [])
            if re.match(r"^[A-Za-z]:[\\/]", str(r))
        )
        home_raw = str(details.get("mac_home") or "").replace("/", "\\")
        home = ntpath.normpath(home_raw) if re.match(r"^[A-Za-z]:\\", home_raw) else ""
    else:
        roots = tuple(posixpath.normpath(str(r)) for r in (details.get("mac_roots") or []) if str(r).startswith("/"))
        home = str(details.get("mac_home") or "")
        home = posixpath.normpath(home) if home.startswith("/") else ""
    with _MAC_STARTED_LOCK:
        rec = _MAC_STARTED.get(machine) or {}
        started, pids = frozenset(rec.get("names", ())), frozenset(rec.get("pids", ()))
    owners = []
    for key, rows in (details.get("mac_owners") or {}).items():
        try:
            owners.append((str(key), tuple((int(p), str(d), str(c)) for p, d, c in rows)))
        except (TypeError, ValueError):
            continue
    return MacScope(roots, home, started, pids, tuple(owners), is_windows=is_win)


def mac_stop_lookup_keys(command: str) -> list[str]:
    """What a Mac command would stop, as things to look up there before
    judging it (empty when it stops nothing)."""
    code, lits = _shell_code_view(command or "", True)
    keys: list[str] = []
    for name, args, _ in _soft_split_commands(code, lits):
        if name in ("kill", "pkill", "killall"):
            keys += mac_stop_lookups(name, args, lits, code)
    return list(dict.fromkeys(keys))[:8]


_LOOKUP_MARK = "__accuretta_lookup__"


def mac_lookup_script(keys: list[str]) -> str:
    """A read-only shell script that lists, for each key, the processes behind
    it: pid, working folder and command line, tab separated. The marker keeps
    the script's own shells (whose command line holds the patterns) out."""
    lines = [
        f"# {_LOOKUP_MARK}",
        "_o() { for p in \"$@\"; do c=$(ps -ww -o command= -p \"$p\" 2>/dev/null) || continue; "
        f"case \"$c\" in *{_LOOKUP_MARK}*) continue;; esac; "
        "d=$(lsof -a -p \"$p\" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -1); "
        "printf '%s\\t%s\\t%s\\n' \"$p\" \"$d\" \"$c\"; done; }",
    ]
    for key in keys:
        kind, _, value = key.partition(":")
        if kind == "port" and value.isdigit():
            source = f"$(lsof -nP -iTCP:{value} -sTCP:LISTEN -t 2>/dev/null)"
        elif kind == "pid" and value.isdigit():
            source = value
        elif kind in ("f", "n", "x") and value:
            flag = {"f": "-f ", "n": "", "x": "-x "}[kind]
            source = f"$(pgrep {flag}-- {shlex.quote(value)} 2>/dev/null)"
        else:
            continue
        lines.append(f"echo {shlex.quote('@' + key)}; _o {source}")
    return "\n".join(lines) + "\n"


def parse_mac_lookup(stdout: str) -> dict[str, list[tuple[int, str, str]]]:
    """The look-up script's output, by key."""
    out: dict[str, list[tuple[int, str, str]]] = {}
    key = None
    for line in (stdout or "").splitlines():
        if line.startswith("@"):
            key = line[1:].strip()
            out.setdefault(key, [])
            continue
        parts = line.split("\t", 2)
        if key and len(parts) == 3 and parts[0].strip().isdigit():
            out[key].append((int(parts[0]), parts[1].strip(), parts[2].strip()))
    return out


def mac_shell_concerns(command: str, details: dict, code_out: list | None = None) -> list[str]:
    """Soft mode's reasons to ask before a command on a remote device (empty:
    it can run)."""
    text = command or ""
    if not text.strip():
        return []
    remote_os = str(details.get("remote_os") or "macOS").strip().lower()
    is_win = remote_os in {"windows", "win", "win32"}
    is_linux = remote_os in {"linux", "unix"}
    scope = mac_scope(details)
    token = _SOFT_MAC.set(scope)
    try:
        kind = "powershell" if is_win else "sandbox"
        concerns = _soft_command_concerns(text, kind, scope.home or None, code_out=code_out)
        code, _ = _shell_code_view(text, not is_win)
    finally:
        _SOFT_MAC.reset(token)
    extra_rules = _WIN_REMOTE_ASK_RES if is_win else (_LINUX_REMOTE_ASK_RES if is_linux else _MAC_ASK_RES)
    for pattern, label in extra_rules:
        if pattern.search(code):
            concerns.append(label)
    return list(dict.fromkeys(concerns))


def mac_write_concerns(kind: str, details: dict) -> list[str]:
    """Reasons to ask before a file write or copy on a remote device. The tools
    keep every write inside the shared folders, so only replacing an unread
    remote file asks."""
    path = str(details.get("path") or "")
    if kind == "remote_file_copy" and details.get("direction") in {"from_mac", "from_remote"}:
        return []                                  # lands in the PC workspace
    if details.get("replaces") and not details.get("checked"):
        return [f"replaces a file on the remote device that it hasn't read: {path}"]
    return []


def mac_goal_gated(kind: str, command: str, details: dict) -> bool:
    """/goal keeps the gate for what it keeps on the PC: deleting outside the
    rules, history rewrites, code it can't vet, and OS-specific remote risks."""
    if kind != "remote_shell":
        return bool(mac_write_concerns(kind, details))
    code_concerns: list[str] = []
    try:
        concerns = mac_shell_concerns(command, details, code_out=code_concerns)
    except Exception:
        return True
    if code_concerns:
        return True
    remote_only = {label for _, label in (*_MAC_ASK_RES, *_WIN_REMOTE_ASK_RES, *_LINUX_REMOTE_ASK_RES)}
    return any(_concern_category(c)[0] in ("delete", "history") or c in remote_only
               or c.startswith(("formats", "reads a private key", "puts files in a protected folder"))
               for c in concerns)


def _background_parts(command: str) -> list[tuple[str, str | None]]:
    """(command text, folder it runs in) for each part of a command line that
    runs in the background (ends in a lone &)."""
    text = re.sub(r"\d?>&\d|&>", " ", command or "")
    out, start, cwd = [], 0, None
    for m in re.finditer(r"(?<![&|>])&(?![&>])", text):
        before = text[start:m.start()]
        pieces = re.split(r"&&|\|\||;|\n", before)
        for piece in pieces[:-1]:
            cd = re.match(r"\s*cd\s+(\S+)\s*$", piece)
            if cd:
                cwd = cd.group(1).strip("\"'")
        out.append((pieces[-1].strip(), cwd))
        start = m.end()
    return out


def note_mac_run(machine: str, command: str, stdout: str = "", home: str = "") -> None:
    """Remember what a Mac command started in the background (program and
    script names, the script's full path, process ids it printed), so stopping
    it later doesn't ask."""
    parts = _background_parts(command)
    if not machine or not parts:
        return
    names: set[str] = set()
    for part, cwd in parts:
        try:
            words = shlex.split(part, posix=True)
        except ValueError:
            continue
        words = [w for w in words if not re.match(r"[\d&]?>|<", w)]
        while words and (words[0] in _LEAD_WORDS or re.match(r"[A-Za-z_]\w*=", words[0])):
            words = words[1:]
        if not words:
            continue
        program = posixpath.basename(words[0])
        if not _INTERPRETERS.fullmatch(program):
            names.add(program)
            continue
        script = next((w for w in words[1:] if not w.startswith("-")), "")
        if "-m" in words[1:]:
            at = words.index("-m")
            script = words[at + 1] if at + 1 < len(words) else ""
        if not script:
            continue
        names.add(posixpath.basename(script))
        if home and cwd and cwd.startswith("~"):
            cwd = home.rstrip("/") + cwd[1:]
        full = script if script.startswith("/") else (posixpath.join(cwd, script) if cwd and cwd.startswith("/") else "")
        if full:
            names.add(posixpath.normpath(full))
    pids = {int(x) for found in re.findall(r"(?i)\bpid\W{0,3}(\d{2,7})\b|^\[\d+\]\s+(\d{2,7})$",
                                          stdout or "", re.M)
            for x in found if x}
    with _MAC_STARTED_LOCK:
        rec = _MAC_STARTED.setdefault(machine, {"names": set(), "pids": set()})
        rec["names"] |= names
        rec["pids"] |= pids
        for key in ("names", "pids"):
            if len(rec[key]) > _MAC_STARTED_MAX:
                rec[key] = set(list(rec[key])[-_MAC_STARTED_MAX:])
