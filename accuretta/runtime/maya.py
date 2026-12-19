# SPDX-License-Identifier: AGPL-3.0-only
"""Maya engine helpers: KV-cache size per token, the matching drafter, CUDA folders, child processes.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import os
from accuretta.core.processes import _process_parent_map
from pathlib import Path


def _maya_kv_bytes_per_token(meta: dict) -> int:
    """Bytes of maya's FP8 KV cache per token of context: K and V of every
    layer visit without a sliding window (the windowed ones are a fixed ring,
    counted in _MAYA_FIXED_GIB). Inkling 2 Mini: 8 of 48 visits x 8 KV heads x
    (128 + 128) = 16 KiB, as the engine reports."""
    keys = meta.get("keys") or {}
    arch = str(meta.get("architecture") or "")
    kv_heads = int(meta.get("head_count_kv") or 8)
    key_len = int(meta.get("key_length") or 128)
    width = key_len + int(meta.get("value_length") or key_len)
    pattern = keys.get(f"{arch}.attention.sliding_window_pattern")
    if isinstance(pattern, list) and pattern:
        full = sum(1 for x in pattern if not x)
    else:
        full = int(meta.get("block_count") or 48) // 6
    return max(1, full) * kv_heads * width


def _maya_drafter_for(model_path: str) -> str:
    """Thinking Machines' drafter beside the model: mtp.safetensors, or another
    *mtp*.safetensors in the same folder. "" when there is none."""
    folder = Path(model_path).parent
    exact = folder / "mtp.safetensors"
    if exact.is_file():
        return str(exact)
    try:
        found = sorted(p for p in folder.glob("*mtp*.safetensors") if p.is_file())
    except OSError:
        found = []
    return str(found[0]) if found else ""


def _maya_cuda_dirs(engine: dict) -> list[str]:
    """Folders with the CUDA runtime DLLs maya-ik2 links (cudart64_*, cublas64_*),
    newest toolkit first. A toolkit installed after the bridge started isn't on
    its PATH yet, so look where NVIDIA's installer puts it. [] off Windows or
    when the DLLs sit beside the engine."""
    if os.name != "nt":
        return []
    try:
        if any(Path(engine.get("engine") or "").parent.glob("cudart64_*.dll")):
            return []
    except OSError:
        pass
    bases = []
    for name, value in os.environ.items():
        if name.upper() == "CUDA_PATH" or name.upper().startswith("CUDA_PATH_V"):
            bases.append(Path(value))
    toolkit = Path(os.environ.get("ProgramW6432") or os.environ.get("PROGRAMFILES") or "C:/Program Files") \
        / "NVIDIA GPU Computing Toolkit" / "CUDA"
    try:
        bases += sorted((p for p in toolkit.glob("v*") if p.is_dir()), reverse=True)
    except OSError:
        pass
    out: list[str] = []
    for base in bases:
        for sub in (base / "bin" / "x64", base / "bin"):
            try:
                if any(sub.glob("cudart64_*.dll")) and str(sub) not in out:
                    out.append(str(sub))
            except OSError:
                continue
    return out


def _process_children(pid: int) -> list[int]:
    """Every process below `pid` (children, grandchildren). [] when it can't be told."""
    parents: dict[int, list[int]] = {}
    for child, ppid in _process_parent_map().items():
        parents.setdefault(ppid, []).append(child)
    out: list[int] = []
    todo = [int(pid)]
    while todo:
        for child in parents.get(todo.pop(), []):
            if child != pid and child not in out:
                out.append(child)
                todo.append(child)
    return out


# ---- maya-nemochonk (Mistral 5 Nano) ----------------------------------------
_NEMOCHONK_BACKENDS_CACHE: dict = {}


def nemochonk_backend(engine_exe: str, env: dict | None = None) -> str:
    """The GPU backend this maya-nemochonk build carries ("cuda", "hip" or
    "sycl"; the engine's own --backends list), "cpu" when it has none. Its
    default is cpu, so the launch always names one."""
    try:
        st = os.stat(engine_exe)
    except OSError:
        return "cpu"
    key = (os.path.normcase(engine_exe), st.st_size, int(st.st_mtime))
    hit = _NEMOCHONK_BACKENDS_CACHE.get(key)
    if hit is None:
        import subprocess
        try:
            r = subprocess.run([engine_exe, "--backends"], capture_output=True, text=True, timeout=60, env=env,
                               creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0))
            have = (r.stdout or "").split()
        except (OSError, subprocess.SubprocessError):
            have = []
        hit = next((b for b in ("cuda", "hip", "sycl") if b in have), "cpu")
        _NEMOCHONK_BACKENDS_CACHE[key] = hit
    return hit


# Measured for Mistral 5 Nano on an RTX 4090 + 31 GB RAM (2026-12-18, Maya-M
# IQ3_S, 512K):
# - lookup drafting on one card under 60 GB: it drafts from text already in
#   the conversation (an edited file, tool output), costs no VRAM and every
#   draft is checked, so answers don't change. Returning a 3,300-token file with
#   one rename: 154 tok/s against 47 with drafting off; plain writing 49-60
#   against 43-48. The MTP block (Project Maya's "auto"/"on") takes 1.4 GiB of
#   expert room and barely drafts there: 138 tok/s on the same edit and 20%
#   slower reading, so only bigger cards use it;
# - an 8-bit cache from 128K: 1.33 GiB at 256K, 2.66 at 512K, 5.31 at 1M;
# - 2 GB of VRAM kept free on Windows, which pages a full card to RAM: with the
#   default 0.4 GB a long prompt's buffers filled it;
# - prompt batches of 4,096 tokens: with any expert on the SSD the engine
#   otherwise reads prompts 64 tokens at a time and loads those experts again
#   for each batch (~50 tok/s reading instead of 700-1,050).
_NEMOCHONK_SAMPLING = {"temperature": 1.0, "top_p": 1.0, "min_p": 0.005}   # Maya's defaults for Nano


def nemochonk_max_tokens(answer_room: int, current: int, ctx_room: int) -> int:
    """max_tokens for a Mistral 5 Nano request. maya's server keeps a quarter of
    max_tokens (512 to 8,192) for the answer and gives the thinking the rest, so
    the answer's own room (`answer_room`, up to 8,192) needs four times that in
    all: 8,192 -> 32,768, of which the thinking may use 24,575. Never below what
    was sent (`current`) nor above the context left (`ctx_room`)."""
    want = 4 * max(512, min(int(answer_room or 0), 8192))
    return max(int(current), min(want, int(ctx_room)))


def nemochonk_launch(model_path: str, ctx: int, backend: str, gpus: list, mmproj: str = "",
                     vision_gpu: bool = False, drafting_allowed: bool = True, windows: bool | None = None) -> dict:
    """The engine arguments and environment maya-nemochonk starts with (see
    above). `gpus` is detect_vram_gb()'s list ({total_gb, ...} per card);
    drafting_allowed False is the user's Speculative decoding: off."""
    windows = (os.name == "nt") if windows is None else windows
    totals = [float((g or {}).get("total_gb") or 0) for g in (gpus or [])]
    one_small_card = len(totals) <= 1 and (not totals or totals[0] < 60)
    drafting = "off" if not drafting_allowed else ("lookup" if one_small_card else "auto")
    args = ["--backend", backend, "--model", model_path, "--max-context", str(int(ctx)),
            "--kv", "q8" if int(ctx) >= 131072 else "f16", "--drafting", drafting]
    if windows and backend != "cpu":
        args += ["--reserve-gb", "2.0"]
    if mmproj:
        args += ["--mmproj", mmproj] + ([] if vision_gpu else ["--vision-cpu"])
    return {"args": args, "env": {"MAYA_NC_BATCH_MAX": "4096"}, "drafting": drafting}
