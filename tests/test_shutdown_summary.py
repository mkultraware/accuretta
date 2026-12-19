"""Save & Close never hangs on the model's session summary.

2026-12-18: with Mistral 5 Nano (maya) busy re-reading its experts, the summary
request was still being read after two minutes; the old 120 s wait ran out and
the window offered only Retry or Close Without Saving. Now the model gets 45 s
with its thinking off, and when it doesn't answer the summary is made from the
chat itself, so the session is still remembered and the app closes.
"""
import unittest
from pathlib import Path

from accuretta.agent import shutdown_summary as ss

ROOT = Path(__file__).resolve().parents[1]
CHAT = [{"role": "user", "content": "Build a lakeside diorama in three.js"},
        {"role": "assistant", "content": "Done: diorama.html"},
        {"role": "user", "content": "Make the  water\nreflect the cabin"}]


class SummaryTests(unittest.TestCase):
    def test_the_models_summary_with_thinking_off_and_a_short_wait(self):
        seen = {}

        def post(path, payload, timeout):
            seen.update(path=path, payload=payload, timeout=timeout)
            return {"choices": [{"message": {"content": "SUMMARY: Built a diorama.\nTAGS: three.js, diorama"}}]}

        summary, tags, from_model = ss.summarize_session(CHAT, {"model": "m"}, post)
        self.assertEqual((summary, tags, from_model), ("Built a diorama.", ["three.js", "diorama"], True))
        self.assertEqual(seen["timeout"], ss.SHUTDOWN_SUMMARY_TIMEOUT)
        self.assertLessEqual(ss.SHUTDOWN_SUMMARY_TIMEOUT, 60)
        self.assertIs(seen["payload"]["chat_template_kwargs"]["enable_thinking"], False)

    def test_a_model_that_does_not_answer_still_leaves_a_summary(self):
        def post(path, payload, timeout):
            raise TimeoutError("timed out")

        summary, tags, from_model = ss.summarize_session(CHAT, {}, post)
        self.assertFalse(from_model)
        self.assertEqual(tags, ["session"])
        self.assertIn('started with "Build a lakeside diorama in three.js"', summary)
        self.assertIn('last asked "Make the water reflect the cabin"', summary)

    def test_an_empty_answer_counts_as_no_answer(self):
        summary, _, from_model = ss.summarize_session(
            CHAT[:1], {}, lambda *a, **k: {"choices": [{"message": {"content": ""}}]})
        self.assertFalse(from_model)
        self.assertIn('"Build a lakeside diorama in three.js"', summary)

    def test_nothing_to_summarize(self):
        self.assertEqual(ss.summarize_session([], {}, lambda *a, **k: {})[0], "")

    def test_shutdown_no_longer_fails_on_the_summary(self):
        src = (ROOT / "accuretta" / "server" / "http_handler.py").read_text(encoding="utf-8")
        block = src[src.index('if p == "/api/shutdown":'):src.index("def hard_exit():")]
        self.assertIn("summarize_session(", block)
        self.assertNotIn("_send_json(500", block)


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
