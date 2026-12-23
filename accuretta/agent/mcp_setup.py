# SPDX-License-Identifier: AGPL-3.0-only
"""Reading an MCP server's setup from whatever the user pasted or the agent found.

People get these from READMEs and vendor pages in many shapes: an npx / uvx /
docker command line, a JSON block for Claude Desktop, Cursor, VS Code, Zed or
Gemini, a `claude mcp add ...` / `codex mcp add ...` line, a Codex TOML block,
a one-click install link, or just the server's URL. parse_mcp_setup turns any
of them into plain server entries ({name, command, args, env}) that the MCP
manager stores in bridge_mcp_config.json.

Two rules keep keys out of sight: placeholders such as "YOUR_API_KEY" become an
empty value (the chat card asks for it), and a key written inline in the
arguments ("--api-key=sk_live_...") moves into the server's env and the
argument becomes ${NAME}, which the MCP client fills in when it starts the
server. A remote server (a URL) runs through mcp-remote, which also handles
the vendor's browser sign-in.
"""
from __future__ import annotations

import base64
import json
import re
import urllib.parse
from typing import Any

# The bridge that runs a remote (HTTP / SSE) server as a local stdio one.
MCP_REMOTE_ARGS = ["-y", "mcp-remote@latest"]

_NAME_OK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_ENV_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)
_PS_ENV_RE = re.compile(r"^\$env:([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", re.IGNORECASE | re.DOTALL)
_URL_RE = re.compile(r"""(?:https?|cursor|vscode|vscode-insiders):[^\s"'<>`]+""", re.IGNORECASE)
_PROMPT_RE = re.compile(r"^\s*(?:PS [^>]{0,200}>|[A-Za-z]:\\[^>]{0,200}>|\$|>|#|%)\s+")

# Values that only stand in for a key the user still has to supply. Each check
# is a plain, linear pattern (one big alternation backtracked badly).
_PLACEHOLDER_WRAP_RE = re.compile(
    r"^(?:<[^<>]*>|\[[^\[\]]*\]|\{\{[^{}]*\}\}|\$\{[^}]*\}|\$[A-Za-z_]\w*|%[A-Za-z_]\w*%|[x*•.·_-]{3,})$",
    re.IGNORECASE)
_PLACEHOLDER_WORD_RE = re.compile(
    r"(?:^|[^a-z])(?:your|my)[\s_-]?(?:[a-z]{1,20}[\s_-]?){0,3}?"
    r"(?:key|token|secret|password|pat|id|username|user|account|email|url|host|workspace|org|team|project)s?(?:[^a-z]|$)"
    r"|replace[\s_-]?me|change[\s_-]?me|placeholder|redacted|\btodo\b|\bfixme\b|insert[\s_-]?here|goes[\s_-]?here"
    r"|[_\s-]here$|\.\.\.$",
    re.IGNORECASE)
_PLACEHOLDER_TOKEN_RE = re.compile(r"^[a-z]{1,10}(?:[_-]+(?:live|test|proj|pat))?[_-]+(?:x{2,}|\*{2,}|\.{2,}|0{4,})$",
                                   re.IGNORECASE)

# Flags whose value is a credential.
_SECRET_FLAG_RE = re.compile(
    r"^--?(?:(?:[a-z0-9]+[-_])?api[-_]?key|(?:[a-z0-9]+[-_])?(?:access|auth|bearer|personal[-_]access|api|bot|app)[-_]?token|"
    r"token|secret|client[-_]?secret|password|passwd|pat|key|license[-_]?key)$",
    re.IGNORECASE,
)

# Positional tokens that are plainly credentials, by their vendor prefix.
_TOKEN_SHAPE_RE = re.compile(
    r"^(?:sk_(?:live|test)_|rk_(?:live|test)_|sk-(?:proj-|ant-)?|ghp_|gho_|ghs_|github_pat_|xox[abpr]-|"
    r"glpat-|AKIA|ntn_|secret_|lin_api_|pplx-|tvly-|fc-|figd_)[A-Za-z0-9_\-]{12,}$"
)

_RUNNERS = {"npx", "npx.cmd", "uvx", "uvx.exe", "docker", "docker.exe", "node", "node.exe",
            "python", "python3", "py", "python.exe", "bunx", "bun", "deno", "pnpm", "pnpx",
            "yarn", "uv", "pipx", "java", "dotnet", "go", "cargo"}


class SetupError(ValueError):
    """The setup text can't be turned into a server entry; the message says why
    in words the agent can act on."""


# ---------------------------------------------------------------------------- helpers

def is_placeholder(value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return True
    if len(text) > 300:
        return False
    return bool(_PLACEHOLDER_WRAP_RE.match(text) or _PLACEHOLDER_TOKEN_RE.match(text)
                or _PLACEHOLDER_WORD_RE.search(text))


def clean_name(raw: str) -> str:
    """A server name the manager accepts: letters, digits, - and _, max 40."""
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", str(raw or "").strip()).strip("-_")
    name = re.sub(r"-{2,}", "-", name)[:40].strip("-_")
    return name.lower()


def _strip_version(pkg: str) -> str:
    if pkg.startswith("@"):
        head, _, rest = pkg[1:].partition("/")
        return "@" + head + "/" + rest.split("@", 1)[0] if rest else pkg
    return pkg.split("@", 1)[0]


def _name_from_package(pkg: str) -> str:
    pkg = _strip_version(pkg.strip())
    if pkg.startswith(("git+", "http://", "https://")):
        tail = pkg.rstrip("/").rsplit("/", 1)[-1]
        return _name_from_package(re.sub(r"\.git$", "", tail))
    scope = ""
    if pkg.startswith("@") and "/" in pkg:
        scope, pkg = pkg[1:].split("/", 1)
    base = pkg.rsplit("/", 1)[-1]
    stem = re.sub(r"(?i)^(?:mcp[-_]server[-_]|server[-_]|mcp[-_])|(?:[-_]mcp[-_]server|[-_]mcp|[-_]server|[-_]mcp[-_]?py)$", "", base)
    stem = re.sub(r"(?i)^(?:mcp[-_]server[-_]|server[-_]|mcp[-_])|(?:[-_]mcp[-_]server|[-_]mcp|[-_]server)$", "", stem)
    if not stem or stem.lower() in {"mcp", "server", "cli", "mcp-server", "index"}:
        stem = scope or base
    stem = re.sub(r"(?i)(?:hq|-?inc|-?labs?|-?ai|-?io|-?dev|-?app|-?mcp)$", "", stem) or stem
    return clean_name(stem)


def _name_from_url(url: str) -> str:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        host = ""
    parts = [p for p in host.split(".") if p and p not in {"www", "mcp", "api", "server", "remote", "app", "sse"}]
    if len(parts) >= 2:
        # drop the public suffix ("com", "co.uk", "app", "dev", "io" ...)
        core = parts[-3] if len(parts) >= 3 and len(parts[-1]) == 2 and len(parts[-2]) <= 3 else parts[-2]
    else:
        core = parts[0] if parts else "remote"
    return clean_name(core) or "remote"


def _name_from_command(command: str, args: list[str]) -> str:
    cmd = command.lower().rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
    rest = [a for a in args if a and not a.startswith("-")]
    if cmd.startswith(("npx", "bunx", "pnpx")) or (cmd in {"pnpm", "yarn", "bun"} and args[:1] in (["dlx"], ["x"])):
        rest = [a for a in rest if a not in {"dlx", "x"}]
        if rest and rest[0].startswith("@smithery/cli") and len(rest) >= 3:
            return _name_from_package(rest[2])
        if rest and rest[0].startswith("mcp-remote"):
            url = next((a for a in rest[1:] if a.startswith("http")), "")
            return _name_from_url(url) if url else "remote"
        return _name_from_package(rest[0]) if rest else ""
    if cmd.startswith("uvx") or cmd == "pipx":
        rest = [a for a in rest if a != "run"]
        if "--from" in args:
            i = args.index("--from")
            if i + 1 < len(args):
                return _name_from_package(args[i + 1])
        return _name_from_package(rest[0]) if rest else ""
    if cmd.startswith("uv") and "run" in args:
        return _name_from_package(rest[-1]) if rest else ""
    if cmd.startswith("docker"):
        image = ""
        skip_next = False
        for a in args[1:] if args[:1] == ["run"] else args:
            if skip_next:
                skip_next = False
                continue
            if a in {"-e", "--env", "-v", "--volume", "--name", "-p", "--network", "--mount", "-w", "--env-file", "--platform"}:
                skip_next = True
                continue
            if a.startswith("-"):
                continue
            image = a
            break
        return _name_from_package(image.rsplit(":", 1)[0].rsplit("/", 1)[-1]) if image else ""
    if cmd.startswith(("python", "py")) and "-m" in args:
        i = args.index("-m")
        if i + 1 < len(args):
            return _name_from_package(args[i + 1].replace(".", "-"))
    if cmd.startswith(("node", "python", "py", "deno", "bun")) and rest:
        script = rest[-1].replace("\\", "/").rstrip("/")
        parts = [p for p in script.split("/") if p and p not in {"dist", "build", "src", "lib", "bin", "index.js", "main.py", "server.py", "index.ts"}]
        if parts:
            return _name_from_package(re.sub(r"\.(?:m?js|ts|py)$", "", parts[-1]))
    return _name_from_package(cmd)


def _env_key_for_flag(server: str, flag: str) -> str:
    base = re.sub(r"[^A-Za-z0-9]+", "_", flag.lstrip("-")).upper().strip("_") or "KEY"
    prefix = re.sub(r"[^A-Za-z0-9]+", "_", server).upper().strip("_")
    if prefix and not base.startswith(prefix):
        base = f"{prefix}_{base}"
    if not _ENV_NAME_RE.match(base):
        base = "MCP_" + base
    return base[:64]


# ----------------------------------------------------------------- command lines

def split_command(line: str) -> list[str]:
    """Split a command line the way a shell would, keeping Windows paths
    (C:\\tools\\x.exe) intact: a backslash only escapes a quote, a space or
    another backslash before one of those."""
    tokens: list[str] = []
    cur: list[str] = []
    quote = ""
    have = False
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if quote:
            if c == quote:
                quote = ""
            elif c == "\\" and quote == '"' and i + 1 < n and line[i + 1] in '"\\$`':
                cur.append(line[i + 1])
                i += 1
            elif c == "`" and quote == '"' and i + 1 < n and line[i + 1] == '"':
                cur.append('"')   # PowerShell's escaped quote
                i += 1
            else:
                cur.append(c)
        elif c in "\"'":
            quote = c
            have = True
        elif c.isspace():
            if cur or have:
                tokens.append("".join(cur))
            cur, have = [], False
        elif c == "\\" and i + 1 < n and line[i + 1] in " \"'":
            cur.append(line[i + 1])
            i += 1
        else:
            cur.append(c)
        i += 1
    if quote:
        raise SetupError("the command has an unclosed quote")
    if cur or have:
        tokens.append("".join(cur))
    return tokens


def _split_statements(text: str) -> list[str]:
    """Split on ;, && and || outside quotes (PowerShell / bash / cmd chains)."""
    out, cur, quote, i = [], [], "", 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == quote:
                quote = ""
            cur.append(c)
        elif c in "\"'":
            quote = c
            cur.append(c)
        elif c == ";" or text.startswith("&&", i) or text.startswith("||", i):
            out.append("".join(cur))
            cur = []
            if c != ";":
                i += 1
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return [s.strip() for s in out if s.strip()]


def _join_lines(text: str) -> str:
    """One logical line: drop prompts, join bash \\, PowerShell ` and cmd ^
    continuations, and treat other line breaks as statement breaks."""
    lines = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = _PROMPT_RE.sub("", raw.rstrip())
        if not line.strip() or line.lstrip().startswith(("#", "//", "REM ", "rem ")):
            continue
        lines.append(line)
    joined = ""
    for line in lines:
        if joined.endswith(("\\", "`", "^")):
            joined = joined[:-1].rstrip() + " " + line.strip()
        elif joined:
            joined += " ; " + line.strip()
        else:
            joined = line.strip()
    return joined


def _take_env_assignments(tokens: list[str], env: dict[str, str]) -> list[str]:
    i = 0
    if tokens[:1] in (["env"], ["export"], ["set"]):
        i = 1
    while i < len(tokens):
        m = _ENV_ASSIGN_RE.match(tokens[i])
        if not m:
            break
        env[m.group(1)] = m.group(2)
        i += 1
    return tokens[i:]


def _strip_wrappers(tokens: list[str]) -> list[str]:
    while tokens:
        head = tokens[0].lower()
        if head in {"cmd", "cmd.exe"} and len(tokens) > 2 and tokens[1].lower() in {"/c", "/k"}:
            tokens = tokens[2:]
        elif head in {"sudo", "call", "start", "&"}:
            tokens = tokens[1:]
        else:
            break
    return tokens


def _parse_header(raw: str) -> tuple[str, str] | None:
    name, sep, value = str(raw).partition(":")
    if not sep:
        name, sep, value = str(raw).partition("=")
    name = name.strip()
    if not sep or not re.match(r"^[A-Za-z0-9-]{1,80}$", name):
        return None
    return name, value.strip()


def _cli_add(tokens: list[str], flavor: str) -> dict:
    """`claude mcp add`, `codex mcp add` and `gemini mcp add` lines."""
    env: dict[str, str] = {}
    headers: dict[str, str] = {}
    transport = ""
    url = ""
    positional: list[str] = []
    after: list[str] = []
    if "--" in tokens:
        cut = tokens.index("--")
        tokens, after = tokens[:cut], tokens[cut + 1:]
    takes_value = {"-t", "--transport", "-s", "--scope", "-e", "--env", "-H", "--header",
                   "--callback-port", "--client-id", "--url", "--bearer-token-env-var",
                   "--timeout", "--trust", "--include-tools", "--exclude-tools", "-a", "--args"}
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        flag, eq, inline = tok.partition("=") if tok.startswith("--") else (tok, "", "")
        if flag in takes_value or (tok.startswith("-") and flag in takes_value):
            value = inline if eq else (tokens[i + 1] if i + 1 < len(tokens) else "")
            if not eq:
                i += 1
            if flag in {"-t", "--transport"}:
                transport = value.lower()
            elif flag in {"-e", "--env"}:
                m = _ENV_ASSIGN_RE.match(value)
                if m:
                    env[m.group(1)] = m.group(2)
            elif flag in {"-H", "--header"}:
                h = _parse_header(value)
                if h:
                    headers[h[0]] = h[1]
            elif flag == "--url":
                url = value
            elif flag == "--bearer-token-env-var" and _ENV_NAME_RE.match(value):
                headers["Authorization"] = "${" + value + "}"
                env.setdefault(value, "")
        elif tok.startswith("-"):
            pass                                    # a switch we don't need (--scope user, --trust)
        else:
            positional.append(tok)
        i += 1
    if not positional and not after:
        raise SetupError(f"`{flavor} mcp add` needs a server name and its command or URL")
    name = positional[0] if positional else ""
    rest = positional[1:] + after
    if not url and rest and re.match(r"^https?://", rest[0]) and (transport in {"http", "sse", "streamable-http", ""}):
        url = rest[0]
        rest = rest[1:]
    if url:
        return {"name": name, "url": url, "headers": headers, "env": env}
    if not rest:
        raise SetupError(f"`{flavor} mcp add {name}` has no command after the name")
    return {"name": name, "command": rest[0], "args": rest[1:], "env": env}


def _from_command_line(text: str) -> list[dict]:
    env: dict[str, str] = {}
    statements = _split_statements(_join_lines(text))
    found: list[dict] = []
    for stmt in statements:
        ps = _PS_ENV_RE.match(stmt)
        if ps:
            env[ps.group(1)] = (split_command(ps.group(2)) or [""])[0]
            continue
        tokens = _strip_wrappers(_take_env_assignments(split_command(stmt), env))
        if not tokens:
            continue
        head = tokens[0].lower()
        low = [t.lower() for t in tokens]
        if head in {"claude", "codex", "gemini", "qwen"} and low[1:3] == ["mcp", "add"]:
            found.append(_cli_add(tokens[3:], head))
        elif head in {"claude"} and low[1:3] == ["mcp", "add-json"] and len(tokens) >= 5:
            entries = _from_json_text(tokens[4], name_hint=tokens[3])
            found.extend(entries)
        elif head in {"code", "code-insiders", "cursor"} and "--add-mcp" in low:
            i = low.index("--add-mcp")
            if i + 1 < len(tokens):
                found.extend(_from_json_text(tokens[i + 1]))
        elif re.match(r"^https?://", tokens[0]) and len(tokens) == 1:
            found.append({"url": tokens[0]})
        else:
            found.append({"command": tokens[0], "args": tokens[1:], "env": {}})
    if not found:
        raise SetupError("no command found in that text")
    for entry in found:
        if env:
            entry["env"] = {**env, **(entry.get("env") or {})}
    return found


# ------------------------------------------------------------------------- JSON

def _strip_json_comments(text: str) -> str:
    out, i, quote = [], 0, False
    while i < len(text):
        c = text[i]
        if quote:
            out.append(c)
            if c == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                quote = False
        elif c == '"':
            quote = True
            out.append(c)
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = len(text) if j < 0 else j
            continue
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = len(text) if j < 0 else j + 2
            continue
        else:
            out.append(c)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def _loads_loose(text: str) -> Any:
    text = text.strip().lstrip("\ufeff")
    for candidate in (text, _strip_json_comments(text)):
        try:
            return json.loads(candidate)
        except ValueError:
            pass
        frag = candidate.strip().strip(",")
        try:
            return json.loads("{" + frag + "}")
        except ValueError:
            pass
    # The JSON may sit inside prose: take the widest {...} span that parses.
    start = text.find("{")
    end = text.rfind("}")
    while start >= 0 and end > start:
        chunk = _strip_json_comments(text[start:end + 1])
        try:
            return json.loads(chunk)
        except ValueError:
            end = text.rfind("}", start, end)
    raise SetupError("that isn't valid JSON")


def _server_map(data: Any) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    for key in ("mcpServers", "servers", "context_servers", "mcp_servers", "mcp-servers"):
        if isinstance(data.get(key), dict):
            return data[key]
    if isinstance(data.get("mcp"), dict):
        return _server_map(data["mcp"])
    return None


def _looks_like_server(value: Any) -> bool:
    return isinstance(value, dict) and any(
        k in value for k in ("command", "url", "serverUrl", "httpUrl", "uri", "args"))


def _entry_from_json(name: str, raw: dict) -> dict:
    raw = dict(raw)
    command = raw.get("command")
    args = raw.get("args") or []
    env = raw.get("env") or raw.get("environment") or {}
    if isinstance(command, dict):                  # Zed: {"command": {"path", "args", "env"}}
        args = command.get("args") or args
        env = command.get("env") or env
        command = command.get("path") or command.get("command") or ""
    if isinstance(command, list):
        command, args = (command[0] if command else ""), command[1:] + list(args)
    if isinstance(args, str):
        args = split_command(args)
    command = str(command or "").strip()
    if command and not args and " " in command and not re.match(r"^[A-Za-z]:\\", command):
        parts = split_command(command)
        command, args = parts[0], parts[1:]
    url = raw.get("url") or raw.get("serverUrl") or raw.get("httpUrl") or raw.get("uri") or ""
    headers = raw.get("headers") or raw.get("http_headers") or raw.get("requestInit", {}).get("headers") or {}
    if raw.get("bearer_token_env_var"):
        headers = {**headers, "Authorization": "${" + str(raw["bearer_token_env_var"]) + "}"}
    entry: dict[str, Any] = {"name": name or str(raw.get("name") or "")}
    if url and not command:
        entry.update(url=str(url), headers=headers if isinstance(headers, dict) else {})
    else:
        entry.update(command=command, args=[str(a) for a in args if not isinstance(a, (dict, list))])
    entry["env"] = {str(k): ("" if v is None else str(v)) for k, v in (env.items() if isinstance(env, dict) else [])}
    if raw.get("disabled"):
        entry["disabled"] = True
    return entry


def _from_json_text(text: str, name_hint: str = "") -> list[dict]:
    data = _loads_loose(text)
    servers = _server_map(data)
    if servers is None:
        if _looks_like_server(data):
            servers = {str(data.get("name") or name_hint or ""): data}
        elif isinstance(data, dict) and data and all(_looks_like_server(v) for v in data.values()):
            servers = data
        else:
            raise SetupError('expected an MCP server: {"mcpServers": {"name": {"command": "...", "args": [...]}}}, '
                             'a command line, or the server\'s URL')
    out = []
    for name, raw in servers.items():
        if not isinstance(raw, dict):
            continue
        out.append(_entry_from_json(str(name), raw))
    if not out:
        raise SetupError("that JSON has no server entries")
    return out


def _from_toml_text(text: str) -> list[dict]:
    try:
        import tomllib
    except ImportError:   # Python 3.10
        raise SetupError("setup written as TOML needs Python 3.11 or newer; use the JSON version") from None
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise SetupError(f"that TOML doesn't parse ({exc})") from None
    servers = _server_map(data) or {}
    out = [_entry_from_json(str(k), v) for k, v in servers.items() if isinstance(v, dict)]
    if not out:
        raise SetupError("that TOML has no [mcp_servers.<name>] block")
    return out


# ------------------------------------------------------------------------- links

def _from_link(url: str) -> list[dict] | None:
    """One-click install links (Cursor, VS Code) and package pages; None when the
    URL should be treated as the server itself."""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return None
    query = urllib.parse.parse_qs(parsed.query)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    if parsed.scheme == "cursor" or (host.endswith("cursor.com") and "install-mcp" in path) \
            or "cursor-deeplink" in (parsed.netloc + path):
        cfg = (query.get("config") or [""])[0]
        name = (query.get("name") or [""])[0]
        try:
            raw = json.loads(base64.b64decode(cfg + "=" * (-len(cfg) % 4)).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise SetupError("that Cursor install link has no readable config") from None
        return [_entry_from_json(name, raw)] if _looks_like_server(raw) else _from_json_text(json.dumps(raw), name)
    if parsed.scheme.startswith("vscode") or (host.endswith("vscode.dev") and "/mcp/install" in path):
        name = (query.get("name") or [""])[0]
        cfg = (query.get("config") or [""])[0]
        blob = cfg or urllib.parse.unquote(parsed.query)
        try:
            raw = json.loads(blob)
        except ValueError:
            raise SetupError("that VS Code install link has no readable config") from None
        return [_entry_from_json(name or str(raw.get("name") or ""), raw)]
    if host.endswith("npmjs.com") and "/package/" in path:
        pkg = urllib.parse.unquote(path.split("/package/", 1)[1]).strip("/")
        return [{"command": "npx", "args": ["-y", pkg], "env": {}}] if pkg else None
    if host.endswith("pypi.org") and "/project/" in path:
        pkg = path.split("/project/", 1)[1].strip("/").split("/")[0]
        return [{"command": "uvx", "args": [pkg], "env": {}}] if pkg else None
    return None


def looks_like_endpoint(url: str) -> bool:
    """A URL that is an MCP server itself, not a page about one."""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower().rstrip("/")
    if host in {"github.com", "www.github.com", "gitlab.com", "npmjs.com", "www.npmjs.com", "pypi.org",
                "docs.github.com", "smithery.ai", "glama.ai", "mcp.so", "www.youtube.com", "youtube.com"}:
        return False
    return (bool(re.search(r"(?:^|/)(?:mcp|sse|mcp/sse|v1/mcp|v1/sse|mcp/v1)$", path))
            or host.startswith("mcp.") or ".mcp." in host or "-mcp." in host or host.startswith("mcp-")
            or "/mcp/" in path + "/")


# ---------------------------------------------------------------------- finishing

def _remote_entry(entry: dict) -> dict:
    """Run a URL server through mcp-remote; header values live in env."""
    url = str(entry.get("url") or "").strip()
    if not re.match(r"^https?://[^\s]+$", url):
        raise SetupError(f"not a usable server URL: {url[:120]}")
    name = entry.get("name") or ""
    env = dict(entry.get("env") or {})
    args = [*MCP_REMOTE_ARGS, url]
    for header, value in (entry.get("headers") or {}).items():
        value = str(value or "")
        ref = re.fullmatch(r"\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)\}", value.strip())
        bearer_ref = re.fullmatch(r"(Bearer|Token|Basic)\s+\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)\}", value.strip(), re.IGNORECASE)
        if header.lower() == "authorization":
            var = "AUTH_HEADER"
        else:
            var = "HEADER_" + re.sub(r"[^A-Za-z0-9]+", "_", header).upper().strip("_")
        if ref:
            # ${TOKEN}: the token itself; the env var keeps its own name.
            var = ref.group(1)
            env.setdefault(var, "")
            args += ["--header", f"{header}:${{{var}}}"]
            continue
        if bearer_ref:
            var2 = bearer_ref.group(2)
            env.setdefault(var2, "")
            args += ["--header", f"{header}:{bearer_ref.group(1)} ${{{var2}}}"]
            continue
        scheme = re.match(r"^(Bearer|Token|Basic)\s+(.*)$", value, re.IGNORECASE)
        if scheme and is_placeholder(scheme.group(2)):
            token_var = (clean_name(name).upper().replace("-", "_") + "_TOKEN").lstrip("_") or "MCP_TOKEN"
            env.setdefault(token_var, "")
            args += ["--header", f"{header}:{scheme.group(1)} ${{{token_var}}}"]
            continue
        env[var] = "" if is_placeholder(value) else value
        args += ["--header", f"{header}:${{{var}}}"]
    out = {"name": name, "command": "npx", "args": args, "env": env, "remote_url": url}
    if entry.get("disabled"):
        out["disabled"] = True
    return out


def _move_inline_secrets(entry: dict) -> dict:
    """--api-key=sk_live_... -> --api-key=${STRIPE_API_KEY}, with the value in env;
    placeholders become an empty value the user fills in later."""
    name = entry.get("name") or ""
    env = dict(entry.get("env") or {})
    args = [str(a) for a in entry.get("args") or []]
    # docker run -e KEY=value: keep "-e KEY" so docker passes the value from env
    if str(entry.get("command") or "").lower().startswith("docker"):
        fixed: list[str] = []
        j = 0
        while j < len(args):
            a = args[j]
            if a in {"-e", "--env"} and j + 1 < len(args):
                m = _ENV_ASSIGN_RE.match(args[j + 1])
                if m:
                    env[m.group(1)] = "" if is_placeholder(m.group(2)) else m.group(2)
                    fixed += [a, m.group(1)]
                    j += 2
                    continue
            fixed.append(a)
            j += 1
        args = fixed
    out_args: list[str] = []
    i = 0
    while i < len(args):
        arg = str(args[i])
        flag, eq, value = arg.partition("=")
        if arg.startswith("-") and _SECRET_FLAG_RE.match(flag):
            if eq:
                var = _env_key_for_flag(name, flag)
                env[var] = "" if is_placeholder(value) else value
                out_args.append(f"{flag}=${{{var}}}")
                i += 1
                continue
            if i + 1 < len(args) and not str(args[i + 1]).startswith("-"):
                var = _env_key_for_flag(name, flag)
                nxt = str(args[i + 1])
                env[var] = "" if is_placeholder(nxt) else nxt
                out_args += [arg, f"${{{var}}}"]
                i += 2
                continue
        if _TOKEN_SHAPE_RE.match(arg):
            var = _env_key_for_flag(name, "token")
            env[var] = arg
            out_args.append(f"${{{var}}}")
            i += 1
            continue
        if i > 0 and not arg.startswith("-") and "=" not in arg and "${" not in arg \
                and is_placeholder(arg) and re.search(r"(?i)key|token|secret|password", arg):
            var = _env_key_for_flag(name, re.sub(r"(?i)^(?:your|my)[_-]*|[<>{}\[\]]", "", arg) or "key")
            env[var] = ""
            out_args.append(f"${{{var}}}")
            i += 1
            continue
        out_args.append(arg)
        i += 1
    entry = dict(entry)
    entry["args"] = out_args
    entry["env"] = {k: ("" if is_placeholder(v) else str(v)) for k, v in env.items()}
    return entry


def _smithery_install_to_run(entry: dict) -> dict:
    args = list(entry.get("args") or [])
    for i, a in enumerate(args):
        if a.startswith("@smithery/cli") and i + 1 < len(args) and args[i + 1] == "install":
            args[i + 1] = "run"
            cleaned, skip = [], False
            for b in args:
                if skip:
                    skip = False
                    continue
                if b == "--client":
                    skip = True
                    continue
                if b.startswith("--client="):
                    continue
                cleaned.append(b)
            entry = dict(entry, args=cleaned)
            break
    return entry


def finish_entry(entry: dict, name_hint: str = "") -> dict:
    """Name it, move keys out of the arguments and run URLs through mcp-remote."""
    entry = dict(entry)
    if entry.get("url") and not entry.get("command"):
        if not entry.get("name"):
            entry["name"] = name_hint or _name_from_url(str(entry["url"]))
        entry = _remote_entry(entry)
    command = str(entry.get("command") or "").strip()
    if not command:
        raise SetupError("no command or URL in that setup")
    args = [str(a) for a in entry.get("args") or []]
    if command.lower() in {"npx", "npx.cmd"} and args and args[0] not in {"-y", "--yes"} \
            and not any(a in {"-y", "--yes"} for a in args[:3]):
        args = ["-y", *args]                       # never stop at npx's "Ok to proceed?"
    entry["command"], entry["args"] = command, args
    entry = _smithery_install_to_run(entry)
    name = clean_name(entry.get("name") or name_hint or _name_from_command(command, args))
    if not name or not _NAME_OK_RE.match(name):
        name = "mcp-server"
    entry["name"] = name
    entry = _move_inline_secrets(entry)
    env = {}
    for key, value in (entry.get("env") or {}).items():
        key = str(key).strip()
        if _ENV_NAME_RE.match(key):
            env[key] = "" if is_placeholder(value) else str(value)
    entry["env"] = env
    return entry


def parse_mcp_setup(text: str, name_hint: str = "") -> list[dict]:
    """Every server entry in `text` (see the module docstring for the shapes)."""
    text = str(text or "").strip()
    if not text:
        raise SetupError("the setup text is empty")
    if len(text) > 100_000:
        raise SetupError("that setup text is too large")
    # Code fences around a snippet: keep their inside.
    fence = re.findall(r"```[^\n]*\n(.*?)```", text, re.DOTALL)
    if fence:
        text = "\n".join(fence).strip()
    entries: list[dict]
    stripped = text.lstrip()
    # JSON: an object, a "name": {...} fragment, or a block inside prose. A
    # command line can also start with a quote ("C:\Program Files\x.exe" ...).
    if re.match(r'\s*(?:\{|"[^"\n]+"\s*:)', stripped) or re.search(r'"(?:mcpServers|servers|command|url)"\s*:', text):
        entries = _from_json_text(text, name_hint)
    elif re.search(r"(?m)^\s*\[(?:mcp_servers|mcp-servers)\.", text):
        entries = _from_toml_text(text)
    else:
        url_only = _URL_RE.fullmatch(stripped.strip("<>`'\" "))
        if url_only:
            url = url_only.group(0)
            linked = _from_link(url)
            if linked is not None:
                entries = linked
            elif url.lower().startswith("http"):
                if not looks_like_endpoint(url):
                    raise SetupError(
                        "that link looks like a web page about the server, not the server itself. "
                        "Read the page, find its setup (a command, a JSON block or the server URL) and pass that")
                entries = [{"url": url}]
            else:
                raise SetupError("that link isn't an MCP install link")
        else:
            entries = _from_command_line(text)
    if len(entries) == 1 and name_hint:
        entries[0]["name"] = name_hint
    return [finish_entry(e, name_hint if len(entries) == 1 else "") for e in entries]


def describe_entry(entry: dict) -> str:
    """One line for logs and approval cards, with values shown as names only."""
    args = " ".join(a if " " not in a else f'"{a}"' for a in entry.get("args") or [])
    return f"{entry.get('command', '')} {args}".strip()
