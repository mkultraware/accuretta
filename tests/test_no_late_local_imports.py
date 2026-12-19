"""No function uses a name before importing it again further down.

2026-12-18: startup._main_owned called find_llama_bin (the module's own import)
and, further down, imported it again inside the function. Python then treats the
name as local to the whole function, so the earlier call raised UnboundLocalError:
a first start with no model picked crashed (v2.0.3 and v2.0.4). This scans every
function for a name read before an import of it in the same function.
"""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def late_imports(source: str):
    """(function, name, line used, line imported) for each name read before its in-function import."""
    out = []
    tree = ast.parse(source)
    nested = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        imported = {}

        def collect(node):
            for ch in ast.iter_child_nodes(node):
                if isinstance(ch, nested):
                    continue
                if isinstance(ch, (ast.Import, ast.ImportFrom)):
                    for a in ch.names:
                        imported.setdefault((a.asname or a.name).split(".")[0], ch.lineno)
                collect(ch)

        def reads(node):
            for ch in ast.iter_child_nodes(node):
                if isinstance(ch, nested):
                    continue
                if (isinstance(ch, ast.Name) and isinstance(ch.ctx, ast.Load) and ch.id in imported
                        and ch.lineno < imported[ch.id]):
                    out.append((fn.name, ch.id, ch.lineno, imported[ch.id]))
                reads(ch)

        collect(fn)
        if imported:
            reads(fn)
    return out


class LateLocalImportTests(unittest.TestCase):
    def test_the_check_catches_the_startup_crash(self):
        src = ("from x import find\n"
               "def main(no_model):\n"
               "    if no_model:\n"
               "        find()\n"
               "    from x import find\n")
        self.assertEqual(late_imports(src), [("main", "find", 4, 5)])

    def test_no_function_reads_a_name_before_importing_it(self):
        files = sorted((ROOT / "accuretta").rglob("*.py")) + [ROOT / "bridge.py", ROOT / "accuretta_app.py"]
        found = []
        for path in files:
            for hit in late_imports(path.read_text(encoding="utf-8-sig")):
                found.append(f"{path.relative_to(ROOT)}: {hit[0]}() reads {hit[1]} on line {hit[2]}, "
                             f"imports it on line {hit[3]}")
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
