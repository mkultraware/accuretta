"""A result written just before the last tool calls stays above the reply's last words
(accuretta/agent/kept_result.py), on the page only: the model never sees it twice."""
import json
import unittest

import bridge
from accuretta.agent.kept_result import KeptResult, result_above
from accuretta.agent.wire_messages import _sanitize_messages_for_openai

ROOT = bridge.ROOT
RESULT = ("## What I found\n\n| File | Problem |\n|---|---|\n| parser.js | drops the last row |\n"
          "| index.html | loads it twice |\n\nBoth are small fixes, and nothing else uses that parser.")


def call(text):
    return {"role": "assistant", "content": text, "tool_calls": [{"id": "c1", "function": {"name": "read_file", "arguments": "{}"}}]}


class KeptResultTests(unittest.TestCase):
    def test_a_result_followed_by_a_tool_and_done_is_kept(self):
        kept = KeptResult()
        self.assertEqual(kept.step("On it, looking into the folder."), "")
        self.assertEqual(kept.step(RESULT), "this")
        self.assertEqual(kept.step("Saving a note of that."), "earlier")
        self.assertEqual(kept.above("Done."), RESULT)

    def test_notes_and_plans_are_not_results(self):
        for text in ("Found it, looking for the broken parser in the file.",
                     "Let me look at three things:\n\n- the parser that reads each row of the file\n- the page that loads it\n- the test for both of them",
                     "Here's my plan for the whole thing:\n\n1. I'll read the parser and see what it does\n2. I'll fix it\n3. Then I check the page again in full",
                     "```js\n" + "const a = 1;\n" * 40 + "```"):
            kept = KeptResult()
            self.assertEqual(kept.step(text), "", text[:40])
            self.assertEqual(kept.above("Done."), "")

    def test_a_real_reply_at_the_end_replaces_it(self):
        kept = KeptResult()
        kept.step(RESULT)
        self.assertEqual(kept.above("## All fixed\n\n- parser.js keeps the last row"), "")
        self.assertEqual(kept.above("x" * 400), "")
        self.assertEqual(kept.above(RESULT + "\n\nDone."), "")

    def test_old_news_is_dropped(self):
        kept = KeptResult()
        kept.step(RESULT)
        for _ in range(3):
            last = kept.step("Checking one more file.")
        self.assertEqual(last, "")
        self.assertEqual(kept.above("Done."), "")

    def test_an_update_from_the_user_starts_over(self):
        steps = [call(RESULT), {"role": "user", "content": "also the css", "_steering_id": "s1"}, call("Looking at the css.")]
        self.assertEqual(result_above(steps, "Done."), "")
        self.assertEqual(result_above(steps[:1], ""), RESULT)

    def test_the_model_is_never_sent_it_again(self):
        sent = _sanitize_messages_for_openai([
            {"role": "user", "content": "check it"}, call(RESULT),
            {"role": "tool", "tool_call_id": "c1", "content": "ok"},
            {"role": "assistant", "content": "Done.", "_above": RESULT}, {"role": "user", "content": "thanks"}])
        self.assertNotIn("_above", json.dumps(sent))
        self.assertEqual(json.dumps(sent).count("What I found"), 1)

    def test_it_is_saved_and_shown_live_and_after_a_reload(self):
        handler = (ROOT / "accuretta/server/http_handler.py").read_text(encoding="utf-8")
        self.assertIn('msg["_above"] = final["_above"]', handler)
        stream = (ROOT / "web/ui/ui-streaming-fade.js").read_text(encoding="utf-8")
        self.assertIn("evt.message._above", stream)
        saved = (ROOT / "web/ui/ui-command-palette.js").read_text(encoding="utf-8")
        self.assertIn("if (m._above) visible = ", saved)
        self.assertIn("copyText([m._above, m.content]", saved)


if __name__ == "__main__":
    unittest.main()
