"""Deleting a session: by holding its name on a phone, gone from every window, and
never in the way of a message being saved."""
import json
import shutil
import subprocess
import threading
import time
import unittest
import urllib.request
from unittest import mock

import bridge
from accuretta.core import persistence
from accuretta.server import chat_purge, http_handler

ROOT = bridge.ROOT
LIST = (ROOT / "web/ui/ui-command-palette.js").read_text(encoding="utf-8")
DIALOGS = (ROOT / "web/ui/ui-desktop-kill-switch.js").read_text(encoding="utf-8")

FINGER = """
const wait = ms => new Promise(r => setTimeout(r, ms));
const node = () => { const on = {}, names = new Set(); return { on, names, classList: { add: n => names.add(n), remove: n => names.delete(n) },
  addEventListener: (n, f) => { (on[n] ??= new Set()).add(f); }, removeEventListener: (n, f) => on[n]?.delete(f), closest: () => null,
  send(n, touches) { const e = { touches, target: this, stopped: false, preventDefault() { this.stopped = true; } }; [...(on[n] || [])].forEach(f => f(e)); return e; } }; };
const asked = [], deleteChat = id => asked.push(id), at = (x, y) => [{ clientX: x, clientY: y }];
const hold = () => { const row = node(), name = node(); deleteOnHold(row, "c1"); [...row.on.touchstart][0]({ touches: at(50, 50), target: name }); return { row, name }; };
"""


def node(code):
    out = subprocess.run(["node", "-"], input="(async () => {" + code + "\nprocess.exit(0); })();",
                         capture_output=True, text=True, encoding="utf-8", timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr[-900:])
    return json.loads(out.stdout)


@unittest.skipUnless(shutil.which("node"), "needs Node")
class HoldingAName(unittest.TestCase):
    def finger(self, code):
        hold = LIST[LIST.index("  const HOLD_MS"):LIST.index("  function wbChatRow(")]
        return node(hold + FINGER + code)

    def test_holding_asks_once_and_lifting_is_no_tap(self):
        self.assertEqual(self.finger("""const { row, name } = hold(); await wait(100); const early = asked.length, seen = row.names.has("holding");
            await wait(500); const up = name.send("touchend", []); await wait(600);
            console.log(JSON.stringify([early, seen, asked, up.stopped, row.names.size]));"""), [0, True, ["c1"], True, 0])

    def test_a_tap_a_scroll_a_second_finger_or_a_call_ask_nothing(self):
        for name, act in {"tap": 'name.send("touchend", [])', "scroll": 'name.send("touchmove", at(50, 65))',
                          "two fingers": 'name.send("touchmove", [...at(50, 50), ...at(90, 90)])',
                          "interrupted": 'name.send("touchcancel", [])'}.items():
            with self.subTest(name):
                self.assertEqual(self.finger(f"""const {{ row, name }} = hold(); await wait(120); const e = {act}; await wait(600);
                    console.log(JSON.stringify([asked.length, e.stopped, row.names.size]));"""), [0, False, 0])

    def test_a_finger_is_never_still(self):
        self.assertEqual(self.finger("""const { name } = hold(); name.send("touchmove", at(53, 48)); await wait(600);
            console.log(JSON.stringify(asked));"""), ["c1"])


WINDOW = """
globalThis.window = globalThis; const wait = ms => new Promise(r => setTimeout(r, ms));
const store = {}, log = []; globalThis.localStorage = { setItem: (k, v) => { store[k] = v; }, removeItem: k => { delete store[k]; } };
globalThis.document = { querySelector: () => null };
const server = { order: ["a", "b"] };
const state = { chatId: "a", mobileTab: "sessions", messageQueues: new Map(), chats: { chats: { a: {}, b: {} }, order: ["a", "b"] } };
const loadChats = async () => { await wait(5); if (server.down) throw new Error(); state.chats = { chats: Object.fromEntries(server.order.map(id => [id, {}])), order: [...server.order] }; };
const selectChat = async id => { store["accuretta:draft:" + state.chatId] = "half a thought"; state.chatId = id; log.push("open " + id + (state.stayOnList ? ", list stays" : "")); await wait(5); };
const newChat = async () => { log.push("new"); await selectChat("new"); };
"""


@unittest.skipUnless(shutil.which("node"), "needs Node")
class GoneFromEveryWindow(unittest.TestCase):
    def window(self, code):
        return node(WINDOW + DIALOGS + """
            const { forgetChat } = Acc.sections["desktop-kill-switch"]({ $: () => null, esc: String, loadChats, newChat, renderChatList: () => log.push("list"), selectChat, state, toast() {} });
            """ + code + "\nconsole.log(JSON.stringify([log, state.chatId, state.chats.order, Object.keys(store), !!state.stayOnList]));")

    def test_the_open_one_makes_way_and_a_phone_stays_on_its_list(self):
        self.assertEqual(self.window('server.order = ["b"]; await forgetChat("a");'),
                         [["open b, list stays"], "b", ["b"], [], False])

    def test_the_answer_and_the_message_to_all_windows_count_once(self):
        self.assertEqual(self.window('server.order = []; await Promise.all([forgetChat("a"), forgetChat("a")]);'),
                         [["new", "open new, list stays"], "new", [], [], False])

    def test_another_one_only_leaves_the_list(self):
        self.assertEqual(self.window('server.order = ["a"]; await forgetChat("b");'), [["list"], "a", ["a"], [], False])

    def test_without_a_connection_it_still_leaves_this_window(self):
        self.assertEqual(self.window('server.down = true; await forgetChat("a");')[:3], [["open b, list stays"], "b", ["b"]])


class TheServer(unittest.TestCase):
    def test_every_window_hears_of_a_deleted_session(self):
        httpd = bridge.AccurettaHTTPServer(("127.0.0.1", 0), bridge.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        chats = bridge.get_chats()
        chats["chats"]["gone1"] = {"id": "gone1", "title": "x", "messages": []}
        chats["order"].insert(0, "gone1")
        bridge.save_json(bridge.CHATS_FILE, chats)
        said = []
        request = urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}/api/chats/gone1", method="DELETE",
                                         headers={"X-Accuretta-Token": http_handler._REQUEST_TOKEN})
        with mock.patch.object(http_handler, "broadcast_event", said.append), mock.patch.object(http_handler, "purge_deleted_chat"):
            with urllib.request.urlopen(request, timeout=10) as reply:
                self.assertEqual(reply.status, 200)
        self.assertEqual(said, [{"type": "chat:deleted", "chat_id": "gone1"}])
        self.assertNotIn("gone1", bridge.get_chats()["chats"])

    def test_saving_waits_for_a_program_that_has_the_file_open(self):
        """Windows refuses to replace an open file; a deletion's clean-up reading it lost other saves."""
        bridge.save_json(bridge.CHATS_FILE, bridge.get_chats())
        held = open(bridge.CHATS_FILE, encoding="utf-8")
        threading.Timer(0.12, held.close).start()
        chats = bridge.get_chats()
        chats["chats"]["kept1"] = {"id": "kept1", "title": "kept", "messages": []}
        bridge.save_json(bridge.CHATS_FILE, chats)
        self.assertIn("kept1", json.loads(bridge.CHATS_FILE.read_text(encoding="utf-8"))["chats"])

    def test_the_clean_up_reads_the_file_only_when_nobody_saves(self):
        done = []
        with persistence._FILE_LOCK:
            reader = threading.Thread(target=lambda: done.append(chat_purge._chats_text()))
            reader.start()
            time.sleep(0.1)
            self.assertEqual(done, [])
        reader.join(5)
        self.assertEqual(len(done), 1)


if __name__ == "__main__":
    unittest.main()
