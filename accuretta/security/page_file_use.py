# SPDX-License-Identifier: AGPL-3.0-only
"""Does a command only read a file, or could it run it?

The web guard asks before a file written from web page text is run. A command that merely
measures such a file, searches it or checks its syntax is not that. Only words known to
read count here: anything else in the command, and the guard asks as before.
"""
from __future__ import annotations

import re

from accuretta.security.shell_text import _shell_code_view


_READ_WORDS = {
    "get-content", "gc", "cat", "type", "get-item", "gi", "get-itemproperty", "get-childitem", "gci",
    "ls", "dir", "test-path", "resolve-path", "split-path", "join-path", "select-string", "sls",
    "findstr", "measure-object", "measure", "select-object", "select", "where-object", "where", "?",
    "foreach-object", "%", "sort-object", "sort", "group-object", "group", "format-table", "ft",
    "format-list", "fl", "out-string", "out-null", "write-output", "write-host", "echo",
    "get-filehash", "compare-object", "compare", "diff", "get-date", "start-sleep", "sleep",
    "convertfrom-json", "convertto-json"}

# These put the text somewhere else: the new file then counts as page text too.
_COPY_WORDS = {"set-content", "add-content", "ac", "out-file", "tee-object", "tee", "copy-item", "cp",
               "copy", "cpi", "move-item", "mv", "move", "mi", "rename-item", "ren", "rni"}

_POSIX_READ_WORDS = {"cat", "head", "tail", "wc", "grep", "ls", "stat", "file", "diff", "cmp", "echo",
                     "printf", "sort", "uniq", "cut", "nl", "sha256sum", "shasum", "md5", "md5sum",
                     "test", "[", "true"}
_POSIX_COPY_WORDS = {"cp", "mv", "tee"}

_GIT_READS = {"status", "diff", "log", "show", "add", "blame"}

_KEYWORDS = {"if", "elseif", "else", "foreach", "for", "while", "do", "until", "try", "catch", "finally",
             "return", "break", "continue", "begin", "process", "end", "exit", "throw"}

# .NET calls that only read or calculate; writing or starting something is not on the list.
_STATIC_CALL_RE = re.compile(r"\[([\w.]+)\]\s*::\s*(\w+)")
_STATIC_FILE_RE = re.compile(r"(?:read\w*|exists|get\w*)$", re.IGNORECASE)
_STATIC_PLAIN = {"io.path", "math", "string", "char", "int", "datetime", "convert", "regex",
                 "text.regularexpressions.regex", "text.encoding", "environment", "guid", "timespan",
                 "stringcomparison", "stringsplitoptions"}
_RUN_METHOD_RE = re.compile(
    r"\.\s*(?:invoke\w*|start(?!swith\b)\w*|exec\w*|shellexecute|run\w*|create\w*|open\w*)\s*\("
    r"|\.\s*[\"$]", re.IGNORECASE)

_CALL_OPERATOR_RE = re.compile(r"(?<![>&])&(?!&)")
_FILE_NAME_RE = re.compile(r"[^\\/:*?\"<>|\r\n]{1,120}\.[A-Za-z0-9]{1,6}$")


def _string_end(cmd: str, i: int, subs: list[tuple[int, int]] | None = None) -> int:
    """Index just past the PowerShell string that starts at `i`, or -1. The
    bodies of its own $(...) go into `subs`; they may hold strings of their own."""
    quote, i = cmd[i], i + 1
    while i < len(cmd):
        if quote == '"' and cmd[i] == "`":
            i += 2
        elif quote == '"' and cmd.startswith("$(", i):
            start, depth, i = i, 1, i + 2
            while i < len(cmd) and depth:
                if cmd[i] in "'\"":
                    i = _string_end(cmd, i)
                    if i < 0:
                        return -1
                    continue
                if cmd[i] == "`":
                    i += 1
                depth += {"(": 1, ")": -1}.get(cmd[i:i + 1], 0)
                i += 1
            if depth:
                return -1
            if subs is not None:
                subs.append((start, i))
        elif cmd[i] == quote:
            if cmd[i + 1:i + 2] != quote:
                return i + 1
            i += 2
        else:
            i += 1
    return -1


def _lift_nested(cmd: str) -> str:
    """"lines: $(($c -split "x").Count)": code inside a string with strings of its
    own. Put it behind the string, where the reader below sees it as the code it is."""
    if re.search(r"@['\"]|<#|(?:^|\s)#", cmd):
        return cmd                              # here-strings and comments: read as they are
    out, i = [], 0
    while i < len(cmd):
        if cmd[i] == "`":
            out.append(cmd[i:i + 2])
            i += 2
        elif cmd[i] in "'\"":
            subs: list[tuple[int, int]] = []
            end = _string_end(cmd, i, subs)
            if end < 0:
                return cmd
            pos, moved = i, []
            for a, b in subs:
                out.append(cmd[pos:a])
                moved.append(f" ( {_lift_nested(cmd[a + 2:b - 1])} ) ")
                pos = b
            out.append(cmd[pos:end])
            out += moved
            i = end
        else:
            out.append(cmd[i])
            i += 1
    return "".join(out)


def _last_part(text: str) -> str:
    return re.split(r"[\\/]", text.strip())[-1]


class _Use:
    def __init__(self, cmd: str, posix: bool):
        self.posix = posix
        self.code, self.lits = _shell_code_view(cmd if posix else _lift_nested(cmd), posix)
        self.written: list[str] = []
        # $out = "C:\...\page.mjs": the one simple way a path is named first.
        self.names = {m.group(1).lower(): self.lits[int(m.group(2))] for m in re.finditer(
            r"\$(\w+)\s*=\s*\"(\d+)\"\s*(?=[;\r\n]|$)", self.code)}

    def text(self, token: str) -> str | None:
        """What a word says, or None for one that isn't known."""
        m = re.fullmatch(r'"(\d+)"', token)
        if m:
            return self.lits[int(m.group(1))]
        if token.startswith("$"):
            return self.names.get(token[1:].lower())
        return None if "$" in token else token

    def _writes(self, tokens: list[str]) -> bool:
        """Note the files these words name as page text; False when one can't be told."""
        found = 0
        skip = False
        for t in tokens:
            if skip:
                skip = False
                continue
            low = t.lower()
            if low.startswith("-") and len(low) > 1:
                skip = low in ("-value", "-encoding", "-filter", "-erroraction", "-ea", "-inputobject", "-width")
                continue
            for part in t.split(","):
                if not part:
                    continue
                said = self.text(part)
                if said is None or "$" in _last_part(said):
                    return False
                if _FILE_NAME_RE.fullmatch(_last_part(said)):
                    self.written.append(_last_part(said).lower())
                    found += 1
        return found > 0

    def _command(self, name: str, args: list[str]) -> bool:
        if name in ("foreach-object", "%", "where-object", "where", "?") and any(
                a.startswith("$") for a in args):
            return False                        # a script block kept in a variable
        if name in (_POSIX_READ_WORDS if self.posix else _READ_WORDS):
            return True
        if name in (_POSIX_COPY_WORDS if self.posix else _COPY_WORDS):
            return self._writes(args)
        low = [a.lower() for a in args]
        if name == "node":
            return len(args) == 2 and low[0] in ("--check", "-c")
        if name in ("python", "python3", "py"):
            return low[:2] in (["-m", "py_compile"], ["-m", "json.tool"])
        if name == "git":
            return bool(low) and low[0] in _GIT_READS and "--ext-diff" not in low
        if name == "curl":
            # Asking a server for the page; saving it elsewhere is not reading.
            for a, following in zip(args, [*args[1:], ""]):
                if a in ("-o", "--output") and following.lower() not in ("nul", "$null", "/dev/null"):
                    return False
                if re.match(r"-[a-zA-Z]*O|--remote-name|-K|--config|-o.", a):
                    return False
            return True
        return False

    def _chunk(self, chunk: str, depth: int = 0) -> bool:
        """One simple command, or a piece of an expression."""
        chunk = chunk.strip()
        if not chunk or depth > 8:
            return not chunk
        redirect = re.search(r"[\d*]?>>?\s*(\S+)", chunk)
        if redirect:
            target = redirect.group(1)
            if (target.lower() not in ("$null", "nul", "/dev/null", "&1", "&2")
                    and not self._writes([target])):
                return False
            chunk = (chunk[:redirect.start()] + " " + chunk[redirect.end():]).strip()
            return self._chunk(chunk, depth + 1)
        head = chunk.split()[0]
        if not self.posix:
            if head.lower() in _KEYWORDS:
                return self._chunk(chunk[len(head):], depth + 1)
            if re.match(r"\$|\[|\"\d+\"|\d[\d.,]*$|-|,|\+|\*|/|!|=|@$|\.[A-Za-z]", head):
                # A value. What is assigned to it can be a command again.
                left, eq, right = chunk.partition("=")
                return self._chunk(right, depth + 1) if eq else True
        name = head.lower().removesuffix(".exe")
        if not re.fullmatch(r"[\w%?\[.-]+", name) or name.startswith("."):
            return False                        # a path: that starts a program
        return self._command(name, chunk.split()[1:])

    def only_reads(self) -> bool:
        code = self.code
        if _CALL_OPERATOR_RE.search(code) or re.search(r"['\"]", re.sub(r'"\d+"', "", code)):
            return False                        # `& something`, or a string that never ends
        if self.posix:
            if re.search(r"\$\(|`|<<|<\(", code) or any("$(" in s or "`" in s for s in self.lits):
                return False
        else:
            calls = _STATIC_CALL_RE.findall(code)
            if len(calls) != code.count("::"):
                return False
            for kind, method in calls:
                kind = kind.lower().removeprefix("system.")
                if not (kind in _STATIC_PLAIN or (kind == "io.file" and _STATIC_FILE_RE.match(method))):
                    return False
            if _RUN_METHOD_RE.search(code):
                return False
        return all(self._chunk(c) for c in re.split(r"\|\||&&|[;|\n{}()]", code.replace("\r", "")))


def only_reads(cmd: str, posix: bool = False) -> tuple[bool, list[str]]:
    """(True, files it copied the text to) when nothing in the command can run a
    file it names; (False, []) when anything might."""
    try:
        use = _Use(cmd or "", posix)
        ok = use.only_reads()
    except (IndexError, ValueError):
        return False, []
    return (True, use.written) if ok else (False, [])
