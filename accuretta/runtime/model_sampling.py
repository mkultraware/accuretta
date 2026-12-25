# SPDX-License-Identifier: AGPL-3.0-only
"""A model's sampling settings: applying its preset, the no-tools sampling, keeping a
manual spec on switch, noting it reasons, the auto-tune at load, the draft-model match
and the too-old llama.cpp message.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import os
import sys
import time
import traceback
from accuretta.core.events import broadcast_event
from accuretta.core.paths import SETTINGS_FILE
from accuretta.core.persistence import load_json
from accuretta.core.persistence import save_json
from accuretta.core.settings import get_settings
from accuretta.runtime.auto_tune import _tune_budget_gb
from accuretta.runtime.auto_tune import auto_tune
from accuretta.runtime.llama_process import _REASONING_CAP_CACHE
from accuretta.runtime.launch_helpers import _VISION_SLACK_MB
from accuretta.runtime.launch_helpers import _vision_gpu_mb
from accuretta.runtime.launch_helpers import _vision_sized_for
from accuretta.runtime.llama_process import _llama
from accuretta.runtime.model_advisor import MODEL_RUNTIME_FILE
from accuretta.runtime.model_advisor import _MODEL_RUNTIME_LOCK
from accuretta.runtime.model_advisor import _model_profile_key
from accuretta.runtime.model_config import MODELS_CONFIG_FILE
from accuretta.runtime.model_config import _MODEL_CONFIG_KEYS
from accuretta.runtime.model_config import _MODEL_TUNE_KEYS
from accuretta.runtime.model_config import _apply_model_config
from accuretta.runtime.model_config import _models_config
from accuretta.runtime.model_config import _proven_cfg
from accuretta.runtime.model_config import _save_model_config
from accuretta.runtime.model_inspect import inspect_model
from accuretta.runtime.model_recommended import recommended_sampling
from accuretta.runtime.settings_update import _SAMPLING_KEYS
from accuretta.runtime.settings_update import _SETTINGS_LOCK
from accuretta.runtime.settings_update import _model_sampling_own_edits
from accuretta.runtime.settings_update import _model_sampling_profile


def _mark_model_reasoning_observed(model: str) -> None:
    """Persist a path-free, content-free fact learned from a real response."""
    if not model:
        return
    key = _model_profile_key(model)
    with _MODEL_RUNTIME_LOCK:
        try:
            data = load_json(MODEL_RUNTIME_FILE, {"version": 1, "models": {}})
            if not isinstance(data, dict):
                data = {"version": 1, "models": {}}
            row = data.setdefault("models", {}).setdefault(key, {})
            if row.get("reasoning_observed"):
                return
            row["reasoning_observed"] = True
            row["reasoning_observed_at"] = int(time.time())
            save_json(MODEL_RUNTIME_FILE, data)
            _REASONING_CAP_CACHE.clear()
        except Exception:
            pass


def llama_too_old_message(lacks: str) -> str:
    """`lacks`: what llama_lacks found missing (an architecture name, or
    "<name> tokenizer")."""
    what = (f"its tokenizer ({lacks[:-len(' tokenizer')]})" if lacks.endswith(" tokenizer")
            else f"its architecture ({lacks})")
    return (f"This model needs a newer llama.cpp: your build doesn't support {what}. "
            f"Update llama.cpp, then load it again.")


def draft_match_payload(match: dict) -> dict:
    """JSON-safe summary of a draft match (the full match carries a fingerprint
    with a set of identities; API responses only need these four fields)."""
    return {
        "path": str((match or {}).get("path") or ""),
        "matched": bool((match or {}).get("matched")),
        "score": int((match or {}).get("score") or 0),
        "reasons": list((match or {}).get("reasons") or []),
    }


# What a model switch writes into the shared settings before the spawn (the
# target's tune, projector and preferences). A switch that fails puts these
# back, so the previous model returns with its own setup.
_SWITCH_RESTORE_KEYS = _MODEL_CONFIG_KEYS + ("mmproj_auto", "enable_speculative")


def _model_no_tools_sampling(model_path: str = "") -> dict:
    """Vendor chat sampling for turns without tools, minus any key the user
    has set for this model themselves (their edit wins)."""
    if not model_path:
        try:
            model_path = str(get_settings().get("model_path") or "")
        except Exception:
            return {}
    own = _model_sampling_own_edits(model_path)
    return {k: v for k, v in recommended_sampling(model_path).no_tools.items() if k not in own}


def _model_no_think_sampling(model_path: str = "") -> dict:
    """Vendor sampling for rounds that don't think, minus any key the user
    has set for this model themselves (their edit wins)."""
    if not model_path:
        try:
            model_path = str(get_settings().get("model_path") or "")
        except Exception:
            return {}
    own = _model_sampling_own_edits(model_path)
    return {k: v for k, v in recommended_sampling(model_path).no_think.items() if k not in own}


def _model_keeps_its_sampling(model_path: str = "") -> bool:
    """True when the maker's own values are known, so a turn with tools runs on them
    instead of the general agentic clamp."""
    if not model_path:
        try:
            model_path = str(get_settings().get("model_path") or "")
        except Exception:
            return False
    return bool(recommended_sampling(model_path).sampling)


def _apply_model_sampling(model_path: str) -> str:
    """Swap the global sampling sliders for this model. Returns "profile",
    "baseline" or "" (nothing changed)."""
    try:
        with _SETTINGS_LOCK:
            s = get_settings()
            profile = _model_sampling_profile(model_path)
            if profile:
                if not isinstance(s.get("sampling_baseline"), dict):
                    s["sampling_baseline"] = {k: s.get(k) for k in _SAMPLING_KEYS}
                s.update(profile)
                save_json(SETTINGS_FILE, s)
                return "profile"
            baseline = s.pop("sampling_baseline", None)
            if isinstance(baseline, dict):
                s.update({k: baseline[k] for k in _SAMPLING_KEYS if k in baseline})
                save_json(SETTINGS_FILE, s)
                return "baseline"
    except Exception:
        traceback.print_exc()
    return ""


def _preserve_manual_model_spec(model_path: str, suggested: dict) -> dict:
    """Keep background tuning from replacing a user's decoder choice."""
    out = dict(suggested or {})
    saved = _models_config().get(model_path)
    if isinstance(saved, dict) and saved.get("spec_strategy_source") == "manual":
        out.pop("spec_strategy", None)
        out["spec_strategy_source"] = "manual"
    return out


# When the placement itself has to change (a rare MoE case, see below), the
# keys a projector re-fit may set: the ones that decide VRAM.
_VISION_RETUNE_KEYS = ("num_ctx", "n_cpu_moe", "num_gpu", "num_batch", "n_ubatch",
                       "kv_cache_type", "kv_cache_type_v", "moe_cache_mib", "ple_mode")
_VISION_RETUNE_SLACK_MB = _VISION_SLACK_MB


def _retune_if_projector_moved(model_path: str) -> bool:
    """Re-fit a saved model's context when its vision projector moved.

    A saved context was sized for the projector's VRAM at the time
    (models_config "vision_gpu_mb", written only by fits; see
    _vision_sized_for for records from before that rule). Putting the
    projector on the GPU afterwards leaves that context too big, and llama.cpp
    quietly moves part of the model to the CPU to make room. Measured
    2026-12-18 on a 4090, Qwen4 IQ3_S at its 387k CPU-projector context with
    the projector on the GPU: reading 5,300 -> 3,700 tok/s, writing ~250 ->
    195-220.

    Only the context moves; everything else the user saved stays (ubatch,
    drafting, placement, cache types). The amount comes from the tuner itself:
    one fit with the old projector price and one with the new, same live VRAM,
    so the difference is what the projector costs in context. The context it
    shortened from is kept ("vision_ctx_from"), and moving the projector back
    restores exactly that. Returns True when settings changed."""
    try:
        cfg = _models_config().get(model_path)
        now = _vision_gpu_mb(model_path)
        name = os.path.basename(model_path)
        if not isinstance(cfg, dict) or not cfg.get("num_ctx"):
            if now > _VISION_RETUNE_SLACK_MB:
                print(f"[llama] {name}: no saved context to re-fit for the vision projector "
                      f"({now:.0f} MB on the GPU); the load's own tune sizes it.", file=sys.stderr)
            return False
        rec_had = float(cfg.get("vision_gpu_mb") or 0)
        sized_for = _vision_sized_for(cfg)
        if sized_for is not None and abs(now - sized_for) <= _VISION_RETUNE_SLACK_MB:
            return False
        if sized_for is None and max(now, rec_had) <= _VISION_RETUNE_SLACK_MB:
            return False                  # no projector on the GPU either way
        saved_ctx = int(cfg.get("num_ctx") or 0)
        had_txt = f"{sized_for:.0f} MB" if sized_for is not None else "an unrecorded amount"
        if not get_settings().get("auto_tune_on_load", True):
            print(f"[llama] {name}: the vision projector now needs {now:.0f} MB of VRAM "
                  f"(the saved context was sized for {had_txt}); auto-tune on load is off, "
                  f"so the saved context stays; use Suggest to re-fit it.", file=sys.stderr)
            return False
        update: dict = {}
        notes = ""
        back_to = int(cfg.get("vision_ctx_from") or 0)
        if sized_for is not None and now < sized_for and back_to > saved_ctx:
            # The projector left the GPU: the exact context from before it came.
            had = sized_for
            update = {"num_ctx": back_to, "vision_ctx_from": 0}
        else:
            vram = _tune_budget_gb()
            if vram <= 0:
                print(f"[llama] {name}: the vision projector moved ({had_txt} -> {now:.0f} MB "
                      f"on the GPU) but there is no VRAM reading to re-fit with; the saved "
                      f"context stays.", file=sys.stderr)
                return False
            prof = inspect_model(model_path)
            # The price the saved context was sized for: the record when a fit
            # wrote it. A record from before only fits wrote it (or none) can be
            # an honest GPU fit or the GPU price stamped on a context sized
            # without it, so every price in play is fit and the fit nearest the
            # saved context says which. Never shaves a context twice.
            cands = ([sized_for] if sized_for is not None
                     else sorted({0.0, float(round(rec_had)), float(round(now))}))
            prices = cands + ([float(round(now))]
                              if all(abs(now - p) > _VISION_RETUNE_SLACK_MB for p in cands) else [])
            fits: dict = {}
            for price in prices:
                fits[price] = auto_tune(model_path, vram, profile=prof, min_ctx=0,
                                        proven_cfg={}, vision_gpu_mb=price)
                if not fits[price].get("num_ctx") or fits[price].get("does_not_fit"):
                    print(f"[llama] {name}: the vision projector moved, but the fit with "
                          f"{price:.0f} MB of it on the GPU does not fit this GPU; the saved "
                          f"context stays.", file=sys.stderr)
                    return False
            had = (cands[0] if sized_for is not None
                   else min(cands, key=lambda p: abs(saved_ctx - int(fits[p]["num_ctx"]))))
            base = fits[had]
            cur = fits[next(p for p in prices if abs(now - p) <= _VISION_RETUNE_SLACK_MB)]
            if abs(now - had) <= _VISION_RETUNE_SLACK_MB:
                # An old record, and the context already fits where the
                # projector is: record that and change nothing.
                _save_model_config(model_path, {"num_ctx": saved_ctx, "vision_gpu_mb": round(now),
                                                "vision_ctx_from": cfg.get("vision_ctx_from") or 0})
                print(f"[llama] {name}: the saved context {saved_ctx:,} already fits the vision "
                      f"projector ({now:.0f} MB on the GPU); recorded.", file=sys.stderr)
                return False
            notes = str(cur.get("notes") or "")
            same_place = all(base.get(k) == cur.get(k) for k in ("n_cpu_moe", "num_gpu"))
            if same_place:
                shift = int(base["num_ctx"]) - int(cur["num_ctx"])
                new_ctx = max(8192, (saved_ctx - shift) // 1024 * 1024)
                update = {"num_ctx": new_ctx,
                          "vision_ctx_from": (cfg.get("vision_ctx_from") or saved_ctx) if now > had else 0}
            else:
                # The projector's price changes where the tuner puts the model
                # (MoE near a placement step): a context shift alone can't tell
                # what fits, so the new placement's memory keys are taken whole.
                update = {k: cur[k] for k in _VISION_RETUNE_KEYS if k in cur}
                update["vision_ctx_from"] = 0
        update["vision_gpu_mb"] = round(now)
        s = get_settings()
        s.update({k: v for k, v in update.items() if k in _VISION_RETUNE_KEYS})
        save_json(SETTINGS_FILE, s)
        _save_model_config(model_path, update)
        try:
            allc = _models_config()
            ent = allc.get(model_path)
            if isinstance(ent, dict):
                dropped = [ent.pop(k, None) for k in ("proven_ctx", "booted_at")]
                if any(v is not None for v in dropped):
                    save_json(MODELS_CONFIG_FILE, allc)
        except Exception:
            pass
        print(f"[llama] {name}: vision projector VRAM {had:.0f} -> {now:.0f} MB since the "
              f"last tune; context {saved_ctx:,} -> {int(update['num_ctx']):,}", file=sys.stderr)
        try:
            broadcast_event({"type": "llama:auto_tuned", "model": model_path,
                             "notes": notes or (f"vision projector moved: context "
                                                f"{saved_ctx:,} -> {int(update['num_ctx']):,}"),
                             "ctx": int(update["num_ctx"]),
                             "n_cpu_moe": int(s.get("n_cpu_moe") or 0),
                             "kv_cache_type": s.get("kv_cache_type"),
                             "kv_cache_type_v": s.get("kv_cache_type_v") or "",
                             "quant_downshift": ""})
        except Exception:
            pass
        return True
    except Exception:
        traceback.print_exc()
        return False


def _auto_tune_for_load(model_path: str) -> bool:
    """Auto-tune on model load: restore the model's remembered config if we
    have one; otherwise run the tuner against live free VRAM and remember the
    result (opt-out via auto_tune_on_load). Returns True if settings were
    updated by either path. Never raises — a tuner hiccup must not block a
    model the user explicitly asked to load."""
    try:
        if _apply_model_config(model_path):
            _retune_if_projector_moved(model_path)
            return True
        if not get_settings().get("auto_tune_on_load", True):
            return False
        vram = _tune_budget_gb()
        if vram <= 0:
            return False
        profile = inspect_model(model_path)
        # A fresh tune (no remembered config): still grow-only vs the saved
        # num_ctx so a user's raised context survives a re-tune here too — but
        # only when that ctx is this model's. On a switch, settings.num_ctx
        # still holds the previous model's window, which is no floor for this one.
        _min_ctx_saved = (int(get_settings().get("num_ctx") or 0)
                          if _llama.loaded_model() == model_path else 0)
        suggested = auto_tune(model_path, vram, profile=profile, min_ctx=_min_ctx_saved,
                              proven_cfg=_proven_cfg(model_path))
        if not suggested.get("num_ctx"):
            return False
        suggested["spec_strategy_source"] = "auto"
        s = get_settings()
        for k in _MODEL_TUNE_KEYS:
            if k in suggested:
                s[k] = suggested[k]
        save_json(SETTINGS_FILE, s)
        _save_model_config(model_path, suggested)
        _kv_disp = suggested.get("kv_cache_type") or ""
        if suggested.get("kv_cache_type_v") and suggested["kv_cache_type_v"] != _kv_disp:
            _kv_disp += "/" + suggested["kv_cache_type_v"]
        print(f"[llama] auto-tuned on load: ctx {suggested['num_ctx']:,} · "
              f"n_cpu_moe {suggested.get('n_cpu_moe', 0)} · {_kv_disp} KV",
              file=sys.stderr)
        try:
            broadcast_event({"type": "llama:auto_tuned", "model": model_path,
                             "notes": suggested.get("notes", ""),
                             "ctx": suggested.get("num_ctx"),
                             "n_cpu_moe": suggested.get("n_cpu_moe", 0),
                             "kv_cache_type": suggested.get("kv_cache_type"),
                             "kv_cache_type_v": suggested.get("kv_cache_type_v") or "",
                             "quant_downshift": suggested.get("quant_downshift") or ""})
        except Exception:
            pass
        return True
    except Exception:
        traceback.print_exc()
        return False
