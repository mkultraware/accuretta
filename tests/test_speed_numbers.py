"""The tok/s the app shows is the engine's own figure.

2026-12-22: a reopened chat's status line divided every token in the chat by the
seconds since it was opened (945 tok/s for a real 70), and the number shown while
a reply was being written was letters / 4 since the first visible word (241 for a
real 86).
"""
import copy
import json
import shutil
import subprocess
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from _source import frontend_files, frontend_source


def timings(n, ms):
    return {"predicted_n": n, "predicted_ms": ms, "prompt_n": 100, "prompt_ms": 50, "cache_n": 900}


def chunk(delta, finish=None, **extra):
    return ("data: " + json.dumps({"choices": [{"delta": delta, "finish_reason": finish}], **extra})).encode()


class LiveSpeedTests(unittest.TestCase):
    def test_speed_is_the_engines_count_over_its_own_clock(self):
        shown = {}
        self.assertEqual(bridge._live_speed({"timings": timings(43, 500)}, shown), {"tps": 86.0})
        self.assertEqual(bridge._live_speed({"timings": timings(60, 700)}, shown), {}, "too soon for a new one")
        self.assertEqual(bridge._live_speed({"timings": timings(90, 900)}, shown), {"tps": 100.0})

    def test_no_running_count_means_no_number(self):
        for obj in ({}, {"timings": None}, {"timings": {}}, {"timings": timings(None, 900)},
                    {"timings": timings(0, 900)}, {"timings": timings(1, 0)}, {"usage": {"completion_tokens": 9}}):
            shown = {}
            self.assertEqual(bridge._live_speed(obj, shown), {})
            self.assertEqual(shown, {})


class LiveSpeedInATurnTests(unittest.TestCase):
    def turn(self, chunks, use_tools=False):
        class Response:
            def __iter__(self):
                yield from chunks
                yield b"data: [DONE]"

            def close(self):
                pass

        requests, events = [], []
        settings = {**bridge.DEFAULT_SETTINGS, "model": "test-model", "num_ctx": 32768,
                    "summarize_enabled": False, "red_team_enabled": False}
        mocks = {"get_settings": lambda: settings,
                 "llama_post_stream": lambda path, payload: requests.append(copy.deepcopy(payload)) or Response(),
                 "_llama_props_ctx": lambda: 32768,
                 "_conversation_token_scale": lambda *a, **kw: 1,
                 "_record_model_observation": lambda *a, **kw: None,
                 "_savings_add": lambda *a, **kw: {"tok_in": 0, "tok_out": 0, "turns": 0, "since": 0},
                 "_models_config": lambda: {},
                 "_undo_begin_turn": lambda *a: None, "_undo_commit_turn": lambda: None,
                 "_turn_journal_begin": lambda *a: "test-turn",
                 "_turn_journal_checkpoint": lambda *a, **kw: None,
                 "get_chats": lambda: {"chats": {}, "order": []}}
        with ExitStack() as stack:
            for name, value in mocks.items():
                stack.enter_context(bridge_patch(name, value))
            stack.enter_context(patch.object(bridge._llama, "loaded_model", return_value="test-model"))
            bridge.run_chat_turn("speed-test", [{"role": "user", "content": "hi"}], use_tools, events.append)
        return requests, events

    def test_reply_text_carries_the_speed_and_ends_on_the_same_number(self):
        requests, events = self.turn([
            chunk({"reasoning_content": "Hm. "}, timings=timings(1, 5)),
            chunk({"reasoning_content": "Say hello. "}, timings=timings(45, 500)),
            chunk({"content": "Hello "}, timings=timings(50, 600)),
            chunk({"content": "there."}, timings=timings(95, 1000)),
            chunk({}, "stop", timings=timings(96, 1010.5)),
        ])
        self.assertIs(requests[0]["timings_per_token"], True)
        text = [e for e in events if e["type"] in ("thinking_delta", "delta")]
        self.assertEqual([e.get("tps") for e in text], [None, 90.0, None, 95.0])
        stats = [e for e in events if e["type"] == "stats"]
        self.assertEqual(len(stats), 1, "running counts must not be added up")
        self.assertEqual(stats[0]["eval_count"], 96)
        self.assertAlmostEqual(stats[0]["eval_count"] / (stats[0]["eval_duration"] / 1e9), 95.0, places=1)

    def test_an_engine_without_running_counts_shows_no_guess(self):
        _, events = self.turn([
            chunk({"content": "Hello "}), chunk({"content": "there. " * 200}),
            chunk({}, "stop", usage={"prompt_tokens": 1000, "completion_tokens": 300,
                                     "prompt_tokens_details": {"cached_tokens": 900}}, timings=timings(300, 3000)),
        ])
        self.assertFalse([e for e in events if "tps" in e])
        self.assertEqual([e["eval_count"] for e in events if e["type"] == "stats"], [300])


def js(start, end):
    """One stretch of the shipped window code, from `start` up to `end`."""
    text = next(t for t in (p.read_text(encoding="utf-8") for p in frontend_files()) if start in t)
    i = text.index(start)
    return text[i:text.index(end, i)]


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ShownSpeedTests(unittest.TestCase):
    def node(self, script):
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_a_reopened_chat_shows_the_last_replys_speed(self):
        got = self.node("const state = { tokTotal: 20000, _lastTps: 0 };\n"
                        + js("  function statusSpeedText(", "\n  function renderStatus(")
                        + js("  function addReplyStats(", "\n  function handleEvent(")
                        + """
            const out = [statusSpeedText(0, false)];
            const row = {}; state.tokTotal += 400;
            state._lastTps = addReplyStats(row, 400, 400 / 70).tps;
            out.push(statusSpeedText(0, false), statusSpeedText(88.04, true), statusSpeedText(0, true));
            process.stdout.write(JSON.stringify(out));""")
        self.assertEqual(got, ["- tok/s", "70.0 tok/s", "88.0 tok/s", "70.0 tok/s"])

    def test_a_reply_in_several_steps_counts_all_of_them(self):
        got = self.node(js("  function addReplyStats(", "\n  function handleEvent(") + """
            const row = {};
            const a = addReplyStats(row, 900, 9), b = addReplyStats(row, 100, 1), c = addReplyStats(row, 50, 0);
            process.stdout.write(JSON.stringify([a, b, c, addReplyStats(null, 30, 1)]));""")
        self.assertEqual(got, [{"tok": 900, "tps": 100}, {"tok": 1000, "tps": 100},
                               {"tok": 1050, "tps": 100}, {"tok": 30, "tps": 30}])

    def test_the_window_no_longer_guesses(self):
        text = frontend_source()
        self.assertNotIn("totalGenDuration", text)
        self.assertNotIn("approxTokens", text)
        self.assertIn("showLiveSpeed(ctx.row, evt.tps", text)


if __name__ == "__main__":
    unittest.main()
