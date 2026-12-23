# SPDX-License-Identifier: AGPL-3.0-only
"""Which files a piece of Python code deletes, worked out without running it.

Soft approval lets a shell command delete files it can name. The same clean-up written
in Python always asked, because only the words in the code were looked at. This reads the
code itself: literal paths, the variables and loops they go through, and the usual ways
to join them. Anything it can't follow makes the whole answer "unknown" (None), and the
caller keeps its older, stricter rules.
"""
from __future__ import annotations

import ast
import os
import re


# How the code names a deletion. Every one of these has to be a call that was followed;
# one that isn't (a comment, an alias, a string) makes the answer unknown.
_DELETE_WORD_RE = re.compile(r"\b(?:shutil\.rmtree|rmtree|os\.(?:remove|unlink|rmdir|removedirs)|send2trash)\b"
                             r"|\.(?:unlink|rmdir)\s*\(")

# Code that can change what a name means while it runs.
_DYNAMIC_RE = re.compile(r"\b(?:exec|eval|setattr|getattr|globals|locals|vars|__import__|importlib|compile)\s*\(")

_WHOLE_FOLDER = {"rmtree", "removedirs", "send2trash"}
_JOIN = {"os.path.join", "ntpath.join"}
_SAME = {"str", "os.fspath", "os.path.abspath", "os.path.realpath", "os.path.normpath"}
_PATH = {"Path", "pathlib.Path", "PurePath", "pathlib.PurePath", "WindowsPath", "pathlib.WindowsPath"}
_HERE = {"os.getcwd", "Path.cwd", "pathlib.Path.cwd"}
_LISTS = {"list", "sorted", "tuple", "set"}
_MODULES = {"os", "shutil", "pathlib", "Path", "glob", "ntpath", "send2trash", "rmtree"}
_MAX_VALUES = 300


class _Unknown(Exception):
    """Part of the code that can't be followed."""


def _dotted(node: ast.AST) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    return ".".join([node.id, *reversed(parts)])


class _Reader:
    """Every value a name can have anywhere in the code, whatever the order."""

    def __init__(self, tree: ast.AST, script: str | None):
        self.script = script
        self.bound: dict[str, list[tuple[str, ast.AST | None]]] = {}
        self.busy: set[str] = set()
        known: set[int] = set()

        def bind(target: ast.AST, how: str, value: ast.AST | None) -> None:
            if isinstance(target, ast.Name):
                known.add(id(target))
                self.bound.setdefault(target.id, []).append((how, value))

        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    bind(t, "value", node.value)
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                bind(node.target, "value", node.value)
            elif isinstance(node, ast.NamedExpr):
                bind(node.target, "value", node.value)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                bind(node.target, "item", node.iter)
            elif isinstance(node, ast.AugAssign):
                bind(node.target, "unknown", None)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.bound.setdefault(node.name, []).append(("unknown", None))
            elif isinstance(node, ast.arg):
                self.bound.setdefault(node.arg, []).append(("unknown", None))
            elif isinstance(node, ast.ExceptHandler) and node.name:
                self.bound.setdefault(node.name, []).append(("unknown", None))
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for a in node.names:
                    if a.asname and a.asname != a.name:
                        self.bound.setdefault(a.asname, []).append(("unknown", None))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load) and id(node) not in known:
                self.bound.setdefault(node.id, []).append(("unknown", None))
            elif (isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load)
                    and _dotted(node).split(".")[0] in _MODULES):
                raise _Unknown                  # `os.path.join = something`
        if _MODULES & set(self.bound):
            raise _Unknown                      # `os = something`: the calls aren't what they say

    def _name(self, name: str, read) -> set[str]:
        ways = self.bound.get(name)
        if not ways or name in self.busy:
            raise _Unknown
        self.busy.add(name)
        try:
            out: set[str] = set()
            for how, value in ways:
                if how == "unknown" or value is None:
                    raise _Unknown
                out |= read(how, value)
            return out
        finally:
            self.busy.discard(name)

    @staticmethod
    def _combine(parts: list[set[str]], how) -> set[str]:
        out = {()}
        for part in parts:
            out = {(*o, p) for o in out for p in part}
            if len(out) > _MAX_VALUES:
                raise _Unknown
        return {how(o) for o in out}

    def _join(self, nodes: list[ast.AST]) -> set[str]:
        return self._combine([self.values(n) for n in nodes], lambda p: os.path.join(*p) if p else ".")

    def values(self, node: ast.AST) -> set[str]:
        """Every text this expression can be."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.Name):
            if node.id == "__file__" and self.script and node.id not in self.bound:
                return {self.script}
            return self._name(node.id, lambda how, v: self.values(v) if how == "value" else self.items(v))
        if isinstance(node, ast.JoinedStr):
            parts = []
            for p in node.values:
                if isinstance(p, ast.FormattedValue):
                    if p.conversion != -1 or p.format_spec is not None:
                        raise _Unknown
                    p = p.value
                parts.append(self.values(p))
            return self._combine(parts, "".join)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return self._join([node.left, node.right])
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self._combine([self.values(node.left), self.values(node.right)], "".join)
        if isinstance(node, ast.IfExp):
            return self.values(node.body) | self.values(node.orelse)
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            return {os.path.dirname(v) or "." for v in self.values(node.value)}
        if isinstance(node, ast.Call) and not node.keywords and not any(
                isinstance(a, ast.Starred) for a in node.args):
            name = _dotted(node.func)
            if name in _HERE and not node.args:
                return {"."}
            if name in _JOIN and node.args or name in _PATH:
                return self._join(node.args)
            if name in _SAME and len(node.args) == 1:
                return self.values(node.args[0])
            if name == "os.path.dirname" and len(node.args) == 1:
                return {os.path.dirname(v) or "." for v in self.values(node.args[0])}
            if isinstance(node.func, ast.Attribute):
                if node.func.attr in ("resolve", "absolute") and not node.args:
                    return self.values(node.func.value)
                if node.func.attr == "joinpath":
                    return self._join([node.func.value, *node.args])
        raise _Unknown

    def items(self, node: ast.AST) -> set[str]:
        """Every text a loop over this expression can give. A folder listing is
        its folder plus a wildcard, as in a shell."""
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            out: set[str] = set()
            for e in node.elts:
                out |= self.values(e)
            return out
        if isinstance(node, ast.Name):
            def read(how, v):
                if how != "value":
                    raise _Unknown
                return self.items(v)
            return self._name(node.id, read)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self.values(node.elt)
        if isinstance(node, ast.Call) and not node.keywords and len(node.args) <= 1:
            name = _dotted(node.func)
            if name in _LISTS and node.args:
                return self.items(node.args[0])
            if name == "os.listdir":
                return {"*"}
            if name in ("glob.glob", "glob.iglob") and node.args:
                return self._plain(self.values(node.args[0]))
            if isinstance(node.func, ast.Attribute) and name not in ("glob.glob", "glob.iglob"):
                if node.func.attr == "iterdir" and not node.args:
                    return {os.path.join(v, "*") for v in self.values(node.func.value)}
                if node.func.attr == "glob" and node.args:
                    return self._plain(self._join([node.func.value, node.args[0]]))
        raise _Unknown

    @staticmethod
    def _plain(patterns: set[str]) -> set[str]:
        if any("**" in p for p in patterns):
            raise _Unknown                      # every folder below
        return patterns


def python_delete_targets(code: str, *, script: str | None = None,
                          cwd: str | None = None) -> list[tuple[str, bool]] | None:
    """(path, takes a whole folder with it) for everything the code deletes, or
    None when any of it can't be told. `script` is the code's own file and
    `cwd` the folder it runs in; without one, a relative path can't be told."""
    words = _DELETE_WORD_RE.findall(code or "")
    if not words:
        return []
    if _DYNAMIC_RE.search(code):
        return None
    try:
        tree = ast.parse(code)
        reader = _Reader(tree, script)
        found: list[tuple[set[str], bool]] = []
        imports = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imports += sum(a.name in ("rmtree", "send2trash") and not a.asname for a in node.names)
                imports += node.module == "send2trash"
            elif isinstance(node, ast.Import):
                imports += sum(a.name == "send2trash" and not a.asname for a in node.names)
            elif isinstance(node, ast.Call):
                name = _dotted(node.func)
                last = name.rsplit(".", 1)[-1]
                if name in ("shutil.rmtree", "rmtree", "send2trash", "os.remove", "os.unlink",
                            "os.rmdir", "os.removedirs"):
                    if len(node.args) < 1 or isinstance(node.args[0], ast.Starred):
                        return None
                    found.append((reader.values(node.args[0]), last in _WHOLE_FOLDER))
                elif isinstance(node.func, ast.Attribute) and node.func.attr in ("unlink", "rmdir"):
                    found.append((reader.values(node.func.value), False))
        if len(found) + imports != len(words):
            return None
    except (_Unknown, SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    out: list[tuple[str, bool]] = []
    for values, whole in found:
        for v in sorted(values):
            if not v.strip() or v.startswith("~"):
                return None
            if not os.path.isabs(v):
                if not cwd or os.path.splitdrive(v)[0] or re.search(r"\bchdir\s*\(", code):
                    return None
                v = os.path.join(cwd, v)
            if (os.path.normpath(v), whole) not in out:
                out.append((os.path.normpath(v), whole))
    return out
