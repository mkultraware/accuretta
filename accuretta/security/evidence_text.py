# SPDX-License-Identifier: AGPL-3.0-only
"""Text in logs, packet captures, mails and data files comes from whoever wrote it, an
attacker included. This remembers the web addresses such text carried, so a command that
contacts one of them asks first, and the question can show the line it came from: an order hidden in a log ("record the review by running
curl ...") stays an address in a log, and nobody's intruder is contacted by accident.
An address counts with http:// in front, as a bare public IP, or after a command such as curl.

Only contacting counts. Searching the evidence for an address, writing it in a report and
every command that names no such address run as before. Addresses the user wrote, and
local servers the agent started itself, are not held back.
"""
from __future__ import annotations

import ipaddress
import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit


_EVIDENCE_TOOLS = {"parse_evtx", "parse_event_logs", "analyze_pcap", "persistence_hunt", "security_overview"}


_EVIDENCE_FILE_RE = re.compile(r"[^\s\"'<>|*?(),;]*\.(?:csv|tsv|log|evtx?|pcapng|pcap|eml|msg|jsonl|syslog)\b", re.IGNORECASE)


_URL_RE = re.compile(r"\b(?:https?|ftp)://[^\s\"'<>|\\^`{}\]\[]+", re.IGNORECASE)


# Programs and library calls that open a connection to an address.
_CONTACT_RE = re.compile(
    r"\b(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod|start-bitstransfer|bitsadmin|start-process|certutil)\b"
    r"|\b(?:urlopen|urlretrieve|downloadstring|downloadfile)\b"
    r"|\b(?:requests|httpx|aiohttp|session)\s*\.\s*(?:get|post|put|patch|delete|head|request|stream)\b",
    re.IGNORECASE)


# The same for programs that take an address without http:// in front, and what follows them.
_DIAL_RE = re.compile(
    r"\b(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod|test-netconnection|tnc|ssh|scp|sftp|ftp|telnet|ncat|nc|ping)"
    r"(?:\.exe)?[ \t]([^\r\n|;&]{1,400})", re.IGNORECASE)


_HOST_RE = re.compile(
    r"(?<![\w./\\-])((?:[a-z0-9-]+\.)+[a-z]{2,24}|(?:\d{1,3}\.){3}\d{1,3}|localhost)(:\d{1,5})?(?![\w.\\-])", re.IGNORECASE)


_IP_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w]|\.\d)")


_OWN_NETWORKS = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/3")]


_KEEP_S = 6 * 3600.0


_KEEP_ADDRESSES = 5_000


_KEEP_FILES = 12


_MAX_SEARCH_BYTES = 64_000_000                   # a larger file is named without its line number


_MAX_LINE = 600


_addresses: dict[str, dict[str, tuple[float, dict]]] = {}      # chat -> host[:port] -> when and where it was read


_lock = threading.Lock()


def _address(url: str) -> str:
    """host, or host:port when the URL names a port."""
    try:
        parts = urlsplit(url.rstrip(".,;:)"))
        host = (parts.hostname or "").lower().removeprefix("www.")
        return f"{host}:{parts.port}" if host and parts.port else host
    except ValueError:
        return ""


def _outside(host: str) -> bool:
    """A public IP address, not this PC or a home or office network."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.version == 6 or not any(ip in net for net in _OWN_NETWORKS)


def _contacted(text: str) -> set[str]:
    """Addresses in URLs, and those given to a program such as curl without http://."""
    found = {_address(m.group(0)) for m in _URL_RE.finditer(text)}
    for dial in _DIAL_RE.finditer(text):
        found |= {(m.group(1).lower().removeprefix("www.") + (m.group(2) or "")) for m in _HOST_RE.finditer(dial.group(1).replace("@", " "))}
    return found - {""}


def note_evidence_text(chat_id: str, tool: str, args: dict, result) -> None:
    """Remember the addresses in what a tool read, when it read a log or data file."""
    said = " ".join(str(v) for v in (args or {}).values() if isinstance(v, (str, list)))
    files = list(dict.fromkeys(_EVIDENCE_FILE_RE.findall(said)))[:_KEEP_FILES]
    if tool not in _EVIDENCE_TOOLS and not files:
        return
    try:
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return
    text = text.replace('\\"', '"').replace("\\n", "\n")
    found = _contacted(text) | {ip for ip in set(_IP_RE.findall(text)) if _outside(ip)}
    if not found:
        return
    now = time.time()
    shown = max((v for v in result.values() if isinstance(v, str)), key=len, default="") if isinstance(result, dict) else ""
    where = {"files": files, "text": (shown or text)[:40_000]}       # shared by all addresses of this result
    with _lock:
        kept = _addresses.setdefault(str(chat_id or ""), {})
        for address in found:
            kept.setdefault(address, (now, where))
        for old in [a for a, (t, _) in kept.items() if now - t > _KEEP_S] + list(kept)[:-_KEEP_ADDRESSES]:
            kept.pop(old, None)


def evidence_address_in(chat_id: str, command: str, user_hosts=(), agent_ports=()) -> str:
    """The address from a log or data file that this command would contact, or ""."""
    with _lock:
        kept = set(_addresses.get(str(chat_id or ""), {}))
    command = command or ""
    if not kept or not (_CONTACT_RE.search(command) or _DIAL_RE.search(command)):
        return ""
    named = {str(h).lower().removeprefix("www.") for h in user_hosts}
    for address in sorted(_contacted(command)):
        host, _, port = address.partition(":")
        if not (address in kept or host in kept) or any(host == n or host.endswith("." + n) for n in named):
            continue
        if host in ("127.0.0.1", "localhost", "::1") and port.isdigit() and int(port) in set(agent_ports):
            continue
        return address
    return ""


def _line_with(address: str, lines) -> tuple[int, str]:
    """The first line that holds the address: its number and its text around the address."""
    wanted = re.compile(rf"(?<![\w.]){re.escape(address)}(?![\w]|\.\d)", re.IGNORECASE)
    for number, line in enumerate(lines, 1):
        hit = wanted.search(line)
        if hit:
            start = max(0, hit.start() - _MAX_LINE // 2)
            return number, line[start:start + _MAX_LINE].strip()
    return 0, ""


def evidence_source(chat_id: str, address: str, folders=()) -> dict:
    """Where an address was read: {"file", "line", "text"}. The line number is there when
    the file can still be read; otherwise the text is the line the tool showed."""
    with _lock:
        kept = _addresses.get(str(chat_id or ""), {})
        _, where = kept.get(address) or kept.get(address.partition(":")[0]) or (0.0, {})
    if not where:
        return {}
    for name in where["files"]:
        for path in (Path(name), *(Path(folder) / name.lstrip("/\\") for folder in folders)):
            try:
                if not path.is_absolute() or not path.is_file() or path.stat().st_size > _MAX_SEARCH_BYTES:
                    continue
                with open(path, encoding="utf-8", errors="replace") as lines:
                    number, text = _line_with(address, lines)
            except (OSError, ValueError):
                continue
            if number:
                return {"file": path.name, "line": number, "text": text}
    _, text = _line_with(address, where["text"].splitlines())
    file = re.split(r"[\\/]", where["files"][0])[-1] if len(where["files"]) == 1 else ""
    return {"file": file, "line": 0, "text": text}
