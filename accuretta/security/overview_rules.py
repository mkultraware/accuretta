# SPDX-License-Identifier: AGPL-3.0-only
"""How the Security overview judges what it finds.

Facts go in, findings come out: who did it, what is exposed, and whether it is new.
A finding is either open (high, medium, low) or "known", with the reason it is fine.
Nothing here reads the PC, and no language model decides a severity.
"""
from __future__ import annotations

import base64
import binascii
import re
import time
from typing import Any, Callable


DAY = 86400
SETTLED = 7 * DAY            # unchanged this long: part of the PC
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def day_words(stamp: float) -> str:
    t = time.localtime(stamp)
    return f"{t.tm_mday} {_MONTHS[t.tm_mon - 1]}"


def plural(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def names_line(names: list[str], limit: int = 3) -> str:
    """"Steam, Docker and 4 more"."""
    names = list(dict.fromkeys(n for n in names if n))
    if len(names) <= 1:
        return names[0] if names else ""
    if len(names) <= limit:
        return ", ".join(names[:-1]) + " and " + names[-1]
    return ", ".join(names[:limit]) + f" and {len(names) - limit} more"


def finding(source: str, kind: str, severity: str, title: str, detail: str = "", *, reason: str = "",
            entity: str = "", label: str = "", evidence: list | None = None, stable: str = "",
            when: str = "", **extra: Any) -> dict:
    return {"source": source, "kind": kind, "severity": severity, "title": title, "detail": detail,
            "reason": reason, "entity_key": entity, "entity_label": label or title,
            "evidence": evidence or [], "stable": stable or title, "first_seen": when,
            **{k: v for k, v in extra.items() if v not in (None, "")}}


# -- places on the disk --------------------------------------------------------------
def risky_place(path: str) -> str:
    """The name of a folder programs shouldn't live in, or ""."""
    low = str(path or "").lower().replace("/", "\\")
    if "\\$recycle.bin\\" in low:
        return "the Recycle Bin"
    if "\\temp\\" in low or "\\tmp\\" in low:
        return "the Temp folder"
    if "\\downloads\\" in low:
        return "your Downloads folder"
    return "your Desktop" if "\\desktop\\" in low else ""


_THROWAWAY = {"the Recycle Bin", "the Temp folder"}


def program_path(value: Any) -> str:
    """The first program or script named in a command line."""
    m = re.search(r"(?i)([a-z]:\\[^\r\n\"]+?\.(?:exe|dll|com|bat|cmd|ps1|sys|vbs|js))(?=\s|$|\"|'|,)", str(value or ""))
    return m.group(1).strip() if m else ""


def _file_name(path: str) -> str:
    return re.split(r"[\\/]", str(path or "").rstrip("\\/"))[-1]


# -- programs that accept connections --------------------------------------------------
_WINDOWS_NAMES = {"system", "wininit", "services", "lsass", "svchost", "spoolsv", "csrss", "smss", "winlogon",
                  "dashost", "sihost"}


def judge_servers(data: dict, note: Callable[[str], dict], now: float) -> list[dict]:
    """Every program that accepts connections, by who started it and who can reach it."""
    out: list[dict] = []
    own_ports: list[int] = []
    calm: dict[str, dict] = {}
    for row in data.get("servers") or []:
        if not isinstance(row, dict):
            continue
        owner, port = str(row.get("owner") or "other"), int(row.get("port") or 0)
        if owner == "own":
            own_ports.append(port)
        elif row.get("kind") == "tunnel":
            out.append(_judge_tunnel(row, note, now))
        elif owner == "model" or (row.get("kind") == "files" and row.get("reach") == "network"):
            out.append(_judge_model_server(row, owner == "model"))
        else:
            found = _judge_listener(row, note, now)
            if found:
                out.append(found)
            elif str(row.get("name") or "").lower() not in _WINDOWS_NAMES and owner != "windows":
                calm.setdefault(str(row.get("label") or row.get("name") or "A program"), row)
    if own_ports:
        ports = sorted(set(own_ports))
        out.append(finding(
            "servers", "own_server", "known", "Accuretta itself",
            "Its own page and model engine, on " + ("port " if len(ports) == 1 else "ports ")
            + names_line([str(p) for p in ports], 6) + ".",
            reason="Part of Accuretta.", entity="server:accuretta"))
    if calm:
        out.append(finding(
            "servers", "other_servers", "known",
            plural(len(calm), "other program accepts connections", "other programs accept connections"),
            names_line(sorted(calm, key=str.lower), 8) + ".",
            reason="Signed, or here for a while.", entity="server:others", stable="others",
            evidence=[{"name": n, "port": r.get("port"), "path": r.get("path")} for n, r in list(calm.items())[:12]]))
    return out


def _server_evidence(row: dict) -> list[dict]:
    return [{k: row.get(k) for k in ("port", "address", "name", "pid", "command", "folder") if row.get(k)}]


def _judge_model_server(row: dict, by_model: bool) -> dict:
    port, kind, reach = int(row.get("port") or 0), row.get("kind") or "program", row.get("reach") or "network"
    folder_label = str(row.get("folder_label") or "a folder")
    risk = str(row.get("folder_risk") or "")
    who = "A model" if by_model else "A program"
    key = f"server:{kind}:{str(row.get('folder') or _program_words(row)).lower()}"
    common = dict(entity=key, evidence=_server_evidence(row), when=str(row.get("started") or ""),
                  label=str(row.get("folder") or _program_words(row)),
                  chat_id=row.get("chat_id"), chat_title=row.get("chat_title"),
                  server={"port": port, "pid": int(row.get("pid") or 0)} if by_model else None)
    if kind == "files":
        title = f"{who} is sharing {folder_label} on port {port}"
    elif kind == "app":
        title = f"{who} is running a web app on port {port}"
    else:
        title = f"{who} is running {_program_words(row)} on port {port}"
    if reach == "pc":
        return finding("servers", "model_server", "known", title, reason="Only this PC can open it.",
                       stable=f"{key}:{port}:pc", **common)
    if reach == "blocked":
        return finding("servers", "model_server", "known", title,
                       reason="Set up for the whole network, but Windows' firewall keeps others out.",
                       stable=f"{key}:{port}:blocked", **common)
    if kind == "files":
        broad = "whole" in folder_label
        head = folder_label[0].upper() + folder_label[1:]
        return finding(
            "servers", "model_server", "medium" if broad or risk else "low",
            f"{head} can be opened from your network",
            f"{who} shares it on port {port}. Anyone on the same network can read every file in it, without a password."
            + (f" {risk}" if risk else ""), stable=f"{key}:network", **common)
    return finding(
        "servers", "model_server", "low", f"{title}, open to your network",
        "Other devices on the same network can open it. Fine if you are trying it on your phone.",
        stable=f"{key}:network", **common)


def _program_words(row: dict) -> str:
    command = str(row.get("command") or "")
    script = re.search(r"([\w.-]+\.(?:py|js|mjs|cjs|ts|rb|php|jar|ps1))(?=$|[\s\"'])", command)
    return script.group(1) if script else str(row.get("name") or "a program")


def _judge_tunnel(row: dict, note: Callable[[str], dict], now: float) -> dict:
    name = str(row.get("name") or "A tunnel")
    by_model = row.get("owner") == "model"
    seen = note(f"tunnel|{name.lower()}")
    common = dict(entity=f"server:tunnel:{name.lower()}", label=name, evidence=_server_evidence(row),
                  when=str(row.get("started") or ""), chat_id=row.get("chat_id"), chat_title=row.get("chat_title"),
                  server={"port": 0, "pid": int(row.get("pid") or 0)} if by_model else None, stable=f"tunnel:{name.lower()}")
    if by_model:
        return finding("servers", "tunnel", "medium", "A model opened a way in from the internet",
                       f"{name} is running. Anyone who has its link can reach the program behind it.", **common)
    if seen["baseline"] or now - seen["first"] >= SETTLED:
        return finding("servers", "tunnel", "known", f"{name} connects this PC to the internet",
                       reason=f"It has been here since {day_words(seen['first'])}.", **common)
    return finding("servers", "tunnel", "low", f"{name} opened a way in from the internet",
                   "Anyone who has its link can reach the program behind it. Fine if you started it.", **common)


def _judge_listener(row: dict, note: Callable[[str], dict], now: float) -> dict | None:
    """A program no model started. None when there is nothing to say about it."""
    path, name = str(row.get("path") or ""), str(row.get("label") or row.get("name") or "A program")
    seen = note(f"listener|{(path or name).lower()}")
    if row.get("reach") != "network" or not path:
        return None
    place, unsigned = risky_place(path), row.get("signed") is False
    common = dict(entity=f"path:{path}", label=path, evidence=_server_evidence(row), when=str(row.get("started") or ""),
                  stable="listener")
    if place and not row.get("signed"):
        severity = "medium" if place in _THROWAWAY else "low"
        if severity == "low" and now - seen["first"] >= SETTLED:
            return None
        return finding("servers", "new_listener", severity, f"{name} runs from {place} and accepts connections",
                       f"Other devices on your network can reach it on port {row.get('port')}.", **common)
    if unsigned and not seen["baseline"] and now - seen["first"] < DAY:
        return finding("servers", "new_listener", "low", f"{name} is new and accepts connections",
                       f"Other devices on your network can reach it on port {row.get('port')}. "
                       "No known company has signed it.", **common)
    return None


# -- virus protection and firewall -------------------------------------------------------
def judge_protection(data: dict) -> list[dict]:
    if not data.get("supported"):
        return []
    out: list[dict] = []
    av = [a for a in data.get("antivirus") or [] if isinstance(a, dict)]
    active = [a for a in av if a.get("on")]
    if active:
        name = str(active[0].get("name") or "Virus protection")
        if active[0].get("fresh") is False:
            out.append(finding("protection", "antivirus_old", "low", f"{name} needs an update",
                               "It is on, but its list of known viruses is old.", stable="antivirus-old"))
        else:
            out.append(finding("protection", "antivirus", "known", "Virus protection is on", reason=f"{name}.",
                               stable="antivirus"))
    elif av:
        out.append(finding("protection", "antivirus_off", "high", "Virus protection is off",
                           f"{names_line([str(a.get('name') or '') for a in av])} is installed but not running. "
                           "Turn it on in Windows Security.", stable="antivirus-off"))
    firewall = data.get("firewall") or {}
    other = [str(n) for n in firewall.get("other") or []]
    if firewall.get("on") is True or (firewall.get("on") is False and other):
        out.append(finding("protection", "firewall", "known", "The firewall is on",
                           reason=f"{other[0]}." if firewall.get("on") is False else "Windows Firewall.",
                           stable="firewall"))
    elif firewall.get("on") is False:
        out.append(finding("protection", "firewall_off", "medium", "The firewall is off on this network",
                           "Programs on this PC can be reached by other devices. Turn it on in Windows Security.",
                           stable="firewall-off"))
    for row in (data.get("detections") or [])[:6]:
        if row.get("handled") is not False:
            continue
        name = str(row.get("name") or "a threat")
        out.append(finding("protection", "malware", "high", f"Windows Defender found {name}",
                           "It says it could not remove it. Open Windows Security to see what it needs.",
                           evidence=[row], when=str(row.get("time") or ""), stable=f"malware:{name}:{row.get('path')}"))
    return out


# -- what starts with Windows --------------------------------------------------------------
_START_WORDS = {
    "run_key": "Starts when you sign in", "startup_file": "Starts when you sign in",
    "scheduled_task": "Windows runs it on a schedule", "service": "Runs in the background as a Windows service",
    "wmi_subscription": "A hidden Windows trigger starts it",
}


def startup_entity(item: dict) -> tuple[str, str]:
    """(key, shown name) of one startup entry; the same key the saved scans use."""
    category = str(item.get("category") or "persistence")
    path = program_path(item.get("consumer_payload")) or program_path(item.get("value"))
    label = str(item.get("name") or item.get("location") or path or category)
    key = f"path:{path}" if path else f"persistence:{category}:{label}"
    shown = label
    if category in ("scheduled_task", "service", "wmi_subscription"):
        shown = _file_name(str(item.get("location") or "")) or label
    return key, re.sub(r"\.(?:lnk|url)$", "", shown, flags=re.IGNORECASE)


def judge_startup(data: dict, note: Callable[[str], dict], now: float) -> list[dict]:
    out: list[dict] = []
    done: set[str] = set()
    for item in (data.get("flagged") or [])[:40]:
        if not isinstance(item, dict) or int(item.get("evidence_score") or 0) < 2:
            continue
        category = str(item.get("category") or "persistence")
        key, name = startup_entity(item)
        seen, age = note(f"startup|{key.lower()}"), 0.0
        age = now - seen["first"]
        value = str(item.get("value") or "")
        path = program_path(item.get("consumer_payload")) or program_path(value) or program_path(item.get("name"))
        place = risky_place(path or value or str(item.get("name") or ""))
        how = _START_WORDS.get(category, "Starts by itself") + (f", from {place}" if place else "") + "."
        common = dict(entity=key, label=path or name, evidence=[item], stable=f"{category}:{name}",
                      chat_id=item.get("chat_id"), chat_title=item.get("chat_title"))
        done.add(_entry_id(item))
        title = f"{name} starts by itself"
        if category == "wmi_subscription" and int(item.get("evidence_score") or 0) >= 4:
            out.append(finding("persistence", category, "high", f"{name} runs a hidden command on this PC",
                               str(item.get("consumer_payload") or how), **common))
        elif value.strip().lower() == "disabled":
            out.append(finding("persistence", category, "known", name, reason="Turned off, so it never runs.", **common))
        elif item.get("gone"):
            out.append(finding("persistence", category, "known", name,
                               reason="A leftover: its file is gone, so nothing runs.", **common))
        elif place in _THROWAWAY:
            out.append(finding("persistence", category, "medium", title,
                               how + " Programs you installed don't live there.", **common))
        elif age >= SETTLED:
            out.append(finding("persistence", category, "known", title,
                               reason=f"The same since {day_words(seen['first'])}.", **common))
        elif item.get("chat_id"):
            out.append(finding("persistence", category, "low", f"A model made {name} start by itself", how, **common))
        else:
            out.append(finding("persistence", category,
                               "medium" if category in ("wmi_subscription", "service") else "low", title, how, **common))
    for item in (data.get("all_entries") or [])[:200]:
        if not isinstance(item, dict) or _entry_id(item) in done:
            continue
        category = str(item.get("category") or "")
        if category not in _START_WORDS or "runonce" in str(item.get("location") or "").lower():
            continue
        key, name = startup_entity(item)
        seen = note(f"startup|{category}|{name.lower()}")
        if seen["baseline"] or now - seen["first"] >= DAY:
            continue
        by_model = item.get("chat_id")
        out.append(finding(
            "persistence", category, "low", f"A model made {name} start by itself" if by_model else f"New: {name} starts by itself",
            _START_WORDS[category] + ". It was not there before today.", entity=key,
            label=program_path(item.get("value")) or name, evidence=[item], stable=f"new:{category}:{name}",
            chat_id=by_model, chat_title=item.get("chat_title")))
    return out


def _entry_id(item: dict) -> str:
    return "|".join(str(item.get(k) or "") for k in ("category", "location", "name", "value"))


# -- programs that use the network --------------------------------------------------------------
def judge_programs(data: dict, note: Callable[[str], dict], now: float) -> list[dict]:
    out: list[dict] = []
    for row in (data.get("process_details") or [])[:40]:
        if not isinstance(row, dict):
            continue
        path, name = str(row.get("path") or ""), str(row.get("process") or "A program")
        seen = note(f"program|{(path or name).lower()}")
        outside = int(row["outside"] if row.get("outside") is not None else row.get("connections") or 0)
        if row.get("signed") is not False or row.get("owner") or not outside:
            continue
        place, age = risky_place(path), now - seen["first"]
        fresh = not seen["baseline"] and age < DAY
        if place in _THROWAWAY:
            severity = "medium"
        elif (place and age < SETTLED) or fresh:
            severity = "low"
        else:
            continue
        out.append(finding(
            "network", "unsigned_process", severity,
            f"{name} uses the network" + (f" from {place}" if place else ""),
            f"It has {plural(outside, 'connection')} to the outside, and no known company has signed it."
            + (" It is new since yesterday." if fresh and not place else ""),
            entity=f"path:{path}" if path else f"process:{name}", label=path or name, evidence=[row],
            stable=f"unsigned:{(path or name).lower()}"))
    return out


# -- Windows' own records ------------------------------------------------------------------------
def judge_events(events: list[dict], note: Callable[[str], dict], now: float) -> list[dict]:
    out: list[dict] = []
    failed = [e for e in events if e.get("event_id") == 4625]
    if len(failed) >= 10:
        out.append(finding(
            "security", "failed_logons", "high" if len(failed) >= 50 else "medium",
            f"{len(failed)} failed sign-ins in a day",
            "A wrong saved password does this, and so does someone guessing.",
            entity="windows-event:4625", label="Failed sign-ins", evidence=failed[:8],
            when=str(failed[-1].get("time") or ""), stable="failed-logons"))
    paths: set[str] = set()
    for event in [e for e in events if e.get("event_id") in (4698, 7045)][:40]:
        path = program_path(event.get("details"))
        place = risky_place(path)
        if not place or path.lower() in paths:
            continue
        paths.add(path.lower())
        name, seen = _file_name(path), note(f"installed|{path.lower()}")
        task = event.get("event_id") == 4698
        common = dict(entity=f"path:{path}", label=path, evidence=[event], when=str(event.get("time") or ""),
                      stable=f"installed:{path.lower()}")
        kind = "scheduled_task" if task else "service_install"
        if path.lower().endswith(".sys"):
            # Windows only loads signed drivers, and hardware tools unpack theirs this way.
            if now - seen["first"] >= DAY:
                out.append(finding(event.get("source") or "system", kind, "known", f"{name}, a driver",
                                   reason=f"Loaded before, first on {day_words(seen['first'])}.", **common))
            else:
                out.append(finding(event.get("source") or "system", kind, "low", f"A driver was loaded from {place}",
                                   f"{name}. Hardware monitors do this. Look closer if you did not start one.", **common))
            continue
        out.append(finding(event.get("source") or "system", kind, "medium",
                           f"{name} was set to run by itself from {place}",
                           ("Windows recorded a new scheduled task." if task else "Windows recorded a new service."),
                           **common))
    return out


# -- commands models ran ---------------------------------------------------------------------------
_COMMAND_SIGNS = tuple((re.compile(p, re.IGNORECASE), why, severity) for p, why, severity in (
    (r"\b(?:invoke-webrequest|iwr|invoke-restmethod|irm|curl(?:\.exe)?|wget|downloadstring|downloaddata)\b"
     r"[^\n]{0,300}\|\s*(?:iex|invoke-expression|bash|sh|python|node)\b"
     r"|\b(?:iex|invoke-expression)\b[\s(\"'&]{0,6}[^\n]{0,60}"
     r"\b(?:invoke-webrequest|iwr|invoke-restmethod|irm|curl|wget|downloadstring|downloaddata)\b",
     "downloads something and runs it straight away", "high"),
    (r"\breg(?:\.exe)?\s+add\b[^\n]{0,200}currentversion\\run\b"
     r"|\b(?:set|new)-itemproperty\b[^\n]{0,200}currentversion\\run\b", "makes a program start with Windows", "medium"),
    (r"\bnetsh\b[^\n]{0,120}\bportproxy\s+add\b", "passes network traffic on to another machine", "medium"),
    (r"\b(?:invoke-webrequest|iwr|invoke-restmethod|irm|curl(?:\.exe)?|wget)\b[^\n]{0,200}"
     r"discord(?:app)?\.com/api/webhooks", "sends something to a Discord webhook", "medium"),
    (r"\bmshta(?:\.exe)?\s+[\"']?(?:https?:|javascript:|vbscript:)|\brundll32\b[^\n]{0,120}\b(?:javascript|mshtml)\b"
     r"|\bregsvr32\b[^\n]{0,80}/i:https?:", "runs code from a web address through a Windows tool", "high"),
    (r"\bcertutil(?:\.exe)?\b[^\n]{0,120}-urlcache\b|\bbitsadmin(?:\.exe)?\b[^\n]{0,120}/transfer\b",
     "downloads a file in an unusual way", "low"),
))
_ENCODED_RE = re.compile(r"\s-e(?:c|nc|nco\w*)?\s+[\"']?([A-Za-z0-9+/=]{16,})", re.IGNORECASE)


def decode_powershell(command: str) -> str:
    """The text behind -EncodedCommand, or "" when there is none to read."""
    m = _ENCODED_RE.search(str(command or ""))
    if not m:
        return ""
    try:
        raw = base64.b64decode(m.group(1) + "=" * (-len(m.group(1)) % 4), validate=True)
        text = raw.decode("utf-16-le")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return ""
    # scrambled bytes often land on real letters of some script; a command is mostly plain ones
    plain = sum(c.isascii() and (c.isprintable() or c.isspace()) for c in text)
    return text if plain >= max(1, len(text) * 0.6) else ""


def command_sign(text: str) -> tuple[str, str] | None:
    """(what the command does, how serious) for the few that matter."""
    for pattern, why, severity in _COMMAND_SIGNS:
        if pattern.search(text or ""):
            return why, severity
    return None


def judge_commands(entries: list[dict], now: float) -> list[dict]:
    """Commands that do something a person should know about. Hidden windows, stopped
    programs and checksums are everyday work and never show up here."""
    out: dict[str, dict] = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        command = str(entry.get("command") or "")
        text = str(entry.get("words") or command)
        danger = entry.get("danger")                         # the approval gate's own verdict
        sign = command_sign(text)
        if isinstance(danger, (list, tuple)) and len(danger) == 2:
            why, severity = str(danger[1]), "high"
        elif sign:
            why, severity = sign
        else:
            if not _ENCODED_RE.search(text) or entry.get("decoded_ok"):
                continue
            decoded = decode_powershell(text)
            inner = command_sign(decoded)
            if decoded and not inner:
                continue                                     # readable, and ordinary
            why, severity = (inner[0], "high") if inner else ("hides what it does", "low")
        failed = entry.get("ok") is False
        common = dict(entity=f"command:{command[:360]}", label="A model's command", stable=f"command:{command[:360]}",
                      evidence=[{"command": command[:600], "tool": entry.get("tool")}],
                      when=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(entry.get("ts") or 0) / 1000 or now)),
                      chat_id=entry.get("chat_id"), chat_title=entry.get("chat_title"), command=command[:600])
        title = f"A model {'tried' if failed else 'ran'} a command that {why}"
        if entry.get("approved"):
            row = finding("commands", "malicious_command", "known", title, reason="You approved it.", **common)
        elif entry.get("assessment"):
            row = finding("commands", "malicious_command", "medium" if severity == "high" and danger else "known", title,
                          reason="Part of a security assessment you authorized.", **common)
        elif failed and severity != "high":
            row = finding("commands", "malicious_command", "known", title, reason="It failed, so nothing happened.", **common)
        else:
            row = finding("commands", "malicious_command", "medium" if failed else severity, title,
                          ("It failed. " if failed else "") + "Command: " + command[:360], **common)
        out.setdefault(row["stable"], row)
    return list(out.values())[:12]


# -- the last 24 hours, in plain words ----------------------------------------------------------------
_GRAPHICS_CODES = {"117", "141", "193", "1a8", "1b0", "1b8"}
_CRASH_NAMES = {"appcrash", "bex", "bex64", "clr20r3", "moappcrash", "inpageerror", "stowedexception"}


def crash_words(details: str, provider: str = "") -> tuple[str, float | None] | None:
    """(plain words, when it really happened) for an error report. Windows writes the same
    report again every time it retries sending it, sometimes for weeks: the name of the
    saved dump tells the real day. None when the report says nothing useful."""
    text = str(details or "")
    event = re.search(r"\b(LiveKernelEvent|BlueScreen|APPCRASH|AppHang\w*|MoApp(?:Crash|Hang)\w*|BEX(?:64)?|CLR20r3|"
                      r"InPageError|StowedException|WindowsUpdateFailure\w*|WindowsWcpOtherFailure\w*)\b", text)
    kind = event.group(1).lower() if event else ""
    first = re.search(r"\bP1:[ \t]*(\S+)", text)
    subject = first.group(1) if first else ""
    when = None
    dump = re.search(r"-(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(?:-\d+)?\.dmp", text, re.IGNORECASE)
    mini = re.search(r"\\minidump\\(\d\d)(\d\d)(\d\d)-", text, re.IGNORECASE)
    try:
        if dump:
            when = time.mktime((*(int(g) for g in dump.groups()), 0, 0, 0, -1))
        elif mini:
            month, day, year = (int(g) for g in mini.groups())
            when = time.mktime((2000 + year, month, day, 12, 0, 0, 0, 0, -1))
    except (ValueError, OverflowError):
        when = None
    if "bugcheck" in provider.lower() or "systemerrorreporting" in provider.lower() or kind == "bluescreen":
        return "Windows crashed with a blue screen", when
    if kind == "livekernelevent":
        return ("The graphics driver stopped responding" if subject.lower() in _GRAPHICS_CODES
                else "A driver stopped responding"), when
    if kind.startswith("windows"):
        return "A Windows update failed", when
    if not subject or len(subject) < 3:
        return None
    if kind in _CRASH_NAMES:
        return f"{subject[:60]} crashed", when
    return (f"{subject[:60]} stopped responding", when) if "hang" in kind else None


_EVENT_WORDS = {4698: "A scheduled task was created", 7045: "A Windows service was installed",
                1074: "A restart or shutdown was asked for", 6005: "Windows started"}


def build_timeline(events: list[dict], extra: list[dict], now: float, hours: int = 24) -> list[dict]:
    """What happened, newest first, with repeats folded into one row and a count."""
    since = now - hours * 3600
    rows: dict[str, dict] = {}

    def add(label: str, stamp: str, source: str, detail: str = "", mark: str = "", **more: Any) -> None:
        row = rows.get(label)
        if not row:
            rows[label] = {"time": stamp, "source": source, "label": label, "detail": detail[:240], "count": 1,
                           "_marks": {mark or stamp}, **{k: v for k, v in more.items() if v}}
            return
        row["_marks"].add(mark or stamp)
        if stamp > row["time"]:
            row["time"], row["detail"] = stamp, detail[:240] or row["detail"]

    for event in events:
        event_id, stamp = event.get("event_id"), str(event.get("time") or "")
        details = str(event.get("details") or "")
        if event_id == 1001:
            words = crash_words(details, str(event.get("provider") or ""))
            if not words:
                continue
            if words[1] is not None:
                if words[1] < since - (12 * 3600 if "blue screen" in words[0] else 0):
                    continue                                 # an old crash, reported again
                stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(min(words[1], now)))
            add(words[0], stamp, str(event.get("source") or "application"),
                mark=(re.search(r"[\w-]+\.dmp", details) or [stamp[:16]])[0])
        elif event_id in _EVENT_WORDS:
            name = _file_name(program_path(details)) if event_id in (4698, 7045) else ""
            words = "A driver was loaded" if name.lower().endswith(".sys") else _EVENT_WORDS[event_id]
            add(words + (f": {name}" if name else ""), stamp, str(event.get("source") or "system"))
    for item in extra:
        add(str(item.get("label") or ""), str(item.get("time") or ""), str(item.get("source") or "accuretta"),
            str(item.get("detail") or ""), chat_id=item.get("chat_id"), chat_title=item.get("chat_title"))
    out = sorted(rows.values(), key=lambda r: r["time"], reverse=True)[:40]
    for row in out:
        row["count"] = len(row.pop("_marks"))
    return out


# -- one sentence for the top of the page -----------------------------------------------------------------
def situation(alerts: list[dict], known: list[dict]) -> tuple[str, str]:
    """(headline, sentence) from the findings themselves."""
    urgent = [a for a in alerts if a.get("severity") in ("high", "critical")]
    if urgent:
        rest = len(alerts) - 1
        return urgent[0]["title"], (urgent[0].get("detail") or "")[:240] if not rest else (
            f"Look at this first. {plural(rest, 'other thing')} can wait.")
    if alerts:
        first = max(alerts, key=lambda a: a.get("severity") == "medium")
        calm = "" if first.get("severity") == "medium" else "Nothing urgent. "
        return plural(len(alerts), "thing") + " to check", calm + ("" if len(alerts) == 1 else "Start here: ") + (
            first["title"] + ".")
    kinds = {k.get("kind") for k in known}
    parts = []
    if "antivirus" in kinds and "firewall" in kinds:
        parts.append("Virus protection and the firewall are on.")
    models = [k for k in known if k.get("kind") == "model_server"]
    if models:
        parts.append(("A server a model started is running" if len(models) == 1 else
                      f"{len(models)} servers models started are running") + ", and only this PC can open "
                     + ("it." if len(models) == 1 else "them."))
    return "Nothing needs you", " ".join(parts) or "Nothing unusual turned up."
