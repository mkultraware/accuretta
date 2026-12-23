# SPDX-License-Identifier: AGPL-3.0-only
"""Whether the first-run setup should open by itself.

Decided here, on the server, before the page is drawn. The page used to decide:
it showed the setup first and hid it once a scan of every drive had come back,
so people whose app was long set up saw it flash by.
"""
from __future__ import annotations

import time

from accuretta.core.paths import DATA
from accuretta.core.persistence import load_json
from accuretta.core.persistence import save_json
from accuretta.core.settings import get_settings


SETUP_STATE_FILE = DATA / "setup_state.json"


def _state() -> str:
    data = load_json(SETUP_STATE_FILE, {})
    return str(data.get("state") or "") if isinstance(data, dict) else ""


def mark_setup(state: str) -> None:
    """"done" (finished or skipped) or "started". Started never undoes done: a
    setup opened again from Settings doesn't make the app a new one."""
    current = _state()
    if state == current or (state == "started" and current == "done"):
        return
    save_json(SETUP_STATE_FILE, {"state": state, "at": int(time.time())})


def setup_needed() -> bool:
    """True on a PC that has never been set up, or whose setup was begun and not
    finished (closed in the middle of a download)."""
    state = _state()
    if state:
        return state != "done"
    s = get_settings()
    set_up = str(s.get("model_path") or "").strip() or (
        str(s.get("llama_bin") or "").strip() and str(s.get("models_dir") or "").strip())
    if set_up:
        # Set up before this file existed. Remembered, so emptying one of those
        # settings later doesn't bring the setup back.
        mark_setup("done")
        return False
    return True
