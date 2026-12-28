"""The top of the prompt (system text, then the tool list) is what llama.cpp
reuses from one request to the next: change it and the whole chat is read
again. A recording of every request (2026-12-11, fake model, the owner's
settings) found two changes that protect nothing:

- A finding confirmed mid-turn in a Target Recon run opened the attack tools in
  that round, but the system text kept saying "target recon mode ... not part of
  this mode" until the next message. The chat was read again twice, and in
  between the model held tools it was told it didn't have.
- The tool bundles a chat loaded lived in memory only, so after a restart the
  chat got a shorter tool list (another full re-read, and loading the bundle
  again cost one more).

The other changes the recording found stay on purpose: a playbook's start and
end change the tools (passive OSINT's allowlist is its zero-contact lock;
engagements hide coding helpers since v1.0.7). So does loading a bundle, except
for models that call late tools as surely as the others (test_steady_tools)."""
import copy
import json
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from accuretta.agent.system_prompt import _rt_mode_line
from accuretta.agent.tool_bundles import _restore_chat_bundles


def _recon_chat(chat_id):
    chat = {"id": chat_id}
    assert bridge._rt_mission_apply_panel(chat, {
        "authorized": True, "target": "example.test", "engagement": "recon",
        "scope_in": ["example.test"]})
    return chat


class _Stream:
    def __init__(self, delta):
        self.delta = delta

    def __iter__(self):
        yield ("data: " + json.dumps({"choices": [{"delta": self.delta}]})).encode()
        yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}'
        yield b'data: [DONE]'

    def close(self):
        pass


class ModeLineFollowsTheToolsTests(unittest.TestCase):
    def test_a_confirmed_finding_changes_the_mode_line_in_the_same_round(self):
        chat = _recon_chat("prefix-recon")
        settings = {**bridge.DEFAULT_SETTINGS, "model": "test-model", "num_ctx": 32768,
                    "summarize_enabled": False, "red_team_enabled": True, "rt_mission_state": True}
        recon_line = _rt_mode_line(chat, settings)
        self.assertIn("target recon mode", recon_line)
        system = "you are a test agent.\n" + recon_line + "\ncurrent date: today"
        requests = []

        def stream(path, payload):
            requests.append(copy.deepcopy(payload))
            self.assertLessEqual(len(requests), 2)
            if len(requests) == 1:
                return _Stream({"content": "<think>log it</think>", "tool_calls": [{
                    "index": 0, "id": "finding-1", "function": {
                        "name": "record_finding",
                        "arguments": json.dumps({"title": "Open admin page", "status": "validated"})}}]})
            return _Stream({"content": "The admin page is open; I can test it now."})

        finding = {"ok": True, "finding": {"title": "Open admin page", "status": "validated",
                                           "source_observed": True, "review": {"eligible": True}}}
        mocks = {
            "get_settings": lambda: settings, "llama_post_stream": stream,
            "_native_tools_broken": lambda: False, "_mark_native_tools_broken": lambda *a, **kw: None,
            "_rt_trailing_system_ok": lambda: True,
            "_llama_props_ctx": lambda: 32768, "_conversation_token_scale": lambda *a, **kw: 1,
            "_record_model_observation": lambda *a, **kw: None,
            "_savings_add": lambda *a, **kw: {"tok_in": 0, "tok_out": 0, "turns": 0, "since": 0},
            "_undo_begin_turn": lambda *a: None, "_undo_commit_turn": lambda: None,
            "_turn_journal_begin": lambda *a: "test-turn",
            "_turn_journal_checkpoint": lambda *a, **kw: None,
            "get_chats": lambda: {"chats": {"prefix-recon": chat}, "order": ["prefix-recon"]},
        }
        with ExitStack() as stack:
            for name, value in mocks.items():
                stack.enter_context(bridge_patch(name, value))
            stack.enter_context(patch.object(bridge._llama, "loaded_model", return_value="test-model"))
            stack.enter_context(bridge_patch("invoke_tool", return_value=finding))
            result = bridge.run_chat_turn("prefix-recon", [
                {"role": "system", "content": system},
                {"role": "user", "content": "Authorized reconnaissance on example.test."}],
                True, lambda e: None)

        self.assertEqual(len(requests), 2)
        self.assertEqual(result.get("_mission_updates", {}).get("phase"), "exploit")
        names = [[t["function"]["name"] for t in r.get("tools") or []] for r in requests]
        self.assertNotIn("http_request", names[0])
        self.assertIn("http_request", names[1])
        first_sys, second_sys = requests[0]["messages"][0]["content"], requests[1]["messages"][0]["content"]
        self.assertEqual(first_sys, system)
        exploit_chat = {"mission": dict(chat["mission"], phase="exploit")}
        red_line = _rt_mode_line(exploit_chat, settings)
        self.assertIn("red team mode", red_line)
        # The round that gets the attack tools gets the matching line, and
        # nothing else in the system text moves.
        self.assertEqual(second_sys, system.replace(recon_line, red_line))

    def test_the_next_message_builds_the_same_line(self):
        # The next turn's system text comes from build_system_prompt with the
        # saved mission. It must hold the line the swap put in, exactly once,
        # or the next message would be read again after all.
        chat = _recon_chat("prefix-next")
        chat["mission"]["phase"] = "exploit"
        settings = dict(bridge.get_settings(), red_team_enabled=True, rt_mission_state=True)
        with bridge_patch("get_settings", lambda: settings), \
                bridge_patch("get_chats", lambda: {"chats": {"prefix-next": chat}}), \
                bridge_patch("_get_current_chat", lambda: "prefix-next"):
            prompt = bridge.build_system_prompt(True)
        line = _rt_mode_line(chat, settings)
        self.assertIn("red team mode", line)
        self.assertEqual(prompt.count(line), 1)
        self.assertNotIn("target recon mode", prompt)


class BundlesSurviveARestartTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(bridge._unlocked_bundles_by_chat.pop, "prefix-bundles", None)
        bridge._unlocked_bundles_by_chat.pop("prefix-bundles", None)

    def test_saved_bundles_come_back(self):
        _restore_chat_bundles("prefix-bundles", {"tool_bundles": ["git", "no-such-bundle", 7]})
        self.assertEqual(bridge._unlocked_bundles_by_chat["prefix-bundles"], {"git"})

    def test_a_bundle_loaded_since_the_start_is_not_overwritten(self):
        bridge._unlocked_bundles_by_chat["prefix-bundles"] = {"sessions"}
        _restore_chat_bundles("prefix-bundles", {"tool_bundles": ["git"]})
        self.assertEqual(bridge._unlocked_bundles_by_chat["prefix-bundles"], {"sessions"})

    def test_nothing_saved_leaves_nothing_behind(self):
        _restore_chat_bundles("prefix-bundles", {"title": "a chat"})
        _restore_chat_bundles("prefix-bundles", None)
        self.assertNotIn("prefix-bundles", bridge._unlocked_bundles_by_chat)

    def test_the_tool_list_after_a_restart_matches_the_one_before(self):
        settings = dict(bridge.get_settings(), red_team_enabled=False)
        chat = {"id": "prefix-bundles", "messages": []}
        with bridge_patch("get_settings", lambda: settings), \
                bridge_patch("get_chats", lambda: {"chats": {"prefix-bundles": chat}}):
            bridge._unlock_bundle("prefix-bundles", "git")
            before = bridge._visible_tool_names(True, "prefix-bundles")
            chat["tool_bundles"] = sorted(bridge._unlocked_bundles_by_chat["prefix-bundles"])
            bridge._unlocked_bundles_by_chat.pop("prefix-bundles")      # the restart
            _restore_chat_bundles("prefix-bundles", chat)
            after = bridge._visible_tool_names(True, "prefix-bundles")
        self.assertIn("git_commit", before)
        self.assertEqual(after, before)

    def test_the_end_of_turn_saves_and_a_new_message_restores(self):
        # Both chat paths (the app and Discord) save the set with the turn and
        # restore it before the message's own bundle auto-load.
        import inspect
        from accuretta.agent import discord_chat
        from accuretta.server import http_handler
        for module in (http_handler, discord_chat):
            src = inspect.getsource(module)
            self.assertIn('chat["tool_bundles"] = _bundles', src, module.__name__)
            self.assertLess(src.index("_restore_chat_bundles(chat_id, chat)"),
                            src.index("_auto_unlock_bundles(chat_id, user_text)"), module.__name__)


if __name__ == "__main__":
    unittest.main()
