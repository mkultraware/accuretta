# SPDX-License-Identifier: AGPL-3.0-only
"""The sampling settings a model's maker recommends (temperature, top-p, repetition
penalty and so on), for any model file.

Looked up in this order, first hit wins:
  1. a preset for the file's name (model_presets.py, taken from the model card);
  2. the values inside the model file: llama.cpp's converter copies the maker's
     generation_config.json into "general.sampling.*";
  3. a known family, by the file's name or by the names inside the file (a fine-tune
     says which model it was made from). For files made before converters wrote (2).

A model found here also keeps its own values while it works with tools; only a model
nothing is known about gets the general agentic clamp (chat_loop.py).
"""
from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import NamedTuple

from accuretta.runtime.gguf import read_gguf_metadata
from accuretta.runtime.model_presets import _MODEL_SAMPLING_PRESETS
from accuretta.runtime.model_presets import _NO_THINK_SAMPLING_PRESETS


class Recommended(NamedTuple):
    sampling: dict      # all seven sampling settings, {} when nothing is known
    source: str         # "preset", "file", "family" or ""
    no_tools: dict      # what differs on turns without tools
    no_think: dict      # what differs on rounds that don't think


# What a maker leaves out is off, as it is on the vLLM / SGLang setups they run.
_OFF = {"temperature": 1.0, "top_p": 1.0, "top_k": 0, "min_p": 0.0,
        "repeat_penalty": 1.0, "presence_penalty": 0.0, "frequency_penalty": 0.0}


# GGUF key -> (our setting, lowest, highest). A value outside is ignored.
_FILE_KEYS = {
    "general.sampling.temp": ("temperature", 0.0, 2.0),
    "general.sampling.top_p": ("top_p", 0.01, 1.0),
    "general.sampling.top_k": ("top_k", -1, 1000),
    "general.sampling.min_p": ("min_p", 0.0, 1.0),
    "general.sampling.penalty_repeat": ("repeat_penalty", 0.5, 2.0),
}


_QWEN_NO_THINK = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0,
                  "repeat_penalty": 1.0, "presence_penalty": 1.5}


# (name pattern, sampling, turns without tools, rounds that don't think). Read from the
# makers' model cards and generation_config.json on 2026-12-24.
_FAMILIES: tuple[tuple[re.Pattern, dict, dict, dict], ...] = (
    (re.compile(r"qwen[-_ ]?3[._][68](?!\d)", re.I),
     {"temperature": 1.0, "top_p": 0.95, "top_k": 20}, {}, _QWEN_NO_THINK),
    # Its card has two thinking sets: one for exact coding work, one for general tasks.
    (re.compile(r"qwen[-_ ]?3[._]5(?!\d)", re.I),
     {"temperature": 0.6, "top_p": 0.95, "top_k": 20},
     {"temperature": 1.0, "presence_penalty": 1.5}, _QWEN_NO_THINK),
    (re.compile(r"qwen[-_ ]?3[-_ ]coder[-_ ](?:30|480)b", re.I),
     {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "repeat_penalty": 1.05}, {}, {}),
    (re.compile(r"qwen[-_ ]?3[-_ ][\d.]+b\b.*instruct", re.I),
     {"temperature": 0.7, "top_p": 0.8, "top_k": 20}, {}, {}),
    (re.compile(r"qwen[-_ ]?3[-_ ][\d.]+b(?![a-z\d])", re.I),
     {"temperature": 0.6, "top_p": 0.95, "top_k": 20}, {},
     {"temperature": 0.7, "top_p": 0.8, "top_k": 20}),
    # The 9B's card has the same two sets; the 35B's files carry their own values.
    (re.compile(r"ornith[-_ ]?1[._]5[-_ ]9b", re.I),
     {"temperature": 0.6, "top_p": 0.95, "top_k": 20},
     {"temperature": 1.0, "presence_penalty": 1.5}, {}),
    (re.compile(r"ornith[-_ ]?1[._]5(?!\d)", re.I),
     {"temperature": 1.0, "top_p": 0.95, "top_k": 20}, {}, {}),
    (re.compile(r"cascade[-_ ]?3(?![\d.])", re.I),
     {"temperature": 1.0, "top_p": 0.95}, {}, {}),
    (re.compile(r"gemma[-_ ]?[34](?![\d.])", re.I),
     {"temperature": 1.0, "top_p": 0.95, "top_k": 64}, {}, {}),
    (re.compile(r"gpt[-_ ]?oss", re.I), {"temperature": 1.0}, {}, {}),
    (re.compile(r"llama[-_ ]?3[._]3(?!\d)", re.I), {"temperature": 0.6, "top_p": 0.9}, {}, {}),
    (re.compile(r"devstral[-_ ]small[-_ ]2(?!\d)", re.I), {"temperature": 0.15}, {}, {}),
)


# What each model file says, by (path, size, time changed): the header is read once.
_FILE_FACTS: dict[tuple, tuple[dict, tuple[str, ...]]] = {}


def _facts_from_keys(keys: dict) -> tuple[dict, tuple[str, ...]]:
    found: dict = {}
    for key, (setting, low, high) in _FILE_KEYS.items():
        value = keys.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            continue
        if not low <= value <= high:
            continue
        # Stored as 32-bit floats: 0.95 comes back as 0.949999988.
        found[setting] = max(0, int(value)) if setting == "top_k" else round(float(value), 4)
    names = [keys.get("general.name"), keys.get("general.basename")]
    names += [v for k, v in keys.items()
              if str(k).startswith("general.base_model.") and str(k).endswith(".name")]
    # A set without a temperature is not a recommendation on how to run the model.
    return (found if "temperature" in found else {},
            tuple(n for n in names if isinstance(n, str) and n.strip()))


def _file_facts(model_path: str) -> tuple[dict, tuple[str, ...]]:
    """(sampling values inside the model file, the model names it gives)."""
    try:
        st = os.stat(model_path)
    except (OSError, ValueError):
        return {}, ()
    key = (str(model_path), st.st_size, st.st_mtime_ns)
    if key not in _FILE_FACTS:
        # The general.* keys come before the tokenizer, so the first MB has them. Read on
        # only when they weren't there and the header goes on.
        meta = read_gguf_metadata(model_path, max_bytes=1024 * 1024, retry_bytes=0)
        facts = _facts_from_keys(meta.get("keys") or {})
        if not facts[0] and meta.get("parse_status") == "truncated":
            facts = _facts_from_keys(read_gguf_metadata(model_path).get("keys") or {})
        _FILE_FACTS[key] = facts
    return _FILE_FACTS[key]


def recommended_sampling(model_path: str) -> Recommended:
    """What this model's maker recommends. Empty (source "") when nothing is known."""
    name = Path(str(model_path or "")).name
    if not name:
        return Recommended({}, "", {}, {})
    in_file, inner = _file_facts(str(model_path))
    names = (name, *inner)
    preset = next(((s, nt) for n in names for p, s, _f, nt in _MODEL_SAMPLING_PRESETS
                   if p.search(n)), None)
    by_name = any(p.search(name) for p, *_ in _MODEL_SAMPLING_PRESETS)
    family = next((f for n in names for f in _FAMILIES if f[0].search(n)), None)
    no_think = next((s for n in names for p, s in _NO_THINK_SAMPLING_PRESETS if p.search(n)),
                    family[3] if family else {})
    if preset and by_name:
        sampling, source, no_tools = preset[0], "preset", preset[1]
    elif in_file:
        sampling, source = in_file, "file"
        no_tools = preset[1] if preset else family[2] if family else {}
    elif preset or family:
        sampling, no_tools = preset if preset else (family[1], family[2])
        source = "family"
    else:
        return Recommended({}, "", {}, {})
    return Recommended({**_OFF, **sampling}, source, dict(no_tools), dict(no_think))


def same_number(a, b) -> bool:
    """1 and 1.0 are the same setting, and so are 0.95 and "0.95"."""
    try:
        return abs(float(a) - float(b)) < 1e-6
    except (TypeError, ValueError):
        return a == b
