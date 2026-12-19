# SPDX-License-Identifier: AGPL-3.0-only
"""Managing MCP servers: their config file, starting, stopping and restarting them,
importing and saving entries, and listing them with their tools.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from accuretta.agent.mcp_setup import SetupError
from accuretta.agent.mcp_setup import _remote_entry
from accuretta.agent.mcp_setup import parse_mcp_setup
from accuretta.agent.tool_contracts import _ANALYSIS_TOOL_NAMES
from accuretta.agent.workbench_status import _ACTIVE_MCP_CLIENTS
from accuretta.agent.workbench_status import _WORKBENCH_CACHE
from accuretta.core.mcp_paths import _MCP_CONFIG_FILE
from accuretta.core.paths import USER_DIR
from accuretta.core.tool_registry import TOOLS
from accuretta.runtime.logos import mcp_server_logo
from accuretta.tools.mcp_calls import _mcp_make_tool_callable
from accuretta.tools.mcp_client import MCPClient
from accuretta.tools.mcp_client import missing_env_refs
from accuretta.tools.mcp_client import unsafe_env_refs
from typing import Any


# Background starts (a save, a restart, an install from the chat) wait longer for
# the first answer than the boot-time start: a first `npx -y` downloads the
# package, and a remote server may wait for the user's browser sign-in.
_MCP_ASYNC_INIT_S = 150.0


def _prune_playwright_mcp(days: int = 3) -> None:
    try:
        pw_dir = USER_DIR / ".playwright-mcp"
        if not pw_dir.exists():
            return
        now = time.time()
        for f in pw_dir.iterdir():
            if f.is_file() and now - f.stat().st_mtime > days * 86400:
                f.unlink(missing_ok=True)
    except Exception as e:
        print(f"[!] Failed to prune playwright-mcp: {e}")


def _load_mcp_servers():
    """Startup: start every enabled server in bridge_mcp_config.json, one
    after another (same order and blocking behavior as before the MCP
    window existed)."""
    _prune_playwright_mcp()
    try:
        config = _mcp_read_config()
    except ValueError as e:
        print(f"[!] Failed to parse bridge_mcp_config.json: {e}")
        return
    for server_name, server_config in config.get("mcpServers", {}).items():
        if isinstance(server_config, dict) and not server_config.get("disabled"):
            _mcp_start_server(server_name, server_config)


_MCP_LOCK = threading.RLock()


_MCP_STATE: dict[str, dict] = {}


_MCP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")


_MCP_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


def _mcp_read_config() -> dict:
    try:
        raw = _MCP_CONFIG_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"mcpServers": {}}
    try:
        cfg = json.loads(raw) if raw.strip() else {}
    except ValueError as e:
        raise ValueError(f"bridge_mcp_config.json is not valid JSON ({e})") from None
    if not isinstance(cfg, dict):
        raise ValueError("bridge_mcp_config.json must hold a JSON object")
    if not isinstance(cfg.get("mcpServers"), dict):
        cfg["mcpServers"] = {}
    return cfg


def _mcp_write_config(cfg: dict) -> None:
    tmp = _MCP_CONFIG_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, _MCP_CONFIG_FILE)
    _WORKBENCH_CACHE.pop("mcp", None)


def _mcp_clean_server(raw: Any, existing: dict | None) -> dict:
    """Validate one server entry from the window. Env values of None keep
    what is already stored, so saved keys never round-trip through the UI."""
    if not isinstance(raw, dict):
        raise ValueError("server entry must be an object")
    if (raw.get("url") or raw.get("serverUrl")) and not raw.get("command"):
        # A remote (HTTP / SSE) server runs through mcp-remote, which speaks
        # stdio to us and handles the vendor's sign-in in the browser.
        raw = {**raw, **_remote_entry({"name": str(raw.get("name") or ""),
                                       "url": raw.get("url") or raw.get("serverUrl"),
                                       "headers": raw.get("headers") or {},
                                       "env": raw.get("env") or {},
                                       "disabled": raw.get("disabled")})}
        raw.pop("url", None)
        raw.pop("type", None)
    command = str(raw.get("command") or "").strip()
    if not command or len(command) > 512 or any(c in command for c in "\r\n\0"):
        raise ValueError("command is required (one line, at most 512 characters)")
    args = raw.get("args") or []
    if isinstance(args, str):
        args = [args]
    if not isinstance(args, list) or len(args) > 64:
        raise ValueError("args must be a list of at most 64 strings")
    clean_args = []
    for arg in args:
        if isinstance(arg, bool) or not isinstance(arg, (str, int, float)):
            raise ValueError("every arg must be text")
        arg = str(arg)
        if len(arg) > 4096 or "\0" in arg:
            raise ValueError("an arg is too long")
        clean_args.append(arg)
    env = raw.get("env") or {}
    if not isinstance(env, dict) or len(env) > 64:
        raise ValueError("env must map at most 64 names to values")
    old_env = (existing or {}).get("env") or {}
    clean_env = {}
    for key, value in env.items():
        key = str(key).strip()
        if not _MCP_ENV_KEY_RE.match(key):
            raise ValueError(f"invalid environment variable name: {key[:40]!r}")
        if value is None:
            if key in old_env:
                clean_env[key] = str(old_env[key])
            continue
        value = str(value)
        if len(value) > 8192 or "\0" in value:
            raise ValueError(f"value for {key} is too long")
        clean_env[key] = value
    out = {k: v for k, v in (existing or {}).items() if k not in {"command", "args", "env", "disabled"}}
    out.update({"command": command, "args": clean_args, "env": clean_env})
    if raw.get("disabled"):
        out["disabled"] = True
    return out


def _mcp_stop_server(name: str) -> None:
    with _MCP_LOCK:
        state = _MCP_STATE.get(name) or {}
        for tool in state.get("registered", []):
            TOOLS.pop(tool, None)
            _ANALYSIS_TOOL_NAMES.discard(tool)
        if state:
            state.update(state="stopped", phase="", registered=[], tools=[], client=None)
        clients = [c for c in _ACTIVE_MCP_CLIENTS if c.name == name]
        for client in clients:
            _ACTIVE_MCP_CLIENTS.remove(client)
        _WORKBENCH_CACHE.pop("mcp", None)
    for client in clients:
        client.stop()


def _mcp_start_server(name: str, server_config: dict, gen: int | None = None,
                      init_deadline: float = 30.0) -> dict:
    """(Re)start one server and register its tools as mcp_<server>_<tool>.
    A newer start for the same name (a quick second save) wins: the older
    one sees its generation is stale and shuts its own process down."""
    with _MCP_LOCK:
        if gen is None:
            gen = _mcp_next_gen(name)
        elif _MCP_STATE.get(name, {}).get("gen") != gen:
            return _MCP_STATE.get(name, {})
    _mcp_stop_server(name)
    with _MCP_LOCK:
        if _MCP_STATE.get(name, {}).get("gen") != gen:
            return _MCP_STATE.get(name, {})
        _MCP_STATE[name] = {"state": "starting", "phase": "launching", "error": "", "tools": [],
                            "registered": [], "started": time.time(), "gen": gen, "stderr": [],
                            "missing": []}

    def fail(error: str, client=None, missing: list | None = None) -> dict:
        if client is not None:
            client.stop()
        with _MCP_LOCK:
            cur = _MCP_STATE.get(name)
            if cur and cur.get("gen") == gen:
                cur.update(state="error", phase="", error=error, client=None, missing=missing or [],
                           stderr=client.stderr_lines() if client is not None else [])
            _WORKBENCH_CACHE.pop("mcp", None)
        return _MCP_STATE.get(name, {})

    # A key the arguments refer to (${NAME}) is still empty: don't launch a
    # server that can only fail, or open a sign-in page for a missing token.
    missing = missing_env_refs(server_config.get("args") or [], server_config.get("env") or {})
    if missing:
        return fail(f"needs a value for {', '.join(missing)}", missing=missing)
    try:
        client = MCPClient(name=name, command=server_config["command"],
                           args=server_config.get("args", []), env=server_config.get("env", {}))
    except Exception as e:
        return fail(str(e))
    with _MCP_LOCK:
        cur = _MCP_STATE.get(name)
        if cur and cur.get("gen") == gen:
            cur["client"] = client          # the chat card reads its output while it starts
    print(f"[*] Starting MCP server: {name}...")
    res = client.start(init_deadline=init_deadline)
    if "error" in res:
        print(f"[!] Failed to start MCP {name}: {res['error']}")
        return fail(_mcp_error_text(res["error"]), client)
    with _MCP_LOCK:
        cur = _MCP_STATE.get(name)
        if cur and cur.get("gen") == gen:
            cur["phase"] = "tools"
    tools_response = client.list_tools()
    if "error" in tools_response:
        print(f"[!] Failed to list tools for {name}: {tools_response['error']}")
        return fail(f"tools/list failed: {_mcp_error_text(tools_response['error'])}", client)
    mcp_tools = tools_response.get("result", {}).get("tools", []) or []
    with _MCP_LOCK:
        cur = _MCP_STATE.get(name)
        stale = not cur or cur.get("gen") != gen
        if not stale:
            _ACTIVE_MCP_CLIENTS.append(client)
            registered, listed = [], []
            for tool_def in mcp_tools:
                if not isinstance(tool_def, dict) or not tool_def.get("name"):
                    continue
                tool_name = tool_def["name"]
                # prefix tool name to avoid collisions
                prefixed_name = f"mcp_{name}_{tool_name}"
                # Inject into the global TOOLS dictionary
                TOOLS[prefixed_name] = {
                    "description": f"[MCP: {name}] {tool_def.get('description', '')}. Approval follows the selected access mode.",
                    "parameters": tool_def.get("inputSchema", {}),
                    "fn": _mcp_make_tool_callable(client, tool_name, tool_def.get('description', ''), prefixed_name),
                }
                # Add to analysis tool names so it's registered
                _ANALYSIS_TOOL_NAMES.add(prefixed_name)
                registered.append(prefixed_name)
                listed.append({"name": tool_name, "description": str(tool_def.get("description") or "")[:300]})
                print(f"  -> Registered MCP tool: {prefixed_name}")
            cur.update(state="running", phase="", error="", tools=listed, registered=registered,
                       client=None)
            _WORKBENCH_CACHE.pop("mcp", None)
    if stale:
        client.stop()
    return _MCP_STATE.get(name, {})


# What a starting server's output says when it waits for the user to sign in
# (mcp-remote's OAuth flow, and servers that open a login page themselves).
_SIGNIN_HINT_RE = re.compile(
    r"authoriz|sign[\s-]?in|log[\s-]?in|oauth|browser (?:window|to)|open(?:ing)? .{0,40}https?://|visit(?:ing)? .{0,40}https?://",
    re.IGNORECASE)


def _mcp_phase(st: dict) -> str:
    """Where a starting server is: launching (download and handshake), signin
    (waiting for the user's browser sign-in) or tools (asking for its tools)."""
    phase = str(st.get("phase") or "launching")
    client = st.get("client")
    if phase == "launching" and client is not None:
        try:
            if any(_SIGNIN_HINT_RE.search(line) for line in client.stderr_lines()[-12:]):
                return "signin"
        except Exception:
            pass
    return phase


def _mcp_error_text(err: Any) -> str:
    if isinstance(err, dict):
        return str(err.get("message") or err)
    return str(err)


def _mcp_next_gen(name: str) -> int:
    cur = _MCP_STATE.setdefault(name, {"gen": 0})
    cur["gen"] = int(cur.get("gen") or 0) + 1
    return cur["gen"]


def _mcp_start_async(name: str, server_config: dict, init_deadline: float = _MCP_ASYNC_INIT_S) -> int:
    with _MCP_LOCK:
        gen = _mcp_next_gen(name)
        _MCP_STATE[name].update(state="starting", phase="launching", error="", stderr=[], missing=[])
        _WORKBENCH_CACHE.pop("mcp", None)
    threading.Thread(target=_mcp_start_server, args=(name, server_config, gen, init_deadline),
                     daemon=True, name=f"mcp-start-{name}").start()
    return gen


def _mcp_tool_tokens(registered: list) -> int:
    """Rough context cost of a server's tool definitions (name, description
    and input schema as the model receives them), at ~4 characters a token.
    Shown in the MCP popover; it's an estimate, not a tokenizer count."""
    chars = 0
    for name in registered:
        spec = TOOLS.get(name)
        if not spec:
            continue
        try:
            chars += len(json.dumps({"name": name, "description": spec.get("description", ""),
                                     "parameters": spec.get("parameters", {})}))
        except (TypeError, ValueError):
            chars += len(name) + len(str(spec.get("description", "")))
    return (chars + 3) // 4


def _mcp_unsandboxed(sc: dict) -> bool:
    """True when a server is told to run its browser without Chromium's
    sandbox: --no-sandbox in its arguments, or Playwright MCP's env switch.
    The MCP window warns about it; Accuretta still runs it as configured."""
    for arg in sc.get("args") or []:
        if isinstance(arg, str) and arg.strip().lower().split("=", 1)[0] == "--no-sandbox":
            return True
    flag = str((sc.get("env") or {}).get("PLAYWRIGHT_MCP_NO_SANDBOX") or "").strip().lower()
    return flag in {"1", "true", "yes", "on"}


def _mcp_list_servers() -> dict:
    out = {"file": _MCP_CONFIG_FILE.name, "servers": [], "error": ""}
    try:
        cfg = _mcp_read_config()
    except ValueError as e:
        out["error"] = str(e)
        return out
    with _MCP_LOCK:
        for name, sc in cfg["mcpServers"].items():
            sc = sc if isinstance(sc, dict) else {}
            st = _MCP_STATE.get(name, {})
            disabled = bool(sc.get("disabled"))
            state = "disabled" if disabled else st.get("state") or "stopped"
            out["servers"].append({
                "name": name,
                "command": str(sc.get("command") or ""),
                "args": [str(a) for a in (sc.get("args") or []) if not isinstance(a, (dict, list))],
                # names only: stored values (API keys) never leave the bridge
                "env": [{"key": str(k), "set": bool(str(v))} for k, v in (sc.get("env") or {}).items()],
                "disabled": disabled,
                "remote": bool(sc.get("url")),
                # "<set>/<file>" under assets/vendor: the service's own logo, or the MCP mark
                "logo": mcp_server_logo(name, str(sc.get("command") or ""), sc.get("args") or [],
                                        str(sc.get("url") or "")),
                "unsandboxed": _mcp_unsandboxed(sc),
                "state": state,
                "phase": _mcp_phase(st) if state == "starting" else "",
                # keys the arguments need (${NAME}) that are still empty
                "needs": missing_env_refs(sc.get("args") or [], sc.get("env") or {}),
                "error": st.get("error", "") if state == "error" else "",
                "tools": st.get("tools", []) if state == "running" else [],
                "tokens": _mcp_tool_tokens(st.get("registered") or []) if state == "running" else 0,
                "stderr": (st.get("stderr") or [])[-12:] if state == "error" else [],
                "started": st.get("started") or 0,
            })
    return out


def _mcp_save_server(body: dict) -> dict:
    name = str(body.get("name") or "").strip()
    original = str(body.get("original") or "").strip()
    if not _MCP_NAME_RE.match(name):
        raise ValueError("name: letters, numbers, - and _, up to 40 characters, "
                         "starting with a letter or number")
    with _MCP_LOCK:
        cfg = _mcp_read_config()
        servers = cfg["mcpServers"]
        if original and original not in servers:
            raise ValueError(f"no server named {original}")
        if name != original and name in servers:
            raise ValueError(f"a server named {name} already exists")
        entry = _mcp_clean_server(body, servers.get(original or name))
        if original and original != name:
            # rename in place so the list keeps its order
            cfg["mcpServers"] = {(name if k == original else k): (entry if k == original else v)
                                 for k, v in servers.items()}
        else:
            servers[name] = entry
        _mcp_write_config(cfg)
    if original and original != name:
        _mcp_stop_server(original)
        with _MCP_LOCK:
            _MCP_STATE.pop(original, None)
    if entry.get("disabled"):
        _mcp_stop_server(name)
    else:
        _mcp_start_async(name, entry)
    return _mcp_list_servers()


def _mcp_delete_server(name: str) -> dict:
    with _MCP_LOCK:
        cfg = _mcp_read_config()
        if name not in cfg["mcpServers"]:
            raise ValueError(f"no server named {name}")
        cfg["mcpServers"].pop(name)
        _mcp_write_config(cfg)
        _mcp_next_gen(name)   # a start still in flight shuts itself down
    _mcp_stop_server(name)
    with _MCP_LOCK:
        _MCP_STATE.pop(name, None)
    return _mcp_list_servers()


def _mcp_restart_server(name: str) -> dict:
    cfg = _mcp_read_config()
    entry = cfg["mcpServers"].get(name)
    if not isinstance(entry, dict):
        raise ValueError(f"no server named {name}")
    if entry.get("disabled"):
        raise ValueError(f"{name} is turned off; turn it on first")
    _mcp_start_async(name, entry)
    return _mcp_list_servers()


def _mcp_import(text: str) -> dict:
    """Paste-in from a server's README: any shape parse_mcp_setup reads (a
    {"mcpServers": {...}} block or a fragment of one, VS Code / Zed / Codex
    configs, an npx or uvx command line, a `claude mcp add` line, an install
    link or the server's URL). Existing names are replaced, which is what
    pasting an updated snippet means; keys already saved for them are kept
    when the snippet leaves them empty."""
    text = str(text or "").strip()
    if not text:
        raise ValueError("paste a JSON snippet or a command first")
    if len(text) > 200_000:
        raise ValueError("that snippet is too large")
    try:
        entries = parse_mcp_setup(text)
    except SetupError as exc:
        raise ValueError(str(exc)) from None
    added = {}
    with _MCP_LOCK:
        cfg = _mcp_read_config()
        for raw in entries:
            name = str(raw.get("name") or "").strip()
            if not _MCP_NAME_RE.match(name):
                raise ValueError(f"invalid server name: {name[:40]!r}")
            added[name] = _mcp_clean_server(_keep_saved_keys(raw, cfg["mcpServers"].get(name)),
                                            cfg["mcpServers"].get(name))
        cfg["mcpServers"].update(added)
        _mcp_write_config(cfg)
    for name, entry in added.items():
        if entry.get("disabled"):
            _mcp_stop_server(name)
        else:
            _mcp_start_async(name, entry)
    result = _mcp_list_servers()
    result["imported"] = list(added)
    return result


def _keep_saved_keys(raw: dict, existing: Any) -> dict:
    """A value the new entry leaves empty keeps the one already saved (None tells
    _mcp_clean_server to keep it), so re-adding a server never wipes its key."""
    old_env = (existing or {}).get("env") or {} if isinstance(existing, dict) else {}
    env = {}
    for key, value in (raw.get("env") or {}).items():
        env[key] = None if (value in (None, "") and str(old_env.get(key) or "")) else value
    return {**raw, "env": env}


def _mcp_upsert(entry: dict) -> tuple[dict, bool]:
    """Save one server entry (from the chat) under its name, replacing a server
    of the same name but keeping keys already saved for it. Returns the stored
    entry and whether a server of that name existed."""
    name = str(entry.get("name") or "").strip()
    if not _MCP_NAME_RE.match(name):
        raise ValueError("name: letters, numbers, - and _, up to 40 characters")
    with _MCP_LOCK:
        cfg = _mcp_read_config()
        existing = cfg["mcpServers"].get(name)
        stored = _mcp_clean_server(_keep_saved_keys(entry, existing),
                                   existing if isinstance(existing, dict) else None)
        stored.pop("disabled", None)
        cfg["mcpServers"][name] = stored
        _mcp_write_config(cfg)
    return stored, existing is not None


# Names a key form must never set: they change how the server's program loads.
_LOADER_ENV_RE = re.compile(
    r"^(?:PATH|PATHEXT|COMSPEC|SYSTEMROOT|WINDIR|NODE_OPTIONS|NODE_PATH|PYTHON\w*|LD_\w+|DYLD_\w+|"
    r"JAVA_TOOL_OPTIONS|_JAVA_OPTIONS|JDK_JAVA_OPTIONS|PERL5\w*|RUBY\w*|BUN_\w+|DENO_\w+)$",
    re.IGNORECASE)


def _mcp_set_keys(name: str, values: Any) -> dict:
    """Fill in keys for a saved server from the chat card: only names the entry
    already lists, never loader variables, values never echoed back. Starts the
    server when it isn't turned off."""
    if not isinstance(values, dict) or not values:
        raise ValueError("no keys given")
    with _MCP_LOCK:
        cfg = _mcp_read_config()
        entry = cfg["mcpServers"].get(name)
        if not isinstance(entry, dict):
            raise ValueError(f"no server named {name}")
        env = dict(entry.get("env") or {})
        changed = 0
        for key, value in values.items():
            key = str(key).strip()
            value = "" if value is None else str(value).strip()
            if key not in env:
                raise ValueError(f"{name} has no setting named {key[:40]}")
            if _LOADER_ENV_RE.match(key):
                raise ValueError(f"{key} can't be set from here; edit the server in Settings")
            if not value:
                continue
            if len(value) > 8192 or any(c in value for c in "\r\n\0"):
                raise ValueError(f"the value for {key} isn't a single line")
            if unsafe_env_refs(entry.get("args") or [], {key: value}):
                # It goes into the command line, which Windows runs through cmd.exe.
                raise ValueError(f"the value for {key} can't hold \" & | < > or ^")
            env[key] = value
            changed += 1
        if not changed:
            raise ValueError("paste the key first")
        entry["env"] = env
        cfg["mcpServers"][name] = entry
        _mcp_write_config(cfg)
    if not entry.get("disabled"):
        _mcp_start_async(name, entry)
    return _mcp_list_servers()
