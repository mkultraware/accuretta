# SPDX-License-Identifier: AGPL-3.0-only
"""chats.json is parsed once and then answered from memory, without two callers
ever sharing a chat, and without losing a change made by someone else."""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import bridge
from _patching import bridge_patch
from accuretta.core import persistence


def chat(cid, *texts, **extra):
    return {"id": cid, "title": cid, "messages": [{"role": "user", "content": t} for t in texts], **extra}


class ChatStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "chats.json"
        p = bridge_patch("CHATS_FILE", self.path)
        p.start()
        self.addCleanup(p.stop)
        self.write({"a": chat("a", "one"), "b": chat("b", "two")})

    def write(self, chats):
        self.path.write_text(json.dumps({"chats": chats, "order": list(chats)}), encoding="utf-8")

    def on_disk(self):
        return json.loads(self.path.read_text(encoding="utf-8"))["chats"]

    def test_looking_again_does_not_read_the_file_again(self):
        bridge.get_chats()
        with mock.patch.object(persistence, "load_json", side_effect=AssertionError("read again")):
            for _ in range(5):
                self.assertEqual(bridge.read_chat("a")["messages"][0]["content"], "one")
                bridge.get_chats()
            snap = bridge.get_chats()
            snap["chats"]["a"]["title"] = "new"
            bridge.save_json(self.path, snap)               # nor does saving
            self.assertEqual(bridge.read_chat("a")["title"], "new")
        self.assertEqual(self.on_disk()["a"]["title"], "new")

    def test_no_two_callers_share_a_chat(self):
        one, two, snap = bridge.read_chat("a"), bridge.read_chat("a"), bridge.get_chats()
        one["messages"].append({"role": "user", "content": "scribble"})
        snap["chats"]["b"]["messages"].clear()
        snap["order"].clear()
        self.assertEqual(len(two["messages"]), 1)
        self.assertEqual(len(bridge.read_chat("a")["messages"]), 1)
        self.assertEqual(len(bridge.get_chats()["chats"]["b"]["messages"]), 1)
        self.assertEqual(bridge.get_chats()["order"], ["a", "b"])
        self.assertIsNone(bridge.read_chat("gone"))

    def test_changing_a_saved_snapshot_does_not_change_the_store(self):
        snap = bridge.get_chats()
        snap["chats"]["a"]["plan"] = [{"title": "x"}]
        bridge.save_json(self.path, snap)
        snap["chats"]["a"]["plan"][0]["title"] = "not saved"
        self.assertEqual(bridge.read_chat("a")["plan"], [{"title": "x"}])
        bridge.save_json(self.path, snap)
        self.assertEqual(self.on_disk()["a"]["plan"], [{"title": "not saved"}])

    def test_a_file_changed_by_something_else_is_read_again(self):
        bridge.get_chats()
        self.write({"a": chat("a", "one", "from outside")})
        self.assertEqual(len(bridge.read_chat("a")["messages"]), 2)
        self.assertIsNone(bridge.read_chat("b"))
        self.path.unlink()
        self.assertIsNone(bridge.read_chat("a"))

    def test_a_read_that_failed_is_tried_again(self):
        real = Path.read_text

        def held(path, *a, **k):
            if path == self.path:
                raise PermissionError("held by another program")
            return real(path, *a, **k)
        with mock.patch.object(Path, "read_text", held), \
             mock.patch.object(Path, "rename", side_effect=PermissionError("held")):
            self.assertEqual(bridge.get_chats()["chats"], {})
        self.assertEqual(set(bridge.get_chats()["chats"]), {"a", "b"})

    def test_memory_and_file_hold_the_same(self):
        snap = bridge.get_chats()
        snap["chats"]["a"]["odd"] = {1: ("t", None), "å": True}
        bridge.save_json(self.path, snap)
        self.assertEqual(bridge.read_chat("a"), self.on_disk()["a"])

    def test_a_rename_during_a_turn_survives_the_turns_save(self):
        turn, ui = bridge.get_chats(), bridge.get_chats()
        ui["chats"]["a"]["title"] = "renamed"
        bridge.save_json(self.path, ui)
        turn["chats"]["a"]["messages"].append({"role": "assistant", "content": "done"})
        bridge.save_json(self.path, turn)
        self.assertEqual(self.on_disk()["a"]["title"], "renamed")
        self.assertEqual(len(self.on_disk()["a"]["messages"]), 2)

    def test_many_chats_saving_at_once_lose_nothing(self):
        self.write({f"c{i}": chat(f"c{i}") for i in range(6)})
        errors = []

        def work(cid):
            try:
                for n in range(15):
                    snap = bridge.get_chats()
                    snap["chats"][cid]["messages"].append({"role": "user", "content": f"{cid}-{n}"})
                    bridge.save_json(self.path, snap)
                    if len(bridge.read_chat(cid)["messages"]) != n + 1:
                        errors.append((cid, n))
            except Exception as e:
                errors.append(repr(e))
        threads = [threading.Thread(target=work, args=(f"c{i}",)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        for cid, row in self.on_disk().items():
            self.assertEqual([m["content"] for m in row["messages"]], [f"{cid}-{n}" for n in range(15)])


class ReplyCountTests(unittest.TestCase):
    def counts(self, *chunks):
        stats = {}
        for c in chunks:
            bridge._note_reply_counts(stats, c)
        return stats.get("prompt_eval_count"), stats.get("prompt_cache_n"), stats.get("eval_count")

    def test_maya_sends_the_whole_prompt_and_the_split_in_one_chunk(self):
        usage = {"prompt_tokens": 115199, "completion_tokens": 80, "prompt_tokens_details": {"cached_tokens": 112000}}
        timings = {"prompt_n": 3199, "cache_n": 112000, "predicted_n": 80, "prompt_ms": 400.0, "predicted_ms": 900.0}
        want = (3199, 112000, 80)
        self.assertEqual(self.counts({"usage": usage, "timings": timings}), want)
        self.assertEqual(self.counts({"usage": usage}, {"timings": timings}), want)
        self.assertEqual(self.counts({"timings": timings}, {"usage": usage}), want)
        self.assertEqual(self.counts({"usage": usage}), want)

    def test_llama_cpp_timings_alone_and_a_plain_usage(self):
        self.assertEqual(self.counts({"timings": {"prompt_n": 12, "cache_n": 900, "predicted_n": 5}}), (12, 900, 5))
        self.assertEqual(self.counts({"usage": {"prompt_tokens": 700, "completion_tokens": 5}}), (700, None, 5))
        self.assertEqual(self.counts({"choices": []}), (None, None, None))


if __name__ == "__main__":
    unittest.main()
