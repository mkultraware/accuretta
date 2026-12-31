# SPDX-License-Identifier: AGPL-3.0-only
"""A test copy of Accuretta with its own data folder.

ACCURETTA_DATA_DIR names the folder that holds the settings and chats, so a command
that mentions it counts as touching them. Setting it to an empty test folder touches
nothing: `$env:ACCURETTA_DATA_DIR='C:\\ui-data'; python bridge.py`. Such a command is
judged as if the setting were not there. Every other use still counts.
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from accuretta.security.shell_writes import assignments_of


_NAME = "accuretta_data_dir"

_NAME_RE = re.compile(_NAME, re.IGNORECASE)

# TEMP itself is set in the same text, so `$env:TEMP\\ui-data` could be any folder.
_TEMP_CHANGED_RE = re.compile(r"\$\{?env:te?mp\}?\s*=(?!=)|(?<![${])env:[\\/]?te?mp\b|\bset\s+\"?te?mp="
                              r"|[\"']te?mp[\"']\s*[\],)]", re.IGNORECASE)

_QUOTED = r"(?:\"[^\"\n]*\"|'[^'\n]*')"

_PS_END = r"(?=\s*(?:[;\n|)}]|$))"

_PY_VALUE = (rf"(?:[ru]?{_QUOTED}|(?:str\(\s*)?(?:tempfile\.)?mkdtemp\((?:\s*(?:prefix\s*=\s*)?{_QUOTED})?\s*\)\)?"
             r"|str\(\s*[a-z_]\w*\s*\)|[a-z_]\w*)")

# Each way of setting the variable. Group "value" is what it is set to.
_SETTINGS = [re.compile(p, re.IGNORECASE) for p in (
    # PowerShell: $env:X = 'C:\ui-data', = $dir, = Join-Path $env:TEMP 'ui-data'
    rf"\$(?:env:{_NAME}\b|\{{env:{_NAME}\}})\s*=\s*"
    rf"(?P<value>{_QUOTED}|\$[a-z_]\w*|join-path\s+(?:{_QUOTED}|\$env:\w+)\s+(?:{_QUOTED}|[\w.-]+)){_PS_END}",
    # PowerShell: Remove-Item Env:\X clears it again.
    rf"\bremove-item\s+(?:-path\s+)?[\"']?env:[\\/]?{_NAME}\b(?P<value>)[\"']?(?=\s*(?:[;\n|)}}]|$|-e))",
    # cmd: set X=C:\ui-data, set "X=C:\ui-data"
    rf"\bset\s+\"?{_NAME}=(?P<value>[^\"'&|;\n]*)",
    # sh: X=/tmp/ui-data python bridge.py
    rf"(?:^|(?<=[\s;&(\"'])){_NAME}=(?P<value>{_QUOTED}|[^\s\"'`;&|,)]+)(?=[\s;&)]|$)",
    # Python and JavaScript: env["X"] = "...", process.env.X = "..."
    rf"\b\w*env\w*\[\s*[\"']{_NAME}[\"']\s*\]\s*=\s*(?P<py>{_PY_VALUE})(?=[ \t]*(?:[\n;#]|$))",
    rf"\benv\.{_NAME}\s*=\s*(?P<py>{_QUOTED})(?=[ \t]*(?:[\n;/]|$))",
    # {**os.environ, "X": "..."}, dict(os.environ, X="...")
    rf"(?:[\"']{_NAME}[\"']|(?<=[\s,{{]){_NAME})\s*:\s*(?P<py>{_PY_VALUE})(?=\s*[,}}\n])",
    rf"(?<=[\s,(]){_NAME}=(?P<py>{_PY_VALUE})(?=\s*[,)])",
)]


def _is_test_folder(value: str, private_dirs: list[Path]) -> bool:
    """One full local path that neither is, holds nor lies in a private data folder."""
    path = re.sub(r"[\\/]+", lambda m: os.sep, value.strip()) if not value.startswith(("\\\\", "//")) else ""
    path = re.sub(r"^(?:\$\{?env:te?mp\}?|%te?mp%)(?=[\\/]|$)", lambda m: tempfile.gettempdir(), path,
                  flags=re.IGNORECASE)
    drive, rest = os.path.splitdrive(path)
    if not rest.startswith(os.sep) or (os.name == "nt" and not re.fullmatch(r"[a-zA-Z]:", drive)):
        return False
    if re.search(r"[$%`\"'*?:<>|{}\[\]!^]", rest):
        return False
    try:
        chosen = Path(os.path.realpath(path).lower())
        private = [Path(p.lower()) for d in private_dirs for p in (str(d), os.path.realpath(d))]
    except (OSError, ValueError):
        return False
    return not any(chosen.is_relative_to(d) or d.is_relative_to(chosen) for d in private)


def _quoted_text(value: str, python: bool) -> str:
    """The text inside a quoted value, or "" when an escape could spell another path."""
    raw = value[:1] in "rR"
    text = value.strip("rRuU")[1:-1] if value[:1] in "rRuU" else value[1:-1]
    if python and not raw:
        text = text.replace("\\\\", "/")
        if re.search(r"\\(?:x[0-9a-f]|u[0-9a-f]|N\{|[0-7]|$)", text, re.IGNORECASE):
            return ""
    return text


def _shell_value_ok(value: str, text: str, at: int, private_dirs: list[Path]) -> bool:
    value = value.strip()
    if not value:                                       # cleared, or `set X=`
        return True
    if value[0] in "\"'":
        return _is_test_folder(value[1:-1], private_dirs)
    joined = re.fullmatch(rf"join-path\s+({_QUOTED}|\$env:\w+)\s+({_QUOTED}|[\w.-]+)", value, re.IGNORECASE)
    if joined:
        return _is_test_folder("\\".join(p.strip("\"'") for p in joined.groups()), private_dirs)
    if re.fullmatch(r"\$\w+", value):                   # $dir, set once before this to one quoted path
        name = value[1:]
        found = re.search(rf"(?:^|[;\n])\s*\${name}\s*=\s*({_QUOTED}){_PS_END}", text[:at], re.IGNORECASE)
        return bool(found) and assignments_of(name, text) == 1 and _is_test_folder(found.group(1)[1:-1], private_dirs)
    return _is_test_folder(value, private_dirs)


def _code_value_ok(value: str, text: str, at: int, private_dirs: list[Path]) -> bool:
    if value[-1:] in "\"'":
        return _is_test_folder(_quoted_text(value, True), private_dirs)
    if "mkdtemp(" in value:                             # always a new, empty folder
        return True
    name = re.sub(r"^str\(\s*|\s*\)$", "", value)
    if len(re.findall(rf"(?<![\w.]){name}\s*(?:[-+*/%|&@]|//)?=(?!=)|\b(?:for|as|global|nonlocal|import)\s+{name}\b"
                      rf"|(?<![\w.]){name}\s*(?:,[^\n=]*=|:=)", text)) != 1:
        return False
    found = re.search(rf"(?:^|\n)[ \t]*{name}[ \t]*=[ \t]*([ru]?{_QUOTED}|(?:str\()?(?:tempfile\.)?mkdtemp\([^()\n]*\)\)?)"
                      r"[ \t]*(?=[\n;#]|$)", text[:at], re.IGNORECASE)
    return bool(found) and _code_value_ok(found.group(1), "", 0, private_dirs)


def without_test_data_dir(text: str, private_dirs: list[Path]) -> str:
    """`text` without the variable's name when all it does with it is point a test
    copy at its own folder; otherwise `text` unchanged. The paths stay in the text."""
    named = {m.start() for m in _NAME_RE.finditer(text or "")}
    if not named or _TEMP_CHANGED_RE.search(text):
        return text
    harmless = set()
    for pattern in _SETTINGS:
        for m in pattern.finditer(text):
            code = m.groupdict().get("py")
            ok = (_code_value_ok(code, text, m.start(), private_dirs) if code is not None
                  else _shell_value_ok(m.group("value"), text, m.start(), private_dirs))
            if ok:
                harmless.update(n for n in named if m.start() <= n < m.end())
    return _NAME_RE.sub("TEST_DATA_DIR", text) if harmless == named else text
