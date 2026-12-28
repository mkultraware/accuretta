# SPDX-License-Identifier: AGPL-3.0-only
"""Facts for the Security overview that need this PC: which programs accept connections,
who started them and who can reach them; the state of virus protection and firewall;
what models ran and what the user approved. Also stops a server a model started.

Reading only, except _security_stop_server. The judging is in security/overview_rules.py.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from accuretta.core.chats import _CHATS_TX_LOCK
from accuretta.core.chats import _chats_doc
from accuretta.core.endpoints import PORT
from accuretta.core.paths import DATA
from accuretta.core.processes import _address_scope
from accuretta.core.processes import _proc_command_line
from accuretta.core.processes import _proc_create_time
from accuretta.core.processes import _proc_cwd
from accuretta.core.processes import _proc_image_path
from accuretta.core.processes import _process_table
from accuretta.core.processes import _tcp_listeners
from accuretta.core.tool_stream import _read_cmd_history
from accuretta.core.windows_bin import _trusted_windows_binary
from accuretta.core.workspace import _workspace_roots
from accuretta.runtime.llama_bin import find_llama_bin
from accuretta.security.agent_processes import _AGENT_PROCS
from accuretta.security.agent_processes import _AGENT_PROCS_LOCK
from accuretta.security.agent_processes import _parse_llama_port
from accuretta.security.agent_processes import _started_by_agent
from accuretta.security.approvals import APPROVAL_LOG_FILE
from accuretta.security.child_env import _child_env
from accuretta.security.danger import _danger_assess
from accuretta.security.overview_rules import program_path
from accuretta.security.overview_rules import risky_place
from accuretta.security.served import command_port
from accuretta.security.served import folder_reach
from accuretta.security.served import is_tunnel
from accuretta.security.served import served_folder
from accuretta.security.served import server_kind
from accuretta.security.shell_text import _command_words
from accuretta.tools.host_forensics import tool_network_snapshot
from accuretta.tools.host_forensics import tool_persistence_hunt
from accuretta.tools.powershell import _run_powershell


# -- virus protection and firewall -----------------------------------------------------
# One read-only pass: security products, the firewall's state and incoming rules, and what
# Defender found this week. None of it needs an administrator.
_PROTECTION_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$out = [ordered]@{ antivirus = @(); firewalls = @(); profiles = @(); current = 0; rules = @(); detections = @() }
foreach ($p in Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntiVirusProduct) {
    $out.antivirus += @{ name = [string]$p.displayName; state = [int]$p.productState }
}
foreach ($p in Get-CimInstance -Namespace root/SecurityCenter2 -ClassName FirewallProduct) {
    $out.firewalls += @{ name = [string]$p.displayName; state = [int]$p.productState }
}
try {
    $fw = New-Object -ComObject HNetCfg.FwPolicy2
    $out.current = [int]$fw.CurrentProfileTypes
    foreach ($bit in 1, 2, 4) {
        $out.profiles += @{ bit = $bit; on = [bool]$fw.FirewallEnabled($bit)
            block_all = [bool]$fw.BlockAllInboundTraffic($bit); allow = ([int]$fw.DefaultInboundAction($bit) -eq 1) }
    }
    foreach ($r in $fw.Rules) {
        if ($r.Direction -ne 1 -or -not $r.Enabled -or $r.ServiceName -or $r.LocalAppPackageId) { continue }
        if ($r.Protocol -ne 6 -and $r.Protocol -ne 256) { continue }
        $out.rules += @{ app = [string]$r.ApplicationName; ports = [string]$r.LocalPorts
            allow = ([int]$r.Action -eq 1); bits = [int]($r.Profiles -band 7) }
    }
} catch {}
try {
    $events = Get-WinEvent -MaxEvents 40 -ErrorAction Stop -FilterHashtable @{
        LogName = 'Microsoft-Windows-Windows Defender/Operational'; Id = 1116, 1117, 1118, 1119
        StartTime = (Get-Date).AddDays(-7) }
    foreach ($e in $events) {
        $d = @{}
        foreach ($n in ([xml]$e.ToXml()).Event.EventData.Data) { $d[[string]$n.Name] = [string]$n.'#text' }
        $out.detections += @{ id = $e.Id; time = $e.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss')
            key = $d['Detection ID']; name = $d['Threat Name']; path = $d['Path'] }
    }
} catch {}
$out | ConvertTo-Json -Compress -Depth 4
"""


_protection_lock = threading.Lock()


_protection_cache: dict = {"at": 0.0, "value": None}


def _read_protection(max_age: float = 30.0) -> dict:
    """The raw answer of the script above; {} when it can't be read."""
    if os.name != "nt":
        return {}
    with _protection_lock:
        if _protection_cache["value"] and time.monotonic() - _protection_cache["at"] < max_age:
            return _protection_cache["value"]
        res = _run_powershell(_PROTECTION_PS, timeout=30, max_stdout=1_000_000)
        try:
            value = json.loads((res.get("stdout") or "").lstrip("\ufeff").strip(), strict=False)
        except Exception:
            value = {}
        value = value if isinstance(value, dict) else {}
        _protection_cache.update(at=time.monotonic(), value=value)
        return value


def _rows(value) -> list[dict]:
    """PowerShell writes a list of one as the thing itself."""
    return [r for r in (value if isinstance(value, list) else [value]) if isinstance(r, dict)]


def _security_collect_protection() -> dict:
    raw = _read_protection(max_age=0)
    if not raw:
        return {"supported": False, "error": "Windows did not answer."} if os.name == "nt" else {"supported": False}
    # productState: 0x1000 in the middle byte is "on", 0x10 in the low byte "definitions out of date"
    antivirus = [{"name": str(r.get("name") or ""), "on": int(r.get("state") or 0) & 0xF000 == 0x1000,
                  "fresh": not int(r.get("state") or 0) & 0x10} for r in _rows(raw.get("antivirus"))]
    current = int(raw.get("current") or 0)
    profiles = [r for r in _rows(raw.get("profiles")) if int(r.get("bit") or 0) & current]
    found: dict[str, dict] = {}
    for row in sorted(_rows(raw.get("detections")), key=lambda r: str(r.get("time") or "")):
        item = found.setdefault(str(row.get("key") or row.get("time")), {"handled": None})
        item.update(time=str(row.get("time") or ""), name=str(row.get("name") or "a threat")[:120],
                    path=str(row.get("path") or "")[:260])
        if row.get("id") == 1117:
            item["handled"] = True
        elif row.get("id") in (1118, 1119) and not item["handled"]:
            item["handled"] = False
    return {
        "supported": True, "antivirus": antivirus,
        "firewall": {"on": all(bool(r.get("on")) for r in profiles) if profiles else None,
                     "other": [str(r.get("name") or "") for r in _rows(raw.get("firewalls"))
                               if int(r.get("state") or 0) & 0xF000 == 0x1000]},
        "detections": list(found.values())[-12:],
    }


def _port_in(ports: str, port: int) -> bool:
    if ports.strip() in ("", "*"):
        return True
    for part in ports.split(","):
        low, _, high = part.strip().partition("-")
        if low.isdigit() and int(low) <= port <= int(high if high.isdigit() else low):
            return True
    return False


def _firewall_lets_in(path: str, port: int, raw: dict) -> bool:
    """Can other devices reach this program's port, by Windows Firewall's own rules?
    A block rule beats an allow rule. Yes when the firewall can't be read."""
    current = int(raw.get("current") or 0)
    profiles = [r for r in _rows(raw.get("profiles")) if int(r.get("bit") or 0) & current]
    if not profiles:
        return True
    program = os.path.normcase(os.path.normpath(path)) if path else ""
    fits = [r for r in _rows(raw.get("rules")) if _port_in(str(r.get("ports") or ""), port) and (
        not r.get("app") or os.path.normcase(os.path.normpath(os.path.expandvars(str(r["app"])))) == program)]
    for profile in profiles:
        if not profile.get("on"):
            return True
        if profile.get("block_all"):
            continue
        rules = [bool(r.get("allow")) for r in fits if int(r.get("bits") or 0) & int(profile["bit"])]
        if (all(rules) if rules else bool(profile.get("allow"))):
            return True
    return False


# -- which chat did it ---------------------------------------------------------------------
def _chat_facts(chat_id: str, cache: dict[str, dict]) -> dict:
    """{"title", "assessment"} of a chat, without copying it."""
    if chat_id and chat_id not in cache:
        with _CHATS_TX_LOCK:
            chat = (_chats_doc().get("chats") or {}).get(chat_id)
            chat = chat if isinstance(chat, dict) else {}
            mission = chat.get("mission")
            cache[chat_id] = {"title": str(chat.get("title") or "")[:120], "found": bool(chat),
                              "assessment": isinstance(mission, dict) and mission.get("authorized") is True}
    return cache.get(chat_id) or {"title": "", "assessment": False, "found": False}


def _with_chat(row: dict, chat_id: str, cache: dict[str, dict]) -> dict:
    facts = _chat_facts(chat_id, cache)
    if chat_id and facts["found"]:
        row["chat_id"], row["chat_title"] = chat_id, facts["title"]
    return row


def _starting_command(created: float | None, program: str, port: int, history: list[dict]) -> dict | None:
    """The recorded command that started a program: it was running when the program began,
    and it names the program (or the port). This is how a server is still recognized
    after Accuretta restarted."""
    if not created:
        return None
    stem = re.sub(r"\.exe$", "", os.path.basename(program or "").lower())
    best = None
    for entry in history:
        begin = int(entry.get("ts") or 0) / 1000
        if not begin - 1 <= created <= begin + int(entry.get("duration_ms") or 0) / 1000 + 6:
            continue
        text = str(entry.get("command") or "")
        low = text.lower()
        named = (len(stem) > 1 and re.search(rf"\b{re.escape(stem)}\b", low)) or server_kind(text)
        if not named or (port and command_port(text) not in (0, port) and str(port) not in text):
            continue
        if best is None or begin > int(best.get("ts") or 0) / 1000:
            best = entry
    return best


# -- programs that accept connections -----------------------------------------------------------
def _personal_folders() -> dict[str, str]:
    """This PC's own personal folders, in any language or place: {path: name}."""
    home = os.path.expanduser("~")
    found = {home: "user folder", os.path.dirname(home): "user folders"}
    for name in ("Desktop", "Documents", "Downloads", "Pictures"):
        found[os.path.join(home, name)] = name if name == "Desktop" else f"{name} folder"
    if os.name == "nt":
        import winreg
        names = {"Desktop": "Desktop", "Personal": "Documents folder", "My Pictures": "Pictures folder",
                 "{374DE290-123F-4565-9164-39C4925E467B}": "Downloads folder"}
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                for value, label in names.items():
                    try:
                        found[os.path.expandvars(str(winreg.QueryValueEx(key, value)[0]))] = label
                    except OSError:
                        continue
        except OSError:
            pass
        for variable in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
            if os.environ.get(variable):
                found[os.environ[variable]] = "OneDrive"
    return {os.path.normcase(os.path.normpath(p)): name for p, name in found.items() if p}


def _own_folders() -> list[str]:
    """Where Accuretta's model engines live."""
    out = [str(DATA / "engines")]
    try:
        engine = find_llama_bin()
        if engine:
            out.append(os.path.dirname(str(engine)))
    except Exception:
        pass
    return [os.path.normcase(os.path.normpath(p)) + os.sep for p in out]


def _runs_under(pid: int, top: int, table: dict[int, tuple[int, str]]) -> bool:
    for _ in range(12):
        if pid == top:
            return True
        parent = (table.get(pid) or (0, ""))[0]
        if not parent or parent == pid:
            return False
        pid = parent
    return False


def _security_collect_servers() -> dict:
    """Every program that accepts connections, plus the ones that open a way in from the
    internet: who started it, what it shares, and who can reach it."""
    table = _process_table()
    parents = {pid: row[0] for pid, row in table.items()}
    history = _read_cmd_history(limit=2000)
    chats: dict[str, dict] = {}
    personal, engines = _personal_folders(), _own_folders()
    windows = os.path.normcase(os.environ.get("SystemRoot") or r"C:\Windows") + os.sep
    own_ports = {int(PORT), _parse_llama_port()}
    with _AGENT_PROCS_LOCK:
        agents = {pid: list(v) for pid, v in _AGENT_PROCS.items()}

    sockets: dict[tuple[int, int], set[str]] = {}
    for address, port, pid in _tcp_listeners():
        sockets.setdefault((port, pid), set()).add(address)
    for pid, (_parent, name) in table.items():
        if is_tunnel(name) or (name in ("ssh", "node", "lt") and is_tunnel(name, _proc_command_line(pid))):
            sockets = {k: v for k, v in sockets.items() if k[1] != pid}
            sockets[(0, pid)] = set()

    rows: list[dict] = []
    seen_pids: dict[int, dict] = {}
    for (port, pid), addresses in sorted(sockets.items()):
        about = seen_pids.get(pid)
        if about is None:
            path, created = _proc_image_path(pid), _proc_create_time(pid)
            name = (table.get(pid) or (0, ""))[1] or os.path.basename(path)
            command = _proc_command_line(pid) if path else ""
            folded = os.path.normcase(path)
            by_model = bool(path) and _started_by_agent(pid, parents, agents)
            source = _starting_command(created, path or name, port, history) if path else None
            if pid == os.getpid() or any(folded.startswith(e) for e in engines):
                owner = "own"
            elif by_model or source:
                owner = "model"
            elif port in own_ports or _runs_under(pid, os.getpid(), table):
                owner = "own"
            else:
                owner = "windows" if folded.startswith(windows) or (not path and name in ("system", "svchost")) else "other"
            about = seen_pids[pid] = {
                "pid": pid, "name": name, "path": path, "command": command[:600], "owner": owner,
                "kind": "tunnel" if is_tunnel(name, command) else server_kind(command), "_source": source,
                "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(created)) if created else ""}
            if about["kind"] == "files":
                folder = served_folder(command, _proc_cwd(pid))
                about["folder"] = folder
                about["folder_label"], about["folder_risk"] = folder_reach(folder, personal, str(DATA))
        row = {k: v for k, v in about.items() if k != "_source"}
        row.update(port=port, address=sorted(addresses)[0] if addresses else "")
        if about["_source"]:
            _with_chat(row, str(about["_source"].get("chat_id") or ""), chats)
        row["reach"] = "pc"
        if any(_address_scope(a) != "pc" for a in addresses):
            row["reach"] = "network"
            if row["owner"] in ("model", "other") and row["path"]:
                row["reach"] = "network" if _firewall_lets_in(row["path"], port, _read_protection()) else "blocked"
        rows.append(row)
    return {"servers": rows}


def _security_stop_server(port: int, pid: int) -> dict:
    """Stop a server, after checking on the live PC that it is still the same one and that
    a model started it. Never Accuretta itself, its engines or anyone else's program."""
    row = next((r for r in _security_collect_servers()["servers"] if r["pid"] == pid and r["port"] == port), None)
    if not row:
        return {"ok": True, "gone": True}
    if row["owner"] != "model" or pid == os.getpid():
        return {"ok": False, "error": "This server was not started by the agent and can't be stopped here."}
    started = _proc_create_time(pid)
    taskkill = _trusted_windows_binary("taskkill.exe") if os.name == "nt" else None
    try:
        if taskkill:
            subprocess.run([taskkill, "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=20,
                           env=_child_env(), creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.kill(pid, 15)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}
    for _ in range(30):
        if _proc_create_time(pid) != started:
            return {"ok": True}
        time.sleep(0.1)
    return {"ok": False, "error": "The server did not stop."}


# -- commands, and what the user said to them ------------------------------------------------------
def _approval_rows(since: float) -> list[dict]:
    try:
        with open(APPROVAL_LOG_FILE, "r", encoding="utf-8") as handle:
            lines = handle.readlines()[-1500:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and int(row.get("t") or 0) >= since:
            out.append(row)
    return out


def _security_collect_commands() -> dict:
    """What models ran in the last 24 hours, with the approval gate's verdict on each and
    whether the user approved it. Commands inside the sandbox can't touch this PC."""
    since = time.time() - 24 * 3600
    chats: dict[str, dict] = {}
    answers = _approval_rows(since)
    entries: list[dict] = []
    for entry in _read_cmd_history(limit=600):
        ts, command = int(entry.get("ts") or 0), str(entry.get("command") or "")
        chat_id = str(entry.get("chat_id") or "")
        # without a chat it is one of Accuretta's own checks, such as this scan
        if ts < since * 1000 or not command or not chat_id or str(entry.get("target") or "") == "sandbox":
            continue
        text = command[:20_000]
        danger = _danger_assess(text)
        words = _command_words(text)
        row = {"ts": ts, "tool": str(entry.get("tool") or "")[:60], "target": str(entry.get("target") or "")[:40],
               "ok": bool(entry.get("ok", True)), "command": command[:600], "words": words[:4000],
               "danger": list(danger) if danger else None, "starts": server_kind(words), "port": 0,
               "assessment": _chat_facts(chat_id, chats)["assessment"]}
        if row["starts"]:
            row["port"] = command_port(words)
        # the command starts right after the answer
        row["approved"] = next((int(a["t"]) for a in answers if a.get("decision") == "approve"
                                and a.get("outcome") == "asked" and a.get("chat_id") == chat_id
                                and -3 <= ts / 1000 - int(a.get("t") or 0) <= 30), 0)
        entries.append(_with_chat(row, chat_id, chats))
    blocked = [_with_chat({"t": int(a.get("t") or 0), "why": re.sub(r"^(?:this |the )?command ", "", str((a.get("reasons") or [""])[0]))[:120]},
                          str(a.get("chat_id") or ""), chats)
               for a in answers if a.get("outcome") == "blocked"]
    return {"entries": entries, "blocked": blocked[-20:]}


# -- the two older sweeps, with what only Accuretta knows added ------------------------------------------
_STARTUP_COMMAND_RE = re.compile(
    r"currentversion\\run|\bschtasks\b[^\n]*/create|\bregister-scheduledtask\b|\bnew-service\b|\bsc(?:\.exe)?\s+create\b"
    r"|\\programs\\startup\b|shell:startup", re.IGNORECASE)


def _security_collect_startup() -> dict:
    """The startup sweep, plus: is the file still there, and did a model set it up?"""
    data = tool_persistence_hunt({}, approved=True)
    if data.get("error"):
        return data
    commands = [e for e in _read_cmd_history(limit=2000) if _STARTUP_COMMAND_RE.search(str(e.get("command") or ""))]
    chats: dict[str, dict] = {}
    for item in {id(i): i for i in [*(data.get("flagged") or []), *(data.get("all_entries") or [])]}.values():
        path = os.path.expandvars(program_path(item.get("value")) or program_path(item.get("name")))
        if path and risky_place(path):
            item["gone"] = not os.path.exists(path)
        words = {w.lower() for w in (os.path.basename(path), str(item.get("name") or ""),
                                     re.split(r"[\\/]", str(item.get("location") or ""))[-1]) if len(w) > 3}
        words -= {"run", "runonce", "startup"}
        by = next((e for e in commands if any(w in str(e.get("command") or "").lower() for w in words)), None)
        if by:
            _with_chat(item, str(by.get("chat_id") or ""), chats)
    return data


def _security_collect_network() -> dict:
    """The network snapshot, with Accuretta's own engines and the user's projects marked."""
    data = tool_network_snapshot(
        {"compare_baseline": "security-overview", "save_baseline": "security-overview"}, approved=True)
    own = _own_folders()
    projects = [root.rstrip("\\/") + os.sep for root in _workspace_roots()]
    for row in data.get("process_details") or []:
        path = os.path.normcase(str(row.get("path") or ""))
        if any(path.startswith(folder) for folder in own):
            row["owner"] = "own"
        elif any(path.startswith(folder) for folder in projects):
            row["owner"] = "project"
    return data
