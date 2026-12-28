# SPDX-License-Identifier: AGPL-3.0-only
"""Reading a server's command line: what it shares, from which folder, and whether a
command starts one at all. Used by the Security overview; text in, plain facts out.
"""
from __future__ import annotations

import ntpath
import os
import re


# Servers that hand out a folder as it is.
_FILE_SERVER_RE = re.compile(
    r"-m\s*[\"',\s]*(?:http\.server|simplehttpserver)\b"
    r"|\b(?:npx|bunx|pnpx|pnpm\s+dlx|yarn\s+dlx)\b[^\n;|&]*?\s(?:http-server|serve|live-server|servor)\b"
    r"|(?:^|[\\/\s\"'])(?:http-server|live-server|servor|miniserve|dufs|webfsd)(?:\.(?:cmd|exe|js|ps1))?(?=$|[\s\"',])"
    r"|(?:^|[;|&\n]\s*)serve(?:\.cmd)?\s+(?:-|\.|[\w:\\/])"
    r"|[\\/]node_modules[\\/](?:http-server|serve|live-server|servor)[\\/]"
    r"|\bcaddy(?:\.exe)?\s+file-server\b|\bruby\b[^\n;|]*\s-run\b[^\n;|]*\bhttpd\b"
    r"|\bphp(?:\.exe)?\s+[^\n;|]*-S\s", re.IGNORECASE)


# Web apps while they are being built.
_APP_SERVER_RE = re.compile(
    r"\b(?:npm|pnpm|yarn|bun)(?:\.cmd|\.exe)?\s+(?:run\s+)?(?:dev|start|serve|preview)\b"
    r"|(?:^|[\\/;|&\n(]\s*|(?:\b(?:npx|bunx|pnpx|exec|run|dlx)|\bpy(?:thon)?[\w.]*[\"']?\s[^\n;|]{0,60}?-m|-filepath|-argumentlist)[\s\"',]+)"
    r"(?:vite|webpack-dev-server|next|nuxt|astro|ng|parcel|storybook|expo|uvicorn|gunicorn|"
    r"hypercorn|waitress-serve|flask|streamlit|gradio|jupyter(?:-lab|-notebook)?|mkdocs|hugo)(?:\.(?:cmd|exe|js))?"
    r"(?=$|[\s\"',])"
    r"|\bmanage\.py\b[\s\"',]+runserver\b|\bdotnet\s+(?:run|watch)\b|\bcargo\s+run\b|\bgo\s+run\b",
    re.IGNORECASE)


# Programs that give this PC an address on the internet.
_TUNNEL_NAMES = {"ngrok", "cloudflared", "frpc", "bore", "localtunnel", "lt", "zrok", "loophole", "pagekite"}
_TUNNEL_CMD_RE = re.compile(
    r"\bngrok(?:\.exe)?\s+(?:http|tcp|tls|start)\b|\bcloudflared(?:\.exe)?\s+[^\n;|]*\btunnel\b"
    r"|\b(?:npx\s+)?(?:localtunnel|lt)\s+[^\n;|]*--port\b|\btailscale(?:\.exe)?\s+funnel\b"
    r"|\bssh(?:\.exe)?\s+[^\n;|]*-(?:[a-z]*R)\s*\S+:\S+", re.IGNORECASE)


_FOLDER_FLAG_RE = re.compile(
    r"(?:--directory|--root|--dir|-WorkingDirectory|(?<![\w-])-d(?=[\s\"',=])|(?<![\w-])-t(?=[\s\"',=]))"
    r"[\s\"',=]+(\"[^\"\n]+\"|'[^'\n]+'|[^\s\"',;|]+)", re.IGNORECASE)
_PORT_FLAG_RE = re.compile(
    r"(?:--port|--http-port|--server\.port|(?<![\w-])-p|(?<![\w-])-l|-S)[\s\"',=]+(?:[\w.\[\]:*-]*:)?(\d{2,5})\b"
    r"|http\.server[\s\"',]+(\d{2,5})\b|runserver[\s\"',]+(?:[\w.\[\]:*-]*:)?(\d{2,5})\b"
    r"|\bhttps?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0):(\d{2,5})\b", re.IGNORECASE)
_BARE_PATH_RE = re.compile(r"\"([^\"\n]+)\"|'([^'\n]+)'|(\S+)")


def server_kind(command: str) -> str:
    """"files" (hands out a folder), "app" (a web app being built), "tunnel" (a way in
    from the internet) or "" when the command doesn't start a server we know."""
    text = str(command or "")
    if _TUNNEL_CMD_RE.search(text):
        return "tunnel"
    if _FILE_SERVER_RE.search(text):
        return "files"
    return "app" if _APP_SERVER_RE.search(text) else ""


def is_tunnel(name: str, command: str = "") -> bool:
    stem = re.sub(r"\.exe$", "", str(name or "").strip().lower())
    if stem == "lt":                                   # too short to go by the name alone
        return bool(_TUNNEL_CMD_RE.search(command or ""))
    return stem in _TUNNEL_NAMES or bool(_TUNNEL_CMD_RE.search(command or ""))


def command_port(command: str) -> int:
    """The port named in a server's command, or 0."""
    m = _PORT_FLAG_RE.search(str(command or ""))
    if m:
        return int(next(g for g in m.groups() if g))
    return 8000 if re.search(r"http\.server(?![\s\"',]+\d)", str(command or ""), re.IGNORECASE) else 0


def served_folder(command: str, cwd: str = "") -> str:
    """The folder a file server shares: the one it was given, else the one it runs in."""
    text = str(command or "")
    m = _FOLDER_FLAG_RE.search(text)
    named = m.group(1).strip("\"'") if m else ""
    if not named and not re.search(r"http\.server|simplehttpserver", text, re.IGNORECASE):
        # http-server ./dist, serve "C:\site": the first plain word after the program
        program = (r"node_modules[\\/].*?\.[cm]?js[\"']?(?=\s|$)" if re.search(r"node_modules[\\/]", text, re.IGNORECASE)
                   else r"(?:http-server|live-server|servor|miniserve|dufs|serve)(?:\.(?:cmd|exe|js|ps1))?[\"']?")
        tail = re.split(program, text, maxsplit=1, flags=re.IGNORECASE)
        skip = False
        for hit in _BARE_PATH_RE.finditer(tail[1] if len(tail) > 1 else ""):
            word = next(g for g in hit.groups() if g is not None)
            if skip or word.startswith("-"):
                skip = word.startswith("-") and "=" not in word and word.lower() in {"-p", "-l", "-a", "--port", "--listen"}
                continue
            if not word.isdigit():
                named = word
            break
    if not named:
        return cwd or ""
    if ntpath.isabs(named) or os.path.isabs(named) or re.match(r"^[a-z]:", named, re.IGNORECASE):
        return os.path.normpath(named)
    return os.path.normpath(os.path.join(cwd, named)) if cwd else ""


def folder_reach(folder: str, personal: dict[str, str], own_data: str = "") -> tuple[str, str]:
    """(what the folder is called, why sharing it would matter). `personal` maps the
    normalized personal folders of this PC to their names; the second value is "" for
    an ordinary project folder."""
    if not folder:
        return "a folder", ""
    norm = os.path.normcase(os.path.normpath(folder))
    name = ntpath.basename(folder.rstrip("\\/")) or folder
    drive, rest = ntpath.splitdrive(norm)
    if norm == "/" or (drive and rest in ("", "\\", "/")):
        return (f"the whole {drive.upper()} drive" if drive else "the whole disk"), "The share includes the entire drive."
    if norm in personal:
        return f"your whole {personal[norm]}", "The folder may contain private files."
    if own_data:
        data = os.path.normcase(os.path.normpath(own_data))
        if data == norm or data.startswith(norm.rstrip("\\/") + os.sep):
            return f"the folder {name}", "The folder contains Accuretta's API keys."
    try:
        inside = {entry.lower() for entry in os.listdir(folder)[:2000]}
    except OSError:
        inside = set()
    secret = next((n for n in (".env", ".ssh", ".aws", "id_rsa", "id_ed25519", "credentials.json", "secrets.json")
                   if n in inside), "") or next(
        (n for n in sorted(inside) if n.endswith((".pem", ".key", ".pfx", ".p12", ".kdbx"))), "")
    return f"the folder {name}", f"The folder contains {secret}, which may include keys or passwords." if secret else ""
