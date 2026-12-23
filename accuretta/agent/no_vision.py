# SPDX-License-Identifier: AGPL-3.0-only
"""What the model is told while it can't see pictures.

The tool texts used to say "you see the page as a picture, or a description when
you can't" whether or not a projector was loaded. On 2026-12-22 Mistral 5 Nano,
which has none, took that at its word while checking a Three.js page: a screenshot
script, a refused picture tool, a second screenshot, then the picture redrawn as
text characters. The errors that mattered came from the page's console.

So without vision the picture-only tools are hidden (tool_sets), these tool
descriptions say what a screenshot is still good for, and the system prompt says
to check with the page's errors, its text and the code.
"""
from __future__ import annotations

from accuretta.runtime.vision_ready import _model_sees_pictures
from accuretta.runtime.vision_ready import _vision_observation_available


def tool_description(spec: dict) -> str:
    """A tool's description as the loaded model should read it."""
    if spec.get("description_no_vision") and not _model_sees_pictures():
        return str(spec["description_no_vision"])
    return str(spec.get("description") or "")


def no_vision_prompt(has_browser: bool) -> str:
    """The system prompt's paragraph for a model that can't see, or ""."""
    if _vision_observation_available():
        return ""
    page = ("open the page with web_render (action=open: its text and console_errors)"
            if has_browser else "run it and read its output and errors")
    return (
        "pictures: the loaded model can't see images. never take or open a screenshot to check your "
        "own work, with any tool or script, even when the request or a skill asks for it. instead "
        f"{page}, read the code for what that can't show, fix what you find, and say in the final "
        "answer that the look itself wasn't checked. a screenshot is only for the user or a report. "
        "if the user wants you to look at a picture, tell them this model needs its vision file "
        "loaded (Settings → Vision projector)."
    )
