"""Nano's answer keeps its room next to its thinking (maya)."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class NanoReplyRoomTests(unittest.TestCase):
    """maya's server keeps a quarter of max_tokens (512..8192) for a Nano answer."""

    def test_the_answer_keeps_its_room(self):
        from accuretta.runtime.maya import nemochonk_max_tokens
        self.assertEqual(nemochonk_max_tokens(8192, 15000, 200_000), 32768)   # was 15,000: 3,750 for the answer
        self.assertEqual(nemochonk_max_tokens(4096, 6000, 200_000), 16384)
        self.assertEqual(nemochonk_max_tokens(20000, 9000, 200_000), 32768)   # maya's quarter stops at 8,192
        self.assertEqual(nemochonk_max_tokens(8192, 15000, 20000), 20000)     # never past the context left
        self.assertEqual(nemochonk_max_tokens(100, 40000, 200_000), 40000)    # never below what was sent

    def test_the_context_keeps_room_for_it(self):
        from unittest.mock import patch
        from accuretta.runtime import llama_process as lp
        self.assertEqual(lp._reply_reserve(524288), 16000)                  # any other model: 16K at most
        self.assertEqual(lp._reply_reserve(32768), 8192)
        with patch.object(lp._llama, "maya_launch", lambda: {"family": "nemochonk"}):
            self.assertEqual(lp._reply_reserve(524288), 33792)              # 32K sent + 1K the clamp keeps
            self.assertEqual(lp._reply_reserve(65536), 16384)               # never more than a quarter
            self.assertEqual(lp._reply_reserve(32768), 8192)

    def test_the_chat_loop_uses_it_for_nano(self):
        src = (ROOT / "accuretta" / "agent" / "chat_loop.py").read_text(encoding="utf-8")
        self.assertIn('_llama.maya_launch().get("family") == "nemochonk"', src)
        self.assertIn("nemochonk_max_tokens(", src)


if __name__ == "__main__":
    unittest.main()
