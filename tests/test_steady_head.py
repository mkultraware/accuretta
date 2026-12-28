"""A chat's first prompt lines stay as they were, so the chat isn't read again.

2026-12-24: a 64,000-token Muse Glimmer chat begun on the phone was continued on
the PC. The device block sits in the system prompt, above the chat, so that one
line made the model read all of it again (161 s). The date line did the same
every new day, and so did the date Muse's own template writes on top.
"""
import time
import unittest
import urllib.error
from unittest import mock

import bridge
from accuretta.agent import steady_head
from accuretta.agent.system_prompt import build_system_prompt
from accuretta.agent.wire_replay import _replay_wire_msg

PHONE, PC = "=== CLIENT ===\nActive browser client: iOS.", "=== CLIENT ===\nActive browser client: Windows."
DAY1 = time.struct_time((2026, 12, 24, 16, 0, 0, 3, 358, 0))
DAY2 = time.struct_time((2026, 12, 25, 9, 0, 0, 4, 359, 0))


class Talk:
    """A chat as the message handler drives it: what the model gets each time."""

    def __init__(self):
        self.chat = {"id": "aaaaaaaaaaaa", "messages": []}

    def say(self, text, device, day=DAY1):
        self.chat["messages"].append({"role": "user", "content": text})
        with mock.patch.object(steady_head.time, "localtime", lambda *a: day):
            head = steady_head.hold_prompt_head(self.chat, device)
        start = int(self.chat.get("summary_through", 0) or 0)
        wire = [{"role": "system", "content": f"rules\ncurrent date: {head['date']}\n\n{head['device']}"}]
        wire += [_replay_wire_msg(m, False) for m in self.chat["messages"][start:]]
        self.chat["messages"].append({"role": "assistant", "content": f"answer to {text}"})
        return wire


class SteadyHeadTests(unittest.TestCase):
    def assertGrows(self, before, after):
        """Everything already sent comes back word for word, in the same place."""
        self.assertEqual(after[:len(before)], before)

    def test_phone_then_pc_only_adds_to_the_chat(self):
        t = Talk()
        one = t.say("fix the panel", PHONE)
        self.assertIn("iOS", one[0]["content"])
        two = t.say("and restart it", PC)
        self.assertGrows(one, two)
        self.assertIn("client: Windows", two[-1]["content"])
        self.assertIn("not written by the user", two[-1]["content"])
        three = t.say("thanks", PC)                         # same device: nothing to add
        self.assertGrows(two, three)
        self.assertEqual(three[-1]["content"], "thanks")
        four = t.say("one more", PHONE)                     # and back
        self.assertGrows(three, four)
        self.assertIn("client: iOS", four[-1]["content"])

    def test_a_new_day_is_told_at_the_end(self):
        t = Talk()
        one = t.say("start", PC)
        two = t.say("go on", PC, DAY2)
        self.assertGrows(one, two)
        self.assertIn("December 24, 2026", two[0]["content"])
        self.assertIn("Today is now Friday, December 25, 2026.", two[-1]["content"])
        self.assertNotIn("client", two[-1]["content"])      # only what changed
        self.assertEqual(t.say("more", PC, DAY2)[-1]["content"], "more")

    def test_the_stored_words_stay_the_users(self):
        t = Talk()
        t.say("a", PHONE)
        t.say("b", PC)
        self.assertEqual([m["content"] for m in t.chat["messages"] if m["role"] == "user"], ["a", "b"])

    def test_sending_a_message_again_from_the_first_device_takes_the_note_back(self):
        t = Talk()
        t.say("a", PHONE)
        t.say("b", PC)
        t.chat["messages"].pop()                            # regenerate: the answer goes
        with mock.patch.object(steady_head.time, "localtime", lambda *a: DAY1):
            steady_head.hold_prompt_head(t.chat, PHONE)
        self.assertNotIn(steady_head.UPDATE, t.chat["messages"][-1])

    def test_a_fold_does_not_lose_the_device(self):
        t = Talk()
        t.say("a", PHONE)
        t.say("b", PC)
        t.say("c", PC)
        gone = t.chat["messages"][:4]
        t.chat["summary_through"] = 4
        steady_head.carry_head_update(t.chat, gone, 4)
        wire = t.say("d", PC)
        self.assertIn("client: Windows", wire[1]["content"])   # now on the first message that stays
        self.assertEqual(wire[-1]["content"], "d")

    def test_the_project_follows_the_agent_without_a_reread(self):
        """The folder chip moves to the folder the agent works in; its paragraph
        and AGENTS.md used to land in the system prompt at the next message."""
        chat = {"messages": [{"role": "user", "content": "a"}]}
        steady_head.hold_prompt_head(chat, PC)
        chat["messages"] += [{"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}]
        rules = ("follow these\n[project instructions: p]\nuse tabs", "id1")
        head = steady_head.hold_prompt_head(chat, PC, "active project: shop", rules)
        self.assertEqual((head["project"], head["rules"]), ("", ""))      # the top stays as it was
        note = _replay_wire_msg(chat["messages"][-1], False)["content"]
        self.assertIn("active project: shop", note)
        self.assertIn("use tabs", note)
        chat["messages"] += [{"role": "assistant", "content": "d"}, {"role": "user", "content": "e"}]
        steady_head.hold_prompt_head(chat, PC, "active project: shop", rules)
        self.assertNotIn(steady_head.UPDATE, chat["messages"][-1])
        chat["messages"] += [{"role": "assistant", "content": "f"}, {"role": "user", "content": "g"}]
        steady_head.hold_prompt_head(chat, PC)                              # the user took the project away
        note = _replay_wire_msg(chat["messages"][-1], False)["content"]
        self.assertIn("No project is selected any more", note)
        self.assertIn("no longer apply", note)

    def test_instructions_a_tool_result_brought_are_not_sent_twice(self):
        chat = {"messages": [{"role": "user", "content": "a"}]}
        steady_head.hold_prompt_head(chat, PC)
        block = "[project instructions: p]\nuse tabs"
        chat["messages"] += [{"role": "tool", "content": "file\n\nthis folder has instructions\n" + block},
                             {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}]
        steady_head.hold_prompt_head(chat, PC, "active project: shop", ("follow these\n" + block, "id1"))
        note = _replay_wire_msg(chat["messages"][-1], False)["content"]
        self.assertIn("active project: shop", note)
        self.assertNotIn("use tabs", note)

    def test_notes_stay_as_they_were_and_a_changed_preference_is_told(self):
        chat = {"messages": [{"role": "user", "content": "a"}]}
        steady_head.hold_prompt_head(chat, PC, memory=("all notes", "- short"), recall=lambda text: "Earlier chats: x")
        self.assertIn("Earlier chats: x", _replay_wire_msg(chat["messages"][0], False)["content"])
        chat["messages"] += [{"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}]
        head = steady_head.hold_prompt_head(chat, PC, memory=("more notes", "- short"), recall=lambda text: "no")
        self.assertEqual(head["memory"], "all notes")
        self.assertNotIn(steady_head.UPDATE, chat["messages"][-1])          # a new fact changes nothing here
        steady_head.hold_prompt_head(chat, PC, memory=("more notes", "- long"))
        self.assertIn("replace the earlier ones:\n- long", _replay_wire_msg(chat["messages"][-1], False)["content"])

    def test_a_chat_from_before_the_notes_were_held_is_not_told_twice(self):
        chat = {"messages": [{"role": "user", "content": "a"}]}
        steady_head.hold_prompt_head(chat, PC)
        for k in ("memory", "prefs"):
            del chat[steady_head.HELD][k]
        chat["messages"] += [{"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}]
        self.assertEqual(steady_head.hold_prompt_head(chat, PC, memory=("notes", "- p"))["memory"], "notes")
        self.assertNotIn(steady_head.UPDATE, chat["messages"][-1])

    def test_a_chat_from_before_starts_where_it_is(self):
        chat = {"messages": [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
                             {"role": "user", "content": "c"}]}
        head = steady_head.hold_prompt_head(chat, PC)
        self.assertEqual(head["device"], PC)
        self.assertNotIn(steady_head.UPDATE, chat["messages"][-1])

    def test_a_message_with_a_picture_keeps_it(self):
        out = steady_head.with_head_update({"role": "user", "content": [
            {"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": "data:x"}}]},
            {"date": "Friday, December 25, 2026"})
        self.assertTrue(out["content"][0]["text"].startswith("look\n\n[automatic update"))
        self.assertEqual(out["content"][1]["type"], "image_url")

    def test_the_system_prompt_carries_the_chats_own_date(self):
        self.assertTrue(build_system_prompt(True, date_text="Monday, May 04, 2026")
                        .endswith("current date: Monday, May 04, 2026"))


class TemplateDateTests(unittest.TestCase):
    def setUp(self):
        steady_head._cache.clear()
        self.addCleanup(steady_head._cache.clear)

    def takes(self, answer):
        llama = type("L", (), {"is_running": lambda self: True, "loaded_model": lambda self: "m.gguf"})()
        with mock.patch.object(steady_head, "_llama", llama), mock.patch.object(steady_head, "llama_post", answer):
            return steady_head.template_takes_date()

    def test_a_template_that_takes_it(self):
        def muse(path, body, timeout):
            day = (body.get("chat_template_kwargs") or {}).get("current_date") or time.strftime("%Y-%m-%d")
            return {"prompt": f"Current date: {day}. hi"}
        self.assertTrue(self.takes(muse))

    def test_templates_without_a_date_or_that_ignore_it(self):
        self.assertFalse(self.takes(lambda *a, **k: {"prompt": "hi"}))
        steady_head._cache.clear()
        self.assertFalse(self.takes(lambda *a, **k: {"prompt": f"date {time.strftime('%Y-%m-%d')} hi"}))

    def test_a_server_still_loading_is_asked_again(self):
        def loading(*a, **k):
            raise urllib.error.HTTPError("u", 503, "Loading model", {}, None)
        self.assertFalse(self.takes(loading))
        self.assertEqual(steady_head._cache, {})


if __name__ == "__main__":
    unittest.main()
