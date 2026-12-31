# SPDX-License-Identifier: AGPL-3.0-only
"""What the first-run setup shows: this PC's card and RAM, the llama.cpp on it (or
the one to download), and the models already here or worth downloading.

Facts only; the page puts them into words. Never returns the settings: they hold
the user's tokens.
"""
from __future__ import annotations

import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from accuretta.core.paths import USER_DIR
from accuretta.core.safe_fs import safe_exists
from accuretta.core.settings import _offline_active
from accuretta.core.settings import get_settings
from accuretta.runtime.gpu_detect import _registry_adapters
from accuretta.runtime.gpu_detect import detect_hardware_specs
from accuretta.runtime.gpu_detect import detect_vram_gb
from accuretta.runtime.llama_bin import find_llama_bin
from accuretta.runtime.llama_bin import llama_lacks
from accuretta.runtime.llama_process import _llama
from accuretta.runtime.llama_update import _install_root
from accuretta.runtime.llama_update import _latest
from accuretta.runtime.llama_update import llama_build_number
from accuretta.runtime.maya_find import _maya_engine_for
from accuretta.runtime.maya_find import _maya_only_model
from accuretta.runtime.model_catalog import DISK_MARGIN_BYTES
from accuretta.runtime.model_catalog import MODEL_CATALOG
from accuretta.runtime.model_catalog import _dest
from accuretta.runtime.model_catalog import _free_bytes
from accuretta.runtime.model_catalog import _have_bytes
from accuretta.runtime.model_catalog import _installed
from accuretta.runtime.model_catalog import _models_dir
from accuretta.runtime.model_catalog import _started
from accuretta.runtime.model_catalog import entry_size
from accuretta.runtime.model_display import model_display_info_for
from accuretta.runtime.model_files import find_all_gguf_files
from accuretta.runtime.model_files import find_mmproj_for
from accuretta.runtime.model_files import find_spec_draft_for
from accuretta.runtime.model_files import scan_gguf_dir
from accuretta.runtime.model_folders import suggest_models_dir
from accuretta.runtime.system_ram import _system_ram_info


# About what each engine package weighs, shown when GitHub can't be asked.
_ENGINE_BYTES = {"CUDA": 800_000_000, "VULKAN": 31_000_000, "CPU": 28_000_000}

# Room an engine needs while it's unpacked beside its own download.
ENGINE_ROOM = {"CUDA": 2_500_000_000, "VULKAN": 300_000_000, "CPU": 300_000_000}

# Below this a card's memory is graphics built into the processor.
_REAL_CARD_GB = 2.0

# A model this size or smaller runs on the processor alone.
_NO_CARD_VRAM_GB = 6.0

# Files that aren't chat models: embedders and rerankers, and llama.cpp's own
# vocabulary-only test files (a few MB each).
_NOT_CHAT_ARCHES = {"bert", "nomic-bert", "nomic-bert-moe", "jina-bert-v2", "jina-bert-v3", "modern-bert",
                    "neo-bert", "eurobert", "gemma-embedding", "t5encoder", "clip", "whisper"}
_NOT_CHAT_NAME = re.compile(r"(?<![a-z])(embed|embedding|embeddings|rerank|reranker)(?![a-z])", re.IGNORECASE)
_MIN_MODEL_BYTES = 100_000_000


def short_card_name(name: str) -> str:
    """"NVIDIA GeForce RTX 4050 Laptop GPU" -> "RTX 4050 Laptop"."""
    text = re.sub(r"\((?:R|TM|C)\)", " ", str(name or ""), flags=re.IGNORECASE)
    text = re.sub(r"\b(?:NVIDIA|GeForce|AMD|Intel|GPU|Graphics|Corporation)\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bRadeon\b(?=.*\bRX\b)", " ", text, flags=re.IGNORECASE)
    return " ".join(text.split())


def setup_hardware() -> dict:
    """{card: {name, gb, count} or None, ram_gb, kind}: the graphics card (all of
    them together when there are several), the RAM as it's sold, and which
    llama.cpp build suits the PC."""
    det = detect_vram_gb() or {}
    gpus = det.get("gpus") or []
    card, kind = None, "CPU"
    if gpus:
        card = {"name": short_card_name(gpus[0]["name"]), "count": len(gpus),
                "gb": round(sum(float(g.get("total_gb") or 0) for g in gpus))}
        kind = "CUDA"
    else:
        kind = str(detect_hardware_specs().get("recommended_build") or "CPU").upper()
        real = [a for a in _registry_adapters() if a["total_gb"] >= _REAL_CARD_GB]
        if real:
            card = {"name": short_card_name(real[0]["name"]), "count": 1, "gb": round(real[0]["total_gb"])}
    info = _system_ram_info()
    # Windows reports what's left after its own share (31.7 of 32 GB): back to
    # the size on the box, which comes in steps of 4 GB on anything recent.
    gib = info[0] * 1e9 / 1024 ** 3 if info else 0
    return {"card": card, "kind": kind,
            "ram_gb": math.ceil(gib / 4 - 0.02) * 4 if gib >= 6 else round(gib)}


def _entry_reason(entry: dict, hw: dict) -> dict:
    """Why a catalogue model doesn't suit this PC: {"ram": 24} or {"card": 20}
    (what it needs, in GB), or {} when it does."""
    if hw["ram_gb"] and hw["ram_gb"] < entry["min_ram_gb"]:
        return {"ram": round(entry["min_ram_gb"])}
    card_gb = (hw["card"] or {}).get("gb") or 0
    if card_gb < entry["min_vram_gb"] and entry["min_vram_gb"] > _NO_CARD_VRAM_GB:
        return {"card": round(entry["min_vram_gb"])}
    return {}


def _catalog_choices(hw: dict, server: str) -> list[dict]:
    """The catalogue for this PC: what suits it first, best first."""
    fits, rest = [], []
    for entry in MODEL_CATALOG:
        reason = _entry_reason(entry, hw)
        if not reason and server and llama_lacks(entry.get("arch") or {}, server):
            reason = {"engine": True}
        item = {"id": entry["id"], "name": entry["name"], "about": entry.get("short") or entry["blurb"],
                "size": entry_size(entry), "have": _have_bytes(entry), "started": _started(entry), "here": _installed(entry),
                "folder": str(_dest(entry, entry["files"][0]).parent), "needs": reason}
        (rest if reason else fits).append(item)
    if fits:
        fits[0]["best"] = True
        best = next(e for e in MODEL_CATALOG if e["id"] == fits[0]["id"]).get("short_best")
        if best:
            fits[0]["about"] = best if hw["card"] else best.replace("your card", "this PC")
    elif rest:
        # Nothing suits a very small PC. The smallest still runs, slowly, and
        # is better than a setup with nothing to pick.
        least = min(rest, key=lambda e: e["size"])
        rest.remove(least)
        least.update(needs={}, about="Small, but it may be slow on this PC.")
        fits = [least]
    return fits + rest


def _is_chat_model(entry: dict, info: dict | None = None) -> bool:
    if int(entry.get("size") or 0) < _MIN_MODEL_BYTES or _NOT_CHAT_NAME.search(str(entry.get("name") or "")):
        return False
    return str((info or {}).get("architecture") or "").lower() not in _NOT_CHAT_ARCHES


def _models_here() -> tuple[str, list[dict]]:
    """(folder, chat models in it): the models folder, or on a new PC the folder
    that holds the most models."""
    folder = str(get_settings().get("models_dir") or "").strip()
    if not folder:
        folder = suggest_models_dir([m for m in find_all_gguf_files() if _is_chat_model(m)])
    if not folder or not safe_exists(folder):
        return folder, []
    out = []
    for m in scan_gguf_dir(folder):
        info = model_display_info_for(m)
        if _is_chat_model(m, info):
            out.append({**m, **info})
    return folder, out


def _found_choices(files: list[dict], hw: dict, server: str) -> list[dict]:
    """The models on this PC as choices: the one in use first, then what runs best
    here, then the rest; what can't run is last and says what it needs."""
    current = _llama.loaded_model() or str(get_settings().get("model_path") or "")
    known = {}
    for i, entry in enumerate(MODEL_CATALOG):
        known[_dest(entry, entry["files"][0]).name.lower()] = (i, entry)
    card_bytes = ((hw["card"] or {}).get("gb") or _NO_CARD_VRAM_GB) * 1024 ** 3
    rows = []
    for m in files:
        path = m["path"]
        place, entry = known.get(Path(path).name.lower(), (0, None))
        needs = {}
        if m.get("parts_missing"):
            needs = {"part": int(m["parts_missing"])}
        elif not _maya_engine_for(path):
            if _maya_only_model(path):
                needs = {"maya": True}
            elif server and llama_lacks({"general.architecture": m.get("architecture") or "",
                                         "tokenizer.ggml.model": m.get("tokenizer_model") or "",
                                         "tokenizer.ggml.pre": m.get("tokenizer_pre") or ""}, server):
                needs = {"engine": True}
        size = int(m.get("size") or 0)
        if current and os.path.normcase(current) == os.path.normcase(path):
            rank = (0, 0)
        elif entry is not None and not _entry_reason(entry, hw):
            rank = (1, place)
        elif size + 1.5 * 1024 ** 3 <= card_bytes:
            rank = (2, -size)
        else:
            rank = (3, size)
        rows.append(((bool(needs), *rank), {
            "id": path, "name": entry["name"] if entry else m.get("display_name") or m["name"],
            "quant": m.get("quant") or "", "size": size, "here": True, "needs": needs,
            "entry_id": entry["id"] if entry else ""}))
    rows.sort(key=lambda r: r[0])
    out = [item for _, item in rows]
    for item in out:
        if item["needs"]:
            continue
        # Its companions, which load with it by themselves.
        try:
            item["drafter"] = bool((find_spec_draft_for(item["id"]) or {}).get("matched"))
            item["vision"] = bool(find_mmproj_for(item["id"]))
        except Exception:
            pass
    return out


def setup_engine(kind: str, look_up: bool = True) -> dict:
    """The llama.cpp on this PC, or what to download: {found, path, folder, build}
    or {found: False, kind, bytes, ...}. One nobody picked (found on the PATH or
    in a usual folder) that is too old for the newest models counts as missing."""
    configured = str(get_settings().get("llama_bin") or "").strip()
    server = find_llama_bin() or ""
    old = {}
    if server:
        out = {"found": True, "path": server, "folder": str(Path(server).parent),
               "ours": _install_root(server) is not None,
               "build": llama_build_number(server)}
        picked = bool(configured) and os.path.normcase(configured) == os.path.normcase(server)
        if picked or os.name != "nt" or not any(llama_lacks(e.get("arch") or {}, server) for e in MODEL_CATALOG):
            return out
        old = {"old_folder": out["folder"], "old_build": out["build"]}
    out = {"found": False, "kind": kind, "bytes": _ENGINE_BYTES.get(kind, 0), "build": 0,
           "can_download": os.name == "nt" and not _offline_active, **old}
    if out["can_download"] and look_up:
        latest = _latest(kind)
        size = sum(int(a.get("size") or 0) for a in latest.get("assets") or [])
        if size:
            out["bytes"] = size
    return out


def setup_scan() -> dict:
    """Everything the setup screen shows. The slow parts (the drives, GitHub) run
    side by side."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        here = pool.submit(_models_here)
        hw = setup_hardware()
        engine = setup_engine(hw["kind"])
        folder, files = here.result()
    server = engine["path"] if engine["found"] else ""
    found = _found_choices(files, hw, server)
    catalog = _catalog_choices(hw, server)
    models, more = catalog, []
    usable = any(not m["needs"] for m in found)
    if usable:
        # The best model to download is offered last, behind "Show more", for a PC
        # that only has something old or odd on it.
        have = {m["entry_id"] for m in found}
        extra = [c for c in catalog if c.get("best") and c["id"] not in have and not _offline_active]
        models, more = found[:3], found[3:] + extra
    target = _models_dir() if str(get_settings().get("models_dir") or "").strip() or not usable else Path(folder)
    return {
        "offline": bool(_offline_active),
        "windows": os.name == "nt",
        "hardware": hw,
        "engine": engine,
        "models": models,
        "more": more,
        "found": usable,
        "folder": str(Path(folder)) if usable else str(target),
        "free": _free_bytes(target),
        "margin": DISK_MARGIN_BYTES,
        "engine_free": _free_bytes(USER_DIR),
        "engine_room": ENGINE_ROOM.get(hw["kind"], 0),
        "same_drive": Path(target).drive.lower() == USER_DIR.drive.lower(),
        "loaded": _llama.loaded_model() if _llama.is_running() else "",
    }
