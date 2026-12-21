# SPDX-License-Identifier: AGPL-3.0-only
"""Finding a built maya engine (maya-ik2, maya-nemochonk), and which models it runs.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import json
import os
import sys
from accuretta.core.paths import DATA
from accuretta.core.paths import USER_DIR
from accuretta.runtime.gguf import read_gguf_metadata
from pathlib import Path


# ---- maya engine -------------------------------------------------------------
# Project Maya's maya-ik2 (github.com/alesha-pro/maya-inkling-mini) is an engine
# written for Inkling 2: every expert resident in VRAM, a token as one CUDA graph,
# and Thinking Machines' DSpark drafter. With the same model on an RTX 4090 it
# wrote 150 tok/s (290 editing, with the drafter) and read 4,000 tok/s, where
# llama.cpp wrote 56 and read 400 (2026-11-21). Its server speaks llama-server's
# HTTP API (/health, /props, /slots, /tokenize, /v1/chat/completions with
# `timings`), so only the launch differs. Nothing to configure: a built checkout
# is found in the home folder or under data/engines (ACCURETTA_MAYA_DIR names
# another place, as ACCURETTA_LLAMA_BIN does for llama.cpp).
_MAYA_DIR_NAMES = ("maya-inkling-mini", "project-maya", "maya")


_MAYA_ARCHES = ("inkling2",)


# Project Maya builds one engine per model family, in one checkout. Accuretta
# runs two: maya-ik2 (Unsloth's looped Inkling 2, above) and maya-nemochonk,
# Mistral 5 Nano's (architecture "nemochonk": 95B, 7B active). That engine keeps
# the most-used experts in VRAM, the next ones in RAM and the rest on the SSD,
# so the 46 GB Maya-M file runs on a 24 GB card with 32 GB of RAM: ~45 tok/s
# writing, ~750-1,050 reading, 512K-1M context (RTX 4090, 2026-12-18). Any
# nemochonk GGUF goes to it when it is built; llama.cpp otherwise.
_MAYA_FAMILY_EXE = {"ik2": "maya-ik2", "nemochonk": "maya-nemochonk"}


_NEMOCHONK_ARCHES = ("nemochonk",)


def _drive_roots() -> list[Path]:
    """The root of every fixed drive (C:\\, D:\\, ...) on Windows: a checkout is
    often cloned straight onto a big data drive. [] elsewhere or when it can't
    be told; removable and network drives are left out (no slow lookups)."""
    if os.name != "nt":
        return []
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        mask = k32.GetLogicalDrives()
        out = []
        for i in range(26):
            if mask & (1 << i):
                root = f"{chr(65 + i)}:\\"
                if k32.GetDriveTypeW(ctypes.c_wchar_p(root)) == 3:   # DRIVE_FIXED
                    out.append(Path(root))
        return out
    except Exception:
        return []


_MAYA_META_CACHE: dict = {}


# The ready-made engine "Install Maya" sets up (tools/maya-package/build.ps1 makes
# it): bin/maya/<version>/, the version in use named by bin/maya/active.json. It
# runs on Accuretta's own Python, with the few libraries Maya needs beyond it
# shipped inside (pylib/).
MAYA_PACKAGE_DIR = USER_DIR / "bin" / "maya"


MAYA_MANIFEST = "accuretta-maya.json"


_MAYA_MANIFEST_CACHE: dict = {}


def maya_package_manifest(root: Path) -> dict:
    """accuretta-maya.json of one installed package, {} when it has none."""
    path = Path(root) / MAYA_MANIFEST
    try:
        st = path.stat()
    except OSError:
        return {}
    key = (str(path), st.st_mtime, st.st_size)
    hit = _MAYA_MANIFEST_CACHE.get(key)
    if hit is None:
        try:
            hit = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            hit = {}
        hit = hit if isinstance(hit, dict) else {}
        if len(_MAYA_MANIFEST_CACHE) > 16:
            _MAYA_MANIFEST_CACHE.clear()
        _MAYA_MANIFEST_CACHE[key] = hit
    return hit


def active_maya_package() -> Path | None:
    """The installed package in use, or None."""
    try:
        version = str(json.loads((MAYA_PACKAGE_DIR / "active.json").read_text(encoding="utf-8")).get("version") or "")
    except (OSError, ValueError, AttributeError):
        return None
    if not version or "/" in version or "\\" in version or version.startswith("."):
        return None
    root = MAYA_PACKAGE_DIR / version
    return root if (root / MAYA_MANIFEST).is_file() else None


def _own_python() -> str:
    """Accuretta's own Python, as a console program (pythonw has no output to log)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").is_file():
        return str(exe.with_name("python.exe"))
    return str(exe)


def _package_python_path(root: Path, manifest: dict) -> list[str]:
    """The package's Python library folders for the Python Accuretta runs on."""
    v = sys.version_info
    out = []
    for rel in (manifest.get("python_libs") or "", str(manifest.get("python_libs_per_version") or "").format(v[0], v[1])):
        if rel and (root / rel).is_dir():
            out.append(str(root / rel))
    return out


# Windows embeddable Python (shipped by the Accuretta installer) has a
# pythonXY._pth file, which causes Python to ignore PYTHONPATH and omit the
# script's folder from sys.path. Packaged Maya scripts launch through this
# bootstrap so the package's pylib, script, and root folders land at the front
# of sys.path on both standard and embeddable Python installations.
_MAYA_PY_RUNNER = (
    "import os, pathlib, runpy, sys; "
    "extra = [p for p in os.environ.get('PYTHONPATH', '').split(os.pathsep) if p]; "
    "script = pathlib.Path(sys.argv[1]).resolve(); "
    "roots = [str(script.parent)] + ([str(script.parents[1])] if len(script.parents) > 1 else []); "
    "sys.path[:0] = roots + extra; "
    "sys.argv = sys.argv[1:]; "
    "runpy.run_path(str(script), run_name='__main__')"
)


def _maya_python_cmd(engine: dict, script: str, *args: str) -> list[str]:
    """Build the command to execute a Maya Python script.

    A developer checkout uses its own .venv directly; a ready-made package runs
    through _MAYA_PY_RUNNER so its bundled pylib is importable even when
    Accuretta runs on Windows embeddable Python (whose ._pth ignores PYTHONPATH).
    """
    if engine.get("pythonpath"):
        return [engine["python"], "-c", _MAYA_PY_RUNNER, script, *args]
    return [engine["python"], script, *args]


def find_maya_engine(family: str = "ik2") -> dict:
    """A built maya engine of one family ("ik2" or "nemochonk", see
    _MAYA_FAMILY_EXE): {root, server, engine, python, vision, tokenizer_tool,
    chat_template, kind, family, ...}, or {} when there is none. A checkout
    someone built (with its own .venv) comes first: in ACCURETTA_MAYA_DIR, the
    home folder, data/engines, then the root of each fixed drive; then (ik2
    only) the package "Install Maya" set up."""
    base_name = _MAYA_FAMILY_EXE.get(family)
    if not base_name:
        return {}
    roots: list[Path] = []
    env_dir = (os.environ.get("ACCURETTA_MAYA_DIR") or "").strip()
    if env_dir:
        roots.append(Path(env_dir))
    for base in [Path.home(), DATA / "engines"] + _drive_roots():
        roots += [base / name for name in _MAYA_DIR_NAMES]
    exe = base_name + (".exe" if os.name == "nt" else "")
    py = (".venv", "Scripts", "python.exe") if os.name == "nt" else (".venv", "bin", "python")
    vision_exe = "maya-vision.exe" if os.name == "nt" else "maya-vision"
    for root in roots:
        try:
            server, engine, python = root / "serve" / "server.py", root / "build" / exe, root.joinpath(*py)
            if not (server.is_file() and engine.is_file() and python.is_file()):
                continue
            if family == "nemochonk":
                # Its tokenizer and chat template come out of the model file
                # itself; pictures go through the engine (--mmproj), not maya-vision.
                return {"root": str(root), "server": str(server), "engine": str(engine), "python": str(python),
                        "vision": "", "tokenizer_tool": str(root / "tools" / "nemochonk_extract_tokenizer.py"),
                        "chat_template": "", "kind": "checkout", "family": "nemochonk"}
            vision = root / "build-vision" / "bin" / vision_exe
            return {"root": str(root), "server": str(server), "engine": str(engine), "python": str(python),
                    "vision": str(vision) if vision.is_file() else "",
                    "tokenizer_tool": str(root / "tools" / "strata_tokenizer.py"),
                    "chat_template": str(root / "tools" / "ik2" / "chat_template.jinja"),
                    "kind": "checkout", "family": "ik2"}
        except OSError:
            continue
    if family not in ("ik2", "nemochonk"):
        return {}
    root = active_maya_package()
    if root is not None:
        manifest = maya_package_manifest(root)
        try:
            server = root / "serve" / "server.py"
            if family == "nemochonk":
                engine = root / str(manifest.get("nemochonk_engine") or f"build/{exe}")
                tok_tool = root / "tools" / "nemochonk_extract_tokenizer.py"
                if server.is_file() and engine.is_file() and tok_tool.is_file():
                    return {"root": str(root), "server": str(server), "engine": str(engine), "python": _own_python(),
                            "vision": "", "tokenizer_tool": str(tok_tool), "chat_template": "",
                            "pythonpath": os.pathsep.join(_package_python_path(root, manifest)),
                            "kind": "package", "version": str(manifest.get("version") or ""), "family": "nemochonk"}
                return {}
            engine = root / str(manifest.get("engine") or f"build/{exe}")
            vision = root / str(manifest.get("vision") or f"build-vision/bin/{vision_exe}")
            if server.is_file() and engine.is_file():
                return {"root": str(root), "server": str(server), "engine": str(engine), "python": _own_python(),
                        "vision": str(vision) if vision.is_file() else "",
                        "tokenizer_tool": str(root / "tools" / "strata_tokenizer.py"),
                        "chat_template": str(root / "tools" / "ik2" / "chat_template.jinja"),
                        "pythonpath": os.pathsep.join(_package_python_path(root, manifest)),
                        "kind": "package", "version": str(manifest.get("version") or ""), "family": "ik2"}
        except OSError:
            pass
    return {}


def _maya_gguf_meta(model_path: str) -> dict:
    """The model's header metadata, cached per file. The first MB holds every
    architecture key (the tokenizer arrays come after), so nothing more is read."""
    try:
        st = os.stat(model_path)
    except OSError:
        return {}
    key = (os.path.normcase(os.path.abspath(model_path)), st.st_size, int(st.st_mtime))
    hit = _MAYA_META_CACHE.get(key)
    if hit is None:
        hit = read_gguf_metadata(model_path, max_bytes=1024 * 1024, retry_bytes=0)
        if len(_MAYA_META_CACHE) > 64:
            _MAYA_META_CACHE.clear()
        _MAYA_META_CACHE[key] = hit
    return hit


def _maya_only_model(model_path: str) -> bool:
    """A model only maya runs right: Unsloth's looped Inkling 2 layout
    (architecture inkling2 with num_loops > 1). Mainline llama.cpp loads it but
    computes it wrong (Unsloth's own warning: gibberish). llama.cpp's looped
    layout (inkling2_loop) and the unlooped Inkling 2 are llama.cpp's."""
    if not model_path:
        return False
    meta = _maya_gguf_meta(model_path)
    arch = str(meta.get("architecture") or "")
    if arch not in _MAYA_ARCHES:
        return False
    loops = (meta.get("keys") or {}).get(f"{arch}.num_loops")
    return not isinstance(loops, bool) and isinstance(loops, (int, float)) and loops > 1


def _maya_nemochonk_model(model_path: str) -> bool:
    """Mistral 5 Nano (architecture nemochonk), any quant."""
    if not model_path:
        return False
    return str(_maya_gguf_meta(model_path).get("architecture") or "") in _NEMOCHONK_ARCHES


def _maya_engine_for(model_path: str) -> dict:
    """The maya engine that runs this model, when it is built: maya-ik2 for a
    model only it runs right (see _maya_only_model), maya-nemochonk for
    Mistral 5 Nano. {} otherwise (llama.cpp runs it)."""
    if not model_path:
        return {}
    if _maya_nemochonk_model(model_path):
        return find_maya_engine("nemochonk")
    eng = find_maya_engine()
    if not eng or not _maya_only_model(model_path):
        return {}
    return eng
