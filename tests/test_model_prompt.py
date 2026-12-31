"""The two system prompt lines only Mistral 5 Nano gets (2026-12-30).

They come from habits measured on Nano: drafting the answer in its thinking, and
looking up what it had already read. No other model may get them.
"""
import unittest
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from accuretta.agent import model_prompt as mp

NANO = r"C:\models\NemoChonk-Nano-GSQ-RCO\NemoChonk-Nano-95B-A7B-Preview-GSQ-RCO-IQ3_S.gguf"
GLIMMER = r"C:\models\Muse-Glimmer-1.5-30B\Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf"
OTHERS = (
    "", GLIMMER,
    "Qwen4-35B-A3B-GSQ-RCO-IQ3_S-00001-of-00002.gguf",
    "Qwen3.8-27B-UD-Q4_K_M.gguf",
    "Inkling-2-Mini-UD-Q4_K_XL.gguf",
    "NemoChonk-Flash-Preview-IQ1_S.gguf",       # Mistral 5 Flash: same architecture, never tried
    "Mistral-5-Flash.gguf",
    "Mistral-Medium-3.5-Q4_K_M.gguf",
    "OrcaCyber-Nano-1.0-AI-Defense-Mix-15.7G.gguf",
    "Nemotron-3-Nano-30B-A3B.gguf",
    "NemoChonk-Nano-95B-A7B-abliterated.gguf",  # a fine-tune is another model
    "mtp-NemoChonk-Nano-95B-A7B-Preview-MXFP4.gguf",
)


class NanoLines(unittest.TestCase):
    def prompt(self, loaded, chosen="", tools=True, **kw):
        settings = dict(bridge.get_settings(), model_path=chosen, model="")
        with patch.object(bridge._llama, "loaded_model", return_value=loaded), \
                bridge_patch("_llama_props_ctx", lambda: 65536), \
                bridge_patch("get_settings", lambda: settings):
            return bridge.build_system_prompt(tools, date_text="Wednesday, December 30, 2026", **kw)

    def test_nano_gets_both_lines_once(self):
        for kw in ({}, {"include_tool_list": False}, {"chat_mode": "ide"}):
            text = self.prompt(NANO, **kw)
            self.assertEqual(text.count(mp._NANO_THINKING), 1, kw)
            self.assertEqual(text.count(mp._NANO_LOOKUPS), 1, kw)

    def test_without_tools_only_the_thinking_line(self):
        text = self.prompt(NANO, tools=False)
        self.assertIn(mp._NANO_THINKING, text)
        self.assertNotIn(mp._NANO_LOOKUPS, text)

    def test_every_other_model_keeps_its_prompt_to_the_letter(self):
        for name in OTHERS:
            with bridge_patch("model_prompt", lambda include_tools: ""):
                before = self.prompt(name)
            self.assertEqual(self.prompt(name), before, name)

    def test_only_the_two_lines_differ_for_nano(self):
        lines = mp._NANO_THINKING + "\n" + mp._NANO_LOOKUPS + "\n"
        with bridge_patch("model_prompt", lambda include_tools: ""):
            before = self.prompt(NANO)
        self.assertEqual(self.prompt(NANO).replace(lines, "", 1), before)

    def test_names_nano_goes_by(self):
        for name in (NANO, "NemoChonk-Nano-95B-A7B-Preview-Maya-M-IQ3_S-00001-of-00002.gguf",
                     "mistralai_NemoChonk-Nano-95B-A7B-Preview-Q2_K.gguf", "Mistral-5-Nano-IQ3_S.gguf"):
            self.assertTrue(mp._is_nano(name), name)

    def test_the_loaded_model_decides(self):
        self.assertNotIn(mp._NANO_THINKING, self.prompt(GLIMMER, chosen=NANO))
        self.assertIn(mp._NANO_THINKING, self.prompt(NANO, chosen=GLIMMER))
        self.assertIn(mp._NANO_THINKING, self.prompt("", chosen=NANO))   # none loaded yet


if __name__ == "__main__":
    unittest.main()
