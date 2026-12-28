"""A reply has no fixed length limit, and a cut-off file write is redone.

A long page written from a phone, 2026-12-22 (Muse Glimmer): the app sent the same
8,192-token limit for every model. The model wrote the whole page in one
write_file call, the limit cut it in half, the recovery switched it to calls
written as text, and the turn ended twice on "writing in parts now." with no
file. On the phone the page then showed one card per part, each card linked to
the wrong folder, and opening one replaced the app with no way back."""
import copy
import json
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from _source import frontend_source
from accuretta.agent.llama_request import llama_options
from accuretta.agent.repeat_guard import RepeatGuard, without_repeats

CTX = 262144
ANNOUNCE = "Writing in parts — part 1: shell, renderer, lights, procedural textures."


def call(name, args, finish="tool_calls", text=""):
    return {"name": name, "args": args if isinstance(args, str) else json.dumps(args),
            "finish": finish, "text": text}


def run_turn(script, *, settings=None, use_tools=True):
    """Drive run_chat_turn with one scripted reply per request: a call(), a text, or a
    list of the server's own deltas."""
    requests, events, ran, broken = [], [], [], []

    class Response:
        def __init__(self, step):
            self.step = step

        def __iter__(self):
            step = self.step
            if isinstance(step, str):
                for i in range(0, len(step), 40):
                    yield ("data: " + json.dumps({"choices": [{"delta": {"content": step[i:i + 40]}}]})).encode()
                finish = "stop"
            elif isinstance(step, list):
                for delta in step:
                    yield ("data: " + json.dumps({"choices": [{"delta": delta}]})).encode()
                finish = "tool_calls"
            else:
                for i in range(0, max(1, len(step["args"])), 400):
                    fn = {"arguments": step["args"][i:i + 400]}
                    if not i:
                        fn["name"] = step["name"]
                    yield ("data: " + json.dumps({"choices": [{"delta": {
                        "content": step["text"] if not i else "",
                        "tool_calls": [{"index": 0, "id": "c1", "function": fn}]}}]})).encode()
                finish = step["finish"]
            yield ("data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": finish}]})).encode()
            yield b"data: [DONE]"

        def close(self):
            pass

    def stream(path, payload):
        requests.append(copy.deepcopy(payload))
        n = len(requests)
        return Response(script[n - 1] if n <= len(script) else "All done.")

    def invoke(name, args, *a, **kw):
        ran.append((name, dict(args)))
        return {"ok": True, "path": args.get("path", ""), "exit_code": 0}

    conf = {**bridge.DEFAULT_SETTINGS, "model": "test-model", "num_ctx": CTX,
            "summarize_history": False, "red_team_enabled": False, "max_tool_rounds": 40,
            **(settings or {})}
    mocks = {
        "get_settings": lambda: conf, "llama_post_stream": stream,
        "_native_tools_broken": lambda: False,
        "_mark_native_tools_broken": lambda names, *a, **kw: broken.append(names),
        "_rt_trailing_system_ok": lambda: True, "_llama_props_ctx": lambda: CTX,
        "_conversation_token_scale": lambda *a, **kw: 1, "_record_model_observation": lambda *a, **kw: None,
        "_savings_add": lambda *a, **kw: {"tok_in": 0, "tok_out": 0, "turns": 0, "since": 0},
        "_undo_begin_turn": lambda *a: None, "_undo_commit_turn": lambda: None,
        "_turn_journal_begin": lambda *a: "test-turn", "_turn_journal_checkpoint": lambda *a, **kw: None,
        "get_chats": lambda: {"chats": {}, "order": []}, "_mid_turn_fold": lambda *a, **kw: None,
        "_maybe_roll_summary": lambda *a, **kw: False, "invoke_tool": invoke,
    }
    with ExitStack() as stack:
        for name, value in mocks.items():
            stack.enter_context(bridge_patch(name, value))
        stack.enter_context(patch.dict(bridge._last_prompt_tokens_by_chat, {"no-limit": 0}))
        stack.enter_context(patch.object(bridge._llama, "loaded_model", return_value="test-model"))
        final = bridge.run_chat_turn("no-limit", [{"role": "user", "content": "Build the page."}],
                                     use_tools, events.append)
    return final, requests, events, ran, broken


class NoFixedLimit(unittest.TestCase):
    def test_nothing_is_sent_unless_the_user_set_a_limit(self):
        # 8,192 is what older versions wrote into every saved settings file.
        for saved in ({}, {"max_output_tokens": 8192}, {"num_predict": -1}, {"num_predict": 0}):
            self.assertNotIn("max_tokens", llama_options({**bridge.DEFAULT_SETTINGS, **saved}))
        self.assertEqual(llama_options({"num_predict": 5000})["max_tokens"], 5000)
        self.assertNotIn("max_output_tokens", bridge.DEFAULT_SETTINGS)

    def test_the_chat_request_has_no_limit(self):
        for use_tools in (True, False):
            _, requests, *_ = run_turn(["Hello."], settings={"max_output_tokens": 8192}, use_tools=use_tools)
            self.assertNotIn("max_tokens", requests[0])
        _, requests, *_ = run_turn(["Hello."], settings={"num_predict": 4000}, use_tools=False)
        self.assertEqual(requests[0]["max_tokens"], 4000)

    def test_a_model_with_its_own_effort_levels_decides_how_long_it_thinks(self):
        native = {"supported": True, "mode": "native_effort", "native_levels": ["low", "medium", "xhigh"]}
        ask = lambda cap, budget: bridge._resolve_reasoning_request(   # noqa: E731
            "auto", cap, {"enable_thinking": True, "thinking_budget": budget}, CTX)["budget"]
        self.assertEqual(ask(native, 4096), -1)
        self.assertEqual(ask(native, 0), 0)                                    # 0 still means no thinking
        self.assertEqual(ask({"supported": True, "mode": "budget"}, 4096), 4096)

    def test_the_settings_page_lost_the_second_limit(self):
        index = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="set-predict"', index)
        self.assertNotIn("set-max-output", index + frontend_source())


class RepeatGuardTests(unittest.TestCase):
    @staticmethod
    def stops(text, step=9):
        guard = RepeatGuard()
        return any(guard.feed(text[i:i + step]) for i in range(0, len(text), step))

    def test_stuck_text_is_noticed(self):
        prose = (bridge.ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")[:9000]
        self.assertTrue(self.stops(prose + "I will now write the file. " * 1200))
        self.assertTrue(self.stops(prose + prose[:5000] * 8))                  # the same page again and again
        self.assertTrue(self.stops("\n".join(f"Item {i}: ok" for i in range(25000))))

    def test_real_files_never_are(self):
        for name in ("web/js/app.js", "web/css/app.css", "bridge.py", "accuretta/agent/chat_loop.py"):
            self.assertFalse(self.stops((bridge.ROOT / name).read_text(encoding="utf-8"), 50), name)
        self.assertFalse(self.stops("\n".join("[" + ",".join("0" * 60) + "]," for _ in range(60))))
        self.assertFalse(self.stops("\n".join(
            f'{{"id": {i}, "name": "{"oak pine fir elm ash".split()[i * 7 % 5]}"}}' for i in range(2500))))

    def test_the_answer_keeps_what_came_before(self):
        text = "Here is the plan. First the walls." + " And the roof." * 2000
        self.assertEqual(without_repeats(text), "Here is the plan. First the walls." + " And the roof." * 2)
        self.assertEqual(without_repeats("No repeats here."), "No repeats here.")

    def test_a_stuck_answer_is_cut_there(self):
        final, requests, events, *_ = run_turn(["The answer is 4." + " So it is 4." * 9000], use_tools=False)
        self.assertEqual(len(requests), 1)
        self.assertLess(len(final["content"]), 100)
        self.assertTrue(final["content"].startswith("The answer is 4."))
        self.assertTrue(any("only repeated itself" in str(e.get("note")) for e in events))

    def test_a_web_address_that_repeats_a_name_is_not_a_loop(self):
        # 2026-12-27: a project named like its owner is the same six tokens twice.
        # Three of them in one thought ended the turn, on all three tries.
        name = ["/", "l", "arp", "-more", "-b", "etter"]
        thought = []
        for i, page in enumerate(("commits", "releases", "issues", "pulls", "tags", "branches") * 5):
            words = f"Step {i}: I need to look for better baseline fps, so I should fetch the {page} page {i * 7} at"
            address = [" `https", "://", "github", ".com", *name, *name, "/", page, "?page=", str(i), "` "]
            thought += [{"reasoning_content": piece} for piece in [" " + w for w in words.split()] + address]
        search = {"tool_calls": [{"index": 0, "id": "c1", "function": {
            "name": "web_search", "arguments": '{"query": "baseline fps commits"}'}}]}
        final, requests, events, ran, _ = run_turn([[*thought, search], "Two commits mention it."])
        self.assertEqual([name for name, _ in ran], ["web_search"])
        self.assertEqual(len(requests), 2)
        self.assertEqual(final["content"], "Two commits mention it.")
        self.assertFalse([e for e in events if "loop" in str(e.get("note"))])

    def test_a_stuck_thought_is_still_stopped_early(self):
        pieces = [{"reasoning_content": w} for w in ["Wait", ",", " let", " me", " check", " again", "."] * 9000]
        final, requests, events, *_ = run_turn([pieces, "The answer is 4."], use_tools=False)
        self.assertEqual(len(requests), 2)
        self.assertIn("The answer is 4.", final["content"])
        self.assertTrue(any("reasoning loop" in str(e.get("note")) for e in events))
        thought = sum(len(e["content"]) for e in events if e.get("type") == "thinking_delta")
        self.assertLess(thought, 7000)

    def test_a_stuck_file_write_does_not_run(self):
        stuck = call("write_file", '{"path": "C:/w/a.html", "content": "' + "<div></div>" * 9000)
        good = call("write_file", {"path": "C:/w/a.html", "content": "<p>short</p>"})
        final, requests, events, ran, _ = run_turn([stuck, good, "Saved."])
        self.assertEqual([a["content"] for _, a in ran], ["<p>short</p>"])
        self.assertIn("got stuck repeating", str(requests[1]["messages"][-1]))


class CutOffFileWrite(unittest.TestCase):
    CUT = call("write_file", '{"path": "C:/w/page.html", "content": "<!doctype html>\\n<p>half a pa', "length")
    PARTS = [call("write_file", {"path": "C:/w/page.html", "content": "<!doctype html>"}),
             call("write_file", {"path": "C:/w/page.html", "content": "<p>rest</p>", "mode": "append"})]

    def test_it_stays_on_native_calls_and_asks_for_parts(self):
        final, requests, events, ran, broken = run_turn([self.CUT, *self.PARTS, "The page is ready."])
        self.assertEqual([a["content"] for _, a in ran], ["<!doctype html>", "<p>rest</p>"])
        self.assertTrue(all(r.get("tools") for r in requests))                 # never switched to text calls
        self.assertEqual(broken, [])
        note = str(requests[1]["messages"][-1]["content"])
        self.assertIn("nothing was saved", note)
        self.assertIn("mode='append'", note)
        self.assertNotIn("<tool_call>", note)
        self.assertEqual(final["content"], "The page is ready.")

    def test_announcing_the_parts_is_not_the_end(self):
        final, requests, events, ran, _ = run_turn([self.CUT, ANNOUNCE, *self.PARTS, "The page is ready."])
        self.assertEqual(len(ran), 2)
        self.assertIn("Continue NOW", str(requests[2]["messages"][-1]))
        self.assertEqual(final["content"], "The page is ready.")

    def test_it_says_so_when_the_file_never_got_written(self):
        final, requests, _, ran, _ = run_turn([self.CUT] + [ANNOUNCE] * 10)
        self.assertEqual(ran, [])
        self.assertEqual(len(requests), 5)                                     # asked again three times, no more
        self.assertIn("that file was not saved", final["content"])

    def test_fields_lost_by_the_parser_still_go_through_text_calls(self):
        lost = call("write_file", {"path": "C:/w/page.html"})
        _, requests, _, _, broken = run_turn([lost, "Done."])
        self.assertFalse(requests[1].get("tools"))
        self.assertTrue(broken)
        self.assertIn("<tool_call>", str(requests[1]["messages"][-1]))


class PhonePageCard(unittest.TestCase):
    def setUp(self):
        ui = bridge.ROOT / "web" / "ui"
        self.preview = (ui / "ui-mobile-preview.js").read_text(encoding="utf-8")
        self.changes = (ui / "ui-turn-changes.js").read_text(encoding="utf-8")
        self.stream = (ui / "ui-streaming-fade.js").read_text(encoding="utf-8")

    def test_one_card_when_the_reply_is_done_not_one_per_write(self):
        self.assertNotIn("injectMobilePreviewCard", self.stream)
        self.assertIn("renderTurnPageCard(evt)", self.changes)
        self.assertIn("old.dataset.page === card.dataset.page", self.preview)

    def test_the_card_finds_the_folder_the_page_is_in(self):
        self.assertIn("taskFileLocation(page)", self.changes)
        self.assertNotIn("folders[0]", self.preview)

    def test_pages_open_inside_the_app_with_a_way_back(self):
        actions = (bridge.ROOT / "web" / "ui" / "ui-file-actions.js").read_text(encoding="utf-8")
        self.assertNotIn("window.open", self.preview + actions)
        self.assertIn("phone-preview-back", self.preview)
        self.assertIn('addEventListener("popstate"', self.preview)
        sandbox = self.preview.split('frame.setAttribute("sandbox", "')[1].split('"')[0]
        self.assertNotIn("allow-same-origin", sandbox)                         # a page can't reach the app


if __name__ == "__main__":
    unittest.main()
