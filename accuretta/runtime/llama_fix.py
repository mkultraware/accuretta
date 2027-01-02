# SPDX-License-Identifier: AGPL-3.0-only
"""Accuretta's patches for llama.cpp, swapped into the llama.cpp builds the app
downloaded itself.

A GitHub job in this repository (.github/workflows/llama-fix.yml,
tools/llama-fix/) builds llama.dll with Accuretta's upstream-pending patches
(pinned chat-state saves from ggml-org/llama.cpp#34590 and automatic shared-layer
deduplication for qwen4exp models) for each new llama.cpp release and publishes
it on the "llama-fix" release with status.json. Every Windows zip of a llama.cpp
release takes llama.dll from the same windows-cpu build, so one file fits CUDA,
Vulkan and CPU packages alike.

The swap only happens in a build the app downloaded (under
bin/llama/releases/<tag>/<kind>, or put into the user's own folder by an update)
whose llama.dll (or preserved llama.dll.official from an earlier swap) is the
exact official file of that release; a build the user brought or built themselves
is never touched. The new file is downloaded and checked in the background
("staged" next to llama.dll), and swapped in right before llama-server starts,
because a running server holds llama.dll open. The official file stays beside it
as llama.dll.official and comes back, for good for that build, when llama-server
exits during start-up with the swap. Once the job records a llama.cpp build that
has every patch itself, nothing is swapped from that build on.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Callable

from accuretta.core.settings import _offline_active
from accuretta.core.updates import _UPDATE_REPO
from accuretta.runtime.llama_download import IN_PLACE_MARKER
from accuretta.runtime.llama_download import MANAGED_LLAMA_DIR


RELEASE_TAG = "llama-fix"
_RELEASE_API = f"https://api.github.com/repos/{_UPDATE_REPO}/releases/tags/{RELEASE_TAG}"
_DOWNLOAD_PREFIX = f"https://github.com/{_UPDATE_REPO}/releases/download/{RELEASE_TAG}/"
_KINDS = {"cuda", "vulkan", "cpu"}
_MAX_ZIP = 64 * 1024 * 1024

DLL = "llama.dll"
OFFICIAL = "llama.dll.official"
STAGED = "llama.dll.accuretta-fix"
STAGED_INFO = "llama.dll.accuretta-fix.json"
FAILED = "llama.dll.accuretta-fix-failed"

_STATUS: dict = {}
_STATUS_TTL_S = 60 * 60
_LOCK = threading.Lock()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _managed(server: str) -> tuple[int, Path] | None:
    """(build, folder) for a CUDA build the app downloaded itself, else None."""
    try:
        rel = Path(server).resolve().relative_to(MANAGED_LLAMA_DIR.resolve())
    except (OSError, ValueError):
        return _updated_in_place(server)
    if len(rel.parts) < 3 or rel.parts[1].lower() not in _KINDS:
        return None
    m = re.fullmatch(r"b(\d+)", rel.parts[0])
    if not m:
        return None
    return int(m.group(1)), Path(server).resolve().parent


def _updated_in_place(server: str) -> tuple[int, Path] | None:
    """The same for a build an update put into the user's own folder."""
    folder = Path(server).resolve().parent
    info = _read_json(folder / IN_PLACE_MARKER)
    build = info.get("build")
    if str(info.get("kind") or "").lower() not in _KINDS or not isinstance(build, int) or build <= 0:
        return None
    return build, folder


def _fetch_status(force: bool = False) -> dict:
    """status.json from the "llama-fix" release with its zip assets:
    {"status": {...}, "assets": {name: {url, size, digest}}, "error": ""}.
    ACCURETTA_LLAMA_FIX_DIR names a folder holding the same files (for testing a
    build before it's published)."""
    now = time.time()
    with _LOCK:
        if _STATUS and not force and now - _STATUS.get("checked_at", 0) < _STATUS_TTL_S:
            return dict(_STATUS)
    found = {"status": {}, "assets": {}, "error": "", "checked_at": now}
    local = (os.environ.get("ACCURETTA_LLAMA_FIX_DIR") or "").strip()
    try:
        if local:
            folder = Path(local)
            found["status"] = json.loads((folder / "status.json").read_text(encoding="utf-8-sig"))
            for p in folder.glob("*.zip"):
                found["assets"][p.name] = {"url": str(p.resolve()), "size": p.stat().st_size,
                                           "digest": "", "local": True}
        elif _offline_active:
            found["error"] = "offline"
        else:
            req = urllib.request.Request(_RELEASE_API, headers={
                "Accept": "application/vnd.github+json", "User-Agent": "Accuretta",
                "X-GitHub-Api-Version": "2022-11-28"})
            with urllib.request.urlopen(req, timeout=15) as r:
                rel = json.loads(r.read().decode("utf-8"))
            for asset in rel.get("assets") or []:
                url = str(asset.get("browser_download_url") or "")
                if url.startswith(_DOWNLOAD_PREFIX):
                    found["assets"][str(asset.get("name") or "")] = {
                        "url": url, "size": int(asset.get("size") or 0),
                        "digest": str(asset.get("digest") or "").lower()}
            status_asset = found["assets"].get("status.json")
            if status_asset and 0 < status_asset["size"] < 1_000_000:
                req = urllib.request.Request(status_asset["url"], headers={"User-Agent": "Accuretta"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    found["status"] = json.loads(r.read().decode("utf-8-sig"))
    except Exception as exc:
        found["error"] = str(exc)[:200]
    with _LOCK:
        _STATUS.clear()
        _STATUS.update(found)
    return dict(found)


def _entry(build: int, status: dict) -> dict:
    entry = ((status.get("builds") or {}).get(str(build))) or {}
    return entry if entry.get("asset") and entry.get("fixed_sha256") and entry.get("official_sha256") else {}


def _can_replace(folder: Path, current_sha: str, official_shas: list[str]) -> bool:
    """True when live llama.dll is official, or an earlier swap preserved the official file."""
    if not official_shas:
        return False
    if current_sha in official_shas:
        return True
    official = folder / OFFICIAL
    if not official.exists():
        return False
    try:
        return _sha256(official) in official_shas
    except OSError:
        return False


def _format_patch_summary(patches: list[str] | None) -> str:
    """Human-readable summary of applied patches for the backend log."""
    labels = {
        "pinned-state-save": "pinned chat-saving fix (ggml-org/llama.cpp#34590)",
        "qwen4exp-shared-layers": "qwen4exp shared-layer deduplication",
    }
    if not patches:
        return labels["pinned-state-save"]
    parts = [labels.get(str(p), str(p)) for p in patches]
    return ", ".join(parts)


def fix_state(server: str, *, fetch: bool = False) -> str:
    """What the fix means for this llama-server: "applied", "staged", "available",
    "not_needed" (llama.cpp has it itself), "failed" (it didn't start with it),
    "unknown" (no fix published for this build yet) or "" (not a build the app
    downloaded or not Windows)."""
    if os.name != "nt" or not server:
        return ""
    info = _managed(server)
    if not info:
        return ""
    build, folder = info
    if (folder / FAILED).exists():
        return "failed"
    if fetch:
        src = _fetch_status()
    else:
        with _LOCK:
            src = dict(_STATUS)
    status = src.get("status") or {}
    fixed_from = int(status.get("fixed_upstream_from") or 0)
    if fixed_from and build >= fixed_from:
        return "not_needed"
    try:
        current = _sha256(folder / DLL)
    except OSError:
        return ""
    staged_info = _read_json(folder / STAGED_INFO)
    entry = _entry(build, status)
    if entry:
        if current == entry["fixed_sha256"]:
            return "applied"
        if ((folder / STAGED).exists()
                and staged_info.get("fixed_sha256") == entry["fixed_sha256"]
                and _can_replace(folder, current, entry["official_sha256"])):
            return "staged"
        if _can_replace(folder, current, entry["official_sha256"]):
            return "available"
        return "unknown"
    if staged_info.get("fixed_sha256") == current:
        return "applied"
    if (folder / STAGED).exists() and _can_replace(folder, current, staged_info.get("official_sha256") or []):
        return "staged"
    return "unknown"


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def stage(server: str) -> bool:
    """Download and check the fixed llama.dll for this build and put it next to
    the official one, to be swapped in at the next start. True when staged."""
    if fix_state(server, fetch=True) != "available":
        return False
    build, folder = _managed(server)
    src = _fetch_status()
    entry = _entry(build, src.get("status") or {})
    asset = (src.get("assets") or {}).get(entry["asset"])
    if not asset:
        return False
    work = folder / f".llama-fix-{uuid.uuid4().hex}"
    work.mkdir()
    try:
        archive = work / "fix.zip"
        if asset.get("local"):
            shutil.copyfile(asset["url"], archive)
        else:
            if not asset["url"].startswith(_DOWNLOAD_PREFIX) or not 0 < asset["size"] <= _MAX_ZIP:
                return False
            digest = hashlib.sha256()
            req = urllib.request.Request(asset["url"], headers={"User-Agent": "Accuretta"})
            with urllib.request.urlopen(req, timeout=60) as r, archive.open("wb") as out:
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    digest.update(chunk)
            if archive.stat().st_size != asset["size"]:
                return False
            if asset["digest"].startswith("sha256:") and digest.hexdigest() != asset["digest"][7:]:
                return False
        with zipfile.ZipFile(archive) as z:
            info = z.getinfo(DLL)
            if info.file_size > _MAX_ZIP:
                return False
            (work / DLL).write_bytes(z.read(info))
        if _sha256(work / DLL) != entry["fixed_sha256"]:
            return False
        os.replace(work / DLL, folder / STAGED)
        (folder / STAGED_INFO).write_text(json.dumps({
            "build": build,
            "fixed_sha256": entry["fixed_sha256"],
            "official_sha256": list(entry["official_sha256"]),
            "patches": list(entry.get("patches") or []),
        }), encoding="utf-8")
        return True
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return False
    finally:
        shutil.rmtree(work, ignore_errors=True)


def stage_in_background(server: str, delay_s: float = 30.0) -> None:
    """stage() on a thread, after `delay_s`, never raising."""
    if os.name != "nt" or not server or not _managed(server):
        return

    def run():
        time.sleep(delay_s)
        try:
            stage(server)
        except Exception:
            pass

    threading.Thread(target=run, name="llama-fix", daemon=True).start()


def swap_in(server: str, log: Callable[[str], None] | None = None) -> bool:
    """Right before llama-server starts: swap a staged fix in for the official
    llama.dll. Only touches files when both are exactly the expected ones. True
    when the swap happened now."""
    if os.name != "nt" or not server:
        return False
    info = _managed(server)
    if not info:
        return False
    build, folder = info
    staged, live = folder / STAGED, folder / DLL
    meta = _read_json(folder / STAGED_INFO)
    if not staged.exists() or (folder / FAILED).exists() or meta.get("build") != build:
        return False
    try:
        if _sha256(staged) != meta.get("fixed_sha256"):
            return False
        official_shas = list(meta.get("official_sha256") or [])
        official_path = folder / OFFICIAL
        live_sha = _sha256(live)
        if official_path.exists():
            # Upgrading an already-patched build: preserve the original official backup.
            if _sha256(official_path) not in official_shas:
                return False
            os.replace(staged, live)
        else:
            if live_sha not in official_shas:
                return False
            os.replace(live, official_path)
            try:
                os.replace(staged, live)
            except OSError:
                os.replace(official_path, live)
                return False
    except OSError:
        return False
    if log:
        summary = _format_patch_summary(meta.get("patches"))
        log(f"[accuretta] llama.cpp b{build}: using Accuretta's patched llama.dll "
            f"({summary}); the official file is kept as {OFFICIAL}")
    return True


def undo(server: str, reason: str = "", log: Callable[[str], None] | None = None) -> bool:
    """Put the official llama.dll back and don't swap again for this build."""
    info = _managed(server)
    if not info:
        return False
    build, folder = info
    official = folder / OFFICIAL
    if not official.exists():
        return False
    try:
        os.replace(official, folder / DLL)
        (folder / FAILED).write_text(reason or "llama-server didn't start with the fix", encoding="utf-8")
        for name in (STAGED, STAGED_INFO):
            try:
                (folder / name).unlink()
            except OSError:
                pass
    except OSError:
        return False
    if log:
        log(f"[accuretta] llama.cpp b{build}: went back to the official llama.dll ({reason or 'start-up failed'})")
    return True
