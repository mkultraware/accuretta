"""The tool list on top of a chat's prompt stays as it was.

The tools stand before every message, and llama.cpp reuses a chat only up to the
first word that changed. Loading a bundle in the middle of a chat made the model
read all of it again: twelve times in two weeks, 1.2 million tokens (2026-12-28).
Now the later tools are described at the end, and only what the template prints
is held: the request still carries every tool, so the engine accepts them all.
"""
import json
import unittest
import urllib.error

import bridge
from _patching import bridge_patch
from accuretta.agent import steady_tools
from accuretta.agent.tool_bundles import _restore_chat_bundles
from accuretta.runtime.model_presets import _calls_late_tools
from test_goal_rounds_and_folds import run_scripted

LONG = 50_000


def tool(name):
    return {"type": "function", "function": {
        "name": name, "description": f"Does {name}.",
        "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}}}


def names(tools):
    return [t["function"]["name"] for t in tools]


class Base(unittest.TestCase):
    CHAT = "steady-tools"

    def setUp(self):
        steady_tools._held.clear()
        steady_tools._answers.clear()
        self.addCleanup(steady_tools._held.clear)
        self.addCleanup(steady_tools._answers.clear)
        self.engine_can = self.model_can = True
        for name, answer in (("engine_shows_given_tools", lambda: self.engine_can),
                             ("_calls_late_tools", lambda model: self.model_can)):
            patcher = bridge_patch(name, answer)
            patcher.start()
            self.addCleanup(patcher.stop)


class ArrangeTests(Base):
    CORE = [tool("read_file"), tool("list_more_tools"), tool("write_file")]
    GIT = [tool("git_add"), tool("git_commit")]

    def arrange(self, tools, system="sys", tokens=LONG, hold=True):
        return steady_tools.arrange(self.CHAT, tools, system, tokens, hold)

    def test_a_bundle_loaded_later_is_described_at_the_end(self):
        self.assertEqual(self.arrange(self.CORE), (self.CORE, []))
        # The registry mixes the new tools in between the old ones.
        now = [self.CORE[0], *self.GIT, *self.CORE[1:]]
        shown, notes = self.arrange(now)
        self.assertEqual(shown, self.CORE)
        self.assertEqual(len(notes), 1)
        for t in self.GIT:
            self.assertIn(json.dumps(t), notes[0])      # the shape templates print
        self.assertNotIn("Does read_file", notes[0])
        # Unchanged for as long as the chat goes on, and the next one adds a note.
        self.assertEqual(self.arrange(now), (shown, notes))
        shown, more = self.arrange(now + [tool("session_start")])
        self.assertEqual((shown, more[0]), (self.CORE, notes[0]))
        self.assertIn("session_start", more[1])

    def test_the_whole_list_goes_on_top_when_the_chat_is_read_again_anyway(self):
        now = self.CORE + self.GIT
        for change in (dict(system="sys, with the folded history"),      # a fold, another mode
                       dict(hold=False)):                                # an engagement
            with self.subTest(change):
                steady_tools._held.clear()
                self.arrange(self.CORE)
                self.assertEqual(len(self.arrange(now)[1]), 1)
                self.assertEqual(self.arrange(now, **change), (now, []))
        steady_tools._held.clear()
        self.arrange(self.CORE)
        self.arrange(now)
        with bridge_patch("_llama", type("L", (), {"loaded_model": lambda self: "another.gguf"})()):
            self.assertEqual(self.arrange(now), (now, []))

    def test_a_tool_that_is_gone_changes_the_list_on_top(self):
        # Shown but gone would mislead the model (another device, a setting).
        self.arrange(self.CORE)
        fewer = self.CORE[:2] + self.GIT
        self.assertEqual(self.arrange(fewer), (fewer, []))
        self.assertEqual(self.arrange(fewer), (fewer, []))
        # The same for one that came late.
        now = fewer + [tool("session_start"), tool("session_stop")]
        self.arrange(now)
        self.assertEqual(self.arrange(now[:-1]), (now[:-1], []))

    def test_short_chats_and_engines_without_the_option_work_as_before(self):
        now = self.CORE + self.GIT
        self.arrange(self.CORE, tokens=500)
        self.assertEqual(self.arrange(now, tokens=900), (now, []))
        steady_tools._held.clear()
        self.engine_can = False
        self.arrange(self.CORE)
        self.assertEqual(self.arrange(now), (now, []))
        # Held already: the chat being short again (an edited message) changes nothing.
        steady_tools._held.clear()
        self.engine_can = True
        self.arrange(self.CORE)
        self.arrange(now)
        self.assertEqual(self.arrange(now, tokens=900)[0], self.CORE)

    def test_a_model_that_was_not_measured_gets_every_tool_on_top(self):
        # Qwen4 named the late tool in its thinking and called another one in a third
        # of the tries (2026-12-28). A wrong call costs more than the reading saved.
        now = self.CORE + self.GIT
        self.model_can = False
        self.arrange(self.CORE)
        self.assertEqual(self.arrange(now), (now, []))
        # Kept with the chat by an earlier version: on top as well.
        steady_tools._held.clear()
        self.model_can = True
        self.arrange(self.CORE)
        self.assertEqual(len(self.arrange(now)[1]), 1)
        self.model_can = False
        self.assertEqual(self.arrange(now), (now, []))

    def test_which_models_were_measured(self):
        for name in ("Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf", "Qwen3.8-27B-UD-Q4_K_M.gguf",
                     "NemoChonk-Nano-95B-A7B-Preview-GSQ-RCO-IQ3_S.gguf"):
            self.assertTrue(_calls_late_tools("D:/MODELS/x/" + name), name)
        for name in ("Qwen4-35B-A3B-GSQ-RCO-IQ3_S-00001-of-00002.gguf", "Swift-1.5-Qwen3.8-27B-Q4_K_M.gguf",
                     "Muse-Glimmer-30B-UD-Q4_K_XL.gguf", "Qwen3.8-Flash-Next-Q4_K_M.gguf",
                     "Muse-Glimmer-1.5-30B-heretic-Q4_K.gguf", "Qwen3.8-27B-abliterated-Q4_K_M.gguf", "", None):
            self.assertFalse(_calls_late_tools(name), name)

    def test_a_restart_brings_the_same_list_back(self):
        now = self.CORE + self.GIT
        self.arrange(self.CORE)
        before = self.arrange(now)
        chat = {"tool_bundles": ["git"]}
        steady_tools.save_to(self.CHAT, chat)
        chat = json.loads(json.dumps(chat))
        steady_tools._held.clear()
        self.addCleanup(bridge._unlocked_bundles_by_chat.pop, self.CHAT, None)
        _restore_chat_bundles(self.CHAT, chat)
        self.assertEqual(self.arrange(now), before)
        # Damaged or missing: the list goes on top, as for a new chat.
        for bad in ({}, {"tools_shown": 5}, {"tools_shown": {"top": "x", "names": [1], "late": []}},
                    {"tools_shown": {"top": "x", "names": [], "late": ["y"]}}):
            steady_tools._held.clear()
            steady_tools.restore(self.CHAT, bad)
            self.assertEqual(self.arrange(now), (now, []))

    def test_the_system_prompt_does_not_mention_a_late_tool(self):
        self.assertTrue(steady_tools.on_top(self.CHAT, "web_render"))
        self.arrange(self.CORE)
        self.arrange(self.CORE + [tool("web_render")])
        self.assertFalse(steady_tools.on_top(self.CHAT, "web_render"))
        self.assertTrue(steady_tools.on_top(self.CHAT, "read_file"))
        steady_tools.forget(self.CHAT)
        self.assertTrue(steady_tools.on_top(self.CHAT, "web_render"))


class ProbeTests(unittest.TestCase):
    """The engine is asked with a real render whether it prints the given list."""

    def setUp(self):
        steady_tools._answers.clear()
        self.addCleanup(steady_tools._answers.clear)
        self.asked = 0

    def ask(self, render, running=True):
        def post(path, payload, **kw):
            self.asked += 1
            self.assertEqual(path, "/apply-template")
            out = render(payload)
            if isinstance(out, Exception):
                raise out
            return {"prompt": out}
        fake = type("L", (), {"loaded_model": lambda s: "m.gguf", "is_running": lambda s: running})()
        with bridge_patch("llama_post", post), bridge_patch("_llama", fake):
            return steady_tools.engine_shows_given_tools()

    def test_an_engine_that_prints_the_given_list(self):
        def render(p):
            return "tools: " + ",".join(names((p.get("chat_template_kwargs") or {}).get("tools") or p["tools"]))
        self.assertTrue(self.ask(render))
        asked = self.asked
        self.assertTrue(self.ask(render))
        self.assertEqual(self.asked, asked)                  # once per started model

    def test_engines_that_do_not(self):
        for render in (lambda p: "tools: " + ",".join(names(p["tools"])),        # ignores the option
                       lambda p: "no tools in this template",
                       lambda p: urllib.error.HTTPError("u", 400, "bad", {}, None)):
            steady_tools._answers.clear()
            self.assertFalse(self.ask(render))

    def test_a_loading_engine_is_asked_again(self):
        self.assertFalse(self.ask(lambda p: urllib.error.HTTPError("u", 503, "loading", {}, None)))
        self.assertFalse(self.ask(lambda p: OSError("gone")))
        self.assertEqual(steady_tools._answers, {})
        self.assertFalse(self.ask(lambda p: "x", running=False))


class ChatLoopTests(Base):
    """The same through run_chat_turn: what goes out over the wire."""

    def run_turn(self, script, invoke=None, history=20_000, **kw):
        self.addCleanup(bridge._unlocked_bundles_by_chat.pop, "goal-scripted", None)
        self.addCleanup(steady_tools.forget, "goal-scripted")
        bridge._unlocked_bundles_by_chat.pop("goal-scripted", None)
        self.called = []

        def run(name, args, *a, **k):
            self.called.append(name)
            if name == "list_more_tools":
                bridge._unlock_bundle("goal-scripted", "sessions")
            return {"ok": True, "exit_code": 0, "stdout": "word " * history} if len(self.called) == 1 else (
                invoke(name) if invoke else {"ok": True, "exit_code": 0, "stdout": "1"})
        return run_scripted(script, goal=False, extra_mocks={"invoke_tool": run}, **kw)

    def test_loading_a_bundle_mid_chat_only_adds_to_the_prompt(self):
        final, requests, *_ = self.run_turn([
            {"tool": "run_python"}, {"tool": "list_more_tools"}, {"tool": "session_list"}, {"text": "Done."}])
        shown = [(r.get("chat_template_kwargs") or {}).get("tools") or r["tools"] for r in requests]
        self.assertEqual([names(s) for s in shown], [names(requests[0]["tools"])] * len(requests))
        self.assertNotIn("session_start", names(shown[0]))
        # The engine still gets all of them, to accept and check the calls.
        self.assertIn("session_start", names(requests[2]["tools"]))
        self.assertNotIn("tools", requests[1].get("chat_template_kwargs") or {})
        for before, after in zip(requests, requests[1:]):
            self.assertEqual(after["messages"][:len(before["messages"])], before["messages"])
        text = [json.dumps(r["messages"], ensure_ascii=False) for r in requests]
        self.assertEqual([t.count(steady_tools.NOTE_PREFIX) for t in text], [0, 0, 1, 1])
        self.assertIn("session_list", self.called)
        # The thinking options of the turn go along with the list.
        first = {k: v for k, v in (requests[0].get("chat_template_kwargs") or {}).items()}
        self.assertEqual({k: v for k, v in requests[2]["chat_template_kwargs"].items() if k != "tools"}, first)

    def test_an_engine_without_the_option_gets_the_list_on_top_as_before(self):
        self.engine_can = False
        final, requests, *_ = self.run_turn([
            {"tool": "run_python"}, {"tool": "list_more_tools"}, {"text": "Done."}])
        self.assertIn("session_start", names(requests[2]["tools"]))
        self.assertNotIn("tools", requests[2].get("chat_template_kwargs") or {})
        self.assertNotIn(steady_tools.NOTE_PREFIX, json.dumps(requests[2]["messages"]))

    def test_the_loop_guards_last_reply_keeps_the_tools_in_the_prompt(self):
        final, requests, *_ = self.run_turn(
            [{"tool": "run_python"}] * 3 + [{"text": "What I did. <tool_call>{\"name\": \"x\"}</tool_call>"}],
            invoke=lambda name: {"error": "refused", "loop_breaker": True, "not_executed": True})
        last = requests[-1]
        self.assertEqual(last["tool_choice"], "none")
        self.assertEqual(names(last["tools"]), names(requests[0]["tools"]))
        self.assertEqual(last["messages"][:len(requests[-2]["messages"])], requests[-2]["messages"])
        self.assertIn("What I did.", final["content"])
        self.assertNotIn("tool_call", final["content"])
        # A call it makes anyway (an engine that still reads them) does not run,
        # and nothing claims the turn hit its round limit.
        final, requests, *_ = self.run_turn(
            [{"tool": "run_python"}] * 9,
            invoke=lambda name: {"error": "refused", "loop_breaker": True, "not_executed": True})
        self.assertEqual((len(requests), len(self.called)), (4, 3))
        self.assertEqual(final["content"].strip(), "Step 4.")


if __name__ == "__main__":
    unittest.main()
