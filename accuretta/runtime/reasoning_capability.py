# SPDX-License-Identifier: AGPL-3.0-only
"""Whether the loaded model reasons, and how: its template's thinking switches and
native effort levels.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import json
import re
from accuretta.runtime.reasoning_request import _nearest_native_level
from accuretta.core.effort import _EFFORT_RANK
from accuretta.core.effort import _REASONING_LEVELS
from accuretta.core.persistence import load_json
from accuretta.core.settings import get_settings
from accuretta.runtime.gguf import read_gguf_metadata
from accuretta.runtime.llama_process import _REASONING_CAP_CACHE
from accuretta.runtime.llama_process import _llama_props_data
from accuretta.runtime.model_advisor import MODEL_RUNTIME_FILE
from accuretta.runtime.model_advisor import _model_profile_key
from pathlib import Path


def _model_reasoning_was_observed(model: str) -> bool:
    """True when a prior real response exposed a reasoning stream.

    This stores no generated text. It is just a durable capability bit, useful
    for brand-new model families whose template names Accuretta has never seen.
    """
    if not model:
        return False
    try:
        rows = (load_json(MODEL_RUNTIME_FILE, {"models": {}}).get("models") or {})
        p = Path(str(model))
        keys = {_model_profile_key(model), p.stem[:180], p.name[:180]}
        return any(bool((rows.get(k) or {}).get("reasoning_observed")) for k in keys)
    except Exception:
        return False


_EFFORT_VAR = r"[\w.]*(?:effort|thinking_level|reasoning_level|reasoning_strength)[\w.]*"
# The names templates take their effort under (Kimi K3.1: thinking_effort).
_NATIVE_PARAMETERS = ("reasoning_effort", "thinking_effort", "reasoning_strength",
                      "thinking_level", "reasoning_level")
_PUBLIC_EFFORT_VARS = "(?:" + "|".join(_NATIVE_PARAMETERS) + ")"
# Values that mean "don't think" rather than a level.
_OFF_NAMES = ("none", "off")
# Where two names in a template mean the same setting, the plainer one shows.
_NAME_PREFERENCE = ("low", "medium", "high", "max", "xhigh", "minimal")


def _effort_names(raw: str) -> list[str]:
    """Known effort names in a quoted list, ordered low to high. "none" is
    thinking-off, which the thinking toggle already covers."""
    found = {m.lower() for m in re.findall(r"['\"]([A-Za-z]+)['\"]", raw or "")}
    return sorted((n for n in found if n in _EFFORT_RANK and n != "none"),
                  key=lambda n: _EFFORT_RANK[n])


def _effort_value_map(text: str) -> dict[str, float]:
    """A name -> number table the template keeps for its effort, e.g. Inkling's
    `set effort_map = {"low": 0.2, "medium": 0.7, ..., "xhigh": 0.99, "max": 0.99}`."""
    for m in re.finditer(r"set\s+[\w.]*(?:effort|thinking|reasoning)[\w.]*\s*=\s*\{([^{}]*)\}", text, re.I):
        pairs = re.findall(r"['\"]([A-Za-z]+)['\"]\s*:\s*(-?[0-9]+(?:\.[0-9]+)?)", m.group(1))
        table = {name.lower(): float(num) for name, num in pairs if name.lower() in _EFFORT_RANK}
        if len([n for n in table if n != "none"]) >= 2:
            return table
    return {}


def _parse_native_effort_levels(template: str) -> tuple[list[str], str]:
    """Read a chat template's own effort level names and its default.

    Tried in order, most to least explicit:
      1. a whitelist the template enforces, e.g. Qwen3.8's
         `resolved_reasoning_effort not in ('xhigh', 'medium', 'low')`;
      2. a name -> number table (Inkling), keeping one name per number so two
         names for the same setting don't show up as two levels;
      3. the values it assigns to its effort variable, for templates that
         fold aliases (high/max/extreme -> xhigh) into a few canonical levels;
      4. the values it compares its effort variable against.
    The default is what the template uses when no level is sent (Qwen4:
    `... else 'high'`; Inkling: `... else 0.9`, read through its table).
    Returns ([], "") when the template names no levels."""
    text = str(template or "").replace('\\"', '"').replace("\\n", "\n")
    levels: list[str] = []
    for m in re.finditer(_EFFORT_VAR + r"\s+not\s+in\s*[\(\[]([^\)\]]*)[\)\]]", text, re.I):
        levels = _effort_names(m.group(1))
        if levels:
            break
    default = ""
    if not levels:
        # `reasoning_effort if ... and reasoning_effort in ['low', 'high'] else 'max'`
        # (NemoChonk, GLM-5.3, Hydra): the list plus the level it falls back to.
        m = re.search(_EFFORT_VAR + r"\s+if\s+[^\n%}]*?" + _EFFORT_VAR
                      + r"\s+in\s*[\(\[]([^\)\]]*)[\)\]]\s*else\s+['\"]([A-Za-z]+)['\"]", text, re.I)
        if m:
            default = m.group(2).lower()
            levels = _effort_names(m.group(1) + f" '{default}'")
    if not levels:
        # `set effort = 'high' if reasoning_effort == 'high' else 'max'` (GLM-5.2)
        m = re.search(r"set\s+[\w.]*effort[\w.]*\s*=\s*(['\"][A-Za-z]+['\"])\s+if\s+[^\n%}]*?" + _EFFORT_VAR
                      + r"\s*==\s*(['\"][A-Za-z]+['\"])\s+else\s+['\"]([A-Za-z]+)['\"]", text, re.I)
        if m:
            default = m.group(3).lower()
            levels = _effort_names(f"{m.group(1)} {m.group(2)} '{default}'")
            if len(levels) < 2:
                levels, default = [], ""
    table = _effort_value_map(text)
    if not levels and table:
        # One level per setting. Where two names share a number, show the name
        # the template's own error message lists (DeepSeek V4.1: low, high,
        # max), else its default, else the plainer name (max over xhigh).
        listed = set(_effort_names(" ".join(re.findall(r"raise_exception\(([^)]*)\)", text))))
        prefer = list(_NAME_PREFERENCE) + [n for n in _EFFORT_RANK if n not in _NAME_PREFERENCE]
        unset = _effort_default(text, table)
        by_value: dict[float, str] = {}
        for name in sorted(table, key=lambda n: (n not in listed, n != unset, prefer.index(n))):
            if name not in _OFF_NAMES:
                by_value.setdefault(table[name], name)
        levels = sorted(by_value.values(), key=lambda n: _EFFORT_RANK[n])
    if not levels:
        assigned = re.findall(r"set\s+" + _EFFORT_VAR + r"\s*=\s*(['\"][A-Za-z]+['\"])", text, re.I)
        levels = _effort_names(" ".join(assigned))
        if len(levels) < 2:
            levels = []
    if not levels:
        compared = re.findall(_EFFORT_VAR + r"\s*==\s*(['\"][A-Za-z]+['\"])", text, re.I)
        levels = _effort_names(" ".join(compared))
        if len(levels) < 2:
            levels = []
    default = default or _effort_default(text, table, levels)
    # "none"/"off" is thinking off by default (Mistral Medium 3.5); keep it as
    # is rather than mapping it onto a level.
    if levels and default and default not in levels and default not in _OFF_NAMES:
        default = _nearest_native_level(default, levels) or ""
    return levels, default


def _effort_default(text: str, table: dict | None = None, levels: list | None = None) -> str:
    """The effort a template uses when none is sent ("" when it doesn't say)."""
    for pat in (_EFFORT_VAR + r"\s*\|\s*default\(\s*['\"]([A-Za-z]+)['\"]",
                r"set\s+[\w.]*default[\w.]*(?:effort|level)[\w.]*\s*=\s*['\"]([A-Za-z]+)['\"]",
                r"set\s+" + _PUBLIC_EFFORT_VARS + r"\s*=\s*['\"]([A-Za-z]+)['\"]"):
        m = re.search(pat, text, re.I)
        if m and m.group(1).lower() in _EFFORT_RANK:
            return m.group(1).lower()
    # `effort = reasoning_effort if reasoning_effort is not none else 'high'`
    m = re.search(_EFFORT_VAR + r"\s+if\s+[^\n%}]*?\belse\s+(?:['\"]([A-Za-z]+)['\"]|(-?[0-9]+(?:\.[0-9]+)?))",
                  text, re.I)
    if m and m.group(1) and m.group(1).lower() in _EFFORT_RANK:
        return m.group(1).lower()
    if m and m.group(2) and table:
        num = float(m.group(2))
        named = [n for n in (levels or []) if n in table] or [n for n in table if n not in _OFF_NAMES]
        return min(named, key=lambda n: (abs(table[n] - num), _EFFORT_RANK[n]))
    return ""


def _thinking_switch(template: str, native_parameter: str = "", levels: list | None = None,
                     default: str = "") -> dict:
    """The template's own thinking on/off input, for templates that don't read
    enable_thinking (the app's switch): {"param", "on", "off", "default_off"}.

    Seen on Hugging Face, 2026-12: DeepSeek V3.2 `thinking_mode` "thinking" /
    "chat"; MiniMax M3 `thinking_mode` "enabled" / "disabled" (unset is
    "adaptive"); Kimi K2.6 and K3.1 `thinking` true / false; Cohere Command A
    `reasoning` true / false; Mistral Medium 3.5 and Small 4 `reasoning_effort`
    "high" / "none", off unless asked. {} when enable_thinking already works."""
    text = str(template or "").replace('\\"', '"')
    if not text or re.search(r"\benable_thinking\b", text):
        return {}
    modes = {v.lower() for v in re.findall(r"(?<![\w.])thinking_mode\s*[!=]=\s*['\"](\w+)['\"]", text)}
    for group in re.findall(r"(?<![\w.])thinking_mode\s+(?:not\s+)?in\s*[\(\[]([^\)\]]*)[\)\]]", text):
        modes |= {v.lower() for v in re.findall(r"['\"](\w+)['\"]", group)}
    on = next((v for v in ("thinking", "enabled", "on") if v in modes), "")
    off = next((v for v in ("chat", "disabled", "off", "none") if v in modes), "")
    if on and off:
        unset = re.search(r"set\s+thinking_mode\s*=\s*['\"](\w+)['\"]", text)
        return {"param": "thinking_mode", "on": on, "off": off,
                "default_off": bool(unset and unset.group(1).lower() == off)}
    if re.search(r"(?<![\w.])thinking\s+is\s+(?:not\s+)?(?:defined|undefined|false|true|none)\b"
                 r"|\{%-?\s*if\s+(?:not\s+)?thinking\s*-?%\}", text):
        unset = re.search(r"set\s+thinking\s*=\s*(true|false)\b", text, re.I)
        return {"param": "thinking", "on": True, "off": False,
                "default_off": bool(unset and unset.group(1).lower() == "false")}
    if re.search(r"(?<![\w.])reasoning\s+(?:if\s+reasoning\s+is|is\s+(?:not\s+)?(?:defined|undefined|false|true)\b)",
                 text):
        return {"param": "reasoning", "on": True, "off": False, "default_off": False}
    levels = list(levels or [])
    off_value = _effort_off_value(text) if native_parameter else ""
    if off_value and len(levels) == 1:
        # Mistral Medium 3.5: "none" or "high", and nothing sent means none.
        return {"param": native_parameter, "on": levels[0], "off": off_value,
                "default_off": default in _OFF_NAMES}
    if off_value and levels:
        # Inkling: "none" is effort 0; turning thinking off sends it.
        return {"param": native_parameter, "on": None, "off": off_value, "default_off": False}
    return {}


def _effort_off_value(text: str) -> str:
    """"none" or "off" when the template takes it as its effort value (in its
    allowed list, its name -> number table, or a comparison), else ""."""
    names = set(_effort_value_map(text))
    for group in re.findall(_EFFORT_VAR + r"\s+(?:not\s+)?in\s*[\(\[]([^\)\]]*)[\)\]]", text, re.I):
        names |= {v.lower() for v in re.findall(r"['\"](\w+)['\"]", group)}
    names |= {v.lower() for v in re.findall(_EFFORT_VAR + r"\s*(?:\|\s*lower\s*)?[!=]=\s*['\"](\w+)['\"]",
                                              text, re.I)}
    return "none" if "none" in names else "off" if "off" in names else ""


def _thinking_always_on(template: str) -> bool:
    """The template refuses enable_thinking=false (Qwen3.8-2.4T: "Disabling
    thinking is not supported"), so it must never be sent."""
    text = str(template or "").replace('\\"', '"')
    return bool(re.search(r"\{%-?\s*if\s+[^%]*?(?:enable_thinking\s+is\s+false|not\s+enable_thinking)\s*-?%\}"
                          r"\s*\{\{-?\s*raise_exception", text))


def _with_thinking_switch(kwargs: dict, capability: dict | None) -> dict:
    """Template kwargs plus the template's own thinking switch, for models that
    don't read enable_thinking (see _thinking_switch): switched off whenever
    enable_thinking is False, and on only where the template doesn't think
    unless asked (Mistral Medium 3.5), so other models keep their own default."""
    if (capability or {}).get("thinking_always_on") and (kwargs or {}).get("enable_thinking") is False:
        # The template raises on enable_thinking=false: leave it out (it thinks).
        return {k: v for k, v in kwargs.items() if k != "enable_thinking"}
    switch = (capability or {}).get("thinking_switch") or {}
    param = switch.get("param")
    if not param or "enable_thinking" not in (kwargs or {}):
        return kwargs
    out = dict(kwargs)
    if out["enable_thinking"] is False:
        out[param] = switch.get("off")
    elif switch.get("default_off") and switch.get("on") is not None:
        out.setdefault(param, switch.get("on"))
    return out


def _thinking_off_kwargs(capability: dict | None = None) -> dict:
    """Template kwargs for a side call that must not think (summaries, parsers),
    for the loaded model whatever its switch is called."""
    kwargs = {"enable_thinking": False, "thinking_budget": 0}
    try:
        return _with_thinking_switch(kwargs, capability if capability is not None else _reasoning_capability())
    except Exception:
        return kwargs


def _reasoning_capability(model_path: str = "", settings: dict | None = None,
                          props: dict | None = None) -> dict:
    """Describe adjustable reasoning support without trusting a single name.

    Detection prefers actual template kwargs from live llama-server /props and
    the GGUF chat template. Known-family names are only a fallback. A Settings
    override exists because new local models routinely arrive before harnesses
    know their template vocabulary.
    """
    settings = settings or get_settings()
    model_path = str(model_path or settings.get("model_path") or "").strip()
    override = str(settings.get("reasoning_capability_override") or "auto").strip().lower()
    if override not in ("auto", "off", "budget", "native_effort"):
        override = "auto"
    if not model_path:
        return {
            "supported": False, "mode": "none", "source": "no_model",
            "levels": list(_REASONING_LEVELS),
            "description": "Load a model to detect adjustable reasoning.",
        }
    if override == "off":
        return {
            "supported": False, "mode": "none", "source": "manual",
            "levels": list(_REASONING_LEVELS),
            "description": "Reasoning control is disabled in Settings.",
        }

    observed = _model_reasoning_was_observed(model_path)
    try:
        st = Path(model_path).stat()
        file_sig = (int(st.st_mtime_ns), int(st.st_size))
    except Exception:
        file_sig = (0, 0)
    props = props if isinstance(props, dict) else _llama_props_data()
    cache_key = (model_path, file_sig, override, observed, id(props))
    cached = _REASONING_CAP_CACHE.get(cache_key)
    if cached:
        return dict(cached)

    if override in ("budget", "native_effort"):
        cap = {
            "supported": True, "mode": override, "source": "manual",
            "levels": list(_REASONING_LEVELS),
            "description": ("Uses the model's native effort levels."
                            if override == "native_effort"
                            else "Uses a token budget with Accuretta's runaway guard."),
        }
        if override == "native_effort":
            cap["native_parameter"] = "reasoning_effort"
            cap["native_levels"] = ["low", "medium", "high"]
            cap["native_default"] = ""
        _REASONING_CAP_CACHE[cache_key] = cap
        return dict(cap)

    # Only inspect chat-template values from GGUF metadata. Other huge metadata
    # strings cannot establish reasoning support and would just waste memory.
    gguf_template = ""
    try:
        keys = (read_gguf_metadata(model_path).get("keys") or {})
        gguf_template = "\n".join(
            str(v) for k, v in keys.items()
            if "chat_template" in str(k).lower() and isinstance(v, str)
        )
    except Exception:
        pass
    # /props also exposes generic server request defaults. Looking for an
    # arbitrary `reasoning_effort` key across that whole object would make the
    # slider appear for every model even when its template drops the value.
    # Inspect only fields explicitly belonging to a chat template/capability.
    prop_templates: list[str] = []
    def _collect_prop_templates(value, key_hint=""):
        if len(prop_templates) >= 24:
            return
        if "chat_template" in key_hint.lower():
            try:
                prop_templates.append(json.dumps(value, ensure_ascii=False)[:262144])
            except Exception:
                pass
            return
        if isinstance(value, dict):
            for k, v in value.items():
                _collect_prop_templates(v, str(k))
        elif isinstance(value, list):
            for v in value[:32]:
                _collect_prop_templates(v, key_hint)
    _collect_prop_templates(props)
    props_text = "\n".join(prop_templates)
    signal = (gguf_template + "\n" + props_text).lower()
    name = Path(model_path).name.lower()

    native_parameter = next((c for c in _NATIVE_PARAMETERS if c in signal), "")
    # The template's own level names and default (Qwen3.8: low, medium, xhigh),
    # read from the GGUF template first, then the live server's.
    native_levels, native_default = _parse_native_effort_levels(gguf_template)
    if not native_levels:
        _props_levels, _props_default = _parse_native_effort_levels(props_text)
        native_levels, native_default = _props_levels, (_props_default or native_default)
    # A template that writes the value into the prompt takes any name (gpt-oss
    # `"Reasoning: " + reasoning_effort`); one that only checks it for "none"
    # (Cohere) or allows a single level (Mistral Medium 3.5: none or high) has
    # an on/off switch, not levels.
    free_form = bool(native_parameter) and bool(re.search(
        r"(?:[+~]\s*|\{\{-?\s*)" + re.escape(native_parameter) + r"\b",
        re.sub(r"raise_exception\([^)]*\)", "", signal)))
    has_native = bool(native_parameter) and (len(native_levels) >= 2 or (not native_levels and free_form))
    thinking_switch = _thinking_switch(gguf_template or props_text, native_parameter,
                                       native_levels, native_default)
    has_budget = ("thinking_budget_tokens" in signal or "thinking_budget" in signal)
    has_toggle = "enable_thinking" in signal or bool(thinking_switch)
    advertised_native_levels = set(re.findall(
        r"['\"](minimal|low|medium|high|xhigh|max|none)['\"]", signal
    ))
    native_family = any(x in name for x in ("gpt-oss", "stepfun", "step-3", "step3"))
    budget_family = any(x in name for x in (
        "qwq", "deepseek-r1", "deepseek_r1", "r1-distill",
        "reasoner", "reasoning", "thinker",
    ))

    if has_native or native_family:
        mode = "native_effort"
        source = "chat_template" if has_native else "model_family"
        description = "The model exposes native low, medium, and high effort levels."
    elif has_budget or has_toggle or observed or budget_family:
        mode = "budget"
        if has_budget or has_toggle:
            source = "chat_template"
        elif observed:
            source = "observed_output"
        else:
            source = "model_family"
        description = "Accuretta adjusts the thinking budget and keeps its runaway guard active."
    else:
        mode = "none"
        source = "not_detected"
        description = "This model did not advertise adjustable reasoning."

    cap = {
        "supported": mode != "none", "mode": mode, "source": source,
        "levels": list(_REASONING_LEVELS), "description": description,
    }
    if mode == "native_effort":
        cap["native_parameter"] = native_parameter or "reasoning_effort"
        native_map = {}
        # The composer uses a compact, model-agnostic Auto/Low/Medium/High
        # ladder. Some templates name their deepest tier xhigh or max. Map the
        # UI tier to an actually advertised value instead of sending a string
        # the template rejects. Qwen3.8, for example, accepts low/medium/xhigh.
        if "high" not in advertised_native_levels:
            if "xhigh" in advertised_native_levels:
                native_map["high"] = "xhigh"
            elif "max" in advertised_native_levels:
                native_map["high"] = "max"
        if native_map:
            cap["native_effort_map"] = native_map
        if advertised_native_levels:
            cap["native_effort_values"] = sorted(advertised_native_levels)
        if not native_levels and any(x in name for x in ("gpt-oss", "gpt_oss")):
            native_levels, native_default = ["low", "medium", "high"], "medium"
        if not native_levels:
            native_levels = [l for l in ("low", "medium", "high", "xhigh", "max")
                             if l in advertised_native_levels]
            if len(native_levels) < 2:
                native_levels = ["low", "medium", "high"]
        cap["native_levels"] = native_levels
        cap["native_default"] = native_default if native_default in native_levels else ""
        cap["levels"] = ["auto"] + native_levels
        cap["description"] = "Uses the model's own effort levels: " + ", ".join(native_levels) + "."
    if thinking_switch and mode != "none":
        cap["thinking_switch"] = thinking_switch
    if _thinking_always_on(gguf_template or props_text):
        cap["thinking_always_on"] = True
    _REASONING_CAP_CACHE[cache_key] = cap
    return dict(cap)
