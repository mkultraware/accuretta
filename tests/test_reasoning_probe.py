"""Earlier reasoning stays in the prompt for templates that show it.

Accuretta drops the reasoning of finished tasks when the next real message comes
in. Where the template shows earlier reasoning (Muse Glimmer renders every
reasoning_content), that rewrote the start of the chat, so llama-server read the
whole chat again: a "thank you" after a 17-round task re-read 36,888 tokens and
three screenshots, 111 s on a 4090. The template is asked once per model through
the server's own /apply-template; templates that hide earlier reasoning (Qwen)
keep the old behavior.
"""
import json
import unittest
import urllib.error
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from accuretta.agent import reasoning_probe

TASK = [
    {"role": "user", "content": "build the page"},
    {"role": "assistant", "content": "<think>\nPlan the layout first.\n</think>\n\nWriting it.",
     "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": "{}"}}]},
    {"role": "tool", "tool_call_id": "c1", "name": "write_file", "content": "wrote index.html"},
    {"role": "assistant", "content": "<think>\nDone, report it.\n</think>\n\nSaved index.html."},
]
THANKS = {"role": "user", "content": "Thank you, very cool."}


class ProbeTests(unittest.TestCase):
    def setUp(self):
        reasoning_probe._cache.clear()
        self.addCleanup(reasoning_probe._cache.clear)

    def probe(self, answer):
        llama = type("L", (), {"is_running": lambda self: True, "loaded_model": lambda self: r"D:\m\model.gguf"})()
        with patch.object(reasoning_probe, "_llama", llama), \
             patch.object(reasoning_probe, "llama_post", answer):
            return reasoning_probe.template_shows_earlier_reasoning()

    def test_a_template_that_shows_it(self):
        shown = lambda path, body, timeout: {
            "prompt": "".join(m.get("reasoning_content", "") + m["content"] for m in body["messages"])}
        self.assertTrue(self.probe(shown))

    def test_a_template_that_hides_it(self):
        hidden = lambda path, body, timeout: {"prompt": "".join(m["content"] for m in body["messages"])}
        self.assertFalse(self.probe(hidden))

    def test_asked_once_per_model(self):
        calls = []
        hidden = lambda path, body, timeout: calls.append(1) or {"prompt": ""}
        self.probe(hidden)
        self.probe(hidden)
        self.assertEqual(len(calls), 1)

    def test_a_server_still_loading_is_asked_again(self):
        def loading(path, body, timeout):
            raise urllib.error.HTTPError("u", 503, "Loading model", {}, None)
        self.assertFalse(self.probe(loading))
        shown = lambda path, body, timeout: {
            "prompt": "".join(m.get("reasoning_content", "") + m["content"] for m in body["messages"])}
        self.assertTrue(self.probe(shown))

    def test_a_refusal_counts_as_hidden_and_a_dead_server_is_asked_again(self):
        def refuse(path, body, timeout):
            raise urllib.error.HTTPError("u", 500, "no", {}, None)
        self.assertFalse(self.probe(refuse))
        self.assertIn(r"D:\m\model.gguf", reasoning_probe._cache)
        reasoning_probe._cache.clear()

        def down(path, body, timeout):
            raise ConnectionRefusedError()
        self.assertFalse(self.probe(down))
        self.assertNotIn(r"D:\m\model.gguf", reasoning_probe._cache)

    def test_no_model_running_is_hidden(self):
        llama = type("L", (), {"is_running": lambda self: False, "loaded_model": lambda self: ""})()
        with patch.object(reasoning_probe, "_llama", llama):
            self.assertFalse(reasoning_probe.template_shows_earlier_reasoning())


class WireTests(unittest.TestCase):
    def wire(self, history, shown, cut=None):
        s = {**bridge.DEFAULT_SETTINGS, "model_path": r"D:\m\Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf"}
        with bridge_patch("get_settings", lambda: s), \
             bridge_patch("template_shows_earlier_reasoning", lambda: shown), \
             bridge_patch("_template_reads_reasoning_content", lambda path: True):
            view = bridge._thinking_wire_view(history, s, keep_reasoning_from=cut)
            return bridge._sanitize_messages_for_openai(view, stub_old_tools=False)

    def test_the_next_message_extends_the_prompt_when_the_template_shows_reasoning(self):
        before, after = self.wire(TASK, True), self.wire(TASK + [THANKS], True)
        self.assertEqual(json.dumps(before), json.dumps(after[:len(before)]))
        self.assertEqual(after[1]["reasoning_content"], "Plan the layout first.")

    def test_templates_that_hide_it_still_drop_finished_tasks(self):
        after = self.wire(TASK + [THANKS], False)
        self.assertFalse(after[1].get("reasoning_content"))
        # within the current task it stays, as before
        self.assertEqual(self.wire(TASK, False)[1]["reasoning_content"], "Plan the layout first.")

    def test_the_reasoning_cleanup_still_frees_it(self):
        history = TASK + [THANKS]
        after = self.wire(history, True, cut=history[3])
        self.assertFalse(after[1].get("reasoning_content"))
        self.assertEqual(after[3]["reasoning_content"], "Done, report it.")


if __name__ == "__main__":
    unittest.main()
