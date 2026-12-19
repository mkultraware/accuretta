"""Muse Glimmer 1.5 loads with Meta's sampling (temperature 1.0, top_p 0.95,
top_k 64) on every turn, tool turns included, and gets its earlier reasoning
back in reasoning_content, the only place its template reads it from.

Sent inline as <think> text inside content (the "native" form Nanbeige's
template wants), Glimmer saw <think> in its own earlier answers and started
writing literal <think> blocks into its replies (live test, 2026-12-19).
"""
import unittest

import bridge
from _patching import bridge_patch

GLIMMER = r"D:\MODELS\Muse-Glimmer-1.5-30B\Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf"

GLIMMER_SAMPLING = {"temperature": 1.0, "top_p": 0.95, "top_k": 64, "min_p": 0.0,
                    "repeat_penalty": 1.0, "presence_penalty": 0.0, "frequency_penalty": 0.0}


class GlimmerPresetTests(unittest.TestCase):
    def test_filenames_match(self):
        for name in ("Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf",      # Meta's own GGUF
                     "Muse-Glimmer-1.5-30B-Q4_K_M.gguf",         # ggml-org conversion
                     "muse_glimmer_1_5-30b-Q8_0.gguf"):
            sampling, features = bridge._model_preset(rf"D:\MODELS\{name}")
            self.assertEqual(sampling, GLIMMER_SAMPLING, name)
            self.assertIn("vendor_agentic_sampling", features, name)
            self.assertNotIn("native_prior_thinking", features, name)

    def test_other_glimmer_versions_and_side_files_are_not_matched(self):
        for name in ("Muse-Glimmer-30B-Q4_K_M.gguf",             # Glimmer 1.0: its card may differ
                     "Muse-Glimmer-1.50-30B-Q4_K_M.gguf"):
            self.assertEqual(bridge._model_preset(rf"D:\MODELS\{name}"), ({}, frozenset()), name)


class GlimmerMenuTests(unittest.TestCase):
    def test_the_model_menu_shows_metas_logo(self):
        # Meta's GGUF (architecture muse-glimmer), ggml-org's, and a bare file name
        for name, meta in (("Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf", {"architecture": "muse-glimmer"}),
                           ("Muse-Glimmer-1.5-30B-Q4_K_M.gguf", {"architecture": "muse-glimmer"}),
                           ("Muse-Glimmer-30B-Q8_0.gguf", {})):
            with self.subTest(name=name):
                info = bridge.model_display_info(name, meta)
                self.assertEqual((info["family"], info["family_label"], info["family_logo"]),
                                 ("muse", "Muse", "meta"))
        self.assertTrue((bridge.ROOT / "assets/vendor/lobe-icons/meta.svg").is_file())


class GlimmerReasoningFieldTests(unittest.TestCase):
    HISTORY = [
        {"role": "user", "content": "save diorama.html"},
        {"role": "assistant", "content": "<think>\nI will write the file first.\n</think>\n\nWriting it now.",
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "write_file", "arguments": "{\"path\": \"diorama.html\"}"}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "write_file", "content": "wrote diorama.html"},
    ]

    def test_this_tasks_reasoning_goes_in_its_own_field(self):
        s = {**bridge.DEFAULT_SETTINGS, "model_path": GLIMMER}
        with bridge_patch("get_settings", lambda: s), \
             bridge_patch("_template_reads_reasoning_content", lambda path: True):
            msgs = bridge._sanitize_messages_for_openai(bridge._thinking_wire_view(self.HISTORY, s))
        reply = [m for m in msgs if m["role"] == "assistant"][0]
        self.assertNotIn("<think>", reply["content"])
        self.assertEqual(reply["content"], "Writing it now.")
        self.assertEqual(reply.get("reasoning_content"), "I will write the file first.")


if __name__ == "__main__":
    unittest.main()
