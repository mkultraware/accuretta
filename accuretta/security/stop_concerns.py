# SPDX-License-Identifier: AGPL-3.0-only
"""Why stopping a process might matter: the model server, Accuretta itself, processes
the agent didn't start, and what a stop command would really hit.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import fnmatch
import os
import posixpath
import re
import sys
from accuretta.core.endpoints import PORT
from accuretta.core.processes import _local_listeners
from accuretta.core.processes import _proc_create_time
from accuretta.core.processes import _proc_image_path
from accuretta.core.processes import _process_parent_map
from accuretta.core.processes import _process_table
from accuretta.security.agent_processes import _AGENT_PROCS
from accuretta.security.agent_processes import _AGENT_PROCS_LOCK
from accuretta.security.agent_processes import _parse_llama_port
from accuretta.security.agent_processes import _started_by_agent
from accuretta.security.process_stops import _stop_pid_file_values
from accuretta.security.process_stops import _stop_var_ok
from accuretta.security.soft_paths import MacScope
from accuretta.security.soft_paths import _SOFT_MAC
from accuretta.security.soft_paths import _posix_depth_under
from accuretta.security.soft_paths import _soft_target_ok


def _model_server_pids() -> set[int]:
    """Processes serving Accuretta itself or its model (llama-server / Maya)."""
    ports = {int(PORT), _parse_llama_port()}
    try:
        return {pid for port, pid in _local_listeners() if port in ports}
    except Exception:
        return set()


def _pid_stop_reason(pid: int, *, table: dict | None = None, model_pids: set | None = None) -> str | None:
    """Why stopping `pid` needs a question, or None when it's fine: not running,
    started by Accuretta's own tools, or a program that lives in the workspace
    or temp folder (the thing it just built)."""
    pid = int(pid)
    if pid == os.getpid():
        return "stops Accuretta itself"
    if _proc_create_time(pid) is None:
        return None                                   # not running: nothing to stop
    if model_pids is None:
        model_pids = _model_server_pids()
    table = table if table is not None else _process_table()
    name = (table.get(pid) or (0, ""))[1] or f"process {pid}"
    if pid in model_pids:
        return f"stops Accuretta's model server ({name})"
    try:
        with _AGENT_PROCS_LOCK:
            agents = {p: list(v) for p, v in _AGENT_PROCS.items()}
        if _started_by_agent(pid, {p: v[0] for p, v in table.items()} if table else _process_parent_map(),
                             agents):
            return None
    except Exception:
        pass
    image = _proc_image_path(pid)
    if image and _soft_target_ok(("host", os.path.normcase(os.path.normpath(image))), delete=False):
        return None
    return f"stops a program Accuretta didn't start ({name})"


# Names too broad to stop by: every Python, Node or shell process on the Mac.
_MAC_BROAD_NAMES = re.compile(r"(?:python[\d.]*|node|nodejs|ruby|perl|php|java|deno|bun|bash|sh|zsh|dash|"
                              r"ksh|fish|login|launchd|finder|dock|windowserver|sshd?)", re.IGNORECASE)


# Programs that run a script: the script is what they are.
_MAC_INTERPRETERS = re.compile(r"python[\d.]*|node|nodejs|ruby|perl|php|deno|bun|bash|sh|zsh", re.IGNORECASE)


def _mac_started_match(target: str, mac: MacScope) -> bool:
    """A kill target names something Accuretta started on the Mac, or a
    program kept in the Mac's shared folders."""
    t = target.strip().strip("\"'")
    if not t or _MAC_BROAD_NAMES.fullmatch(os.path.basename(t)) or re.search(r"[*?\[\]|^$\\]", t.replace("\\.", "")):
        return False
    if t.startswith("~/") and mac.home:
        t = mac.home.rstrip("/") + t[1:]
    if t.startswith("/") and any(_posix_depth_under(t, r) >= 1 for r in mac.roots):
        return True
    for s in mac.started:
        if t == s or (s.startswith("/") and "/" in t and s.endswith("/" + t.lstrip("/"))):
            return True
    return False


def _mac_owner_ok(mac: MacScope, pid: int, cwd: str, cmd: str) -> bool:
    """A running Mac process may be stopped without asking: Accuretta started
    it, or it is a program (or the script an interpreter runs) from the Mac's
    shared folders."""
    if pid in mac.pids:
        return True
    words = cmd.split()
    if not words:
        return False
    program = words[0]
    if program.startswith("/") and any(_posix_depth_under(posixpath.normpath(program), r) >= 1 for r in mac.roots):
        return True
    rest = [w for w in words[1:] if not w.startswith("-")]
    if any(w in mac.started or (posixpath.basename(w) in mac.started
                                and not _MAC_BROAD_NAMES.fullmatch(posixpath.basename(w))) for w in rest[:3]):
        return True
    if _MAC_INTERPRETERS.fullmatch(posixpath.basename(program)) and rest:
        script = rest[0]
        if script.startswith("~/") and mac.home:
            script = mac.home.rstrip("/") + script[1:]
        if not script.startswith("/") and cwd.startswith("/"):
            script = posixpath.join(cwd, script)
        if script.startswith("/") and any(_posix_depth_under(posixpath.normpath(script), r) >= 1
                                          for r in mac.roots):
            return True
    return False


def _mac_owners_ok(mac: MacScope, key: str) -> bool | None:
    """True when every process behind a look-up (a port's listener, a pkill
    pattern, a process id) may be stopped, or none is running; None when it
    wasn't looked up on the Mac."""
    owners = dict(mac.owners).get(key)
    if owners is None:
        return None
    return all(_mac_owner_ok(mac, pid, cwd, cmd) for pid, cwd, cmd in owners)


def _mac_source_keys(code: str, lits: list[str]) -> list[str]:
    """Look-up keys for processes a command finds itself and then stops:
    `lsof -t -i :PORT` (a port's listener) and `pgrep [-f|-x] PATTERN`."""
    keys = []
    for seg in re.split(r"\|\||&&|[;|\n]|\$\(", code):
        words = seg.replace(")", " ").split()
        if not words:
            continue
        if words[0] == "lsof":
            keys += [f"port:{p}" for p in re.findall(r"(?::|tcp:|TCP:)(\d{2,5})\b", seg)]
        elif words[0] == "pgrep":
            args = [lits[int(w[1:-1])] if re.fullmatch(r'"\d+"', w) else w for w in words[1:]]
            pats = [a for a in args if not a.startswith("-")]
            if pats:
                how = "f" if "-f" in args else ("x" if "-x" in args else "n")
                keys.append(f"{how}:{pats[0]}")
    return keys


def _mac_stop_keys(name: str, args: list[str], lits: list[str], code: str) -> list[str]:
    """What one kill / pkill / killall stops, as look-up keys ("?" when it
    can't be told)."""
    lit = lambda tok: lits[int(tok[1:-1])] if re.fullmatch(r'"\d+"', tok) else tok  # noqa: E731
    vals = [lit(a).strip() for a in args]
    keys: list[str] = []
    if name == "kill":
        i = 2 if vals and vals[0] in ("-s", "-n") else (1 if vals and vals[0].startswith("-") else 0)
        backgrounds = bool(re.search(r"(?<![&|>])&(?![&>])", code))
        targets = [v for v in vals[i:] if v and not re.match(r"[\d&]?>|/dev/null$", v)]
        if not targets:
            # `lsof -ti :3000 | xargs kill`: the pipe brings the targets.
            return _mac_source_keys(code, lits) or ["?"]
        for v in targets:
            var = re.fullmatch(r"\$\{?(\w+)\}?", v)
            if v.startswith("-") or "`" in v:
                keys.append("?")                  # -1 is every process
            elif v in ("$", "$(") or v.startswith("$("):
                keys += _mac_source_keys(code, lits) or ["?"]   # kill $(lsof -ti :3000)
            elif re.fullmatch(r"%\d*|\$!", v):
                keys.append("bg" if backgrounds else "?")
            elif var:
                name_ = re.escape(var.group(1))
                if backgrounds and re.search(rf"(?:^|[\s;&]){name_}=\$!", code):
                    keys.append("bg")             # PID=$! after starting it here
                else:
                    src = re.search(rf"(?:^|[\s;&]){name_}=\$\(([^)]*)", code)
                    keys += (_mac_source_keys(src.group(1), lits) if src else []) or ["?"]
            elif v.isdigit():
                keys.append(f"pid:{v}")
            else:
                keys.append("?")
        return keys
    value_flags = {"-u", "-U", "-g", "-G", "-P", "-t", "-s", "-F"} if name == "pkill" else {"-u", "-t"}
    full = name == "pkill" and "-f" in vals
    i = 0
    while i < len(vals):
        v = vals[i]
        if v in value_flags:
            return ["?"]                          # a user, group, terminal or session: many programs
        if name == "killall" and v == "-c" and i + 1 < len(vals):
            keys.append(f"x:{vals[i + 1]}")
            i += 2
            continue
        if v and not v.startswith("-") and not re.match(r"[\d&]?>|/dev/null$", v):
            if "$" in v or "`" in v:
                return ["?"]
            keys.append(("f:" if full else "n:" if name == "pkill" else "x:") + v)
        i += 1
    return keys or ["?"]


def mac_stop_lookups(name: str, args: list[str], lits: list[str], code: str) -> list[str]:
    """The look-ups worth running on the Mac before judging this stop."""
    return [k for k in _mac_stop_keys(name, args, lits, code) if k not in ("?", "bg")]


def _mac_stop_concerns(name: str, args: list[str], lits: list[str], code: str, mac: MacScope) -> list[str]:
    """kill / pkill / killall on the paired Mac, by the PC's rule: no reason to
    ask when every process it stops is one Accuretta started (a background job
    of this same command, a process or program it started there earlier), a
    program from the Mac's shared folders, or not running at all."""
    unknown, named = False, []
    for key in _mac_stop_keys(name, args, lits, code):
        if key == "bg":
            continue
        if key == "?":
            unknown = True
            continue
        verdict = _mac_owners_ok(mac, key)
        kind, _, value = key.partition(":")
        if verdict is None:
            # Not looked up: fall back to what Accuretta remembers starting.
            if kind == "pid":
                verdict = int(value) in mac.pids
            elif kind in ("f", "n", "x"):
                verdict = _mac_started_match(value, mac)
        if verdict is None:
            unknown = True
        elif not verdict:
            named.append(f"pid {value}" if kind == "pid" else f"port {value}" if kind == "port" else value)
    if unknown:
        return ["stops a program on the Mac that can't be checked first"]
    return [f"stops a program on the Mac that Accuretta didn't start ({n})" for n in dict.fromkeys(named)]


def _stop_name_reasons(pattern: str, table: dict, model_pids: set) -> list[str]:
    pat = pattern.lower().strip("\"'")
    pat = pat[:-4] if pat.endswith(".exe") else pat
    if not pat:
        return []
    pids = [pid for pid, (_, name) in table.items() if fnmatch.fnmatchcase(name, pat)]
    reasons = [r for r in (_pid_stop_reason(p, table=table, model_pids=model_pids) for p in pids) if r]
    return list(dict.fromkeys(reasons))


def _process_stop_concerns(name: str, args: list[str], lits: list[str], code: str,
                           posix: bool, cwd: str | None = None) -> list[str]:
    """Concerns for a Stop-Process / taskkill / kill command: none when every
    process it targets is one Accuretta's tools started, or a program from the
    workspace, or not running at all."""
    if posix:
        mac = _SOFT_MAC.get()
        if mac is not None:
            return _mac_stop_concerns(name, args, lits, code, mac)
        return []                                     # the WSL sandbox is disposable
    lit = lambda tok: lits[int(tok[1:-1])] if re.fullmatch(r'"\d+"', tok) else tok  # noqa: E731
    vals = [lit(a).strip(",") for a in args]
    pids: list[int] = []
    names: list[str] = []
    ports: list[int] = []
    unknown = False
    low = [v.lower() for v in vals]
    if name in ("taskkill", "tskill"):
        i = 0
        while i < len(low):
            a = low[i]
            if a in ("/pid", "-pid") and i + 1 < len(vals):
                (pids.append(int(vals[i + 1])) if vals[i + 1].isdigit() else None)
                unknown |= not vals[i + 1].isdigit()
                i += 2
                continue
            if a in ("/im", "-im") and i + 1 < len(vals):
                names.append(vals[i + 1])
                i += 2
                continue
            if a in ("/fi", "-fi", "/s", "/u", "/p"):
                unknown = True
                i += 2
                continue
            if name == "tskill" and not a.startswith(("/", "-")):
                (pids.append(int(a)) if a.isdigit() else names.append(vals[i]))
            i += 1
    else:
        piped = False                          # a target that comes down the pipeline ($_, $p from Get-Process)
        vetted = False                         # a variable already shown to be fine (started by this command)
        i = 0

        def var_target(tok: str) -> None:
            nonlocal unknown, piped, vetted
            file_pids = _stop_pid_file_values(tok, code, lits, cwd)
            if file_pids is not None:
                pids.extend(file_pids)
                return
            if re.match(r"\$(?:_|psitem)\b", tok, re.IGNORECASE) and "owningprocess" not in tok.lower():
                piped = True
            elif re.match(r"\$(\w+)", tok) and re.search(
                    rf"\${re.escape(re.match(r'[$](\w+)', tok).group(1))}\s*=\s*(?:get-process|gps)\b", code,
                    re.IGNORECASE):
                piped = True
            elif _stop_var_ok(tok, code, ports):
                vetted = True
            else:
                unknown = True

        while i < len(vals):
            a, la = vals[i], low[i]
            if la in ("-id", "-processid", "-pid") and i + 1 < len(vals):
                for part in vals[i + 1].split(","):
                    part = part.strip()
                    if part.isdigit():
                        pids.append(int(part))
                    elif part:
                        var_target(part)
                i += 2
                continue
            if la in ("-name", "-processname") and i + 1 < len(vals):
                names += [p.strip() for p in vals[i + 1].split(",") if p.strip()]
                i += 2
                continue
            if la in ("-inputobject",) and i + 1 < len(vals):
                var_target(vals[i + 1])
                i += 2
                continue
            if la.startswith("-") or re.match(r"[\d*]?>", la):
                i += 1
                continue
            if a.isdigit():
                pids.append(int(a))
            elif a.startswith("$"):
                var_target(a)
            elif a:
                names.append(a)
            i += 1
        if piped or not (pids or names or ports or unknown or vetted):
            # Fed from a pipeline: Get-Process <name|id> | Stop-Process, a CIM
            # process lookup, or the owner of a port.
            cim = _cim_stop_targets(code, lits)
            producer = re.search(r"\b(?:get-process|gps)\b([^|;\n]*)\|\s*(?:stop-process|spps|kill)\b",
                                 code, re.IGNORECASE)
            piped_var = re.search(r"\$(\w+)\s*\|\s*(?:stop-process|spps|kill)\b", code, re.IGNORECASE) \
                or re.search(r"(?:-id|-inputobject)\s+\$(\w+)", code, re.IGNORECASE)
            if not producer and piped_var:
                # $p = Get-Process -Name X ...; $p | Stop-Process
                producer = re.search(rf"\${re.escape(piped_var.group(1))}\s*=\s*(?:get-process|gps)\b([^|;\n]*)",
                                     code, re.IGNORECASE)
            port = re.search(r"get-nettcpconnection\b[^|;\n]*-localport\s+(\d+)", code, re.IGNORECASE)
            if cim is not None:
                if cim[0] is None:
                    unknown = True
                else:
                    pids += cim[1]
            elif producer:
                found = 0
                for tok in producer.group(1).split():
                    t = lit(tok).strip(",")
                    if t.startswith("-") or t.lower() in ("silentlycontinue", "stop", "ignore", "continue"):
                        continue
                    (pids.append(int(t)) if t.isdigit() else names.append(t))
                    found += 1
                unknown = unknown or not found
            elif port:
                ports.append(int(port.group(1)))
            else:
                unknown = True
    if unknown:
        return ["stops a program that can't be checked first"]
    table = _process_table()
    model_pids = _model_server_pids()
    reasons: list[str] = []
    for pid in pids:
        r = _pid_stop_reason(pid, table=table, model_pids=model_pids)
        if r:
            reasons.append(r)
    for n in names:
        reasons += _stop_name_reasons(n, table, model_pids)
    if ports:
        try:
            owners = [pid for port, pid in _local_listeners() if port in ports]
        except Exception:
            owners = []
        for pid in owners:
            r = _pid_stop_reason(pid, table=table, model_pids=model_pids)
            if r:
                reasons.append(r)
    return list(dict.fromkeys(reasons))


def _own_command_line() -> str:
    return " ".join([sys.executable] + list(sys.argv))


def _cim_stop_targets(code: str, lits: list[str]):
    """Get-CimInstance / Get-WmiObject Win32_Process -Filter "Name='x.exe'"
    [| Where-Object { $_.CommandLine -like '*y*' }] | ... Stop-Process.
    Returns None when the command has no such lookup, (None, []) when it can't
    be followed, else (names, pids) of the processes it would stop. A
    CommandLine filter is checked against each process when psutil can read
    command lines, and always against Accuretta's own."""
    m = re.search(r"\b(?:get-ciminstance|gcim|get-wmiobject|gwmi)\b[^|;\n]*win32_process\b([^|;\n]*)", code,
                  re.IGNORECASE)
    if not m or not re.search(r"\b(?:stop-process|spps|kill|remove-ciminstance|terminate)\b", code, re.IGNORECASE):
        return None
    filt = re.search(r'-filter\s+"(\d+)"', m.group(1), re.IGNORECASE)
    text = lits[int(filt.group(1))] if filt else ""
    name = re.search(r"name\s*=\s*'([^']+)'", text, re.IGNORECASE)
    if not name:
        return None, []
    image = name.group(1).lower()
    image = image[:-4] if image.endswith(".exe") else image
    like = re.search(r'commandline\s+-(like|match)\s+"(\d+)"', code, re.IGNORECASE)
    pattern = lits[int(like.group(2))] if like else ""
    def matches(cmdline: str) -> bool:
        if not like:
            return True
        if like.group(1).lower() == "like":
            return fnmatch.fnmatch(cmdline.lower(), pattern.lower())
        try:
            return bool(re.search(pattern, cmdline, re.IGNORECASE))
        except re.error:
            return True
    if like and matches(_own_command_line()):
        return None, []                    # the filter would match Accuretta itself
    pids = []
    for pid, (_, pname) in _process_table().items():
        if pname != image or pid == os.getpid():
            continue
        if like:
            try:
                import psutil                                    # optional
                cmdline = " ".join(psutil.Process(pid).cmdline())
            except Exception:
                cmdline = ""
            if cmdline and not matches(cmdline):
                continue
        pids.append(pid)
    return [image], pids
