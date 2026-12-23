"""The README promises Python 3.10 or newer, and a clone runs on whatever is installed.

From 2.0.0 to 2.0.6 one line used an f-string only Python 3.12 can read, so the
app didn't start on 3.10 or 3.11. The tests run on a newer Python and never saw it.
"""
import ast
import builtins
import io
import re
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
from accuretta.agent import mcp_setup
from accuretta.tools import deps

ROOT = Path(bridge.__file__).resolve().parent
OLDEST = (3, 10)


def too_new(source: str) -> list[tuple[int, str]]:
    """Syntax the oldest promised Python can't read. ast knows most of it; the
    freer f-strings of 3.12 have to be found in the tokens."""
    try:
        ast.parse(source, feature_version=OLDEST)
    except SyntaxError as exc:
        return [(exc.lineno or 0, exc.msg)]
    if sys.version_info < (3, 12):
        return []   # this Python refuses such f-strings by itself, above
    found, open_quotes = [], []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        kind = tokenize.tok_name[tok.type]
        if kind == "FSTRING_START":
            quote = re.sub(r"^[a-zA-Z]+", "", tok.string)
            if quote in open_quotes:
                found.append((tok.start[0], "the same quotes inside an f-string"))
            open_quotes.append(quote)
        elif kind == "FSTRING_END":
            open_quotes.pop()
        elif open_quotes and kind == "STRING":
            quote = re.match(r"[a-zA-Z]*(\"\"\"|\'\'\'|\"|\')", tok.string).group(1)
            if quote in open_quotes:
                found.append((tok.start[0], "the same quotes inside an f-string"))
            if "\\" in tok.string:
                found.append((tok.start[0], "a backslash inside an f-string's braces"))
        elif kind == "COMMENT" and open_quotes:
            found.append((tok.start[0], "a comment inside an f-string"))
    return found


class OldestPythonTests(unittest.TestCase):
    def test_every_shipped_file_can_be_read_by_the_oldest_python(self):
        files = [p for p in ROOT.glob("*.py")] + [p for p in (ROOT / "accuretta").rglob("*.py")]
        files += [p for folder in ("email_plugin", "builtin_skills", "tools") for p in (ROOT / folder).rglob("*.py")
                  if "installer" not in p.parts]
        self.assertGreater(len(files), 250)
        bad = [f"{p.relative_to(ROOT)}:{line} {why}" for p in files
               for line, why in too_new(p.read_text(encoding="utf-8-sig"))]
        self.assertEqual(bad, [])

    @unittest.skipIf(sys.version_info < (3, 12), "this Python can't read the examples")
    def test_the_check_sees_what_broke(self):
        self.assertTrue(too_new("x = f\"{re.match(r'(\\w+)', t).group(1)}\"\n"))
        self.assertTrue(too_new('x = f"{d["key"]}"\n'))
        self.assertTrue(too_new("type Name = str\n"))
        self.assertEqual(too_new("x = f\"{d['key']}\\n\"\n"), [])

    def test_without_a_toml_reader_only_toml_files_are_refused(self):
        real = builtins.__import__

        def no_toml(name, *args, **kwargs):
            if name == "tomllib":
                raise ImportError(name)
            return real(name, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp, patch("builtins.__import__", no_toml):
            reqs = Path(tmp) / "requirements.txt"
            reqs.write_text("requests==2.31.0\n", encoding="utf-8")
            self.assertEqual(deps._parse_dependency_manifest(reqs)[1], [{"name": "requests", "version": "2.31.0"}])
            lock = Path(tmp) / "uv.lock"
            lock.write_text("", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Python 3.11"):
                deps._parse_dependency_manifest(lock)
            with self.assertRaisesRegex(mcp_setup.SetupError, "Python 3.11"):
                mcp_setup._from_toml_text("[mcp_servers.x]\ncommand = 'x'\n")


if __name__ == "__main__":
    unittest.main()
