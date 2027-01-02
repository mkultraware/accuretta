"""Qwen4 loads with the sampling its model card recommends.

Model card (Qwen/Qwen4-35B-A3B, 2026-12): thinking mode temperature 1.0,
top_p 0.95, top_k 20, min_p 0, no penalties; non-thinking mode temperature 0.7,
top_p 0.8, top_k 20, min_p 0, presence_penalty 1.5. Its template keeps earlier
reasoning by default (preserve_thinking), so earlier reasoning goes back as is.
"""
import copy
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from _sandbox import sandbox_user_files

QWEN4 = r"D:\MODELS\Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
UNKNOWN = r"D:\MODELS\Homemade-27B-Q3_K_XL.gguf"      # nothing recommended is known
THINKING = {"temperature": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0.0,
            "repeat_penalty": 1.0, "presence_penalty": 0.0, "frequency_penalty": 0.0}
NON_THINKING = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0,
                "repeat_penalty": 1.0, "presence_penalty": 1.5}
NATIVE_CAP = {"supported": True, "mode": "native_effort", "source": "chat_template",
              "native_parameter": "reasoning_effort", "native_levels": ["low", "high", "xhigh"],
              "native_default": "", "levels": ["auto", "low", "high", "xhigh"]}


class Qwen4PresetTests(unittest.TestCase):
    def test_filenames_match(self):
        for name in ("Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf", "Qwen4-35B-A3B-Q8_0.gguf",
                     "qwen-4-35b-a3b-IQ4_XS.gguf"):
            sampling, features = bridge._model_preset(rf"D:\MODELS\{name}")
            self.assertEqual(sampling, THINKING, name)
            self.assertIn("vendor_agentic_sampling", features)
            self.assertIn("native_prior_thinking", features)
            self.assertEqual(bridge._model_no_think_preset(rf"D:\MODELS\{name}"), NON_THINKING)

    def test_other_qwen_versions_are_not_matched(self):
        for name in ("Qwen3.6-27B-UD-Q3_K_XL.gguf", "Qwen3-4B-Q8_0.gguf", "Qwen4.5-80B-A5B-Q4_K_M.gguf",
                     "Qwen3-14B-Q4_K_M.gguf"):
            self.assertEqual(bridge._model_preset(rf"D:\MODELS\{name}"), ({}, frozenset()), name)
            self.assertEqual(bridge._model_no_think_preset(rf"D:\MODELS\{name}"), {}, name)


class Qwen4SamplingSwapTests(unittest.TestCase):
    def setUp(self):
        sandbox_user_files(self)
        tmp = Path(tempfile.mkdtemp())
        store_patch = bridge_patch("MODELS_CONFIG_FILE", tmp / "models_config.json")
        store_patch.start()
        self.addCleanup(store_patch.stop)
        self.mine = {"temperature": 0.5, "top_p": 0.9, "top_k": 40, "min_p": 0.05,
                     "repeat_penalty": 1.1, "presence_penalty": 0, "frequency_penalty": 0}
        bridge.SETTINGS_FILE.write_text(json.dumps({**self.mine, "model_path": UNKNOWN}), encoding="utf-8")

    def sampling(self):
        s = bridge.get_settings()
        return {k: s[k] for k in bridge._SAMPLING_KEYS}

    def test_loading_qwen4_applies_the_card_and_switching_away_gives_yours_back(self):
        self.assertEqual(bridge._apply_model_sampling(QWEN4), "profile")
        self.assertEqual(self.sampling(), THINKING)
        self.assertEqual(bridge._apply_model_sampling(UNKNOWN), "baseline")
        self.assertEqual(self.sampling(), self.mine)

    def test_your_own_edit_wins_in_non_thinking_rounds_too(self):
        bridge._apply_model_sampling(QWEN4)
        s = bridge.get_settings()
        s["model_path"] = QWEN4
        bridge.save_json(bridge.SETTINGS_FILE, s)
        self.assertEqual(bridge._model_no_think_sampling(), NON_THINKING)
        bridge.update_settings({**self.sampling(), "temperature": 0.9})
        self.assertNotIn("temperature", bridge._model_no_think_sampling())
        self.assertEqual(bridge._model_no_think_sampling()["presence_penalty"], 1.5)


class _Response:
    def __iter__(self):
        yield ("data: " + json.dumps({"choices": [{"delta": {"content": "ok"}, "finish_reason": None}]})).encode()
        yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}'
        yield b"data: [DONE]"

    def close(self):
        pass


class Qwen4TurnPayloadTests(unittest.TestCase):
    def payload_for(self, model_path, use_tools, effort="auto", thinking=True):
        requests = []
        sampling = THINKING if model_path == QWEN4 else {}
        settings = {**bridge.DEFAULT_SETTINGS, **sampling, "model": "test-model",
                    "model_path": model_path, "num_ctx": 32768,
                    "summarize_enabled": False, "red_team_enabled": False,
                    "enable_thinking": thinking}
        mocks = {"get_settings": lambda: settings,
                 "llama_post_stream": lambda path, payload: requests.append(copy.deepcopy(payload)) or _Response(),
                 "_llama_props_ctx": lambda: 32768,
                 "_conversation_token_scale": lambda *a, **kw: 1,
                 "_record_model_observation": lambda *a, **kw: None,
                 "_savings_add": lambda *a, **kw: {"tok_in": 0, "tok_out": 0, "turns": 0, "since": 0},
                 "_models_config": lambda: {},
                 "_reasoning_capability": lambda *a, **kw: dict(NATIVE_CAP),
                 "_undo_begin_turn": lambda *a: None, "_undo_commit_turn": lambda: None,
                 "_turn_journal_begin": lambda *a: "test-turn",
                 "_turn_journal_checkpoint": lambda *a, **kw: None,
                 "get_chats": lambda: {"chats": {}, "order": []}}
        with ExitStack() as stack:
            for name, value in mocks.items():
                stack.enter_context(bridge_patch(name, value))
            stack.enter_context(patch.object(bridge._llama, "loaded_model", return_value="test-model"))
            bridge.run_chat_turn("qwen4-test", [{"role": "user", "content": "hi"}], use_tools,
                                 lambda e: None, reasoning_effort=effort)
        return requests[0]

    def test_thinking_turns_use_the_thinking_set_with_and_without_tools(self):
        for use_tools in (True, False):
            p = self.payload_for(QWEN4, use_tools, effort="high")
            self.assertEqual((p["temperature"], p["top_p"], p["top_k"], p["presence_penalty"]),
                             (1.0, 0.95, 20, 0.0), use_tools)

    def test_thinking_off_uses_the_non_thinking_set(self):
        p = self.payload_for(QWEN4, True, thinking=False)
        self.assertIs(p["chat_template_kwargs"]["enable_thinking"], False)
        self.assertEqual((p["temperature"], p["top_p"], p["top_k"], p["presence_penalty"]),
                         (0.7, 0.8, 20, 1.5))

    def test_other_models_are_unchanged(self):
        p = self.payload_for(UNKNOWN, True, thinking=False)
        self.assertEqual(p["temperature"], 0.4)                 # generic agentic clamp
        self.assertEqual(p["presence_penalty"], 0.0)


class NativePriorThinkingWireTests(unittest.TestCase):
    """Models with native_prior_thinking keep earlier reasoning across turns,
    and send it in `reasoning_content` when their template reads that field
    (Qwen4, Agnes 3.1) or inline `<think>` when their template does not."""

    HISTORY = [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "<think>\nFirst thought.\n</think>\n\nFirst answer."},
        {"role": "user", "content": "second question"},
        {"role": "assistant", "content": "<think>\nSecond thought.\n</think>\n\nSecond answer."},
        {"role": "user", "content": "third question"},
    ]

    def _wire(self, model_path: str, reads_rc: bool):
        s = {**bridge.DEFAULT_SETTINGS, "model_path": model_path}
        with bridge_patch("get_settings", lambda: s), \
             bridge_patch("_template_reads_reasoning_content", lambda path: reads_rc):
            view = bridge._thinking_wire_view(self.HISTORY, s)
            return bridge._sanitize_messages_for_openai(view, stub_old_tools=False)

    def test_qwen4_and_agnes_split_into_reasoning_content_without_stripping_turns(self):
        agnes = r"D:\MODELS\Agnes-3.1-Flash\Agnes-3.1-Flash-NumaroQ-IQ4_XS-00001-of-00002.gguf"
        for model in (QWEN4, agnes):
            msgs = self._wire(model, reads_rc=True)
            replies = [m for m in msgs if m["role"] == "assistant"]
            self.assertEqual(len(replies), 2, model)
            self.assertEqual(replies[0].get("reasoning_content"), "First thought.", model)
            self.assertEqual(replies[0]["content"], "First answer.", model)
            self.assertNotIn("<think>", replies[0]["content"], model)
            self.assertEqual(replies[1].get("reasoning_content"), "Second thought.", model)
            self.assertEqual(replies[1]["content"], "Second answer.", model)

    def test_inline_think_templates_still_keep_verbatim_tags(self):
        nanbeige = r"D:\MODELS\Nanbeige4.3-33B-AD-IQ4_XS.gguf"
        msgs = self._wire(nanbeige, reads_rc=False)
        replies = [m for m in msgs if m["role"] == "assistant"]
        self.assertNotIn("reasoning_content", replies[0])
        self.assertIn("<think>\nFirst thought.\n</think>", replies[0]["content"])


if __name__ == "__main__":
    unittest.main()
