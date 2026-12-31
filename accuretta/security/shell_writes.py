# SPDX-License-Identifier: AGPL-3.0-only
"""Every path a PowerShell command deletes, moves or writes, when that can be known.

The rule that protects the running server used to refuse any command that named
bridge.py beside a delete or a write. This module reads which files the command really
changes. It answers only for commands it can follow completely: a name built at run
time, an alias, an evaluator or an unusual spelling gives None, and the rule then
refuses as before.

`likely_paths` is the other way round: it reads what it can and skips the rest, so a
plain `rm bridge.py` in the running folder is recognised and nothing is guessed.
"""
from __future__ import annotations

import os
import re
from accuretta.security.shell_text import _command_words
from accuretta.security.shell_text import _shell_code_view
from accuretta.security.shell_text import _shell_subexpressions
from accuretta.security.shell_paths import _soft_resolve


# Things that make the plain reading below wrong: text run as code, renamed commands,
# new drives and links, other shells, scripts and jobs (they can switch folder), .NET
# file calls, curly quotes and long dashes (PowerShell reads them as quotes and dashes).
_NOT_FOLLOWED_RE = re.compile(
    r"(?<![-\w.])(?:iex|invoke-expression|invoke-command|icm|scriptblock|powershell|pwsh|cmd|wsl|bash|new-psdrive|"
    r"subst|mklink|junction|symboliclink|hardlink|set-alias|new-alias|sal|nal|set-variable|new-variable|sv|nv|"
    r"set-item|si|clear-item|import-module|ipmo|start-job|start-threadjob|function|filter|workflow|class|param|"
    r"rename-item|rni|ren)\b|\b(?:alias|function|variable):|--%|\[(?:system\.)?io\.(?!path\b)|streamwriter"
    r"|\.ps1\b|psdefaultparametervalues|executioncontext|setenvironmentvariable"
    r"|\.(?:delete|moveto|copyto|invoke)\s*\(|-(?:(?:out|pipeline|error|warning|information)?variable|outv|ov|ev|wv|iv|pv)\b"
    r"|[\u2018-\u201f\u2013-\u2015]", re.IGNORECASE)

_CD = {"cd", "set-location", "sl", "chdir", "pushd", "push-location"}
_CLEAR = {"clear-content", "clc"}
_DELETE = {"remove-item", "ri", "rm", "del", "erase", "rmdir", "rd"} | _CLEAR
_WRITE = {"set-content", "sc", "add-content", "ac", "out-file", "tee-object", "tee"}
_MOVE = {"move-item", "mi", "mv", "move"}
_COPY = {"copy-item", "cpi", "cp", "copy"}
_CREATE = {"new-item", "ni", "mkdir", "md"}
_WRITERS = _DELETE | _WRITE | _MOVE | _COPY | _CREATE
_KEYWORDS = {"if", "elseif", "else", "while", "for", "foreach", "switch", "try", "catch", "finally", "do", "until",
             "return", "begin", "process", "end", "throw", "exit"}

_PATH_PARAMS = {"-path", "-literalpath", "-filepath"}
_VALUE_PARAMS = {"-value", "-encoding", "-erroraction", "-ea", "-warningaction", "-wa", "-filter", "-include",
                 "-exclude", "-width", "-inputobject", "-itemtype", "-type"}
_SHORT_SWITCHES = {"-r", "-re", "-rec", "-recur", "-f", "-fo", "-for", "-rf", "-fr"}
_SWITCHES = {"-force", "-recurse", "-append", "-noclobber", "-nonewline", "-passthru", "-verbose", "-container",
             "-confirm:$false"}

# Folders from the environment the command gets. Anything else may not be set there.
_ENV_FOLDERS = {"temp", "tmp", "userprofile", "localappdata", "appdata", "public"}

_TOKEN_RE = re.compile(r"[;\n|&(){}]|[^\s;|&(){}]+")


class _Unknown(Exception):
    """Part of the command can't be followed."""


def assignments_of(name: str, code: str) -> int:
    """How many places in a PowerShell text can set $name."""
    var = rf"\$\{{?(?:\w+:)?{re.escape(name)}\b\}}?"
    return len(re.findall(rf"{var}\s*(?:[-+*/%]|\?\?)?=(?!=)|{var}\s*(?:\+\+|--)|(?:\+\+|--){var}"
                          rf"|{var}\s*,[^;\n=]*=|\bforeach\s*\(\s*{var}|\[ref\]\s*{var}", code, re.IGNORECASE))


def _parse(tokens: list, closer: str) -> list:
    """Statements, each a list of piped commands, each a list of items. An item is
    a word, or ("(" or "{", statements); glued items (`$a.b(1)`) become None."""
    block, pipeline, command = [], [], []
    glued_to = -1

    def end_command():
        nonlocal command
        if command:
            pipeline.append(command)
        command = []

    def end_statement():
        nonlocal pipeline
        end_command()
        if pipeline:
            block.append(pipeline)
        pipeline = []

    while tokens:
        text, start, end = tokens.pop(0)
        if text in ")}":
            if text != closer:
                raise _Unknown
            end_statement()
            return block, end
        if text in ";&" or (text == "\n" and (command or not pipeline)):
            if text == "&" and not command:
                command.append("&")                      # the call operator
            else:
                end_statement()
        elif text == "|":
            if not command:
                raise _Unknown
            end_command()
        elif text != "\n":
            item = text
            if text in "({":
                inner, end = _parse(tokens, ")" if text == "(" else "}")
                item = (text, inner)
            if command and glued_to == start and not (command[-1] == "@" and text in "({"):
                command.append(None)                     # part of the item before it
            command.append(item)
            glued_to = end
    if closer:
        raise _Unknown
    end_statement()
    return block, 0


class _Reader:
    """Reads one command. With `verbs` every part must be understood. Without, a part
    that can't be followed is skipped and a folder change is taken to work."""

    def __init__(self, cmd: str, cwd: str, verbs: re.Pattern | None):
        text = re.sub(r"\r\n?", "\n", cmd)
        code, self.lits = _shell_code_view(text, False)
        code = re.sub(r"`\n", " ", code)
        code = re.sub(r"(?<![^\s\"])[\d*]?>>?&\d", " ", code)
        bare = re.sub(r'"\d+"', "", code)
        self.strict = verbs is not None
        if ((self.strict and _NOT_FOLLOWED_RE.search(text)) or re.search(r"[\u2018-\u201f\u2013-\u2015]", text) or re.search(r"[\"'`]", bare) or re.search(r"[^\S \t\n]|\0", text)
                or any("$(" in lit and (lit.count("(") != lit.count(")") or f"'{lit}'" in text
                                        or f"'\n{lit}\n'" in text) for lit in self.lits)):
            raise _Unknown
        self.text, self.code, self.verbs = text, code, verbs
        self.first = os.path.normpath(cwd)
        self.cwds = {self.first}                         # where the next command may run
        self.nested = set()                              # folders a block may switch to
        self.seen = {self.first}
        self.vars: dict[str, str] = {}
        self.stack: list[set] = []                       # Push-Location
        self.deleted = False
        self.paths: list[tuple[str, str]] = []           # (path, "delete", "write" or "place")
        self.later: list[tuple[str, dict, str]] = []     # targets inside a block
        self.understood = 0
        tokens = [(m.group(0), m.start(), m.end()) for m in _TOKEN_RE.finditer(code)]
        self.block(_parse(tokens, "")[0], True)
        for word, known, kind in self.later:
            self.paths += [(self.resolve(word, folder, known), kind) for folder in self.seen]
        # Every delete or write word must have been one of the commands read above.
        if self.strict and len(verbs.findall(_command_words(text))) != self.understood:
            raise _Unknown

    def resolve(self, word: str, cwd: str, known: dict) -> str:
        lit = re.fullmatch(r'"(\d+)"', word)
        text = self.lits[int(lit.group(1))] if lit else word
        rest = re.sub(r"^\$\{?env:(\w+)\}?(?=[\\/]|$)",
                      lambda m: "" if self.env_ok(m.group(1)) else m.group(0), text, flags=re.IGNORECASE)
        if ("env:" in rest.lower() or re.search(r"[%^!<>|]", text) or ":" in re.sub(r"^[a-zA-Z]:(?=[\\/])", "", rest)
                or re.match(r"/|\\\\|~[^\\/]", text)):
            raise _Unknown
        found = _soft_resolve(word, self.lits, known, cwd, False)
        if not found or found[0] != "host" or re.search(r"^\\\\|[%^!<>|\"]|(?<!^[a-z]):", found[1]):
            raise _Unknown
        return found[1]

    def env_ok(self, name: str) -> bool:
        return name.lower() in _ENV_FOLDERS and not re.search(
            rf"\$\{{?env:{name}\b\}}?\s*[-+]?=(?!=)|(?<![${{])env:[\\/]?{name}\b", self.code, re.IGNORECASE)

    def target(self, item, top: bool, kind: str) -> None:
        """Note one path the command changes."""
        word = self.word(item)
        if top or not self.strict:
            self.paths += [(self.resolve(word, folder, self.vars), kind) for folder in self.cwds | self.nested]
        else:
            self.later.append((word, dict(self.vars), kind))

    def word(self, item) -> str:
        """An item as one path token; (Join-Path a b) becomes the joined path."""
        if isinstance(item, tuple) and item[0] == "(" and len(item[1]) == 1 and len(item[1][0]) == 1:
            joined = self.joined(item[1][0][0])
            if joined is not None:
                self.lits.append(joined)
                return f'"{len(self.lits) - 1}"'
        if not isinstance(item, str):
            raise _Unknown
        return item

    def joined(self, items: list) -> str | None:
        """The path of `Join-Path a b`, or None for anything else."""
        words = [i for i in items if not (isinstance(i, str) and i.lower() in ("-path", "-childpath"))]
        if len(words) != 3 or not all(isinstance(w, str) for w in words) or words[0].lower() != "join-path":
            return None
        parts = []
        for w in words[1:]:
            lit = re.fullmatch(r'"(\d+)"', w)
            text = self.lits[int(lit.group(1))] if lit else w
            whole = re.fullmatch(r"\$(\w+)", text)
            if whole:
                text = self.vars.get(whole.group(1).lower(), text)
            parts.append(text)
        return parts[0].rstrip("\\/") + "\\" + parts[1].lstrip("\\/")

    def block(self, statements: list, top: bool) -> None:
        for pipeline in statements:
            for at, items in enumerate(pipeline):
                self.command(list(items), top, piped=at > 0, alone=len(pipeline) == 1)

    def groups(self, items: list) -> None:
        for item in items:
            if isinstance(item, tuple):
                self.block(item[1], False)

    def command(self, items: list, top: bool, piped: bool, alone: bool) -> None:
        try:
            self.read(items, top, piped, alone)
        except _Unknown:
            if self.strict:
                raise

    def read(self, items: list, top: bool, piped: bool, alone: bool) -> None:
        items = self.redirects(items, top)
        # The code of "$(...)" follows its text in the code view: run it, then drop it.
        kept = []
        for item in items:
            if isinstance(item, tuple) and kept and self.expands(kept[-1], items, item):
                self.block(item[1], False)
                continue
            kept.append(item)
        items = kept
        if not items:
            return
        head = items[0]
        if isinstance(head, str) and head.startswith("$"):
            self.assignment(items, top, piped, alone)
            return
        if isinstance(head, str) and head.lower() in _KEYWORDS:
            for i, item in enumerate(items):
                if isinstance(item, tuple):
                    self.block(item[1], False)
                elif isinstance(item, str) and item.lower() not in _KEYWORDS:
                    self.command(items[i:], False, piped, False)   # `if (x) { } Remove-Item y`
                    return
            return
        if head in ("&", "."):
            called = items[1] if len(items) > 1 else None
            if isinstance(called, tuple) and called[0] == "{":
                self.groups(items)
                return
            name = self.called(called)
            if name in _WRITERS or name in _CD or name in ("popd", "pop-location"):
                raise _Unknown
            self.groups(items)
            return
        name = head.lower().replace("/", "\\").rsplit("\\", 1)[-1].removesuffix(".exe") if isinstance(head, str) else ""
        if name in _CD or name in ("popd", "pop-location"):
            self.change_folder(name, items[1:], top and alone)
        elif name in _WRITERS:
            self.writer(name, items[1:], top, piped)
        else:
            self.groups(items)

    def expands(self, before, items: list, group: tuple) -> bool:
        lit = re.search(r'"(\d+)"$', before) if isinstance(before, str) else None
        if not lit or group[0] != "(":
            return False
        at = next(i for i, x in enumerate(items) if x is group)
        run = 0
        while at - run - 1 >= 0 and isinstance(items[at - run - 1], tuple):
            run += 1
        return run < len(_shell_subexpressions(self.lits[int(lit.group(1))], False))

    def called(self, item) -> str:
        """The program or command behind `& "..."` or `& $tool`."""
        if not isinstance(item, str):
            raise _Unknown
        lit = re.fullmatch(r'"(\d+)"', item)
        text = self.lits[int(lit.group(1))] if lit else item
        whole = re.fullmatch(r"\$(\w+)", text)
        if whole:
            text = self.vars.get(whole.group(1).lower(), "$")
        if "$" in text.replace("$env:", "") or "`" in text:
            raise _Unknown
        return text.lower().replace("/", "\\").rsplit("\\", 1)[-1].removesuffix(".exe")

    def redirects(self, items: list, top: bool) -> list:
        kept, i = [], 0
        while i < len(items):
            item = items[i]
            i += 1
            m = re.match(r"([^>]*?)[\d*]?>>?(.*)$", item) if isinstance(item, str) else None
            if not m:
                kept.append(item)
                continue
            if m.group(1):
                kept.append(m.group(1))
            to = m.group(2)
            if not to:
                to, i = (items[i] if i < len(items) else None), i + 1
            if not (isinstance(to, str) and to.lower() == "$null"):
                self.target(to, top, "write")
        return kept

    def assignment(self, items: list, top: bool, piped: bool, alone: bool) -> None:
        """$x = one known text is remembered; `$x = command` is read as the command."""
        head = items[0]
        if "=" in head[1:]:
            name, value = head.split("=", 1)
            rest = ([value] if value else []) + items[1:]
        elif len(items) > 1 and isinstance(items[1], str) and items[1].startswith("="):
            name, rest = head, ([items[1][1:]] if items[1][1:] else []) + items[2:]
        else:
            self.groups(items)
            return
        plain = re.fullmatch(r"\$(\w+)", name)
        if plain and rest and top and alone and not piped and assignments_of(plain.group(1), self.code) == 1:
            value = self.joined(rest)
            lit = re.fullmatch(r'"(\d+)"', rest[0]) if len(rest) == 1 and isinstance(rest[0], str) else None
            if lit:
                value = self.lits[int(lit.group(1))]
            if value is not None and all(self.env_ok(e) for e in re.findall(r"env:(\w+)", value, re.IGNORECASE)):
                self.vars[plain.group(1).lower()] = value
                return
        self.command(rest, False if not top else top, piped, False)

    def follow_folder(self, name: str, items: list) -> None:
        """The folder after a cd that is taken to work: the folder is there, or an
        earlier part of the command makes it (mkdir, git clone). Unknown: no folder."""
        if name in ("popd", "pop-location"):
            self.cwds = self.stack.pop() if self.stack else self.cwds
            return
        before, self.cwds = self.cwds, set()
        if name in ("pushd", "push-location"):
            self.stack.append(before)
        paths = [i for i in items if not (isinstance(i, str) and i.startswith("-"))]
        if len(paths) != 1:
            raise _Unknown
        word = self.word(paths[0])
        for folder in before or ({""} if re.match(r"[a-zA-Z]:[\\/]", self.plain(word)) else set()):
            to = self.resolve(word, folder, self.vars)
            made = self.text.lower().count(os.path.basename(to)) > 1
            self.cwds.add(to if made or os.path.isdir(to) else folder)

    def plain(self, word: str) -> str:
        lit = re.fullmatch(r'"(\d+)"', word)
        return self.lits[int(lit.group(1))] if lit else word

    def change_folder(self, name: str, items: list, certain: bool) -> None:
        if not self.strict:
            self.follow_folder(name, items)
            return
        if name in ("popd", "pop-location"):
            self.cwds |= self.seen
            return
        paths = [i for i in items if not (isinstance(i, str) and i.lower() in ("-path", "-literalpath"))]
        if len(paths) != 1 or (isinstance(paths[0], str) and paths[0].startswith("-")):
            raise _Unknown
        word = self.word(paths[0])
        to = {self.resolve(word, folder, self.vars) for folder in self.cwds | self.nested}
        self.seen |= to
        if not certain:
            self.nested |= to
        elif not self.deleted and all(os.path.isdir(t) for t in to):
            self.cwds = to
        else:
            self.cwds |= to                              # a failed cd leaves the shell where it was

    def writer(self, name: str, items: list, top: bool, piped: bool) -> None:
        pieces: list = []                                # words split at commas, "," between list parts
        for item in items:
            if item is None:
                raise _Unknown
            if isinstance(item, str):
                pieces += [p for p in re.split(r"(,)", item) if p]
            else:
                pieces.append(item)
        args: list[list] = []
        joined = False
        for piece in pieces:
            if piece == ",":
                joined = True
                if not args:
                    raise _Unknown
                continue
            if joined:
                args[-1].append(piece)
            else:
                args.append([piece])
            joined = False
        named: dict[str, list] = {}
        positional: list[list] = []
        i = 0
        while i < len(args):
            arg, first = args[i], args[i][0]
            i += 1
            if not (isinstance(first, str) and first.startswith("-") and len(first) > 1):
                positional.append(arg)
                continue
            low = first.lower()
            if len(arg) == 1 and (low in _SWITCHES or (not self.strict and low in _SHORT_SWITCHES)):
                continue
            param, _, value = low.partition(":")
            if param not in _PATH_PARAMS | _VALUE_PARAMS | {"-destination"} or param in named:
                raise _Unknown
            if value:
                named[param] = [first[len(param) + 1:]] + arg[1:]
            elif len(arg) == 1 and i < len(args) and not (isinstance(args[i][0], str) and args[i][0].startswith("-")):
                named[param] = args[i]
                i += 1
            else:
                raise _Unknown
        given = [p for p in _PATH_PARAMS if p in named]
        if len(given) > 1:
            raise _Unknown
        source = named[given[0]] if given else (positional.pop(0) if positional else None)
        if source is None or (piped and name in _DELETE | _MOVE | _COPY):
            raise _Unknown                               # the files come down the pipe
        if not self.strict and {"-include", "-exclude", "-filter"} & set(named):
            raise _Unknown                               # which files is not known
        kind_of = "place" if name in _MOVE | _COPY | _CREATE else "write" if name in _WRITE | _CLEAR else "delete"
        targets = list(source)
        if name in _MOVE | _COPY:
            to = named.get("-destination") or (positional.pop(0) if positional else ["."])
            targets = (targets if name in _MOVE else []) + to
        elif name in ("new-item", "ni"):
            kind = (named.get("-itemtype") or named.get("-type") or ["file"])[0]
            lit = re.fullmatch(r'"(\d+)"', kind) if isinstance(kind, str) else None
            if (self.lits[int(lit.group(1))] if lit else str(kind)).lower() not in ("file", "directory"):
                raise _Unknown
        elif name in ("set-content", "sc", "add-content", "ac", "out-file") and "-value" not in named and positional:
            positional.pop(0)                            # the text, or Out-File's encoding
        if positional:
            raise _Unknown
        for item in targets:
            self.target(item, top, kind_of)
        self.deleted = self.deleted or name in _DELETE | _MOVE
        if self.strict and self.verbs.match(" ".join([name] + [i for i in items[:1] if isinstance(i, str)])):
            self.understood += 1
        for value in args:                               # each "(...)" once, wherever it was used
            self.groups(value)


def written_paths(cmd: str, cwd: str, verbs: re.Pattern) -> set[tuple[str, str]] | None:
    """Everything the command changes when it starts in `cwd`, as (full path, "delete",
    "write" or "place"); None when any of it can't be known for certain. A path may hold
    wildcards. `verbs` finds the words that delete or write; each must be a command
    read here."""
    try:
        return set(_Reader(cmd, cwd, verbs).paths)
    except Exception:
        return None


def likely_paths(cmd: str, cwd: str) -> set[tuple[str, str]]:
    """The changes that are plain to see in the command; parts that can't be followed
    are left out."""
    try:
        return set(_Reader(cmd, cwd, None).paths)
    except Exception:
        return set()
