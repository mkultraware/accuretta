"""Deleting a chat deletes what data/ kept about it.

The owner's ask (2026-12-10): a deleted chat must really be gone from data/,
not just from the sidebar. Its commands and their output, undo copies, log
lines, approval requests, versions and the pictures only it showed go with it.
A turn still finishing must not save it back. The audit trail and approval log
(hashes and decisions only) stay, so an agent can't erase its own record.
"""
import http.client
import json
import re
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import bridge
from _patching import bridge_patch
from tests._sandbox import sandbox_user_files

from accuretta.core import persistence
from accuretta.security import approvals
from accuretta.server import chat_purge

GONE = "aaaaaaaaaaaa"
KEPT = "bbbbbbbbbbbb"
ONLY_GONE_PIC = "0123456789abcdef01234567.png"
SHARED_PIC = "fedcba9876543210fedcba98.png"
TOOL_PIC = "00112233445566778899aabb.png"


def _chat(cid, text=""):
    return {"id": cid, "title": cid, "created": 0, "updated": 0, "origin": "desktop",
            "messages": [{"role": "assistant", "content": text}]}


class ChatDeletePurgeTests(unittest.TestCase):
    def setUp(self):
        sandbox_user_files(self)
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        self.d = tmp
        self.paths = {
            "CMD_HISTORY_FILE": tmp / "cmd_history.jsonl",
            "FOLD_EVENTS_FILE": tmp / "fold_events.jsonl",
            "_COMPACT_DEBUG_FILE": tmp / "compaction_debug.log",
            "_UNDO_DIR": tmp / "undo",
            "VERSIONS_DIR": tmp / "versions",
            "PENDING_DIR": tmp / "pending",
            "CHAT_MEDIA_DIR": tmp / "chat-media",
            "TOOL_IMAGE_DIR": tmp / "tool_images",
            "TURN_JOURNAL_DIR": tmp / "turn_journal",
            "_STATE_NOTES_DIR": tmp / "state_notes",
        }
        for name, path in self.paths.items():
            p = bridge_patch(name, path)
            p.start()
            self.addCleanup(p.stop)
        for name, new in (("_rt_log_sweep", mock.Mock(return_value=0)),
                          ("_DELETED_CHAT_IDS", set())):
            p = bridge_patch(name, new)
            p.start()
            self.addCleanup(p.stop)
        self._seed()

    def _seed(self):
        P = self.paths
        gone_text = (f"shown /api/chat-media/{ONLY_GONE_PIC} and /api/chat-media/{SHARED_PIC} "
                     f"C:\\data\\tool_images\\{TOOL_PIC}")
        chats = bridge.get_chats()
        chats["chats"][GONE] = _chat(GONE, gone_text)
        chats["chats"][KEPT] = _chat(KEPT, f"/api/chat-media/{SHARED_PIC}")
        chats["order"] = [GONE, KEPT]
        bridge.save_json(bridge.CHATS_FILE, chats)

        def jsonl(rows):
            return "".join(json.dumps(r) + "\n" for r in rows)
        P["CMD_HISTORY_FILE"].write_text(jsonl([
            {"chat_id": GONE, "command": "type secret.txt", "stdout": "hunter2"},
            {"chat_id": KEPT, "command": "dir"},
            {"chat_id": "", "command": "boot"},
            {"chat_id": "discord", "command": "ping"},
        ]), encoding="utf-8")
        P["FOLD_EVENTS_FILE"].write_text(jsonl([
            {"chat_id": GONE, "title": "secret plans"}, {"chat_id": KEPT, "title": "ok"}]), encoding="utf-8")
        P["_COMPACT_DEBUG_FILE"].write_bytes(
            f"01:00:00 [{GONE}] pre_turn\r\n01:00:01 [{KEPT}] pre_turn\r\nfree line\r\n".encode())
        for folder in ("_UNDO_DIR", "PENDING_DIR", "TURN_JOURNAL_DIR", "CHAT_MEDIA_DIR", "TOOL_IMAGE_DIR",
                       "_STATE_NOTES_DIR"):
            P[folder].mkdir()
        for cid in (GONE, KEPT):
            (P["_STATE_NOTES_DIR"] / f"{cid}.json").write_text(json.dumps(
                {"chat_id": cid, "notes": [{"body": "task: secret plans"}]}), encoding="utf-8")
        (P["_UNDO_DIR"] / "reviews").mkdir()
        for turn, cid in (("t1", GONE), ("t2", KEPT), ("t3", "lite")):
            (P["_UNDO_DIR"] / f"{turn}.json").write_text(json.dumps(
                {"turn_id": turn, "chat_id": cid, "entries": [{"prior": "old file text"}]}), encoding="utf-8")
        (P["_UNDO_DIR"] / "reviews" / "t1.json").write_text(
            json.dumps({"turn_id": "t1", "chat_id": GONE, "files": []}), encoding="utf-8")
        (P["PENDING_DIR"] / "p1.json").write_text(
            json.dumps({"id": "p1", "chat_id": GONE, "command": "rm -rf x"}), encoding="utf-8")
        (P["PENDING_DIR"] / "p2.json").write_text(
            json.dumps({"id": "p2", "chat_id": KEPT, "command": "dir"}), encoding="utf-8")
        (P["TURN_JOURNAL_DIR"] / f"{GONE}.json").write_text("{}", encoding="utf-8")
        for cid in (GONE, KEPT):
            (P["VERSIONS_DIR"] / cid).mkdir(parents=True)
        for folder, name in (("CHAT_MEDIA_DIR", ONLY_GONE_PIC), ("CHAT_MEDIA_DIR", SHARED_PIC),
                             ("TOOL_IMAGE_DIR", TOOL_PIC)):
            (P[folder] / name).write_bytes(b"png")

    def _chat_ids_in(self, path):
        return [json.loads(line).get("chat_id") for line in path.read_text(encoding="utf-8").splitlines()]

    def _assert_gone_chat_cleared(self):
        P = self.paths
        self.assertEqual(self._chat_ids_in(P["CMD_HISTORY_FILE"]), [KEPT, "", "discord"])
        self.assertNotIn("hunter2", P["CMD_HISTORY_FILE"].read_text(encoding="utf-8"))
        self.assertEqual(self._chat_ids_in(P["FOLD_EVENTS_FILE"]), [KEPT])
        self.assertEqual(P["_COMPACT_DEBUG_FILE"].read_bytes(),
                         f"01:00:01 [{KEPT}] pre_turn\r\nfree line\r\n".encode())
        self.assertEqual(sorted(p.name for p in P["_UNDO_DIR"].glob("*.json")), ["t2.json", "t3.json"])
        self.assertEqual(list((P["_UNDO_DIR"] / "reviews").glob("*.json")), [])
        self.assertEqual(sorted(p.name for p in P["PENDING_DIR"].glob("*.json")), ["p2.json"])
        self.assertFalse((P["TURN_JOURNAL_DIR"] / f"{GONE}.json").exists())
        self.assertFalse((P["VERSIONS_DIR"] / GONE).exists())
        self.assertTrue((P["VERSIONS_DIR"] / KEPT).exists())
        self.assertFalse((P["CHAT_MEDIA_DIR"] / ONLY_GONE_PIC).exists())
        self.assertTrue((P["CHAT_MEDIA_DIR"] / SHARED_PIC).exists())   # the kept chat shows it too
        self.assertFalse((P["TOOL_IMAGE_DIR"] / TOOL_PIC).exists())
        self.assertEqual([p.name for p in P["_STATE_NOTES_DIR"].glob("*.json")], [f"{KEPT}.json"])

    def test_delete_over_http_clears_what_data_kept(self):
        class QuietHandler(bridge.Handler):
            def log_message(self, *args):
                pass

        server = bridge.AccurettaHTTPServer(("127.0.0.1", 0), QuietHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 1)
        self.addCleanup(server.shutdown)

        def call(method, path):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                conn.request(method, path, headers={"X-Accuretta-Token": getattr(self, "token", "")})
                resp = conn.getresponse()
                return resp.status, resp.read()
            finally:
                conn.close()

        page = call("GET", "/")[1]
        self.token = re.search(rb'name="accuretta-request-token" content="([^"]+)"', page)[1].decode()
        status, _ = call("DELETE", f"/api/chats/{GONE}")
        self.assertEqual(status, 200)
        for t in [t for t in threading.enumerate() if t.name == "chat-purge"]:
            t.join(10)
        self.assertEqual(list(bridge.get_chats()["chats"]), [KEPT])
        self._assert_gone_chat_cleared()

    def test_a_turn_finishing_after_the_delete_does_not_save_it_back(self):
        turn_copy = bridge.get_chats()            # loaded when the turn started
        fresh = bridge.get_chats()
        bridge.mark_chat_deleted(GONE) if hasattr(bridge, "mark_chat_deleted") else \
            __import__("accuretta.core.persistence", fromlist=["x"]).mark_chat_deleted(GONE)
        fresh["chats"].pop(GONE)
        fresh["order"].remove(GONE)
        bridge.save_json(bridge.CHATS_FILE, fresh)
        turn_copy["chats"][GONE]["messages"].append({"role": "assistant", "content": "late reply"})
        turn_copy["chats"][KEPT]["title"] = "renamed meanwhile"
        bridge.save_json(bridge.CHATS_FILE, turn_copy)
        saved = json.loads(bridge.CHATS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(list(saved["chats"]), [KEPT])
        self.assertEqual(saved["order"], [KEPT])
        self.assertEqual(saved["chats"][KEPT]["title"], "renamed meanwhile")
        # A plain dict written whole is cleaned the same way.
        bridge.save_json(bridge.CHATS_FILE, {"chats": {GONE: _chat(GONE), KEPT: _chat(KEPT)},
                                             "order": [GONE, KEPT]})
        saved = json.loads(bridge.CHATS_FILE.read_text(encoding="utf-8"))
        self.assertEqual((list(saved["chats"]), saved["order"]), ([KEPT], [KEPT]))

    def test_an_open_approval_of_the_deleted_chat_is_refused(self):
        ev = threading.Event()
        entry = {"id": "live1", "chat_id": GONE, "details": {}, "status": "pending", "decision": None}
        with approvals._approvals_lock:
            approvals._approvals["live1"] = entry
            approvals._approval_events["live1"] = ev
        self.addCleanup(approvals._approvals.pop, "live1", None)
        self.addCleanup(approvals._approval_events.pop, "live1", None)
        with mock.patch.object(approvals, "broadcast_event"):
            chat_purge.purge_deleted_chat(GONE, _chat(GONE))
        self.assertTrue(ev.is_set())
        self.assertEqual(entry["decision"], "deny")

    def test_startup_sweep_clears_chats_deleted_before(self):
        chats = bridge.get_chats()
        chats["chats"].pop(GONE)
        chats["order"].remove(GONE)
        bridge.save_json(bridge.CHATS_FILE, chats)
        out = chat_purge.sweep_deleted_chats()
        self.assertEqual(out["commands"], 1)
        self._assert_gone_chat_cleared_except_journal()

    def _assert_gone_chat_cleared_except_journal(self):
        # The crash journal is startup recovery's to handle; everything else matches.
        (self.paths["TURN_JOURNAL_DIR"] / f"{GONE}.json").unlink()
        self._assert_gone_chat_cleared()

    def test_startup_sweep_does_nothing_when_chats_json_is_unreadable(self):
        bridge.CHATS_FILE.write_text("{ half written", encoding="utf-8")
        self.assertEqual(chat_purge.sweep_deleted_chats(), {})
        self.assertEqual(len(self._chat_ids_in(self.paths["CMD_HISTORY_FILE"])), 4)
        self.assertTrue((self.paths["CHAT_MEDIA_DIR"] / ONLY_GONE_PIC).exists())

    def test_audit_trail_and_approval_log_are_not_touched(self):
        source = Path(chat_purge.__file__).read_text(encoding="utf-8")
        for name in ("ACTION_AUDIT_FILE", "APPROVAL_LOG_FILE", "action_audit", "approval_log"):
            self.assertNotIn(name, source.split('"""', 2)[2])


if __name__ == "__main__":
    unittest.main()
