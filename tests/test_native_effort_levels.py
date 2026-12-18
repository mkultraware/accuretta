"""The effort picker shows each model's own level names, read from its chat
template, and the chosen name reaches the template unchanged.

Template snippets are copied from real GGUFs: Qwen3.8 (whitelist, xhigh
default, with and without the high->xhigh alias), a Qwen fine-tune that folds
aliases into canonical levels, and gpt-oss (no list in the template).
"""
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from accuretta.runtime.reasoning_capability import _thinking_off_kwargs
from accuretta.runtime.reasoning_capability import _with_thinking_switch

QWEN38 = """
{%- set resolved_reasoning_effort = reasoning_effort|default('xhigh') %}
{%- if resolved_reasoning_effort not in ('xhigh', 'medium', 'low') %}
{{- raise_exception('Unexpected reasoning effort ' ~ reasoning_effort ~ '. Supported types are xhigh (default), medium, and low.') }}
{%- endif %}
{%- if resolved_reasoning_effort == 'xhigh' %}x{%- elif resolved_reasoning_effort == 'low' %}l{%- endif %}
"""

QWEN38_ALIAS = """
{%- set resolved_reasoning_effort = reasoning_effort|default('xhigh') %}
{%- if resolved_reasoning_effort == 'high' %}
{%- set resolved_reasoning_effort = 'xhigh' %}
{%- endif %}
{%- if resolved_reasoning_effort not in ('xhigh', 'medium', 'low') %}
{{- raise_exception('bad') }}
{%- endif %}
"""

FOLDED = """
{%- set _default_reasoning_effort = 'medium' %}
{%- set _effort_raw = (reasoning_effort | string | lower) if reasoning_effort is defined else _default_reasoning_effort %}
{%- if _effort_raw in ('none', 'off') %}
{%- set _initial_effort = 'medium' %}
{%- elif _effort_raw in ('minimal', 'low') %}
{%- set _initial_effort = 'low' %}
{%- elif _effort_raw in ('high', 'xhigh', 'max', 'ultracode', 'extreme') %}
{%- set _initial_effort = 'xhigh' %}
{%- else %}
{%- set _initial_effort = 'medium' %}
{%- endif %}
"""

GPT_OSS = """
{%- if not reasoning_effort is defined %}
    {%- set reasoning_effort = "medium" %}
{%- endif %}
{{- "Reasoning: " + reasoning_effort + "\\n\\n" }}
"""


# Qwen4-35B-A3B (also Cyber-Frost): a whitelist with 'off', default 'high' when unset.
QWEN4 = """
{%- set enable_thinking = enable_thinking | default(none) -%}
{%- set reasoning_effort = reasoning_effort | default(none) -%}
{%- if reasoning_effort is not none and reasoning_effort not in ('xhigh', 'high', 'low', 'off') -%}
    {{- raise_exception('Unexpected reasoning effort ' ~ reasoning_effort ~ '. Supported efforts are xhigh, high, low and off.') -}}
{%- endif -%}
{%- if enable_thinking is none -%}
    {%- set effort = reasoning_effort if reasoning_effort is not none else 'high' -%}
{%- elif enable_thinking -%}
    {%- if reasoning_effort == 'off' -%}
        {{- raise_exception('Conflicting thinking settings: enable_thinking=true with reasoning_effort=off.') -}}
    {%- endif -%}
    {%- set effort = reasoning_effort if reasoning_effort is not none else 'high' -%}
{%- else -%}
    {%- set effort = 'off' -%}
{%- endif -%}
{{- '<|im_start|>system\\n' + 'Reasoning effort is set to ' + effort + '.' -}}
"""

# Inkling 2 Mini: names mapped to numbers, two names for 0.99, default 0.9 when unset.
INKLING = """
{%- set effort_map = {"none": 0.0, "minimal": 0.1, "low": 0.2, "medium": 0.7, "high": 0.9, "xhigh": 0.99, "max": 0.99} -%}
{%- macro emit_thinking_effort() -%}
    {%- set eff = reasoning_effort if reasoning_effort is defined and reasoning_effort is not none else 0.9 -%}
    {%- if eff is string -%}
        {%- set key = eff | trim -%}
        {%- if key not in effort_map -%}
            {{- raise_exception("Unknown reasoning_effort: " ~ eff) -}}
        {%- endif -%}
        {%- set num = effort_map[key] -%}
    {%- else -%}
        {%- set num = eff | float -%}
    {%- endif -%}
    {{- "<|message_system|><|content_text|>Thinking effort level: " -}}
    {%- if num == 0.0 -%}0{%- else -%}{{ num }}{%- endif -%}
    {{- "<|end_message|>" -}}
{%- endmacro -%}
{{- emit_thinking_effort() -}}
"""


# Shortened from popular models' chat templates on Hugging Face (2026-12).
NEMOCHONK = """
{%- set effort = reasoning_effort if reasoning_effort is defined and reasoning_effort in ['low', 'high', 'max'] else 'low' -%}
{{- '[MODEL_SETTINGS]{"reasoning_effort": "' + effort + '"}[/MODEL_SETTINGS]' -}}
"""

GLM53 = """
{%- set effective_reasoning_effort = reasoning_effort if reasoning_effort is defined and reasoning_effort in ['low', 'high'] else 'max' -%}
{%- if effective_reasoning_effort is not none -%}<|system|>Reasoning Effort: {{ effective_reasoning_effort | capitalize }}{%- endif -%}
"""

GLM52 = """
{%- set effective_reasoning_effort = 'high' if reasoning_effort is defined and reasoning_effort == 'high' else 'max' -%}
{%- if (enable_thinking is not defined or enable_thinking) and effective_reasoning_effort is not none -%}<|system|>Reasoning Effort: {{ effective_reasoning_effort | capitalize }}{%- endif -%}
{{- '<think></think>' if (enable_thinking is defined and not enable_thinking) else '<think>' -}}
"""

DEEPSEEK41 = """
{%- if thinking_mode is not defined -%}
    {%- if enable_thinking is defined and enable_thinking is not none -%}
        {%- set thinking_mode = "thinking" if enable_thinking else "chat" -%}
    {%- else -%}
        {%- set thinking_mode = "chat" if (reasoning_effort is defined and reasoning_effort == "none") else "thinking" -%}
    {%- endif -%}
{%- endif -%}
{%- if reasoning_effort is not defined or reasoning_effort is none -%}{%- set reasoning_effort = "high" -%}{%- endif -%}
{%- set effort_map = {"none": 75, "minimal": 50, "low": 50, "medium": 75, "high": 75, "xhigh": 75, "max": 100} -%}
{%- if reasoning_effort is string and reasoning_effort in effort_map -%}
    {%- set budget = effort_map[reasoning_effort] -%}
{%- else -%}
    {{- raise_exception("Invalid reasoning effort: " ~ reasoning_effort ~ ", should be one of \\"low\\", \\"high\\", \\"max\\"") -}}
{%- endif -%}
{{- thinking_mode ~ ' budget ' ~ budget -}}
"""

KIMI31 = """
{%- if thinking is undefined -%}{%- set thinking = true -%}{%- endif -%}
{%- if thinking_effort is undefined -%}{%- set thinking_effort = 'max' -%}{%- endif -%}
{%- if thinking and thinking_effort is not none and thinking_effort not in ['low', 'high', 'max'] -%}
    {{- raise_exception('Unsupported thinking_effort') -}}
{%- endif -%}
{%- if thinking and thinking_effort in ['low', 'high', 'max'] -%}effort: {{ thinking_effort }}{%- endif -%}
{%- if thinking -%}<think>{%- else -%}<think></think>{%- endif -%}
"""

MISTRAL_LARGE = """
{%- if reasoning_effort is not defined or reasoning_effort is none %}
    {%- set reasoning_effort = 'high' %}
{%- endif %}
{%- if reasoning_effort not in ['low', 'medium', 'high'] %}
    {{- raise_exception('reasoning_effort must be one of "low", "medium", "high"') }}
{%- endif %}
{{- '[MODEL_SETTINGS]{"reasoning_effort": "' ~ reasoning_effort ~ '"}[/MODEL_SETTINGS]' -}}
"""

MISTRAL_MEDIUM = """
{%- if reasoning_effort is not defined or reasoning_effort is none %}
    {%- set reasoning_effort = 'none' %}
{%- endif %}
{%- if reasoning_effort not in ['none', 'high'] %}
    {{- raise_exception('reasoning_effort must be either "none" or "high"') }}
{%- endif %}
{{- '[MODEL_SETTINGS]{"reasoning_effort": "' ~ reasoning_effort ~ '"}[/MODEL_SETTINGS]' -}}
"""

DEEPSEEK32 = """
{%- if not thinking_mode is defined -%}{%- set thinking_mode = "thinking" -%}{%- endif -%}
{%- if thinking_mode not in ["chat", "thinking"] -%}{{ raise_exception("Invalid thinking_mode") }}{%- endif -%}
{%- if thinking_mode == "thinking" -%}<think>{%- else -%}</think>{%- endif -%}
"""

MINIMAX_M3 = """
{%- if thinking_mode is defined -%}
    {%- if thinking_mode == "enabled" -%}mode: enabled
    {%- elif thinking_mode == "disabled" -%}mode: disabled
    {%- elif thinking_mode == "adaptive" -%}mode: adaptive{%- endif -%}
{%- else -%}mode: adaptive{%- endif -%}
"""

KIMI26 = """
{%- if thinking is defined and thinking is false -%}<think></think>{%- else -%}<think>{%- endif -%}
"""

COHERE = """
{%- set reasoning = reasoning if reasoning is not undefined else (false if reasoning_effort is defined and reasoning_effort | lower == "none" else true) -%}
{%- if reasoning -%}<|START_THINKING|>{%- else -%}<|START_RESPONSE|>{%- endif -%}
"""

QWEN38_ALWAYS = """
{%- if enable_thinking is defined and enable_thinking is false %}
    {{- raise_exception('Disabling thinking is not supported.') }}
{%- endif %}
{%- set resolved_reasoning_effort = reasoning_effort|default('xhigh') %}
{%- if resolved_reasoning_effort not in ('xhigh', 'medium', 'low') %}{{- raise_exception('bad') }}{%- endif %}
{{- 'effort ' + resolved_reasoning_effort -}}
"""


def capability_for(template: str, name: str = "Some-Model-Q4_K_M.gguf") -> dict:
    bridge._REASONING_CAP_CACHE.clear()
    meta = {"keys": {"tokenizer.chat_template": template}}
    with bridge_patch("read_gguf_metadata", return_value=meta), \
            bridge_patch("_model_reasoning_was_observed", return_value=False), \
            patch.object(Path, "stat", side_effect=OSError):
        return bridge._reasoning_capability(
            "D:/MODELS/" + name, {"reasoning_capability_override": "auto"}, props={})


class TemplateParsing(unittest.TestCase):
    def test_qwen38_whitelist_and_default(self):
        self.assertEqual(bridge._parse_native_effort_levels(QWEN38), (["low", "medium", "xhigh"], "xhigh"))

    def test_alias_line_does_not_add_high(self):
        self.assertEqual(bridge._parse_native_effort_levels(QWEN38_ALIAS), (["low", "medium", "xhigh"], "xhigh"))

    def test_folded_aliases_use_canonical_levels(self):
        self.assertEqual(bridge._parse_native_effort_levels(FOLDED), (["low", "medium", "xhigh"], "medium"))

    def test_json_escaped_template_from_props(self):
        import json
        self.assertEqual(bridge._parse_native_effort_levels(json.dumps(QWEN38))[0], ["low", "medium", "xhigh"])

    def test_no_levels(self):
        self.assertEqual(bridge._parse_native_effort_levels("{{ messages }}"), ([], ""))

    def test_qwen4_levels_and_its_unset_default(self):
        # 'off' is the thinking switch, not a level; unset means 'high'.
        self.assertEqual(bridge._parse_native_effort_levels(QWEN4), (["low", "high", "xhigh"], "high"))

    def test_a_number_table_gives_one_level_per_setting(self):
        # Inkling: xhigh and max are both 0.99, so one shows (the plainer
        # name, max); minimal is a real level; unset (0.9) is high.
        self.assertEqual(bridge._parse_native_effort_levels(INKLING),
                         (["minimal", "low", "medium", "high", "max"], "high"))

    def test_shapes_seen_on_hugging_face(self):
        # Shortened from the templates of popular models, December 2026.
        for name, template, expected in (
                ("NemoChonk: a list with a fallback", NEMOCHONK, (["low", "high", "max"], "low")),
                ("GLM-5.3: the fallback joins the list", GLM53, (["low", "high", "max"], "max")),
                ("GLM-5.2: one name or the other", GLM52, (["high", "max"], "max")),
                ("DeepSeek V4.1: the names its error lists", DEEPSEEK41, (["low", "high", "max"], "high")),
                ("Kimi K3.1: thinking_effort", KIMI31, (["low", "high", "max"], "max")),
                ("Mistral Large 4", MISTRAL_LARGE, (["low", "medium", "high"], "high")),
                ("Mistral Medium 3.5: on or off", MISTRAL_MEDIUM, (["high"], "none"))):
            with self.subTest(name):
                self.assertEqual(bridge._parse_native_effort_levels(template), expected)


try:
    import jinja2
    from jinja2.sandbox import ImmutableSandboxedEnvironment
except ImportError:                     # pragma: no cover
    jinja2 = None


@unittest.skipUnless(jinja2, "needs jinja2")
class EveryOfferedLevelReachesTheModel(unittest.TestCase):
    """Render each template with exactly what the chat loop sends for every
    level the picker offers: no template error, a different setting for each
    level, and Default the same as the level its label names."""

    @staticmethod
    def render(template: str, kwargs: dict) -> str:
        def fail(msg):
            raise jinja2.TemplateError(msg)
        env = ImmutableSandboxedEnvironment()
        env.globals["raise_exception"] = fail
        return env.from_string(template).render(messages=[], **kwargs)

    def sent(self, cap: dict, choice: str) -> dict:
        cfg = bridge._resolve_reasoning_request(choice, cap, {"enable_thinking": True, "thinking_budget": 4096}, 262144)
        kwargs = {"enable_thinking": cfg["enabled"]}
        if cfg["native_effort"]:
            kwargs[cap.get("native_parameter") or "reasoning_effort"] = cfg["native_effort"]
        if cfg["budget"] >= 0:
            kwargs["thinking_budget"] = cfg["budget"]
        return _with_thinking_switch(kwargs, cap)

    @staticmethod
    def sent_off(cap: dict) -> dict:
        """What a round, summary or parser that must not think sends."""
        return _thinking_off_kwargs(cap)

    def test_each_model(self):
        for name, template in (("qwen4", QWEN4), ("qwen38", QWEN38), ("inkling", INKLING),
                               ("gpt-oss", GPT_OSS), ("nemochonk", NEMOCHONK), ("glm-5.3", GLM53),
                               ("glm-5.2", GLM52), ("deepseek-v4.1", DEEPSEEK41), ("kimi-k3.1", KIMI31),
                               ("mistral-large-4", MISTRAL_LARGE), ("qwen3.8-2.4t", QWEN38_ALWAYS)):
            with self.subTest(name):
                cap = capability_for(template, f"{name}-Q4_K_M.gguf")
                outputs = {level: self.render(template, self.sent(cap, level))
                           for level in cap["native_levels"]}
                self.assertEqual(len(set(outputs.values())), len(outputs),
                                 f"two {name} levels give the model the same setting")
                default = self.render(template, self.sent(cap, "auto"))
                self.assertEqual(default, outputs[cap["native_default"]],
                                 f"{name}: Default isn't {cap['native_default']}")
                self.render(template, self.sent_off(cap))      # never a template error

    def test_thinking_turns_off_whatever_the_switch_is_called(self):
        for name, template in (("qwen4", QWEN4), ("inkling", INKLING), ("glm-5.2", GLM52),
                               ("deepseek-v4.1", DEEPSEEK41), ("kimi-k3.1", KIMI31),
                               ("deepseek-v3.2", DEEPSEEK32), ("minimax-m3", MINIMAX_M3),
                               ("kimi-k2.6", KIMI26), ("cohere", COHERE),
                               ("mistral-medium-3.5", MISTRAL_MEDIUM)):
            with self.subTest(name):
                cap = capability_for(template, f"{name}-Q4_K_M.gguf")
                self.assertNotEqual(self.render(template, self.sent_off(cap)),
                                    self.render(template, self.sent(cap, "auto")),
                                    f"{name}: thinking off changes nothing")

    def test_a_model_off_unless_asked_thinks_when_thinking_is_on(self):
        # Mistral Medium 3.5 doesn't think unless reasoning_effort is "high".
        cap = capability_for(MISTRAL_MEDIUM, "Mistral-Medium-3.5-128B-Q4_K_M.gguf")
        self.assertIn('"reasoning_effort": "high"', self.render(MISTRAL_MEDIUM, self.sent(cap, "auto")))
        self.assertIn('"reasoning_effort": "none"', self.render(MISTRAL_MEDIUM, self.sent_off(cap)))

    def test_on_by_default_models_keep_their_own_default_when_on(self):
        # MiniMax M3 unset is "adaptive": thinking on doesn't force "enabled".
        cap = capability_for(MINIMAX_M3, "MiniMax-M3-Q4_K_M.gguf")
        self.assertIn("mode: adaptive", self.render(MINIMAX_M3, self.sent(cap, "auto")))
        self.assertIn("mode: disabled", self.render(MINIMAX_M3, self.sent_off(cap)))

    def test_a_template_that_refuses_thinking_off_is_never_sent_it(self):
        cap = capability_for(QWEN38_ALWAYS, "Qwen3.8-2.4T-A95B-Q4_K_M.gguf")
        self.assertNotIn("enable_thinking", self.sent_off(cap))
        self.render(QWEN38_ALWAYS, self.sent_off(cap))


class OnOffModels(unittest.TestCase):
    def test_on_off_effort_is_a_switch_not_levels(self):
        # Mistral Medium 3.5 (none / high) and Cohere (only "none" matters)
        # get the usual thinking-budget levels and their own off switch.
        for template, param in ((MISTRAL_MEDIUM, "reasoning_effort"), (COHERE, "reasoning")):
            cap = capability_for(template)
            self.assertEqual(cap["mode"], "budget")
            self.assertEqual(cap["thinking_switch"]["param"], param)

    def test_templates_reading_enable_thinking_get_no_extra_switch(self):
        for template in (QWEN4, DEEPSEEK41, GLM52):
            self.assertNotIn("thinking_switch", capability_for(template))


class Capability(unittest.TestCase):
    def test_qwen38_capability(self):
        cap = capability_for(QWEN38)
        self.assertEqual(cap["mode"], "native_effort")
        self.assertEqual(cap["native_levels"], ["low", "medium", "xhigh"])
        self.assertEqual(cap["native_default"], "xhigh")
        self.assertEqual(cap["levels"], ["auto", "low", "medium", "xhigh"])

    def test_gpt_oss_gets_its_three_levels(self):
        cap = capability_for(GPT_OSS, "gpt-oss-20b-Q4_K_M.gguf")
        self.assertEqual(cap["mode"], "native_effort")
        self.assertEqual(cap["native_levels"], ["low", "medium", "high"])
        self.assertEqual(cap["native_default"], "medium")


class Resolve(unittest.TestCase):
    CAP = {"supported": True, "mode": "native_effort", "native_parameter": "reasoning_effort",
           "native_levels": ["low", "medium", "xhigh"], "native_effort_map": {"high": "xhigh"}}

    def resolve(self, choice, cap=None):
        return bridge._resolve_reasoning_request(choice, cap or self.CAP, {"enable_thinking": True}, 131072)

    def test_native_name_passes_through(self):
        r = self.resolve("xhigh")
        self.assertEqual(r["native_effort"], "xhigh")
        self.assertEqual(r["effort"], "high")      # tier: verification etc. still see "high"
        self.assertEqual(r["choice"], "xhigh")

    def test_old_saved_high_maps_to_xhigh(self):
        self.assertEqual(self.resolve("high")["native_effort"], "xhigh")
        self.assertEqual(self.resolve("deep")["native_effort"], "xhigh")

    def test_low_and_medium(self):
        self.assertEqual(self.resolve("low")["native_effort"], "low")
        self.assertEqual(self.resolve("medium")["native_effort"], "medium")

    def test_auto_sends_nothing(self):
        self.assertIsNone(self.resolve("auto")["native_effort"])

    def test_budget_model_treats_xhigh_as_high(self):
        cap = {"supported": True, "mode": "budget"}
        r = self.resolve("xhigh", cap)
        self.assertEqual(r["effort"], "high")
        self.assertIsNone(r["native_effort"])
        self.assertEqual(r["budget"], bridge._reasoning_budget_for_effort("high", 131072))

    def test_settings_keep_native_names(self):
        self.assertEqual(bridge._normalize_effort_choice("xhigh"), "xhigh")
        self.assertEqual(bridge._normalize_effort_choice("bogus"), "auto")
        self.assertEqual(bridge._effort_tier("max"), "high")
        self.assertEqual(bridge._effort_tier("minimal"), "low")


if __name__ == "__main__":
    unittest.main()
