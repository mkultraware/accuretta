# SPDX-License-Identifier: AGPL-3.0-only
"""How much VRAM llama.cpp itself thinks it may use, per device.

At every launch llama-server's --fit check (-ngl -1) compares its own memory
estimate against the free VRAM CUDA reports, minus --fit-target. When the plan
is over, it silently moves part of the model to the CPU, and a model the tuner
planned whole on the GPU runs several times slower. On a 4090 under Windows,
CUDA reports 23,036 MiB free on an idle card whatever else is open, while
nvidia-smi (the tuner's source) showed anything from 22,400 to 23,500. A Qwen4
context the tuner sized with nvidia-smi's larger figure was 158 MiB over
llama.cpp's own check at every start: writing fell from 138 to 3.6 tok/s
(2026-12-11).

So the launcher measures llama.cpp's figure while the card is idle (right
before a start, after the previous model stopped) and the tuner never plans past
it. With another CUDA process holding memory, a new process sees a distorted,
lower figure (18,197 MiB with a 22 GB model loaded), so the highest reading for
the same card is the one kept.
"""
from __future__ import annotations

import os
import re
import subprocess
import time

from accuretta.core.paths import SETTINGS_FILE
from accuretta.core.persistence import load_json
from accuretta.core.persistence import save_json
from accuretta.runtime.llama_bin import _fit_params_bin
from accuretta.security.child_env import _child_env

# The launcher's --fit-target: llama.cpp moves weights to the CPU at a start
# only when its estimate leaves less than this free on a device.
LLAMA_FIT_TARGET_MIB = 384
# What a plan leaves free of llama.cpp's figure: llama.cpp's own default
# --fit-target. Its estimate leaves out what the CUDA context and driver take
# (~460 MiB measured), and under Windows the last few hundred MiB past that go
# to shared system memory instead. IQ3_S Qwen4 on a 4090, 23,036 MiB free:
# 1,068 spare ran whole on the card (134 tok/s writing, ~5,000 reading); 917
# spare put 126 MiB in shared memory (102 writing, ~3,000 reading).
LLAMA_PLAN_MARGIN_MIB = 1024

_SETTINGS_KEY = "_llama_vram_budget"
# "|   - CUDA0 (RTX 4090)   | 24563 = 23036 + (15075 = ..." in llama.cpp's
# memory breakdown (common_memory_breakdown_print).
_BREAKDOWN = re.compile(r"\|\s*-\s*(\S+)\s*\([^)]*\)\s*\|\s*(\d+)\s*=\s*(\d+)\s*\+")


def _parse_breakdown(text: str) -> dict:
    """{device: (total MiB, free MiB)} from llama.cpp's first memory breakdown."""
    out: dict = {}
    for name, total, free in _BREAKDOWN.findall(text or ""):
        if name not in out:
            out[name] = (int(total), int(free))
    return out


def measure_llama_free(model_path: str) -> dict:
    """llama.cpp's free VRAM per device right now, from its fit tool (no model
    is loaded; ~0.7 s). {} when the tool is missing or says nothing."""
    exe = _fit_params_bin()
    if not exe or not model_path or not os.path.isfile(model_path):
        return {}
    try:
        r = subprocess.run([exe, "-m", model_path, "-c", "4096", "-ngl", "-1", "-fit", "on", "-lv", "4"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=60, env=_child_env(keep=("gpu",)),
                           creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0))
    except Exception:
        return {}
    return _parse_breakdown((r.stdout or "") + "\n" + (r.stderr or ""))


def remember_llama_free(model_path: str) -> dict:
    """Measure while the card is idle and keep the highest free figure per device
    (and card size: a different card starts over). Returns what is stored."""
    seen = measure_llama_free(model_path)
    if not seen:
        return llama_free_budget()
    try:
        raw = load_json(SETTINGS_FILE, {})
        if not isinstance(raw, dict):
            return {}
        old = raw.get(_SETTINGS_KEY) if isinstance(raw.get(_SETTINGS_KEY), dict) else {}
        devices = dict(old.get("devices") or {})
        for name, (total, free) in seen.items():
            prev = devices.get(name) if isinstance(devices.get(name), dict) else {}
            if prev.get("total") == total and int(prev.get("free") or 0) >= free:
                continue
            devices[name] = {"total": total, "free": free}
        new = {"devices": devices, "at": int(time.time())}
        if new["devices"] != old.get("devices"):
            raw[_SETTINGS_KEY] = new
            save_json(SETTINGS_FILE, raw)
        return new
    except Exception:
        return {}


def llama_free_budget() -> dict:
    """The stored figures: {"devices": {name: {"total", "free"}}}, or {}."""
    try:
        raw = load_json(SETTINGS_FILE, {})
        value = raw.get(_SETTINGS_KEY) if isinstance(raw, dict) else None
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def llama_usable_mib(device: str) -> float | None:
    """MiB of llama.cpp's own estimate a plan may use on this device (its free
    figure minus LLAMA_PLAN_MARGIN_MIB), or None when not measured."""
    entry = (llama_free_budget().get("devices") or {}).get(device)
    if not isinstance(entry, dict) or not entry.get("free"):
        return None
    return float(entry["free"]) - LLAMA_PLAN_MARGIN_MIB
