# SPDX-License-Identifier: AGPL-3.0-only
"""How much of the context one piece of text may take."""
from __future__ import annotations

from accuretta.core.settings import get_settings
from accuretta.runtime.llama_process import _llama_props_ctx


def share_of_context(least: int, most: int) -> int:
    """Characters worth a sixteenth of the model's context, within least..most:
    the full amount from 64k (16,000) or 128k (32,000) tokens on, less on a
    small context so the work keeps its room."""
    try:
        ctx = int(_llama_props_ctx() or get_settings().get("num_ctx") or 32768)
    except Exception:
        ctx = 32768
    return max(least, min(most, ctx * 4 // 16))
