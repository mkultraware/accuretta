"""Post-compaction prompt cache stability and non-evicting summary side calls.

2027-01-01: after every mid-turn compaction on NemoChonk Nano, the very next
user message forced a full prompt re-read (144K tokens / 128 s at 22:35, and
100K tokens / 82 s at 22:49). Root causes pinned here:

1. `_ensure_user_anchor` inserted a stand-in user message at wire[1] after a
   mid-turn fold (because the unfolded tail began with an assistant turn), then
   stopped inserting it once the user sent a new message at the end. That
   shifted every message after the system prompt and moved NemoChonk's
   [AVAILABLE_TOOLS] block from the top to the end of the prompt.
2. `_splice_rolling_summary` appended a chat's first mid-turn summary after the
   pin_note / goal / text-tools tail, whereas `chat_system_prompt` puts it
   before that tail. The mismatch broke the system prompt on the next turn and
   reset `steady_tools` (moving late-loaded bundles back to the top).
3. `carry_head_update` mutated `chat["prompt_head"]` when no user message
   remained in the unfolded tail, causing the next turn's system prompt to
   diverge from the mid-turn fold's system prompt.
4. One-off summary side calls omitted `cache_prompt: False`, letting Maya park
   throwaway compaction chunks into its slot cache and evict real parked chats.
"""
import time
import unittest
from unittest import mock

import bridge
from _patching import bridge_patch
from accuretta.agent import steady_head
from accuretta.agent import steady_tools
from accuretta.agent.history_fold import _splice_rolling_summary
from accuretta.agent.request_head import chat_system_prompt
from accuretta.agent.user_anchor import _ensure_user_anchor
from accuretta.agent.wire_replay import _replay_wire_msg

PHONE = "=== CLIENT ===\nActive browser client: iOS."
PC = "=== CLIENT ===\nActive browser client: Windows."
DAY1 = time.struct_time((2027, 1, 1, 22, 20, 0, 4, 1, 0))


def _tool_round(i: int) -> list[dict]:
    return [
        {
            "role": "assistant",
            "content": f"<think>step {i}</think>",
            "_internal": True,
            "tool_calls": [{
                "id": f"call_{i}",
                "type": "function",
                "function": {"name": "read_file", "arguments": f'{{"path": "f{i}.py"}}'},
            }],
        },
        {
            "role": "tool",
            "tool_call_id": f"call_{i}",
            "name": "read_file",
            "content": f"contents of file {i}",
        },
    ]


class PostCompactionPrefixStabilityTests(unittest.TestCase):
    def test_first_and_second_mid_turn_fold_match_next_turn_system_prompt(self):
        """Every combination of tools, /goal, and text-tools produces a system
        prompt that matches _splice_rolling_summary byte-for-byte."""
        chat = {"id": "fold-sys-test", "messages": [{"role": "user", "content": "hi"}]}
        with mock.patch.object(steady_head.time, "localtime", lambda *a: DAY1):
            head = steady_head.hold_prompt_head(chat, PC)
        for use_tools in (True, False):
            for goal in (False, True):
                for native_tools in (True, False):
                    with self.subTest(use_tools=use_tools, goal=goal, native_tools=native_tools):
                        c0 = {**chat, "rolling_summary": ""}
                        sys0 = chat_system_prompt(
                            c0, head, "agent",
                            use_tools=use_tools, native_tools=native_tools, goal=goal,
                        )
                        s1 = "## ACTIVE TASK:\n- First summary with C:\\path\\file.py\n## NEXT ACTION:\n- Keep going"
                        after_fold1 = _splice_rolling_summary(sys0, s1)
                        next_turn1 = chat_system_prompt(
                            {**chat, "rolling_summary": s1}, head, "agent",
                            use_tools=use_tools, native_tools=native_tools, goal=goal,
                        )
                        self.assertEqual(after_fold1, next_turn1)

                        s2 = "## ACTIVE TASK:\n- Second summary\n## NEXT ACTION:\n- Finish"
                        after_fold2 = _splice_rolling_summary(after_fold1, s2)
                        next_turn2 = chat_system_prompt(
                            {**chat, "rolling_summary": s2}, head, "agent",
                            use_tools=use_tools, native_tools=native_tools, goal=goal,
                        )
                        self.assertEqual(after_fold2, next_turn2)

    def test_user_anchor_stays_stable_when_next_user_turn_arrives(self):
        """After a mid-turn fold starting on an assistant turn, appending a new
        user prompt keeps wire[:len(post_fold)] byte-for-byte identical."""
        stored = [{"role": "user", "content": "Find all session memories and compile a list."}]
        for i in range(6):
            stored += _tool_round(i)
        stored.append({"role": "assistant", "content": "Here is the compiled list."})

        summary_through = 5  # lands on an assistant turn
        sys_msg = {"role": "system", "content": "sys with summary"}

        post_fold = [sys_msg] + [_replay_wire_msg(m, False) for m in stored[summary_through:]]
        post_fold = _ensure_user_anchor(post_fold, stored, summary_through)
        self.assertEqual(post_fold[1]["role"], "user")
        self.assertIn("Find all session memories", post_fold[1]["content"])

        # User sends a follow-up message at the end of the chat.
        stored_next = stored + [{"role": "user", "content": "Now write a longer response."}]
        next_turn = [sys_msg] + [_replay_wire_msg(m, False) for m in stored_next[summary_through:]]
        next_turn = _ensure_user_anchor(next_turn, stored_next, summary_through)

        self.assertEqual(next_turn[:len(post_fold)], post_fold)
        self.assertEqual(next_turn[-1]["content"], "Now write a longer response.")

    def test_steady_tools_survives_first_mid_turn_fold_into_next_user_turn(self):
        """Loading a tool bundle after a first mid-turn fold stays in the late
        note on the next user turn because the system prompt hash matches."""
        cid = "fold-steady-tools"
        steady_tools._held.clear()
        self.addCleanup(steady_tools._held.clear)
        chat = {"id": cid, "messages": [{"role": "user", "content": "start"}]}
        with mock.patch.object(steady_head.time, "localtime", lambda *a: DAY1):
            head = steady_head.hold_prompt_head(chat, PC)

        core = [{"type": "function", "function": {"name": n, "description": n, "parameters": {}}}
                for n in ("read_file", "list_more_tools")]
        late = [{"type": "function", "function": {"name": "remember", "description": "save", "parameters": {}}}]

        sys_before = chat_system_prompt({**chat, "rolling_summary": ""}, head, "agent")
        sys_after_fold1 = _splice_rolling_summary(sys_before, "## ACTIVE TASK:\n- folded")
        sys_next_turn = chat_system_prompt({**chat, "rolling_summary": "## ACTIVE TASK:\n- folded"}, head, "agent")

        with bridge_patch("engine_shows_given_tools", lambda: True), \
                bridge_patch("_calls_late_tools", lambda model: True), \
                bridge_patch("_llama", type("L", (), {"loaded_model": lambda self: "NemoChonk-Nano"})()):
            # Right after Fold 1, core tools sit on top; later in the same turn `remember` unlocks.
            shown_post_fold, notes_post_fold = steady_tools.arrange(cid, core, sys_after_fold1, 30_000)
            self.assertEqual((shown_post_fold, notes_post_fold), (core, []))
            shown_mid, notes_mid = steady_tools.arrange(cid, core + late, sys_after_fold1, 60_000)
            self.assertEqual(shown_mid, core)
            self.assertEqual(len(notes_mid), 1)

            # Next user turn builds the system prompt from scratch: tools on top stay unchanged.
            shown_next, notes_next = steady_tools.arrange(cid, core + late, sys_next_turn, 65_000)
            self.assertEqual(shown_next, core)
            self.assertEqual(notes_next, notes_mid)

    def test_mid_turn_fold_with_head_updates_keeps_prompt_head_steady(self):
        """When a mid-turn fold swallows a user message carrying _head_update
        and leaves no user message at summary_through, chat['prompt_head'] is
        not mutated; the stand-in anchor carries the folded update identically
        on both the post-fold rounds and the next user turn."""
        chat = {"id": "fold-head-test", "messages": [{"role": "user", "content": "start"}]}
        with mock.patch.object(steady_head.time, "localtime", lambda *a: DAY1):
            head0 = steady_head.hold_prompt_head(chat, PHONE, memory=("notes", "- old pref"))
            chat["messages"].append({"role": "assistant", "content": "ok"})
            chat["messages"].append({"role": "user", "content": "switch to PC and update prefs"})
            head1 = steady_head.hold_prompt_head(chat, PC, memory=("notes", "- no em dashes"))
            self.assertEqual(head1, head0)
            self.assertIn(steady_head.UPDATE, chat["messages"][-1])

            for i in range(4):
                chat["messages"] += _tool_round(i)

            # Mid-turn fold swallows up to index 5 (tail starts on an assistant turn).
            cut = 5
            gone = chat["messages"][:cut]
            chat["summary_through"] = cut
            steady_head.carry_head_update(chat, gone, cut)

            # chat["prompt_head"] must stay untouched so the system prompt does not change.
            self.assertEqual(chat[steady_head.HELD], head0)

            sys_msg = {"role": "system", "content": "sys"}
            post_fold = _ensure_user_anchor(
                [sys_msg] + [_replay_wire_msg(m, False) for m in chat["messages"][cut:]],
                chat["messages"], cut,
            )
            self.assertIn("Active browser client: Windows", post_fold[1]["content"])
            self.assertIn("no em dashes", post_fold[1]["content"])

            # Next user turn on PC with same prefs: prefix matches post_fold and adds no duplicate note.
            chat["messages"].append({"role": "assistant", "content": "done"})
            chat["messages"].append({"role": "user", "content": "continue"})
            head2 = steady_head.hold_prompt_head(chat, PC, memory=("notes", "- no em dashes"))
            self.assertEqual(head2, head0)
            self.assertNotIn(steady_head.UPDATE, chat["messages"][-1])

            next_turn = _ensure_user_anchor(
                [sys_msg] + [_replay_wire_msg(m, False) for m in chat["messages"][cut:]],
                chat["messages"], cut,
            )
            self.assertEqual(next_turn[:len(post_fold)], post_fold)

            # Switching back to PHONE is still detected because hold_prompt_head saw PC on wire[1].
            chat["messages"].append({"role": "assistant", "content": "ok"})
            chat["messages"].append({"role": "user", "content": "from phone now"})
            steady_head.hold_prompt_head(chat, PHONE, memory=("notes", "- no em dashes"))
            self.assertEqual(chat["messages"][-1][steady_head.UPDATE]["device"], PHONE)

    def test_second_fold_landing_on_user_carries_earlier_folded_updates(self):
        """If Fold 1 landed on an assistant message and Fold 2 lands on a user
        message, Fold 2 still carries Fold 1's folded _head_update onto it."""
        chat = {"id": "fold-head-2", "messages": [{"role": "user", "content": "a"}]}
        with mock.patch.object(steady_head.time, "localtime", lambda *a: DAY1):
            steady_head.hold_prompt_head(chat, PHONE)
            chat["messages"].append({"role": "assistant", "content": "r1"})
            chat["messages"].append({"role": "user", "content": "b"})
            steady_head.hold_prompt_head(chat, PC)
            chat["messages"] += _tool_round(0)
            # Fold 1 lands on assistant (index 3)
            chat["summary_through"] = 3
            steady_head.carry_head_update(chat, chat["messages"][:3], 3)
            chat["messages"].append({"role": "user", "content": "c"})
            steady_head.hold_prompt_head(chat, PC)
            chat["messages"].append({"role": "assistant", "content": "r2"})
            # Fold 2 lands on user "c" (index 5)
            chat["summary_through"] = 5
            steady_head.carry_head_update(chat, chat["messages"][3:5], 5)
            self.assertEqual(chat["messages"][5][steady_head.UPDATE]["device"], PC)


class SideCallsCachePromptTests(unittest.TestCase):
    def test_rolling_summary_sends_cache_prompt_false(self):
        sent = []

        def post(path, payload, timeout=None):
            sent.append(payload)
            return {"choices": [{"message": {"content": (
                "## ACTIVE TASK:\n- test\n## NEW PROGRESS:\n- done\n"
                "## ROADBLOCKS:\n- None recorded.\n## DECISIONS AND CONSTRAINTS:\n- None recorded.\n"
                "## NEXT ACTION:\n- finish"
            )}, "finish_reason": "stop"}]}

        with bridge_patch("llama_post", post), \
                bridge_patch("broadcast_event", lambda *a, **kw: None), \
                bridge_patch("_log_compact", lambda *a, **kw: None):
            bridge._update_rolling_summary("", _tool_round(0), chat_id="c1", notify=False, ctx_limit=65536)
        self.assertEqual(len(sent), 1)
        self.assertIs(sent[0].get("cache_prompt"), False)


if __name__ == "__main__":
    unittest.main()
