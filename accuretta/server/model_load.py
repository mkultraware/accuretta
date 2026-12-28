# SPDX-License-Identifier: AGPL-3.0-only
"""Switching to a model: the checks before it, its tune and sampling, and the start.

Moved out of http_handler.py (POST /api/models/load) unchanged, so the first-run
setup loads a model through the very same steps as the model menu.
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

from accuretta.agent import head_start
from accuretta.agent.context_estimate import _is_gemma_model
from accuretta.agent.native_tools import _warmup_tool_grammar
from accuretta.core.events import broadcast_event
from accuretta.core.paths import SETTINGS_FILE
from accuretta.core.persistence import save_json
from accuretta.core.safe_fs import safe_exists
from accuretta.core.settings import _normalized_mmproj_mode
from accuretta.core.settings import get_settings
from accuretta.runtime.gguf import read_gguf_metadata
from accuretta.runtime.gguf_split import gguf_split_parts
from accuretta.runtime.gguf_split import is_secondary_split
from accuretta.runtime.llama_bin import llama_lacks
from accuretta.runtime.llama_process import _llama
from accuretta.runtime.maya_find import _maya_engine_for
from accuretta.runtime.maya_find import _maya_only_model
from accuretta.runtime.maya_find import find_maya_engine
from accuretta.runtime.maya_sizing import maya_needed_message
from accuretta.runtime.model_config import _MODEL_PROJECTOR_KEYS
from accuretta.runtime.model_config import _models_config
from accuretta.runtime.model_sampling import _SWITCH_RESTORE_KEYS
from accuretta.runtime.model_sampling import _apply_model_sampling
from accuretta.runtime.model_sampling import _auto_tune_for_load
from accuretta.runtime.model_sampling import _retune_if_projector_moved
from accuretta.runtime.model_sampling import llama_too_old_message
from accuretta.runtime.settings_update import _SETTINGS_LOCK
from accuretta.runtime.vision_server import _start_vision_fallback_if_needed


# The latest load: {"path", "state": loading | ready | failed, "error"}. A phone drops a
# request that takes minutes, or one its screen locked on; it asks here how the load went.
_load_status: dict = {}
_load_status_lock = threading.Lock()


def load_status() -> dict:
    with _load_status_lock:
        return dict(_load_status)


def _set_load_status(path: str, state: str, error: str = "") -> None:
    with _load_status_lock:
        _load_status.clear()
        _load_status.update(path=path, state=state, error=error)
    # Every open page shows it, not just the one that asked for the model.
    broadcast_event({"type": "models:load", "path": path, "state": state, "error": error})


def load_model(target: str) -> tuple[int, dict]:
    """Switch the active model: stops the current llama-server and starts one with
    `target`. Returns (HTTP status, body); body["ok"] and body["ready"] when it runs."""
    target = str(target or "").strip()
    error = "The load stopped unexpectedly."
    ready = False
    try:
        code, body = _load_model(target)
        ready = bool(body.get("ok") and body.get("ready"))
        error = "" if ready else str(body.get("error") or "llama-server did not report the model ready")
        return code, body
    finally:
        if load_status() == {"path": target, "state": "loading", "error": ""}:
            _set_load_status(target, "ready" if ready else "failed", error)


def _load_model(target: str) -> tuple[int, dict]:
    if not target:
        return 400, {"error": "path required"}
    if not safe_exists(target):
        return 400, {"error": f"file not found: {target}"}
    # A model in several files loads from its first file, and only with
    # every part beside it: say which part is missing before stopping
    # the running model.
    _split = gguf_split_parts(target)
    if is_secondary_split(target) or _split["missing"]:
        _gone = [Path(x).name for x in _split["missing"]]
        return 409, {"ok": False, "parts_missing": len(_gone), "error": (
            f"{Path(target).name} is only one part of a model: pick {Path(_split['parts'][0]).name}"
            if is_secondary_split(target) else
            "Part of this model is missing: " + ", ".join(_gone)
            + " must be in the same folder as " + Path(target).name)}
    # A build that doesn't know the architecture can only fail; say why
    # before stopping the running model or touching any settings.
    _target_keys = (read_gguf_metadata(target, max_bytes=1024 * 1024, retry_bytes=0)
                    .get("keys") or {})
    if _maya_only_model(target) and not find_maya_engine():
        return 409, {"ok": False, "needs_maya": True,
                     "error": maya_needed_message(target)}
    _lacks = llama_lacks(_target_keys)
    if _lacks and not _maya_engine_for(target):
        return 409, {"ok": False, "llama_too_old": True,
                     "error": llama_too_old_message(_lacks)}

    _set_load_status(target, "loading")
    # Per-model config memory + auto-tune on load: restore this model's tuned
    # flags (or compute them on first load) before the spawn reads settings, so
    # no model inherits the previous one's config.
    target_cfg = _models_config().get(target)
    target_cfg = target_cfg if isinstance(target_cfg, dict) else {}
    _before_switch = get_settings()
    _prev_model = str(_llama.loaded_model() or "")
    _prev_model_settings = {k: _before_switch[k] for k in _SWITCH_RESTORE_KEYS
                            if k in _before_switch}
    _auto_tune_for_load(target)
    _sampling_swap = _apply_model_sampling(target)
    if _sampling_swap:
        print(f"[llama] sampling: {'model profile applied' if _sampling_swap == 'profile' else 'baseline restored'}"
              f" for {os.path.basename(target)}", file=sys.stderr)

    s = get_settings()
    if target != _llama.loaded_model():
        # Restore a projector choice remembered for this model. For a
        # new model with no projector profile, never carry a manual
        # path across: an incompatible projector can crash at startup.
        if not any(k in target_cfg for k in _MODEL_PROJECTOR_KEYS):
            mode = _normalized_mmproj_mode(s)
            if mode == "manual":
                s["mmproj_mode"] = "off"
                s["mmproj_auto"] = False
                s["mmproj_path"] = ""
                save_json(SETTINGS_FILE, s)
                # The load-time re-fit above priced the projector just
                # turned off; fit the context to the one that loads.
                _retune_if_projector_moved(target)

    # Big models load slowly from a cold disk (a 24 GB GGUF on an HDD takes 5-8
    # min before llama-server answers), so scale the wait with file size: floor
    # 120s, cap 15 min.
    try:
        _sz_gb = os.path.getsize(target) / 1e9
    except Exception:
        _sz_gb = 0.0
    wait_s = max(120, min(900, int(_sz_gb * 20)))
    res = _llama.start(target, wait_seconds=wait_s)
    if res.get("ok"):
        s = get_settings()
        s["model_path"] = target
        # The model id sent to llama-server is the file's stem (any id works; this
        # one reads well in logs and the UI).
        s["model"] = Path(target).stem
        save_json(SETTINGS_FILE, s)
        _start_vision_fallback_if_needed(s)
        broadcast_event({"type": "models:update", "loaded_model": target})
        # Compile the tool-call grammar now (background) so the first real turn
        # emits structured tool_calls (see _warmup_tool_grammar). Skipped for Gemma
        # (text-tools) and Project Maya (no lazy llama.cpp tool grammar; a dummy
        # request only evicts the live KV + recurrent state).
        # Then the model reads what the next new chat starts with (head_start).
        def _get_ready(warm: bool) -> None:
            if warm:
                _warmup_tool_grammar()
            head_start.after_load()
        threading.Thread(target=_get_ready, daemon=True, args=(
            _llama.engine() != "maya" and not _is_gemma_model(s.get("model") or target),)).start()
    else:
        _prev_still_up = bool(_prev_model and _prev_model != target and _llama.loaded_model() == _prev_model)
        if _prev_still_up or not _llama.is_running():
            # The target didn't come up: give the previous model back the
            # tune, projector and draft that were swapped for the target's
            # above, so the watchdog restarts it as it was. The page names the
            # target in model_path before it asks for the load, so the name
            # goes back too, or the next start of the app tries the target
            # again on the previous model's setup. (Still loading: leave it be.)
            _back_to = str(res.get("fallback_model") or _prev_model)
            with _SETTINGS_LOCK:
                s = get_settings()
                s.update(_prev_model_settings)
                if _back_to and _back_to != target:
                    s["model_path"] = _back_to
                    s["model"] = Path(_back_to).stem
                save_json(SETTINGS_FILE, s)
            broadcast_event({"type": "settings:update"})
        if _sampling_swap:
            # Same for sampling: rather than leave the failed
            # target's profile.
            _apply_model_sampling(str(get_settings().get("model_path") or ""))
    return (200 if res.get("ok") else 500), res
