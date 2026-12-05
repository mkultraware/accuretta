"""The agent's own screenshots reach the model as pictures.

They used to go through a separate look that wrote a text description:
~30 s per screenshot on Qwen4, and it called a render's curled fingers
straight (2026-12-04). Now a model that takes pictures in tool results gets
the screenshot itself, and every replay rebuilds the exact same tool message,
so a new message never makes a hybrid model re-read the chat.
"""
import contextvars
import copy
import json
import tempfile
import unittest
import urllib.error
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from accuretta.tools import tool_images as ti
from accuretta.core.optional_imports import Image

CTX = 65536


def png(path: Path, size=(1440, 900), mode="RGB", color=(30, 60, 90)) -> str:
    Image.new(mode, size, color).save(path)
    return str(path)


class ScratchDir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        p = patch.object(ti, "TOOL_IMAGE_DIR", self.tmp / "tool_images")
        p.start()
        self.addCleanup(p.stop)
        ti._file_urls.clear()


class ProbeTests(unittest.TestCase):
    def setUp(self):
        ti._probe_cache.clear()
        self.addCleanup(ti._probe_cache.clear)

    def probe(self, answer, model="m.gguf"):
        calls = []

        def post(path, body, timeout=10):
            calls.append(body)
            if isinstance(answer, Exception):
                raise answer
            return {"prompt": answer}
        with patch.object(ti._llama, "is_vision_capable", return_value=True), \
                patch.object(ti._llama, "loaded_model", return_value=model), \
                patch.object(ti._llama, "loaded_mmproj", return_value="p.gguf"), \
                patch.object(ti, "llama_post", post):
            return ti.tool_images_supported(), calls

    def test_marker_inside_the_tool_message_means_yes(self):
        ok, calls = self.probe("<|im_start|>tool\naccuretta-tool-image-probe<__media_ab12__>\n<|im_end|>")
        self.assertTrue(ok)
        tool = calls[0]["messages"][-1]
        self.assertEqual(tool["role"], "tool")
        self.assertEqual([p["type"] for p in tool["content"]], ["text", "image_url"])

    def test_a_template_that_drops_the_picture_means_no(self):
        ok, _ = self.probe("<|im_start|>tool\naccuretta-tool-image-probe\n<|im_end|>")
        self.assertFalse(ok)

    def test_asked_once_per_model(self):
        self.probe("accuretta-tool-image-probe<__media__>")
        ok, calls = self.probe("anything")
        self.assertTrue(ok)
        self.assertEqual(calls, [])
        ok, calls = self.probe("no marker", model="other.gguf")
        self.assertFalse(ok)
        self.assertEqual(len(calls), 1)

    def test_a_refusal_is_remembered_but_an_unreachable_server_is_asked_again(self):
        err = urllib.error.HTTPError("u", 500, "unsupported content part", {}, None)
        self.assertFalse(self.probe(err)[0])
        self.assertEqual(self.probe("accuretta-tool-image-probe<__media__>")[1], [])
        ti._probe_cache.clear()
        self.assertFalse(self.probe(urllib.error.URLError("refused"))[0])
        ok, calls = self.probe("accuretta-tool-image-probe<__media__>")
        self.assertTrue(ok)
        self.assertEqual(len(calls), 1)

    def test_no_projector_no_question(self):
        with patch.object(ti._llama, "is_vision_capable", return_value=False), \
                patch.object(ti, "llama_post", side_effect=AssertionError("asked")):
            self.assertFalse(ti.tool_images_supported())


class StashAndReplayTests(ScratchDir):
    def test_a_big_screenshot_is_capped_and_kept_by_content(self):
        src = png(self.tmp / "big.png", size=(2560, 1600))
        a = ti.stash_tool_image(src)
        self.assertEqual((a["width"], a["height"]), (1568, 980))
        self.assertTrue(Path(a["file"]).is_file())
        self.assertTrue(a["url"].startswith("data:image/png;base64,"))
        b = ti.stash_tool_image(src)
        self.assertEqual(a["file"], b["file"])
        self.assertEqual(len(list((self.tmp / "tool_images").iterdir())), 1)

    def test_transparency_lands_on_white(self):
        src = png(self.tmp / "clear.png", size=(40, 40), mode="RGBA", color=(0, 0, 0, 0))
        with Image.open(ti.stash_tool_image(src)["file"]) as img:
            self.assertEqual(img.mode, "RGB")
            self.assertEqual(img.getpixel((5, 5)), (255, 255, 255))

    def test_replay_rebuilds_the_exact_message_that_was_sent(self):
        pic = ti.stash_tool_image(png(self.tmp / "shot.png"))
        live = ti.tool_message_with_images(
            {"role": "tool", "tool_call_id": "c1", "name": "web_render", "content": '{"ok": true}'},
            [pic["file"]], [pic["url"]])
        stored = {"role": "tool", "tool_call_id": "c1", "name": "web_render",
                  "content": live["content"], **ti.stored_tool_fields(live)}
        self.assertEqual(stored["content"], '{"ok": true}')
        self.assertNotIn("base64", json.dumps(stored))          # the chat file holds a path, not pixels
        ti._file_urls.clear()                                     # as after a restart
        wire = bridge._replay_wire_msg(stored, True, True)
        self.assertEqual(wire["content"], live["content"])
        self.assertEqual(wire["content"][1]["image_url"]["url"], pic["url"])
        self.assertEqual(wire["_tool_image_files"], [pic["file"]])     # so it can be cleared later
        sent = bridge._sanitize_messages_for_openai([wire], stub_old_tools=False)[0]
        self.assertEqual(set(sent), {"role", "content", "tool_call_id", "name"})

    def test_a_model_without_tool_pictures_gets_the_text_and_a_note(self):
        pic = ti.stash_tool_image(png(self.tmp / "shot.png"))
        stored = {"role": "tool", "tool_call_id": "c1", "content": "text", "image_files": [pic["file"]]}
        self.assertEqual(bridge._replay_wire_msg(stored, True, False)["content"], "text" + ti._BLIND_NOTE)
        self.assertEqual(bridge._replay_wire_msg(stored, False)["content"], "text" + ti._BLIND_NOTE)
        Path(pic["file"]).unlink()
        ti._file_urls.clear()
        self.assertEqual(bridge._replay_wire_msg(stored, True, True)["content"], "text" + ti._GONE_NOTE)

    def test_other_messages_replay_as_before(self):
        self.assertEqual(bridge._replay_wire_msg({"role": "tool", "content": "x", "tool_call_id": "c"}, True, True),
                         {"role": "tool", "content": "x", "tool_call_id": "c"})
        self.assertEqual(ti.stored_tool_fields({"role": "tool", "content": "x"}), {})

    def test_the_turn_journal_keeps_the_file_not_the_pixels(self):
        pic = ti.stash_tool_image(png(self.tmp / "shot.png"))
        live = ti.tool_message_with_images({"role": "tool", "tool_call_id": "c1", "content": "t"},
                                           [pic["file"]], [pic["url"]])
        saved = {}
        with patch("accuretta.agent.turn_records.save_json",
                   lambda path, data, *a, **kw: saved.update(data)):
            bridge._turn_journal_checkpoint("chat", "turn", [live])
        entry = saved["entries"][0]
        self.assertEqual(entry["content"], "t")
        self.assertEqual(entry["image_files"], [pic["file"]])
        self.assertNotIn("base64", json.dumps(saved))

    def test_old_results_stubbed_without_compaction_lose_their_pictures_too(self):
        live = ti.tool_message_with_images({"role": "tool", "tool_call_id": "c1", "name": "web_render",
                                            "content": "t"}, ["f.png"], ["data:image/png;base64,AAAA"])
        msgs = [{"role": "user", "content": "go"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c1", "function": {"name": "web_render", "arguments": "{}"}}]},
                live] + [{"role": "user", "content": f"u{i}"} for i in range(bridge._TOOL_RESULT_KEEP_RECENT + 1)]
        out = bridge._sanitize_messages_for_openai(msgs, stub_old_tools=True)
        self.assertIsInstance(out[2]["content"], str)
        self.assertIn("elided", out[2]["content"])


def picture_url(size=(1440, 900)):
    import base64
    import io
    buf = io.BytesIO()
    Image.new("RGB", size).save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def tool_pic(i, url):
    return {"role": "tool", "tool_call_id": f"c{i}", "content": [
        {"type": "text", "text": f"shot {i}"}, {"type": "image_url", "image_url": {"url": url}}],
        "_tool_text": f"shot {i}", "_tool_image_files": [f"f{i}.png"]}


class ClearOldestTests(unittest.TestCase):
    """New screenshots are always pictures; the oldest make room, in one go."""

    URL = picture_url()                 # 45 x 29 = 1,305 tokens

    def setUp(self):
        ti._retired.clear()
        self.addCleanup(ti._retired.clear)

    def test_tokens_follow_the_picture_size(self):
        self.assertEqual(ti.image_tokens_estimate(1440, 900), 45 * 29)
        self.assertEqual(ti.conversation_image_tokens([tool_pic(1, self.URL)] * 2), 2 * 45 * 29)

    def test_only_a_context_too_small_for_one_picture_keeps_text(self):
        self.assertFalse(ti.tool_pictures_fit(4096))
        self.assertTrue(ti.tool_pictures_fit(8192))
        self.assertTrue(ti.tool_pictures_fit(612352))
        self.assertFalse(ti.tool_pictures_fit(0))

    def test_under_the_share_nothing_changes(self):
        msgs = [tool_pic(i, self.URL) for i in range(12)]          # 15,660 of 16,384
        before = copy.deepcopy(msgs)
        self.assertEqual(ti.retire_old_tool_pictures("c", msgs, 65536), (0, 0))
        self.assertEqual(msgs, before)

    def test_past_the_share_the_oldest_go_down_to_half_in_one_go(self):
        msgs = [{"role": "user", "content": [{"type": "text", "text": "ref"},
                                             {"type": "image_url", "image_url": {"url": self.URL}}]}]
        msgs += [tool_pic(i, self.URL) for i in range(13)]         # 16,965 > 16,384
        cleared, freed = ti.retire_old_tool_pictures("c", msgs, 65536)
        self.assertEqual(cleared, 7)                               # 6 left = 7,830 <= 8,192
        self.assertEqual(freed, 7 * 1305)
        for i, m in enumerate(msgs[1:8]):
            self.assertEqual(m["content"], f"shot {i}" + ti.RETIRED_NOTE)
            self.assertNotIn("_tool_image_files", m)
            self.assertNotIn("_tool_text", m)
        for m in msgs[8:]:
            self.assertIsInstance(m["content"], list)
        self.assertIsInstance(msgs[0]["content"], list)            # the user's picture stays
        self.assertEqual(ti._retired["c"], {f"c{i}|f{i}.png" for i in range(7)})
        # right after, nothing more to do: the next screenshots add without clearing
        self.assertEqual(ti.retire_old_tool_pictures("c", msgs + [tool_pic(20, self.URL)], 65536), (0, 0))

    def test_the_newest_always_stays(self):
        big = picture_url((1568, 1568))                            # 2,401 tokens
        msgs = [tool_pic(i, big) for i in range(2)]
        self.assertEqual(ti.retire_old_tool_pictures("c", msgs, 8192)[0], 1)
        self.assertIsInstance(msgs[1]["content"], list)
        msgs = [tool_pic(9, big)]
        self.assertEqual(ti.retire_old_tool_pictures("c", msgs, 8192), (0, 0))

    def test_stored_earlier_turns_get_the_note_too(self):
        msgs = [tool_pic(i, self.URL) for i in range(13)]
        ti.retire_old_tool_pictures("chat", msgs, 65536)
        stored = [{"role": "tool", "tool_call_id": f"c{i}", "content": f"shot {i}",
                   "image_files": [f"f{i}.png"]} for i in range(13)]
        self.assertEqual(ti.retire_stored_tool_pictures("other", stored), 0)
        self.assertEqual(ti.retire_stored_tool_pictures("chat", stored), 7)
        self.assertEqual(stored[0], {"role": "tool", "tool_call_id": "c0",
                                     "content": "shot 0" + ti.RETIRED_NOTE})
        self.assertEqual(stored[12]["image_files"], ["f12.png"])
        self.assertEqual(ti.retire_stored_tool_pictures("chat", stored), 0)   # once only
        # the same page shot again later is the same file: only the cleared message changes
        twice = [{"role": "tool", "tool_call_id": "c0", "content": "again", "image_files": ["f0.png"]},
                 {"role": "tool", "tool_call_id": "c99", "content": "again", "image_files": ["f0.png"]}]
        self.assertEqual(ti.retire_stored_tool_pictures("chat", twice), 1)
        self.assertEqual(twice[1]["image_files"], ["f0.png"])
        ti.forget_retired("chat")
        self.assertNotIn("chat", ti._retired)


class ToolSwitchTests(ScratchDir):
    def run_in(self, on, fn, *a):
        ctx = contextvars.copy_context()
        ti.allow_native_tool_images(ctx, on)
        return ctx.run(fn, *a)

    def test_web_render_takes_the_switch_from_the_chat_loop_never_the_model(self):
        seen = []
        with patch.object(bridge._CASUAL_BROWSER_WORKER, "call", lambda p: seen.append(p) or {"ok": True}):
            self.run_in(True, bridge.tool_web_render, {"action": "screenshot"})
            self.run_in(False, bridge.tool_web_render, {"action": "screenshot", "model_image": True})
        self.assertEqual([p["model_image"] for p in seen], [True, False])
        self.assertFalse(ti.native_tool_images_on())         # outside a tool run it is off

    def view(self, path, on):
        with bridge_patch("is_in_workspace", lambda p: True), \
                bridge_patch("is_blocked_path", lambda p: False), \
                bridge_patch("is_data_path", lambda p: False), \
                bridge_patch("_vision_observation_available", lambda: True), \
                bridge_patch("describe_image", lambda *a, **kw: "described"):
            return self.run_in(on, bridge.tool_view_image, {"path": path, "question": "what color?"})

    def test_view_image_hands_back_the_file(self):
        src = png(self.tmp / "crop.png", size=(64, 32))
        out = self.view(src, True)
        self.assertEqual(out["_model_image"]["path"], src)
        self.assertEqual(out["image_size"], [64, 32])
        self.assertNotIn("description", out)
        self.assertEqual(self.view(src, False)["description"], "described")

    def test_desktop_captures_keep_their_description(self):
        shots = self.tmp / "screens"
        shots.mkdir()
        src = png(shots / "cap.png", size=(64, 32))
        with patch("accuretta.tools.screen_view._SCREEN_SHOT_DIR", shots):
            out = self.view(src, True)
        self.assertEqual(out["description"], "described")
        self.assertNotIn("_model_image", out)


class ChatLoopTests(ScratchDir):
    """The real run_chat_turn with a scripted model and a fake screenshot tool."""

    def run_turn(self, *, supported=True, ctx=CTX, shots=1, summarize=False, on_shot=None):
        chat_id = "tool-pictures"
        requests, switch = [], []
        self.folds, self.fills = [], []
        shot_files = iter(png(self.tmp / f"render{i}.png", color=(i, 60, 90)) for i in range(shots))

        class Response:
            def __init__(self, i):
                self.i = i

            def __iter__(self):
                if self.i <= shots:
                    delta = {"content": "Looking.", "tool_calls": [{"index": 0, "id": f"c{self.i}", "function": {
                        "name": "web_render", "arguments": json.dumps({"action": "screenshot"})}}]}
                else:
                    delta = {"content": "The fingers are curled."}
                yield ("data: " + json.dumps({"choices": [{"delta": delta}]})).encode()
                yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}'
                yield b'data: [DONE]'

            def close(self):
                pass

        def stream(path, payload):
            self.fills.append(bridge._last_prompt_tokens_by_chat.get(chat_id, 0))
            requests.append(copy.deepcopy(payload))
            return Response(len(requests))

        def invoke(name, args, *a, **kw):
            on = ti.native_tool_images_on()
            switch.append(on)
            shot = next(shot_files)
            if on_shot:
                on_shot(len(switch), chat_id)
            result = {"ok": True, "saved": shot}
            if on:
                result["_model_image"] = {"path": shot, "note": "the screenshot is shown below"}
            else:
                result["description"] = "a hand with straight fingers"
            return result

        settings = {**bridge.DEFAULT_SETTINGS, "model": "test-model", "num_ctx": ctx,
                    "summarize_history": summarize, "red_team_enabled": False, "max_tool_rounds": shots + 3}
        chats = {"chats": {}, "order": []}
        mocks = {
            "get_settings": lambda: settings, "llama_post_stream": stream,
            "_native_tools_broken": lambda: False, "_mark_native_tools_broken": lambda *a, **kw: None,
            "_rt_trailing_system_ok": lambda: True,
            "_llama_props_ctx": lambda: ctx, "_conversation_token_scale": lambda *a, **kw: 1,
            "_record_model_observation": lambda *a, **kw: None,
            "_savings_add": lambda *a, **kw: {"tok_in": 0, "tok_out": 0, "turns": 0, "since": 0},
            "_undo_begin_turn": lambda *a: None, "_undo_commit_turn": lambda: None,
            "_turn_journal_begin": lambda *a: "test-turn",
            "_turn_journal_checkpoint": lambda *a, **kw: None,
            "get_chats": lambda: chats,
            "_mid_turn_fold": lambda *a, **kw: self.folds.append(len(requests)),
            "_maybe_roll_summary": lambda *a, **kw: False,
            "invoke_tool": invoke,
            "tool_images_supported": lambda: supported,
        }
        with ExitStack() as stack:
            for name, value in mocks.items():
                stack.enter_context(bridge_patch(name, value))
            stack.enter_context(patch.dict(bridge._last_prompt_tokens_by_chat, {chat_id: 0}))
            stack.enter_context(patch.object(bridge._llama, "loaded_model", return_value="test-model"))
            final = bridge.run_chat_turn(
                chat_id, [{"role": "user", "content": "Render it and look."}], True, lambda e: None)
        return final, requests, switch

    @staticmethod
    def tool_msg(payload):
        return next(m for m in payload["messages"] if m.get("role") == "tool")

    def test_the_screenshot_reaches_the_model_as_a_picture(self):
        final, requests, switch = self.run_turn()
        self.assertEqual(switch, [True])
        content = self.tool_msg(requests[1])["content"]
        self.assertIsInstance(content, list)
        self.assertEqual([p["type"] for p in content], ["text", "image_url"])
        text = json.loads(content[0]["text"])
        self.assertEqual(text["image"], "the screenshot is shown below")
        self.assertNotIn("_model_image", text)
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        stored = next(m for m in final["_appended_intermediate"] if m.get("role") == "tool")
        fields = ti.stored_tool_fields(stored)
        self.assertEqual(fields["content"], content[0]["text"])
        self.assertTrue(Path(fields["image_files"][0]).is_file())
        # the next turn replays the very same message
        replayed = bridge._replay_wire_msg({"role": "tool", "tool_call_id": "c1", **fields}, True, True)
        self.assertEqual(replayed["content"], content)

    def test_a_model_that_cant_take_them_gets_the_description(self):
        final, requests, switch = self.run_turn(supported=False)
        self.assertEqual(switch, [False])
        content = self.tool_msg(requests[1])["content"]
        self.assertIsInstance(content, str)
        self.assertIn("straight fingers", content)

    def test_a_small_context_gets_the_description(self):
        final, requests, switch = self.run_turn(ctx=4096)
        self.assertEqual(switch, [False])

    def test_past_the_share_the_oldest_screenshots_become_a_note(self):
        # 1,305 tokens a picture; the share fits one new picture but not three
        with patch.object(ti, "TOOL_IMAGE_CTX_SHARE", 3000 / CTX),                 patch.object(ti, "TOOL_IMAGE_KEEP_SHARE", 1400 / CTX):
            final, requests, switch = self.run_turn(shots=3)
        self.assertEqual(switch, [True, True, True])
        tools = lambda payload: [m for m in payload["messages"] if m.get("role") == "tool"]
        self.assertEqual([type(m["content"]) for m in tools(requests[2])], [list, list])
        first, second, third = tools(requests[3])
        self.assertTrue(first["content"].endswith(ti.RETIRED_NOTE))      # cleared in one go
        self.assertTrue(second["content"].endswith(ti.RETIRED_NOTE))
        self.assertIsInstance(third["content"], list)                   # the newest stays
        sent_before = tools(requests[2])[0]["content"][0]["text"]
        self.assertEqual(first["content"], sent_before + ti.RETIRED_NOTE)
        stored = [m for m in final["_appended_intermediate"] if m.get("role") == "tool"]
        self.assertEqual([bool(ti.stored_tool_fields(m)) for m in stored], [False, False, True])
        self.assertTrue(stored[0]["content"].endswith(ti.RETIRED_NOTE))

    def test_clearing_counts_before_the_summary_check(self):
        # The last round's fill still holds the pictures just cleared; just over the
        # summary point, the clearing alone must bring it back under (2026-12-04 e2e).
        trigger = bridge._summary_trigger_limit(CTX)

        def fill_up(n, chat_id):
            if n == 3:
                bridge._last_prompt_tokens_by_chat[chat_id] = trigger + 1000

        with patch.object(ti, "TOOL_IMAGE_CTX_SHARE", 3000 / CTX),                 patch.object(ti, "TOOL_IMAGE_KEEP_SHARE", 1400 / CTX):
            final, requests, switch = self.run_turn(shots=3, summarize=True, on_shot=fill_up)
        self.assertTrue(final["_appended_intermediate"])
        self.assertEqual(self.folds, [])
        self.assertEqual(self.fills[3], trigger + 1000 - 2 * 1305)


if __name__ == "__main__":
    unittest.main()
