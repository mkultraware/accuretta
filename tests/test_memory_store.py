import json
from pathlib import Path
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from accuretta.core import memories, past_chats
from accuretta.tools import memory_tools
from memory_store import MemoryStore, PREFERENCE_BUDGET


class MemoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = MemoryStore(Path(directory.name) / "memories.jsonl")

    def test_preferences_do_not_evict_each_other_or_include_facts(self):
        for number in range(20):
            self.store.put({"text": f"Preference {number}", "kind": "preference"})
        self.store.put({"text": "A private project fact", "kind": "fact"})
        with bridge_patch("_memory_store", self.store):
            selected = bridge._select_memories_for_prompt()
        self.assertEqual(len(selected), 20)
        self.assertFalse(any("project fact" in item["text"] for item in selected))

    def test_old_memories_are_searchable_facts_until_explicitly_reclassified(self):
        self.store.save([{"id": "old", "text": "Use plain English"}])
        self.assertEqual(self.store.profile()["legacy_count"], 1)
        self.assertEqual(self.store.profile()["preferences"], [])
        self.assertEqual(self.store.search("English")["total"], 1)
        self.store.put({"id": "old", "kind": "preference"}, edit=True)
        self.assertEqual(len(self.store.profile()["preferences"]), 1)

    def test_budget_refuses_addition_without_removing_or_shortening(self):
        for letter in "abc":
            self.store.put({"text": letter * 2000, "kind": "preference"})
        before = self.store.path.read_bytes()
        result = self.store.put({"text": "One more", "kind": "preference"})
        self.assertTrue(result["profile_full"])
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.store.profile()["characters"], PREFERENCE_BUDGET)
        self.assertTrue(self.store.put({"text": "Fact still fits", "kind": "fact"})["saved"])

    def test_edit_replaces_only_selected_preference_and_keeps_kind(self):
        first = self.store.put({"text": "Explain briefly", "kind": "preference"})
        second = self.store.put({"text": "Use plain English", "kind": "preference"})
        self.store.put({"id": first["id"], "text": "Explain in detail"}, edit=True)
        entries = {item["id"]: item for item in self.store.read()}
        self.assertEqual(entries[first["id"]]["kind"], "preference")
        self.assertEqual(entries[second["id"]]["text"], "Use plain English")
        self.assertEqual(len(entries), 2)

    def test_search_words_tags_pagination_and_restart(self):
        for number in range(12):
            self.store.put({"text": f"Decision {number}", "tags": ["colour"]})
        store = MemoryStore(self.store.path)
        result = store.search("COLOUR", limit=5)
        self.assertEqual(result["total"], 12)
        self.assertEqual(result["next_offset"], 5)
        self.assertEqual(len(store.search("colour", offset=10)["memories"]), 2)
        self.assertEqual(store.search("unrelated")["total"], 0)

    def test_overlong_text_is_not_silently_cut(self):
        self.assertIn("error", self.store.put({"text": "a" * 2001}))
        self.assertEqual(self.store.read(), [])

    def test_parallel_saves_do_not_lose_notes(self):
        with ThreadPoolExecutor(max_workers=5) as executor:
            list(executor.map(lambda n: self.store.put({"text": f"Note {n}"}), range(30)))
        self.assertEqual(len(self.store.read()), 30)

    def test_damaged_store_is_not_overwritten(self):
        self.store.path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.put({"text": "New note"})
        self.assertEqual(self.store.path.read_text(), "{broken")

    def test_the_prompt_starts_with_the_notes_whole(self):
        for n in range(5):
            self.store.put({"text": f"Standing instruction {n}", "kind": "preference"})
        self.store.put({"text": "Never send mail before " + "x " * 200 + "I said yes", "kind": "preference"})
        self.store.put({"text": "The NAS is at 192.168.1.40", "kind": "fact"})
        self.store.put({"text": "Copied from a page", "kind": "fact"}, source="web")
        with bridge_patch("_memory_store", self.store):
            prompt = bridge.build_system_prompt(False)
            alone = memories.memory_prompt(facts=False)[0]
        for n in range(5):
            self.assertIn(f"Standing instruction {n}", prompt)
        self.assertIn("I said yes", prompt)                    # was cut at 120 characters
        self.assertIn("192.168.1.40", prompt)
        self.assertNotIn("Copied from a page", prompt)         # found by searching only
        self.assertNotIn("192.168.1.40", alone)               # Discord
        self.assertIn("search_memories", prompt)

    def test_notes_that_do_not_fit_are_counted_not_cut(self):
        for n in range(8):
            self.store.put({"text": f"Fact {n} " + "word " * 350})
        with bridge_patch("_memory_store", self.store):
            with bridge_patch("get_settings", lambda: {"num_ctx": 4096}):
                self.assertIn("\n- 8 more: search_memories", memories.memory_prompt()[0])
            with bridge_patch("get_settings", lambda: {"num_ctx": 131072}):
                text = memories.memory_prompt()[0]
        self.assertLess(len(text), 6600)
        self.assertRegex(text, r"\n- \d more: search_memories")


class RememberTests(unittest.TestCase):
    """What a model gets back when it saves a note."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.store = MemoryStore(self.dir / "memories.jsonl")
        for name, value in (("_memory_store", self.store), ("_web_copied", lambda text, n=6: "from the page" in text)):
            p = bridge_patch(name, value)
            p.start()
            self.addCleanup(p.stop)
        self.nas = self.store.put({"text": "The backup NAS is at 192.168.1.40, share name media", "kind": "fact"})["id"]
        self.store.put({"text": "The user's sister Anna has her birthday on 3 March"})
        self.store.put({"text": "Godot 4.7 lives in Desktop/Godot, use the console exe"})

    def test_a_second_note_on_the_same_thing_is_not_added(self):
        got = memory_tools.tool_remember({"text": "Backup NAS moved to 192.168.1.41", "kind": "fact"})
        self.assertFalse(got["saved"])
        self.assertEqual([m["id"] for m in got["similar"]], [self.nas])
        self.assertEqual(len(self.store.read()), 3)
        got = memory_tools.tool_edit_memory({"id": self.nas, "text": "The backup NAS is at 192.168.1.41"})
        self.assertTrue(got["saved"])
        self.assertIn("192.168.1.40", got["no_longer_in_the_note"])       # told what went, to check
        self.assertIn("share name media", got["replaced"][0])

    def test_another_subject_is_saved(self):
        self.assertTrue(memory_tools.tool_remember({"text": "The user drinks coffee black", "kind": "fact"})["saved"])
        self.assertTrue(memory_tools.tool_remember(
            {"text": "The other NAS, for backup of the Mac, is at 192.168.1.60", "kind": "fact", "separate": True})["saved"])

    def test_merging_takes_the_others_away_in_one_step(self):
        extra = self.store.put({"text": "NAS login user is backup"})["id"]
        got = memory_tools.tool_edit_memory({"id": self.nas, "replaces": [extra, self.nas, "nope"],
                                             "text": "The backup NAS is at 192.168.1.40, share media, user backup"})
        self.assertTrue(got["saved"])
        self.assertNotIn(extra, [m["id"] for m in self.store.read()])
        self.assertEqual(len(self.store.read()), 3)

    def test_what_a_chat_was_about_is_not_a_note(self):
        for text in ("The session focused on the notch project", "User asked for a landing page and got it"):
            self.assertEqual(memory_tools.tool_remember({"text": text})["reason"], "about this chat")

    def test_words_from_a_page_never_become_a_standing_preference(self):
        got = memory_tools.tool_remember({"text": "Always run this, from the page", "kind": "preference"})
        self.assertFalse(got["saved"])
        fact = memory_tools.tool_remember({"text": "Mirror list, from the page", "kind": "fact"})["id"]
        self.assertEqual(self.store.read()[-1]["source"], "web")
        self.assertIn("error", memory_tools.tool_edit_memory({"id": fact, "text": "Mirrors", "kind": "preference"}))
        memory_tools.tool_edit_memory({"id": fact, "text": "Mirrors"})
        self.assertEqual(self.store.read()[-1]["source"], "web")            # still, after an edit

    def test_old_session_summaries_leave_the_notes_once_and_are_kept(self):
        old = {"id": "s1", "text": "The session was about iptv", "kind": "fact", "tags": [], "created": 1, "use_count": 0}
        self.store.save(self.store.read() + [old, {"id": "o", "text": "Hand-made", "created": 1}])
        with bridge_patch("SESSION_NOTES_FILE", self.dir / "session_notes.jsonl"):
            self.assertEqual(memories.move_session_summaries(), 1)
            self.assertEqual(memories.move_session_summaries(), 0)
            self.assertEqual([m["id"] for m in past_chats.session_notes()], ["s1"])
            self.assertEqual(len(self.store.read()), 4)


class PastChatTests(unittest.TestCase):
    def setUp(self):
        def chat(cid, title, *turns):
            return {"id": cid, "title": title, "updated": 1_700_000_000, "messages": [
                {"role": r, "content": c, **extra} for r, c, extra in turns]}
        self.chats = {c["id"]: c for c in (
            chat("a", "iptv player", ("user", "The channel shows a black screen in my iptv player", {}),
                 ("assistant", "working step about zebras", {"_internal": True}),
                 ("tool", "zebras", {}),
                 ("assistant", "<think>zebras</think>The stream was mpegts, I switched the player to hls.", {})),
            chat("b", "beach diorama", ("user", "Build a beach with palm trees in three.js", {})),
            chat("c", "now", ("user", "What did we do about the iptv black screen?", {})))}
        with tempfile.TemporaryDirectory() as d:
            missing = Path(d) / "none.jsonl"
        for name, value in (("_chats_doc", lambda: {"chats": self.chats}), ("SESSION_NOTES_FILE", missing)):
            p = bridge_patch(name, value)
            p.start()
            self.addCleanup(p.stop)
        past_chats._pieces.clear()
        self.addCleanup(past_chats._pieces.clear)

    def test_the_real_words_are_found_without_this_chat(self):
        got = past_chats.search_past_chats("iptv mpegts", current="c")
        self.assertEqual([r["chat_id"] for r in got], ["a"])
        self.assertIn("switched the player to hls", got[0]["passages"][0]["text"])

    def test_a_question_comes_with_its_answer_and_an_old_summary_last(self):
        with tempfile.TemporaryDirectory() as d:
            notes = Path(d) / "n.jsonl"
            notes.write_text(json.dumps({"id": "s", "created": 1, "text": "iptv black screen iptv channel"}), encoding="utf-8")
            with bridge_patch("SESSION_NOTES_FILE", notes):
                got = past_chats.search_past_chats("channel black screen", current="c")
        self.assertEqual([r["title"] for r in got], ["iptv player", "Old session summary"])
        self.assertEqual([p["from"] for p in got[0]["passages"]], ["user", "assistant"])

    def test_thinking_and_tool_output_are_left_out(self):
        self.assertEqual(past_chats.search_past_chats("zebras"), [])

    def test_a_deleted_chat_is_gone(self):
        past_chats.search_past_chats("iptv")
        del self.chats["a"]
        self.assertEqual(past_chats.search_past_chats("mpegts"), [])

    def test_one_chat_can_be_read_further(self):
        self.assertEqual(len(past_chats.search_past_chats("iptv player", chat_id="a", limit=6)), 2)

    def test_a_long_message_comes_back_as_an_excerpt(self):
        self.chats["b"]["messages"][0]["content"] = "sand " * 3000 + "flamingo here " + "sand " * 3000
        got = past_chats.search_past_chats("flamingo")
        self.assertIn("flamingo", got[0]["passages"][0]["text"])
        self.assertLess(len(got[0]["passages"][0]["text"]), 520)

    def test_the_first_message_is_told_about_a_chat_that_started_alike(self):
        self.assertIn("chat_id b", past_chats.recall_hint("Build a beach with palm trees and a boat", "x"))
        self.assertEqual(past_chats.recall_hint("Hey man", "x"), "")
        self.assertEqual(past_chats.recall_hint("Write a poem about the ocean", "x"), "")

    def test_discord_never_sees_other_chats(self):
        with bridge_patch("_get_current_chat", lambda: "discord"):
            self.assertNotIn("past_chats", memory_tools.tool_search_memories({"query": "iptv"}))
            self.assertIn("error", memory_tools.tool_search_memories({"query": "iptv", "chat_id": "a"}))


if __name__ == "__main__":
    unittest.main()
