# SPDX-License-Identifier: AGPL-3.0-only
"""Lines of the system prompt that only one model gets.

Mistral 5 Nano has two habits that the other models here don't show as much. In 47
saved answers a typical one was 40% written out in the thinking already (Glimmer and
Qwen4: 0%), and it looked things up about twice as often as Glimmer. Mistral's own
Vibe prompt tells its models to stop both (2026-12-30).

A line here is for the model it was seen on. Nothing shows that it helps another one,
so every other model's prompt stays as it was.
"""
from __future__ import annotations

import re
from pathlib import Path

from accuretta.core.settings import get_settings
from accuretta.runtime.llama_process import _llama
from accuretta.runtime.model_presets import _FINE_TUNE_NAME

# Nano only: Mistral 5 Flash shares the architecture, but was never tried here.
_NANO_NAME = re.compile(r"^(?:mistralai[-_ ])?(?:nemochonk|mistral[-_ ]?5(?:[._]0)?)[-_ ]?nano(?![a-z])", re.I)

_NANO_THINKING = "thinking: never draft your answer in your thinking. write it directly in your reply."
_NANO_LOOKUPS = (
    "looking things up: reuse what you already read in this chat. read it again only if it changed, was cut "
    "off, or a part is missing. don't search again to confirm a settled fact, unless the task needs a second source."
)


def _is_nano(model: str) -> bool:
    name = Path(str(model or "")).name
    return bool(_NANO_NAME.search(name)) and not _FINE_TUNE_NAME.search(name)


def model_prompt(include_tools: bool) -> str:
    """The lines for the model in use, or "". The loaded model decides; the chosen
    one only counts while none is loaded."""
    settings = get_settings()
    if not _is_nano(_llama.loaded_model() or settings.get("model_path") or settings.get("model") or ""):
        return ""
    return _NANO_THINKING + ("\n" + _NANO_LOOKUPS if include_tools else "")
