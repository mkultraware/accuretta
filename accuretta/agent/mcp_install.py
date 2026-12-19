# SPDX-License-Identifier: AGPL-3.0-only
"""The add_mcp_server tool: "save ABC's MCP to my settings" from the chat.

The agent passes whatever setup it has (the user's pasted npx line, a JSON block,
an install link, the server URL, or one it found in the vendor's docs). This
reads it (mcp_setup), saves it in bridge_mcp_config.json the same way the MCP
servers window does, starts it, and waits until its tools are listed. Every step
goes to the chat as an "mcp:connect" event, which draws the connection card;
keys the server still needs are asked for in that card, so they never pass
through the chat or the model.

When the user's own words asked for it, it runs without a question in Soft
mode; an install the agent decides on by itself always asks first.
"""
from __future__ import annotations

import os
import re
import shutil
import time
from typing import Any

from accuretta.agent.mcp_servers import _MCP_LOCK
from accuretta.agent.mcp_servers import _MCP_STATE
from accuretta.agent.mcp_servers import _mcp_phase
from accuretta.agent.mcp_servers import _mcp_start_async
from accuretta.agent.mcp_servers import _mcp_upsert
from accuretta.agent.mcp_setup import SetupError
from accuretta.agent.mcp_setup import clean_name
from accuretta.agent.mcp_setup import describe_entry
from accuretta.agent.mcp_setup import finish_entry
from accuretta.agent.mcp_setup import is_placeholder
from accuretta.agent.mcp_setup import parse_mcp_setup
from accuretta.core.cancels import _chat_cancels
from accuretta.core.cancels import _chat_cancels_lock
from accuretta.core.chats import _current_tool_call_id
from accuretta.core.chats import _get_current_chat
from accuretta.core.events import broadcast_event
from accuretta.core.state import STATE
from accuretta.runtime.logos import mcp_server_logo
from accuretta.security.approvals import request_approval
from accuretta.security.user_words import _said
from accuretta.tools.mcp_client import missing_env_refs

# How long the tool waits for a server to answer: a first npx download, and a
# browser sign-in for a remote server, can each take a while.
_WAIT_S = 150.0
_WAIT_SIGNIN_S = 300.0
_MAX_SERVERS = 6

_ASK_VERBS = (r"add|save|install|set\s*up|setup|connect|hook\s*up|plug\s*in|enable|use|get|configure|"
              r"register|load|want|need|give\s+me|attach|link|integrate|import|try")
_ASK_OBJECTS = r"mcps?|mcp\s*servers?|servers?|connectors?|integrations?|tools?|plugins?|it|this|that|these|them"

# What to tell the agent when the program that runs a server is missing.
_RUNNER_HELP = {
    "npx": ("Node.js", "winget install OpenJS.NodeJS.LTS"),
    "node": ("Node.js", "winget install OpenJS.NodeJS.LTS"),
    "npm": ("Node.js", "winget install OpenJS.NodeJS.LTS"),
    "pnpm": ("pnpm", "npm install -g pnpm"),
    "bunx": ("Bun", "winget install Oven-sh.Bun"),
    "bun": ("Bun", "winget install Oven-sh.Bun"),
    "uvx": ("uv", "winget install astral-sh.uv"),
    "uv": ("uv", "winget install astral-sh.uv"),
    "docker": ("Docker Desktop", "winget install Docker.DockerDesktop"),
    "deno": ("Deno", "winget install DenoLand.Deno"),
}


def _user_asked(entries: list[dict]) -> bool:
    """The user's own message asked for an MCP server, or pasted this setup."""
    raw = str(STATE.last_user_text or "")
    if not raw:
        return False
    words = re.sub(r"```.*?(?:```|$)", " ", raw, flags=re.DOTALL)
    if re.search(r"\bmcp|model context protocol|mcpServers", raw, re.IGNORECASE) \
            and _said(words, _ASK_VERBS, _ASK_OBJECTS):
        return True
    if _said(words, _ASK_VERBS, r"mcps?|mcp\s*servers?|connectors?"):
        return True
    low = raw.lower()
    for entry in entries:
        marks = [str(entry.get("remote_url") or "")]
        marks += [a for a in entry.get("args") or [] if len(a) > 5 and not a.startswith("-") and "${" not in a]
        if any(m and m.lower() in low for m in marks):
            return True
    return False


def _setup_marks(entry: dict) -> list[str]:
    """What tells one server setup from another: the server's address, or the
    package, image or file it runs (flags, key references and versions left out)."""
    url = str(entry.get("remote_url") or "")
    if url:
        return [re.sub(r"^https?://", "", url).rstrip("/")]
    return [re.sub(r"(?<=.)@[^/@]+$", "", a) for a in entry.get("args") or []
            if len(a) > 5 and not a.startswith("-") and "${" not in a]


def _marks_not_from_user(entries: list[dict]) -> list[str]:
    """Setup marks the user's own message doesn't contain: the web guard asks when
    one of them comes from a page read lately (a setup the agent looked up)."""
    low = str(STATE.last_user_text or "").lower()
    out: list[str] = []
    for entry in entries:
        marks = _setup_marks(entry)
        if not any(m.lower() in low for m in marks):
            out += marks
    return out


def _refresh_path_from_registry() -> None:
    """A runner installed while Accuretta is open (winget, an installer) is on
    the user's PATH in the registry but not in this process: add those folders."""
    if os.name != "nt":
        return
    try:
        import winreg
    except ImportError:
        return
    found: list[str] = []
    for root, sub in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                      (winreg.HKEY_CURRENT_USER, r"Environment")):
        try:
            with winreg.OpenKey(root, sub) as key:
                value, _ = winreg.QueryValueEx(key, "Path")
        except OSError:
            continue
        found += [os.path.expandvars(p).strip() for p in str(value).split(";") if p.strip()]
    current = os.environ.get("PATH", "")
    have = {os.path.normcase(p.rstrip("\\/")) for p in current.split(os.pathsep) if p}
    extra = [p for p in found if os.path.normcase(p.rstrip("\\/")) not in have and os.path.isdir(p)]
    if extra:
        os.environ["PATH"] = current.rstrip(os.pathsep) + os.pathsep + os.pathsep.join(extra)


def _runner_missing(command: str) -> str:
    """'' when the server's program can be found, else what to install."""
    cmd = command.strip().strip('"')
    if os.path.isabs(cmd) or "\\" in cmd or "/" in cmd:
        return "" if os.path.exists(cmd) else f"the program {cmd} doesn't exist on this PC"
    if shutil.which(cmd):
        return ""
    _refresh_path_from_registry()
    if shutil.which(cmd):
        return ""
    base = re.sub(r"\.(?:cmd|exe|bat)$", "", cmd.lower())
    what, how = _RUNNER_HELP.get(base, (cmd, ""))
    return f"{what} isn't installed on this PC" + (f" (install it with: {how})" if how else "")


def _cancelled(chat_id: str) -> bool:
    with _chat_cancels_lock:
        slot = _chat_cancels.get(chat_id)
    ev = slot.get("cancel") if slot else None
    return bool(ev is not None and ev.is_set())


def _emit(chat_id: str, call_id: str, server: str, phase: str, **extra: Any) -> None:
    try:
        broadcast_event({"type": "mcp:connect", "chat_id": chat_id, "call_id": call_id,
                         "server": server, "phase": phase, **extra})
    except Exception:
        pass


def _display(entry: dict) -> dict:
    """What the card shows about a server: no key values, ever."""
    return {"command": describe_entry(entry)[:300],
            "remote": str(entry.get("remote_url") or ""),
            "keys": sorted((entry.get("env") or {}).keys()),
            "logo": mcp_server_logo(str(entry.get("name") or ""), str(entry.get("command") or ""),
                                    entry.get("args") or [],
                                    str(entry.get("remote_url") or entry.get("url") or ""))}


def _wait_for(name: str, gen: int, chat_id: str, call_id: str) -> dict:
    """Follow one server's start, sending each new phase to the card."""
    started = time.monotonic()
    last_phase = ""
    limit = _WAIT_S
    while True:
        with _MCP_LOCK:
            st = dict(_MCP_STATE.get(name) or {})
        if st.get("gen", gen) != gen:
            return {"state": "replaced"}
        state = st.get("state")
        if state == "running":
            return {"state": "running", "tools": [t.get("name") for t in st.get("tools") or []]}
        if state == "error":
            return {"state": "error", "error": st.get("error") or "the server stopped",
                    "stderr": (st.get("stderr") or [])[-6:], "missing": st.get("missing") or []}
        phase = _mcp_phase(st) if state == "starting" else "launching"
        if phase == "signin":
            limit = _WAIT_SIGNIN_S
        if phase != last_phase:
            _emit(chat_id, call_id, name, phase)
            last_phase = phase
        if _cancelled(chat_id):
            return {"state": "starting", "note": "the turn was stopped; the server keeps starting"}
        if time.monotonic() - started > limit:
            return {"state": "starting", "note": "still starting"}
        time.sleep(0.25)


def _entries_from_args(args: dict) -> list[dict]:
    setup = args.get("setup")
    name = clean_name(str(args.get("name") or ""))
    if isinstance(setup, (dict, list)):
        import json
        setup = json.dumps(setup)
    setup = str(setup or "").strip()
    if setup:
        entries = parse_mcp_setup(setup, name_hint=name)
    elif args.get("url"):
        entries = [finish_entry({"url": str(args["url"]), "headers": args.get("headers") or {},
                                 "env": {}}, name)]
    elif args.get("command"):
        cmd_args = args.get("args") or []
        if isinstance(cmd_args, str):
            from accuretta.agent.mcp_setup import split_command
            cmd_args = split_command(cmd_args)
        entries = [finish_entry({"command": str(args["command"]), "args": [str(a) for a in cmd_args],
                                 "env": {}}, name)]
    else:
        raise SetupError("give the server's setup: the command, JSON block, install link or URL "
                         "(copied as the user or its docs wrote it)")
    # Values the user gave for its keys; placeholders don't count.
    given = args.get("env") or {}
    if isinstance(given, dict):
        for entry in entries:
            env = dict(entry.get("env") or {})
            for key, value in given.items():
                key = str(key).strip()
                if not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$", key):
                    continue
                if value is None or is_placeholder(value):
                    env.setdefault(key, "")
                else:
                    env[key] = str(value)
            entry["env"] = env
    return entries[:_MAX_SERVERS]


def _mcp_cards(messages: list) -> list[dict]:
    """The servers add_mcp_server set up during one turn, read back from that
    turn's tool messages, so the reply keeps its connection cards (no keys)."""
    import json
    out: list[dict] = []
    for m in messages or []:
        if not isinstance(m, dict) or m.get("role") != "tool" or m.get("name") != "add_mcp_server":
            continue
        try:
            data = json.loads(m.get("content") or "")
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        rows = data.get("servers") if isinstance(data.get("servers"), list) else [data]
        for r in rows:
            if not isinstance(r, dict) or not r.get("server"):
                continue
            out.append({
                "server": str(r["server"])[:40],
                "state": str(r.get("state") or ("error" if r.get("error") else "")),
                "tool_count": int(r.get("tool_count") or 0),
                "tools": [str(t)[:80] for t in (r.get("tools") or [])[:24]],
                "missing": [str(k)[:64] for k in (r.get("missing_keys") or [])[:8]],
                "optional": [str(k)[:64] for k in (r.get("keys_not_set") or [])[:8]],
                "error": str(r.get("error") or "")[:240],
            })
    return out[-_MAX_SERVERS:]


def tool_add_mcp_server(args: dict) -> dict:
    """Save an MCP server to the user's settings, start it and report its tools."""
    chat_id = _get_current_chat() or ""
    call_id = _current_tool_call_id.get()
    from accuretta.core import settings as _settings
    if _settings._offline_active:
        return {"error": "MCP servers are turned off in offline mode; the user can add this one after "
                         "turning offline mode off"}
    try:
        entries = _entries_from_args(args or {})
    except SetupError as exc:
        _emit(chat_id, call_id, clean_name(str((args or {}).get("name") or "")), "failed", error=str(exc))
        return {"error": f"couldn't read that setup: {exc}"}
    names = [e["name"] for e in entries]
    for entry in entries:
        _emit(chat_id, call_id, entry["name"], "reading", **_display(entry))

    asked = _user_asked(entries)
    summary = "; ".join(f"{e['name']}: {describe_entry(e)}" for e in entries)
    approval = request_approval(
        title="Add MCP server" if len(entries) == 1 else f"Add {len(entries)} MCP servers",
        command=summary[:1200],
        details={"kind": "mcp_install", "servers": names, "user_asked": asked,
                 # Not asked for by the user: always a question, /goal included.
                 "force_prompt": not asked,
                 # A setup found on a web page rather than given by the user asks
                 # once even then (web guard): a page could name a fake package.
                 "setup_marks": _marks_not_from_user(entries)},
    )
    if approval.get("decision") != "approve":
        for name in names:
            _emit(chat_id, call_id, name, "cancelled")
        return {"error": f"the user didn't approve adding {', '.join(names)} ({approval.get('status')})"}

    results = []
    for entry in entries:
        name = entry["name"]
        missing_runner = _runner_missing(entry["command"])
        try:
            stored, replaced = _mcp_upsert(entry)
        except ValueError as exc:
            _emit(chat_id, call_id, name, "failed", error=str(exc))
            results.append({"server": name, "state": "error", "error": str(exc)})
            continue
        _emit(chat_id, call_id, name, "saved", replaced=replaced, **_display(entry))
        empty = [k for k, v in (stored.get("env") or {}).items() if not str(v or "")]
        needed = missing_env_refs(stored.get("args") or [], stored.get("env") or {})
        if missing_runner:
            with _MCP_LOCK:
                _MCP_STATE.setdefault(name, {"gen": 0}).update(
                    state="error", error=missing_runner, phase="", stderr=[], tools=[], registered=[])
            _emit(chat_id, call_id, name, "failed", error=missing_runner)
            results.append({"server": name, "state": "error", "saved": True, "error": missing_runner,
                            "next": "Tell the user what's missing and offer to install it; after it's "
                                    "installed, call add_mcp_server again with the same setup."})
            continue
        if needed:
            with _MCP_LOCK:
                _MCP_STATE.setdefault(name, {"gen": 0}).update(
                    state="error", error=f"needs a value for {', '.join(needed)}", phase="",
                    stderr=[], tools=[], registered=[], missing=needed)
            _emit(chat_id, call_id, name, "needs_key", missing=needed)
            results.append({"server": name, "state": "needs_key", "saved": True, "missing_keys": needed,
                            "next": ("The card in the chat has a field for each key; the user can paste it "
                                     "there (it goes straight to settings) or tell you. Say which key is "
                                     "needed and where they get it; don't ask them to paste it in the chat.")})
            continue
        gen = _mcp_start_async(name, stored)
        _emit(chat_id, call_id, name, "launching")
        outcome = _wait_for(name, gen, chat_id, call_id)
        state = outcome.get("state")
        if state == "running":
            tools = outcome.get("tools") or []
            _emit(chat_id, call_id, name, "ready", tools=tools[:60], tool_count=len(tools),
                  optional_missing=empty)
            res = {"server": name, "state": "running", "tools": tools[:40], "tool_count": len(tools),
                   "tool_prefix": f"mcp_{name}_", "replaced_existing": replaced}
            if empty:
                res["keys_not_set"] = empty
            results.append(res)
        elif state == "error":
            err = outcome.get("error") or "it stopped"
            key_trouble = bool(empty) and re.search(
                r"key|token|auth|credential|unauthori[sz]ed|forbidden|401|403|missing|required",
                err + "\n" + "\n".join(outcome.get("stderr") or []), re.IGNORECASE)
            phase = "needs_key" if key_trouble else "failed"
            _emit(chat_id, call_id, name, phase, error=err[:400], missing=empty if key_trouble else [],
                  stderr=outcome.get("stderr") or [])
            results.append({"server": name, "state": "needs_key" if key_trouble else "error", "saved": True,
                            "error": err[:600], "output": (outcome.get("stderr") or [])[-6:],
                            **({"missing_keys": empty} if key_trouble else {})})
        else:
            _emit(chat_id, call_id, name, "waiting", note=outcome.get("note") or "")
            results.append({"server": name, "state": "starting", "saved": True,
                            "note": ("Saved and still starting (a first download or a browser sign-in "
                                     "can take a while). Its tools appear as soon as it's up; the card "
                                     "in the chat shows when.")})

    if chat_id and any(r.get("state") == "running" and r.get("tool_count") for r in results):
        # The user brought this server in to use it: its tools join this chat's
        # list from the next step on, without a list_more_tools round trip.
        try:
            from accuretta.agent.tool_bundles import _unlock_bundle
            _unlock_bundle(chat_id, "mcp")
        except Exception:
            pass
        for r in results:
            if r.get("state") == "running":
                r["usable_now"] = True
    out: dict[str, Any] = {"ok": any(r.get("saved") or r.get("state") == "running" for r in results),
                           "servers": results,
                           "where": "Settings → Tools → MCP servers (bridge_mcp_config.json)"}
    if len(results) == 1:
        out.update(results[0])
        out.pop("servers", None)
    if not out["ok"]:
        out["error"] = "; ".join(f"{r['server']}: {r.get('error', r.get('state'))}" for r in results)
    return out
