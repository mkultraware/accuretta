# SPDX-License-Identifier: AGPL-3.0-only
"""Downloading and unpacking a llama.cpp release safely, with progress.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import errno
import hashlib
import http.client
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from accuretta.core.events import broadcast_event
from accuretta.core.paths import USER_DIR
from accuretta.runtime.llama_releases import _latest_llama_release_assets
from accuretta.runtime.settings_update import update_settings
from pathlib import Path


# Thread-safe global state for the installer downloader
DOWNLOAD_LOCK = threading.Lock()


DOWNLOAD_STATE = {
    "status": "idle",       # idle, resolving, downloading, extracting, done, failed, cancelled
    "bytes_written": 0,
    "bytes_total": 0,
    "speed": "0 KB/s",
    "error_msg": ""
}


# Set to stop the setup's engine download (cancel_llama_download).
CANCEL = threading.Event()


class DownloadCancelled(Exception):
    pass


class DownloadDamaged(RuntimeError):
    """All of it arrived, but it isn't what was published."""


def download_reason(exc: BaseException) -> str:
    """Why a download stopped, for the setup screen's words: "disk" (full),
    "folder" (can't write there), "server" (it answered with an error),
    "network" (it stopped answering, or no connection), "damaged" (the checksum
    didn't match), "" for anything else."""
    if isinstance(exc, DownloadDamaged):
        return "damaged"
    if isinstance(exc, urllib.error.HTTPError):
        return "server"
    if isinstance(exc, PermissionError):
        return "folder"
    if isinstance(exc, OSError) and not isinstance(exc, urllib.error.URLError) and (
            exc.errno == errno.ENOSPC or getattr(exc, "winerror", 0) in (39, 112)):
        return "disk"
    if isinstance(exc, (OSError, http.client.HTTPException)):
        return "network"
    return ""


def _extract_zip_safely(archive: Path, destination: Path) -> None:
    destination = destination.resolve()
    with zipfile.ZipFile(archive, "r") as bundle:
        total_unpacked = sum(max(0, int(info.file_size)) for info in bundle.infolist())
        if total_unpacked > 5_000_000_000:
            raise RuntimeError(f"refusing oversized llama.cpp archive: {archive.name}")
        for info in bundle.infolist():
            target = (destination / info.filename).resolve()
            try:
                target.relative_to(destination)
            except ValueError as exc:
                raise RuntimeError(f"unsafe path in llama.cpp archive: {info.filename}") from exc
        bundle.extractall(destination)


MANAGED_LLAMA_DIR = USER_DIR / "bin" / "llama" / "releases"


# Left in the user's own llama.cpp folder by an update that went into it
# (llama_in_place): which release it holds and where the build before it is.
IN_PLACE_MARKER = "accuretta-build.json"


def fetch_llama_release(kind: str, progress: dict, lock: threading.Lock,
                        release: tuple[str, list[dict]] | None = None,
                        cancel: threading.Event | None = None) -> tuple[str, Path]:
    """Download, check and unpack one official llama.cpp release into the app's own
    folder (bin/llama/releases/<tag>/<kind>), without switching to it. `release`
    is (tag, assets) when the caller already looked it up. Progress goes into
    `progress` under `lock`. Setting `cancel` stops it (DownloadCancelled); what
    was downloaded is removed. Returns (tag, path of its llama-server.exe)."""
    kind = str(kind or "CPU").strip().upper()
    if kind not in {"CUDA", "VULKAN", "CPU"}:
        kind = "CPU"
    stage = USER_DIR / "bin" / f".llama-download-{uuid.uuid4().hex}"
    try:
        tag, assets = release or _latest_llama_release_assets(kind)
        total_size = sum(int(asset["size"]) for asset in assets)
        extract_dir = stage / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=False)
        with lock:
            progress.update({
                "status": "downloading", "bytes_total": total_size,
                "release": tag,
            })

        downloaded = 0
        started = time.monotonic()
        for asset in assets:
            archive = stage / asset["name"]
            digest = hashlib.sha256()
            request = urllib.request.Request(
                asset["url"], headers={"User-Agent": "AccurettaBootstrapper/2.0"})
            with urllib.request.urlopen(request, timeout=30) as response, archive.open("wb") as output:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise DownloadCancelled()
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
                    digest.update(chunk)
                    downloaded += len(chunk)
                    elapsed = max(time.monotonic() - started, 0.001)
                    speed = downloaded / elapsed
                    speed_text = (f"{speed / (1024 * 1024):.1f} MB/s" if speed >= 1024 * 1024
                                  else f"{speed / 1024:.1f} KB/s")
                    with lock:
                        progress.update({
                            "bytes_written": downloaded, "speed": speed_text,
                        })
            if archive.stat().st_size < int(asset["size"]):
                raise ConnectionError(f"incomplete llama.cpp download: {asset['name']}")
            expected = str(asset.get("digest") or "")
            if archive.stat().st_size != int(asset["size"]) or (
                    expected.startswith("sha256:") and digest.hexdigest() != expected[7:]):
                raise DownloadDamaged(f"checksum mismatch for llama.cpp asset: {asset['name']}")

        with lock:
            progress["status"] = "extracting"
        for asset in assets:
            if cancel is not None and cancel.is_set():
                raise DownloadCancelled()
            _extract_zip_safely(stage / asset["name"], extract_dir)

        server = next(extract_dir.rglob("llama-server.exe"), None)
        if server is None or not server.is_file():
            raise RuntimeError("downloaded llama.cpp package contains no llama-server.exe")
        relative_server = server.relative_to(extract_dir)
        install_root = MANAGED_LLAMA_DIR / tag / kind.lower()
        if install_root.exists():
            existing = install_root / relative_server
            if existing.is_file():
                server = existing
            else:
                shutil.rmtree(install_root)
                install_root.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(extract_dir), str(install_root))
                server = install_root / relative_server
        else:
            install_root.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(extract_dir), str(install_root))
            server = install_root / relative_server
        # Accuretta's chat-saving fix for this build, if published: swapped in
        # when llama-server next starts (llama_fix).
        try:
            from accuretta.runtime import llama_fix
            llama_fix.stage(str(server))
        except Exception:
            pass
        return tag, server
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def download_and_extract_llama(build_type: str, release: tuple[str, list[dict]] | None = None):
    """Download the newest complete official llama.cpp package set and use it
    (the first-run setup)."""
    try:
        _tag, server = fetch_llama_release(build_type, DOWNLOAD_STATE, DOWNLOAD_LOCK,
                                           release=release, cancel=CANCEL)
        # Through the normal settings path: its lock keeps a save the model
        # download makes at the same moment (the models folder) intact.
        update_settings({"llama_bin": str(server.resolve())})
        broadcast_event({"type": "settings:update"})
        with DOWNLOAD_LOCK:
            DOWNLOAD_STATE.update({
                "status": "done", "bytes_written": DOWNLOAD_STATE.get("bytes_total") or 0,
                "speed": DOWNLOAD_STATE.get("speed") or "0 KB/s",
            })
    except DownloadCancelled:
        with DOWNLOAD_LOCK:
            DOWNLOAD_STATE.update({"status": "cancelled", "bytes_written": 0, "error_msg": ""})
    except Exception as exc:
        with DOWNLOAD_LOCK:
            DOWNLOAD_STATE.update({"status": "failed", "error_msg": str(exc),
                                   "reason": download_reason(exc)})


def download_running() -> bool:
    with DOWNLOAD_LOCK:
        return DOWNLOAD_STATE.get("status") in {"resolving", "downloading", "extracting"}


def start_llama_download(build_type: str, release: tuple[str, list[dict]] | None = None) -> bool:
    """Start the setup's engine download in the background. False when one runs already."""
    with DOWNLOAD_LOCK:
        if DOWNLOAD_STATE.get("status") in {"resolving", "downloading", "extracting"}:
            return False
        DOWNLOAD_STATE.update({
            "status": "resolving", "bytes_written": 0, "bytes_total": 0,
            "speed": "0 KB/s", "error_msg": "", "reason": "", "release": "",
        })
        CANCEL.clear()
    threading.Thread(target=download_and_extract_llama, args=(build_type, release),
                     daemon=True, name="llama-download").start()
    return True


def cancel_llama_download() -> None:
    if download_running():
        CANCEL.set()
