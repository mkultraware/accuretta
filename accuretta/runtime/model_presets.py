# SPDX-License-Identifier: AGPL-3.0-only
"""Per-model presets matched by file name: vendor sampling, model features, and
the overrides for turns without tools.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import re
from accuretta.core.settings import get_settings
from pathlib import Path


# (filename pattern, vendor sampling, model features, no-tools overrides).
# Features: "subagents" exposes spawn_subagent (the model was trained on that
# exact orchestration schema); "vendor_agentic_sampling" keeps the profile on
# tool turns instead of the generic agentic clamp in run_chat_turn;
# "native_prior_thinking" sends earlier reasoning verbatim, for templates that
# render it back as reasoning (Nanbeige4.3: its card recommends keeping it for
# multi-turn tool use, and its template keeps it by default). The
# no-tools overrides apply to turns without tools (IDE mode) for vendors that
# publish separate chat and agentic sampling.
_MODEL_SAMPLING_PRESETS: tuple[tuple[re.Pattern, dict, frozenset, dict], ...] = (
    (re.compile(r"sage[-_ ]?a1[._-]?5", re.I),
     {"temperature": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0.0,
      "repeat_penalty": 1.0, "presence_penalty": 1.5, "frequency_penalty": 0.0},
     frozenset({"subagents", "vendor_agentic_sampling"}),
     {}),
    # Nanbeige4.3 model card: agentic / tool use temp 1.0, top_p 0.95; reasoning
    # and chat temp 0.6, top_p 0.95. Nothing else is set, so the other samplers
    # are off, as on the vendor's vLLM / SGLang setups (top_k 0 = disabled).
    # "4.3" as a version only: Nanbeige4-3B is a different (3B) model.
    (re.compile(r"nanbeige[-_ ]?4[._]3(?![\db])", re.I),
     {"temperature": 1.0, "top_p": 0.95, "top_k": 0, "min_p": 0.0,
      "repeat_penalty": 1.0, "presence_penalty": 0.0, "frequency_penalty": 0.0},
     frozenset({"vendor_agentic_sampling", "native_prior_thinking"}),
     {"temperature": 0.6}),
    # Inkling 2 (Thinking Machines): generation_config.json is do_sample with
    # temperature 1.0 and nothing else, so the other samplers are off. Under the
    # generic agentic clamp (0.4, top_k 40, min_p 0.05) Mini's reasoning went in
    # circles on tool turns until maya's loop guard ended it (2026-11-21).
    (re.compile(r"inkling", re.I),
     {"temperature": 1.0, "top_p": 1.0, "top_k": 0, "min_p": 0.0,
      "repeat_penalty": 1.0, "presence_penalty": 0.0, "frequency_penalty": 0.0},
     frozenset({"vendor_agentic_sampling"}),
     {}),
    # Qwen4 model card (2026-12): thinking mode temp 1.0, top_p 0.95, top_k 20,
    # min_p 0, no penalties; the card gives no separate agentic set, so tool
    # turns keep it too. Its template keeps earlier reasoning by default
    # (preserve_thinking), so earlier reasoning goes back verbatim, which also
    # keeps the cached prompt intact between turns. Non-thinking rounds get
    # the card's other set (_NO_THINK_SAMPLING_PRESETS). "Qwen4" only, not a
    # later Qwen4.5, whose card may differ.
    (re.compile(r"qwen[-_ ]?4(?![\d.])", re.I),
     {"temperature": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0.0,
      "repeat_penalty": 1.0, "presence_penalty": 0.0, "frequency_penalty": 0.0},
     frozenset({"vendor_agentic_sampling", "native_prior_thinking"}),
     {}),
    # Agnes 3.1 Flash model card and generation_config.json (2026-12): temp 1.0,
    # top_p 0.95, top_k 20, min_p 0, no penalties. Its template sets
    # preserve_thinking = true by default, so earlier reasoning stays verbatim
    # across turns and keeps the hybrid prompt cache intact.
    (re.compile(r"agnes[-_ ]?3[._]1(?!\d)", re.I),
     {"temperature": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0.0,
      "repeat_penalty": 1.0, "presence_penalty": 0.0, "frequency_penalty": 0.0},
     frozenset({"vendor_agentic_sampling", "native_prior_thinking"}),
     {}),
    # Muse Glimmer 1.5 model card (Meta, 2026-12): temperature 1.0, top_p 0.95,
    # top_k 64, with no separate agentic set, so tool turns keep it too (the
    # GGUF's general.sampling keys say the same). No "native_prior_thinking":
    # its template reads earlier reasoning only from reasoning_content (and
    # renders it as to=self), never from <think> inside content. Sent inline,
    # the model saw "<think>" text in its own past answers and began writing
    # literal <think> blocks into its replies (2026-12-19). The default path
    # sends the current task's reasoning in reasoning_content instead.
    # "1.5" only: Glimmer 1.0's card may differ.
    (re.compile(r"muse[-_ ]?glimmer[-_ ]?1[._]5(?!\d)", re.I),
     {"temperature": 1.0, "top_p": 0.95, "top_k": 64, "min_p": 0.0,
      "repeat_penalty": 1.0, "presence_penalty": 0.0, "frequency_penalty": 0.0},
     frozenset({"vendor_agentic_sampling"}),
     {}),
)


# Sampling for rounds that don't think (thinking switched off, or a round
# forced to answer directly), for vendors that publish a separate set.
_NO_THINK_SAMPLING_PRESETS: tuple[tuple[re.Pattern, dict], ...] = (
    # Qwen4 model card, non-thinking mode.
    (re.compile(r"qwen[-_ ]?4(?![\d.])", re.I),
     {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0,
      "repeat_penalty": 1.0, "presence_penalty": 1.5}),
)


# Models that never took a wrong tool for one described at the end of the chat
# (steady_tools). Only what was measured: the same request asked 20 to 25 times per
# case on the real model, tools late against tools on top, then whole jobs
# (2026-12-28). A model that isn't here gets every tool on top, and reads the chat
# again when some are loaded. Glimmer and Qwen3.8 are as sure as with the list on
# top; Nano sometimes lists the tools or plans first, and got every job right.
# Qwen4 is left out on purpose: several messages later it named the right
# tool in its thinking and then called run_powershell: 48 of 145 tries went wrong
# against 1 of 40 with the list on top, whatever the wording. A fine-tune is
# another model.
_LATE_TOOLS_PRESETS: tuple[re.Pattern, ...] = (
    re.compile(r"^muse[-_ ]?glimmer[-_ ]?1[._]5(?!\d)", re.I),
    re.compile(r"^qwen[-_ ]?3[._]8[-_ ]?27b", re.I),
    re.compile(r"^nemochonk[-_ ]?nano", re.I),
)
_FINE_TUNE_NAME = re.compile(r"ablit|uncensor|heretic|derestrict|fine-?tun|distill|merge|lora", re.I)


def _calls_late_tools(model_path: str) -> bool:
    name = Path(str(model_path or "")).name
    return not _FINE_TUNE_NAME.search(name) and any(p.search(name) for p in _LATE_TOOLS_PRESETS)


def _model_no_think_preset(model_path: str) -> dict:
    name = Path(str(model_path or "")).name
    for pattern, sampling in _NO_THINK_SAMPLING_PRESETS:
        if name and pattern.search(name):
            return dict(sampling)
    return {}


def _model_preset_entry(model_path: str) -> tuple[dict, frozenset, dict]:
    name = Path(str(model_path or "")).name
    for pattern, sampling, features, no_tools in _MODEL_SAMPLING_PRESETS:
        if name and pattern.search(name):
            return dict(sampling), features, dict(no_tools)
    return {}, frozenset(), {}


def _model_preset(model_path: str) -> tuple[dict, frozenset]:
    sampling, features, _no_tools = _model_preset_entry(model_path)
    return sampling, features


def _model_features(model_path: str = "") -> frozenset:
    """Feature flags for the given (default: currently selected) model."""
    if not model_path:
        try:
            model_path = str(get_settings().get("model_path") or "")
        except Exception:
            model_path = ""
    return _model_preset(model_path)[1]
