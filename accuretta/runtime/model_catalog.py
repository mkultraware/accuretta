# SPDX-License-Identifier: AGPL-3.0-only
"""Curated model catalogue for Settings > Model > "Get a model".

A short, hand-checked list: for each kind of PC, the strongest open model that
llama.cpp runs well there, in the file its maker (or a quantizer whose quality
was measured) published. Each entry pins a Hugging Face commit and lists every
file it needs (the model, and its drafter, vision projector or second part),
with the exact size and sha256 Hugging Face reports. A model goes into a folder
of its own inside the models folder (or ~/models, which then becomes the models
folder), so its projector and drafter pair with it by themselves.

Each file downloads as a .part file that a later Download resumes, is checked
against its sha256 and only then renamed, so a partial or damaged file never
shows up in the model picker. Nothing here searches Hugging Face: "Search for
more" opens the site in the system browser instead.
"""
from __future__ import annotations

import hashlib
import http.client
import os
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

from accuretta.core.events import broadcast_event
from accuretta.core.settings import _offline_active
from accuretta.core.settings import get_settings
from accuretta.runtime.gpu_detect import detect_vram_gb
from accuretta.runtime.llama_download import DownloadDamaged
from accuretta.runtime.llama_download import download_reason
from accuretta.runtime.settings_update import update_settings
from accuretta.runtime.system_ram import _system_ram_info


# Checked against the Hugging Face API on 2026-12-20: repo, commit, and each
# file's size (bytes) and sha256 (Glimmer on 2026-12-30). A file from another repo
# names its own repo and revision. Best first: the panel marks the first entry
# that fits this PC. min_vram_gb / min_ram_gb are what the model needs to run
# usefully (weights, a working context and runtime headroom), not just to load.
# short is the setup screen's line (short_best when it's the one it picks); arch is what llama.cpp must know to load it
# (from the file's own header), so an old build is noticed before the download.
# Picks, by the Artificial Analysis small and tiny open-model rankings of
# December 2026 and runs on an RTX 4090 with 32 GB of RAM:
# - Muse Glimmer 1.5 30B: first among open models under 40B. Unsloth's
#   UD-IQ4_XS, the size of Meta's INT4 file: Unsloth measured the full model's
#   next word in 94.9% of cases against 91.2%, and here it ran at the same speed.
#   Meta's DFlash-2 drafter (long code ~235 tok/s instead of 52 on a 4090) and
#   vision projector, both tested with this file.
# - Qwen4 35B-A3B: second. IST Austria's GSQ-RCO IQ3_S measured the same as
#   Q4_K_M on our own tests and fits a 24 GB card whole; on smaller cards the
#   experts that don't fit stay in RAM (3B active, so it stays usable). Its
#   n-gram table is the build's second part and is read from disk as needed;
#   the Q8_0 table measures the same as BF16 at half the size. The files carry
#   Qwen's updated MTP layer (December 7).
# - Nanbeige4.3-3B: first among open models under 4B, ahead of several 7-15B
#   ones. Q8_0, its maker's near-lossless build.
_META_GLIMMER = {"repo": "meta-models/Muse-Glimmer-1.5-30B-GGUF",
                 "revision": "916bf4e6737f6e99751310a7d4c569f21da516aa"}
MODEL_CATALOG = [
    {
        "id": "muse-glimmer-1.5-30b",
        "name": "Muse Glimmer 1.5 30B",
        "maker": "Meta",
        "blurb": "Highest quality for a single 24 GB card. Includes a draft model that speeds up "
                 "code generation about four times, and vision support.",
        "short": "Fast at code. Supports images.",
        "short_best": "Highest quality for your card. Fast at code, supports images.",
        "arch": {"general.architecture": "muse-glimmer", "tokenizer.ggml.model": "gpt2",
                 "tokenizer.ggml.pre": "inkling2"},
        "repo": "unsloth/Muse-Glimmer-1.5-30B-GGUF",
        "revision": "3fd47b689ebdc2e160b537717cae869a85e1811a",
        "folder": "Muse-Glimmer-1.5-30B",
        "files": [
            {"path": "Muse-Glimmer-1.5-30B-UD-IQ4_XS.gguf", "size": 15678766368,
             "sha256": "99ffe674d68fe1fa100f27b635cf7f75387f08a1660accad96a27609b89f412b"},
            {"path": "dflash-Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf", "size": 1883980192,
             "sha256": "f60ab6dee1087d830cea161e8b9aa0190fe4e1dd857a78caa892aa2664f461d2",
             "role": "drafter", **_META_GLIMMER},
            {"path": "mmproj-Muse-Glimmer-1.5-30B-INT4.gguf", "size": 1664293760,
             "sha256": "7b7ccaf0d05732d42c6c41add16616086cffdf426c7c55b9460db82429da2827",
             "role": "vision", **_META_GLIMMER},
        ],
        "min_vram_gb": 20.0,
        "min_ram_gb": 16.0,
        "license": "Apache-2.0",
    },
    {
        "id": "qwen4-35b-a3b-gsq-rco-iq3-s",
        "name": "Qwen4 35B-A3B",
        "maker": "Qwen",
        "blurb": "General-purpose model for 8 GB cards and up. Layers that don't fit in VRAM run "
                 "from RAM. Matches standard 4-bit quality at a smaller size and includes "
                 "vision support.",
        "short": "General purpose. Supports images.",
        "short_best": "Highest quality for your card. General purpose, supports images.",
        "arch": {"general.architecture": "qwen4exp", "tokenizer.ggml.model": "gpt2",
                 "tokenizer.ggml.pre": "qwen4"},
        "repo": "ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF",
        "revision": "38e9fe264223145a2c0b52e77d569da0a1161e9f",
        "folder": "Qwen4-35B-A3B-GSQ-RCO",
        "files": [
            {"path": "Qwen4-35B-A3B-GSQ-RCO-IQ3_S-00001-of-00002.gguf", "size": 16613949728,
             "sha256": "4177fa7433d4f4d98a079d2520ae85316151ed883b2a2f2fd1ab05d18c2d73c6"},
            # The n-gram table every build shares, saved as this build's second
            # part (llama.cpp's Qwen4 layout, as the model card says).
            {"path": "ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf", "size": 21760487616,
             "sha256": "537fac733dd303202d4d13e517fd27eb0726b4e6452a45ae6540fa5db067ba0e",
             "save_as": "Qwen4-35B-A3B-GSQ-RCO-IQ3_S-00002-of-00002.gguf", "role": "table"},
            {"path": "mmproj-Qwen4-35B-A3B-BF16.gguf", "size": 902822048,
             "sha256": "93d26db1c905ea7fe0635cd85ff7622c477b94dc5d6fbe3f9926a14ad123d69a",
             "role": "vision"},
        ],
        "min_vram_gb": 8.0,
        "min_ram_gb": 24.0,
        "license": "Apache-2.0",
    },
    {
        "id": "nanbeige4.3-3b-q8-0",
        "name": "Nanbeige4.3 3B",
        "maker": "Nanbeige",
        "blurb": "Small, fast model for 6 GB cards and laptops.",
        "short": "Small and fast.",
        "short_best": "Recommended for your card. Small and fast.",
        "arch": {"general.architecture": "nanbeige", "tokenizer.ggml.model": "llama"},
        "repo": "Nanbeige/Nanbeige4.3-3B-GGUF",
        "revision": "fe50591c889c2beeb957f0bc39a9bec23783846f",
        "folder": "Nanbeige4.3-3B",
        "files": [
            {"path": "Nanbeige4.3-3B-Q8_0.gguf", "size": 4434786912,
             "sha256": "ce7e36fe9782fbe45d960d3dcca0fce46026b7cffdc7c209ddb8b10b75aad097"},
        ],
        "min_vram_gb": 6.0,
        "min_ram_gb": 8.0,
        "license": "Apache-2.0",
    },
]

HF_SEARCH_URL = "https://huggingface.co/models?library=gguf&sort=trending"

# Room left on the drive after a download, so Windows and the app aren't
# starved (the chat-save cache keeps 10 GB free for the same reason).
DISK_MARGIN_BYTES = 5 * 1024 ** 3
CHUNK = 1024 * 1024

DOWNLOAD_LOCK = threading.Lock()
DOWNLOAD_STATE: dict = {"status": "idle"}
CANCEL = threading.Event()

_RUNNING = {"downloading", "checking"}


def download_url(entry: dict, file: dict) -> str:
    source = file if file.get("repo") else entry
    return (f"https://huggingface.co/{source['repo']}/resolve/{source['revision']}/"
            f"{urllib.parse.quote(file['path'])}")


def find_entry(entry_id: str) -> dict | None:
    return next((e for e in MODEL_CATALOG if e["id"] == entry_id), None)


def _models_dir() -> Path:
    mdir = str(get_settings().get("models_dir") or "").strip()
    return Path(mdir) if mdir else Path.home() / "models"


def _entry_dir(entry: dict) -> Path:
    # Only a plain folder name from the catalogue, never a path.
    return _models_dir() / Path(entry["folder"]).name


def _dest(entry: dict, file: dict) -> Path:
    return _entry_dir(entry) / Path(file.get("save_as") or file["path"]).name


def _part(dest: Path) -> Path:
    return dest.with_name(dest.name + ".part")


def _file_done(entry: dict, file: dict) -> bool:
    try:
        dest = _dest(entry, file)
        return dest.is_file() and dest.stat().st_size == file["size"]
    except OSError:
        return False


def _part_bytes(entry: dict, file: dict) -> int:
    try:
        part = _part(_dest(entry, file))
        return part.stat().st_size if part.is_file() else 0
    except OSError:
        return 0


def entry_size(entry: dict) -> int:
    return sum(f["size"] for f in entry["files"])


def _installed(entry: dict) -> bool:
    return all(_file_done(entry, f) for f in entry["files"])


def _have_bytes(entry: dict) -> int:
    """Bytes already on disk for this entry: finished files and partial ones."""
    return sum(f["size"] if _file_done(entry, f) else _part_bytes(entry, f) for f in entry["files"])


def _started(entry: dict) -> bool:
    """Whether this model itself is partly here. Its drafter or projector alone can
    come from another build of the same model, which is no download to resume."""
    first = entry["files"][0]
    return _file_done(entry, first) or _part_bytes(entry, first) > 0


def _free_bytes(path: Path) -> int | None:
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free
    except OSError:
        return None


def _ram_total_gb() -> float:
    info = _system_ram_info()
    return round(info[0], 1) if info else 0.0


def catalog_status() -> dict:
    """What Settings shows: each catalogue model, whether it is already here (or
    partly), whether this PC's card and RAM run it, which one fits best, the free
    disk space and the running job."""
    gpu = detect_vram_gb() or {}
    total_gb = float(gpu.get("total_gb") or 0.0)
    ram_gb = _ram_total_gb()
    mdir = _models_dir()
    entries = []
    best = ""
    for entry in MODEL_CATALOG:
        fits_vram = (total_gb >= entry["min_vram_gb"]) if total_gb else None
        fits_ram = (ram_gb >= entry["min_ram_gb"]) if ram_gb else None
        fits = None if fits_vram is None else bool(fits_vram and fits_ram is not False)
        installed = _installed(entry)
        if fits and not best:
            best = entry["id"]
        public = {k: v for k, v in entry.items() if k not in {"files", "short", "short_best", "arch"}}
        entries.append({**public, "files": len(entry["files"]), "size": entry_size(entry),
                        "have": _have_bytes(entry), "started": _started(entry),
                        "files_left": sum(not _file_done(entry, f) for f in entry["files"]),
                        "installed": installed,
                        "fits": fits, "fits_vram": fits_vram, "fits_ram": fits_ram,
                        "folder_path": str(_entry_dir(entry))})
    for e in entries:
        e["best"] = e["id"] == best
    with DOWNLOAD_LOCK:
        job = dict(DOWNLOAD_STATE)
    return {
        "offline": bool(_offline_active),
        "models_dir": str(mdir),
        "free_bytes": _free_bytes(mdir),
        "gpu": {"name": gpu.get("name", ""), "total_gb": total_gb},
        "ram_gb": ram_gb,
        "entries": entries,
        "job": job,
    }


def _set(**fields) -> None:
    with DOWNLOAD_LOCK:
        DOWNLOAD_STATE.update(fields)


class _Cancelled(Exception):
    pass


def _speed_text(rate: float) -> str:
    return (f"{rate / (1024 * 1024):.1f} MB/s" if rate >= 1024 * 1024
            else f"{rate / 1024:.1f} KB/s")


def _hash_existing(part: Path, hasher, done_before: int, total: int, label: str) -> int:
    """Feed a resumed .part file into the hash; returns its size."""
    size = 0
    with part.open("rb") as f:
        while True:
            if CANCEL.is_set():
                raise _Cancelled()
            chunk = f.read(8 * CHUNK)
            if not chunk:
                break
            hasher.update(chunk)
            size += len(chunk)
            _set(status="checking", file=label, bytes_written=done_before + size, bytes_total=total)
    return size


def _download_file(entry: dict, file: dict, done_before: int, total: int, index: int) -> None:
    dest = _dest(entry, file)
    part = _part(dest)
    label = f"file {index} of {len(entry['files'])}"
    hasher = hashlib.sha256()
    have = 0
    if part.is_file():
        if part.stat().st_size > file["size"]:
            part.unlink()
        else:
            have = _hash_existing(part, hasher, done_before, total, label)
    request = urllib.request.Request(download_url(entry, file),
                                     headers={"User-Agent": "AccurettaModelDownload/2.0"})
    if have:
        request.add_header("Range", f"bytes={have}-")
    _set(status="downloading", file=label, bytes_written=done_before + have, bytes_total=total)
    if have < file["size"]:
        with urllib.request.urlopen(request, timeout=60) as response:
            mode = "ab"
            if have and getattr(response, "status", 200) != 206:
                # The server sent the whole file: start this one over.
                have, hasher, mode = 0, hashlib.sha256(), "wb"
            started, got = time.monotonic(), 0
            with part.open(mode) as output:
                while True:
                    if CANCEL.is_set():
                        raise _Cancelled()
                    chunk = response.read(CHUNK)
                    if not chunk:
                        break
                    output.write(chunk)
                    hasher.update(chunk)
                    have += len(chunk)
                    got += len(chunk)
                    if have > file["size"]:
                        break
                    rate = got / max(time.monotonic() - started, 0.001)
                    _set(bytes_written=done_before + have, speed=_speed_text(rate))
        if have < file["size"]:
            # The connection ended early without an error. What arrived is fine
            # and stays for the next try; it used to be deleted as a bad checksum.
            raise ConnectionError(f"the connection closed after {have / 1e9:.1f} GB")
    if have != file["size"] or hasher.hexdigest() != file["sha256"]:
        try:
            part.unlink()
        except OSError:
            pass
        raise DownloadDamaged(f"{dest.name} didn't match its checksum, so it was removed. "
                              "Download it again.")
    os.replace(part, dest)


def _run_download(entry: dict) -> None:
    total = entry_size(entry)
    try:
        target = _entry_dir(entry)
        target.mkdir(parents=True, exist_ok=True)
        if not str(get_settings().get("models_dir") or "").strip():
            # The default ~/models becomes the models folder, through the normal
            # settings path (its lock keeps a save from the page intact).
            update_settings({"models_dir": str(_models_dir())})
        done = 0
        for index, file in enumerate(entry["files"], 1):
            if _file_done(entry, file):
                done += file["size"]
                continue
            _download_file(entry, file, done, total, index)
            done += file["size"]
        _set(status="done", bytes_written=total, bytes_total=total, speed="",
             message=f"{entry['name']} is in {target}. Pick it in Chat model to load it.",
             finished_at=int(time.time()))
        broadcast_event({"type": "models:update"})
    except _Cancelled:
        _set(status="cancelled", speed="", finished_at=int(time.time()),
             message="Download paused. Download again to resume.")
    except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException) as exc:
        _set(status="failed", speed="", finished_at=int(time.time()), reason=download_reason(exc),
             error=f"Download stopped: {exc}. Download again to resume.")
    except Exception as exc:
        _set(status="failed", speed="", finished_at=int(time.time()), error=str(exc),
             reason=download_reason(exc))
    finally:
        CANCEL.clear()
        broadcast_event({"type": "catalog:download"})


def start_catalog_download(entry_id: str) -> tuple[int, dict]:
    """Start (or resume) one catalogue download in the background. Returns
    (HTTP status, body)."""
    entry = find_entry(str(entry_id or ""))
    if not entry:
        return 404, {"ok": False, "error": "That model is not in the catalogue."}
    if _offline_active:
        return 409, {"ok": False, "error": "Offline mode is on."}
    if _installed(entry):
        return 409, {"ok": False, "error": f"{entry['name']} is already in your models folder."}
    need = entry_size(entry) - _have_bytes(entry)
    free = _free_bytes(_models_dir())
    if free is not None and free - need < DISK_MARGIN_BYTES:
        return 409, {"ok": False, "error": (
            f"Not enough disk space: {entry['name']} needs {need / 1e9:.1f} GB more and "
            f"{free / 1e9:.1f} GB is free where the models folder is. Free some space or "
            "pick another models folder.")}
    with DOWNLOAD_LOCK:
        if DOWNLOAD_STATE.get("status") in _RUNNING:
            return 409, {"ok": False, "error": "A download is already running."}
        DOWNLOAD_STATE.clear()
        DOWNLOAD_STATE.update({"status": "downloading", "entry_id": entry["id"],
                               "name": entry["name"], "file": "", "bytes_written": _have_bytes(entry),
                               "bytes_total": entry_size(entry), "speed": "", "error": "",
                               "started_at": int(time.time())})
        CANCEL.clear()
    threading.Thread(target=_run_download, args=(entry,), daemon=True).start()
    return 200, {"ok": True}


def cancel_catalog_download() -> tuple[int, dict]:
    """Stop the running download; its partial file stays for a later resume."""
    with DOWNLOAD_LOCK:
        if DOWNLOAD_STATE.get("status") not in _RUNNING:
            return 409, {"ok": False, "error": "No download is running."}
    CANCEL.set()
    return 200, {"ok": True}


def open_hf_search() -> tuple[int, dict]:
    """Open the Hugging Face model search in the system default browser."""
    if _offline_active:
        return 409, {"ok": False, "error": "Offline mode is on."}
    try:
        webbrowser.open(HF_SEARCH_URL, new=1)
    except Exception as exc:
        return 500, {"ok": False, "error": f"Could not open your browser: {exc}"}
    return 200, {"ok": True}
