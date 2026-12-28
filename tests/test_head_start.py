"""The model reads a new chat's instructions before its first message.

2026-12-28: 42 new chats waited 2 to 12 seconds while the model
read about 7,000 tokens that were the same words every time. Now they are read
behind the splash, after a model switch and when a session is opened. That only
helps while the text is exactly the one the first message sends, and it must
never be in the way: any message goes first, and a chat in the engine's memory
is not pushed out where going back to it would mean reading it again.
"""
import json
import shutil
import tempfile
import threading
import time
import unittest
import urllib.request
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import bridge
from _patching import bridge_patch
from _source import ROOT
from accuretta.agent import head_start
from accuretta.agent import request_head
from accuretta.runtime import kv_disk
from accuretta.runtime import read_ahead

CID = "c0ffee123456"
PC = {"os": "Windows", "execution_target": "host"}
PHONE = {"os": "iOS", "mobile": True, "execution_target": "host"}
GLIMMER = {"supported": True, "mode": "native_effort", "native_parameter": "reasoning_strength",
           "native_levels": ["low", "medium", "high"], "native_effort_map": {}}
BUDGET = {"supported": True, "mode": "budget"}


def _fresh_read_ahead(case):
    for name, value in (("_reading", None), ("_slot", ""), ("_slot_pid", 0), ("_slot_request", {}), ("_used_pid", 0)):
        p = mock.patch.object(read_ahead, name, value)
        p.start()
        case.addCleanup(p.stop)


class _Stream:
    def __iter__(self):
        yield b'data: {"choices":[{"delta":{"content":"ready"}}]}'
        yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}'
        yield b'data: [DONE]'

    def close(self):
        pass


class SameTextTests(unittest.TestCase):
    """What is read in advance is what the first message sends, word for word."""

    @classmethod
    def setUpClass(cls):
        bridge.Handler.log_message = lambda self, fmt, *a: None
        cls.httpd = bridge.AccurettaHTTPServer(("127.0.0.1", 0), bridge.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        _fresh_read_ahead(self)

    def compare(self, *, model="test-model", capability=None, settings=None, chat=None, client=PC,
                mode="agent", effort="auto", date=False):
        settings = {**bridge.DEFAULT_SETTINGS, "model": model, "num_ctx": 32768, **(settings or {})}
        chat = {"id": CID, "title": "new session", "messages": [], **(chat or {})}
        chats = {"chats": {CID: chat}, "order": [CID]}
        sent = []

        def stream(path, payload):
            sent.append(json.loads(json.dumps(payload)))
            return _Stream()
        mocks = {
            "get_settings": lambda: dict(settings), "llama_post_stream": stream,
            "_native_tools_broken": lambda: False, "_llama_props_ctx": lambda: 32768,
            "_rt_trailing_system_ok": lambda: True, "_tools_spec_overhead_tokens": lambda text: 4000,
            "_conversation_token_scale": lambda *a, **kw: 1,
            "_record_model_observation": lambda *a, **kw: None,
            "_savings_add": lambda *a, **kw: {"tok_in": 0, "tok_out": 0, "turns": 0, "since": 0},
            "_undo_begin_turn": lambda *a: None, "_undo_commit_turn": lambda: None,
            "_turn_journal_begin": lambda *a: "test-turn",
            "_turn_journal_checkpoint": lambda *a, **kw: None,
            "_reasoning_capability": lambda *a, **kw: dict(capability or {}),
            "template_takes_date": lambda: date,
            "recall_hint": lambda *a, **kw: "Earlier chats that may be about this: none.",
            "get_chats": lambda: chats, "save_json": lambda *a, **kw: None,
            "broadcast_event": lambda e: None,
            "_get_current_chat": lambda: CID,
        }
        with ExitStack() as stack:
            for name, value in mocks.items():
                stack.enter_context(bridge_patch(name, value))
            stack.enter_context(mock.patch.object(bridge._llama, "loaded_model", return_value=model))
            before = json.dumps(chat, sort_keys=True)
            ctx = bridge._handler_client_context(mock.Mock(client_address=("127.0.0.1", 1), headers={}), client)
            ahead = request_head.first_request(chat, ctx, mode, effort)
            self.assertEqual(json.dumps(chat, sort_keys=True), before)      # only looked at
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.httpd.server_address[1]}/api/chat",
                data=json.dumps({"chat_id": CID, "message": "hello there", "mode": mode,
                                 "reasoning_effort": effort, "client_context": client}).encode(),
                headers={"Content-Type": "application/json", "X-Accuretta-Token": bridge._REQUEST_TOKEN})
            with urllib.request.urlopen(req, timeout=20) as r:
                r.read()
        self.assertTrue(sent, "the message never reached the model")
        first = sent[0]
        self.assertEqual(ahead["messages"][0]["content"], first["messages"][0]["content"])
        self.assertEqual(json.loads(json.dumps(ahead.get("tools"))), first.get("tools"))
        self.assertEqual(ahead.get("chat_template_kwargs"), first.get("chat_template_kwargs"))
        self.assertEqual(request_head.head_key(json.loads(json.dumps(ahead))), request_head.head_key(first))
        return first

    def test_a_plain_chat(self):
        first = self.compare()
        self.assertGreater(len(first["tools"]), 10)
        self.assertIn("current date:", first["messages"][0]["content"])

    def test_effort_levels_and_the_templates_own_date(self):
        first = self.compare(capability=GLIMMER, effort="high", date=True)
        self.assertEqual(first["chat_template_kwargs"]["reasoning_strength"], "high")
        self.assertEqual(first["chat_template_kwargs"]["current_date"], time.strftime("%Y-%m-%d"))
        first = self.compare(capability=BUDGET, effort="low")
        self.assertIn("thinking_budget_tokens", first)

    def test_thinking_off(self):
        first = self.compare(capability=GLIMMER, settings={"enable_thinking": False})
        self.assertIs(first["chat_template_kwargs"]["enable_thinking"], False)

    def test_a_model_that_gets_its_tools_as_text(self):
        first = self.compare(model="gemma-3-27b-it")
        self.assertNotIn("tools", first)
        self.assertIn("- list_more_tools(", first["messages"][0]["content"])

    def test_ide_mode_phone_and_project(self):
        self.compare(mode="ide", settings={"composer_mode": "ide"})
        self.compare(mode="ide", chat={"last_mode": "ide"})
        first = self.compare(client=PHONE)
        self.assertIn("Active browser client: iOS", first["messages"][0]["content"])
        with bridge_patch("_project_workspace_prompt", lambda chat: "project: the pelican one" if chat.get(
                "project_workspace") else ""):
            first = self.compare(chat={"project_workspace": {"path": "x", "name": "pelican"}})
        self.assertIn("project: the pelican one", first["messages"][0]["content"])

    def test_other_words_have_another_key(self):
        one = {"messages": [{"role": "system", "content": "a"}], "tools": [1]}
        for change in ({"messages": [{"role": "system", "content": "b"}]}, {"tools": [2]},
                       {"chat_template_kwargs": {"reasoning_strength": "low"}}, {"reasoning_effort": "low"}):
            self.assertNotEqual(request_head.head_key({**one, **change}), request_head.head_key(one))
        self.assertEqual(request_head.head_key({**one, "temperature": 1, "stream": True}), request_head.head_key(one))


class FakeEngine:
    """llama-server's calls for reading ahead, and Maya's chat call. One token per letter."""

    def __init__(self):
        self.calls, self.read, self.chats = [], [], []
        self.on_step = lambda: None
        self.hold = threading.Event()          # a chat answers once this is set
        self.gone = threading.Event()          # ... or its connection was closed
        self.hold.set()
        self.broken = False
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.calls.append(self.path)
                out = {}
                if self.path == "/apply-template":
                    out = {"prompt": "".join(f"<{m['role']}>{m['content']}" for m in body["messages"])}
                elif self.path == "/tokenize":
                    out = {"tokens": [ord(c) for c in body["content"]]}
                elif self.path == "/completion":
                    fake.read.append(body)
                    fake.on_step()
                elif self.path == "/v1/chat/completions":
                    fake.chats.append(body)
                    self.connection.settimeout(0.05)
                    while not fake.hold.is_set():
                        try:
                            if not self.connection.recv(1):
                                fake.gone.set()
                                return
                        except TimeoutError:
                            continue
                        except OSError:
                            fake.gone.set()
                            return
                data = json.dumps(out).encode()
                self.send_response(500 if fake.broken else 200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.hold.set()
        self.server.shutdown()
        self.server.server_close()


class ReadAheadTests(unittest.TestCase):
    def setUp(self):
        _fresh_read_ahead(self)
        self.engine = FakeEngine()
        self.addCleanup(self.engine.close)
        self.request = {"messages": [{"role": "system", "content": "s" * 3000}]}

    def test_steps_grow_into_exactly_the_shared_start(self):
        tokens = read_ahead.start_tokens(self.engine.base, self.request)
        self.assertEqual("".join(map(chr, tokens)), "<system>" + "s" * 3000 + "<user>")
        reading = read_ahead.begin("k", 1)
        self.assertTrue(read_ahead.read_steps(reading, self.engine.base, tokens))
        read = [b["prompt"] for b in self.engine.read]
        self.assertGreater(len(read), 1)
        self.assertEqual(len(read[0]), read_ahead.FIRST_STEP)
        for shorter, longer in zip(read, read[1:]):
            self.assertEqual(longer[:len(shorter)], shorter)
        self.assertEqual(read[-1], tokens)
        self.assertTrue(all(b["n_predict"] == 0 and b["cache_prompt"] for b in self.engine.read))

    def test_it_goes_on_from_what_the_engine_has(self):
        # Qwen4 prints the tools first, so a new note changes only the end. A first
        # step of 256 tokens made the engine drop the 6,300 it could keep, and a
        # message sent at once waited for them (measured 2026-12-28).
        reading = read_ahead.begin("k", 1)
        tokens = list(range(5000))
        self.assertTrue(read_ahead.read_steps(reading, self.engine.base, tokens, have=4000))
        self.assertEqual(len(self.engine.read[0]["prompt"]), 4000 + read_ahead.FIRST_STEP)
        self.assertEqual(self.engine.read[-1]["prompt"], tokens)
        self.assertEqual(read_ahead.shared([1, 2, 3], [1, 2, 4, 5]), 2)
        self.assertEqual(read_ahead.shared([], [1]), 0)

    def test_a_message_ends_it_after_the_step_at_hand(self):
        self.engine.on_step = read_ahead.stop
        reading = read_ahead.begin("k", 1)
        self.assertFalse(read_ahead.read_steps(reading, self.engine.base, list(range(5000))))
        read_ahead.done(reading, False)
        self.assertEqual(len(self.engine.read), 1)
        self.assertIsNotNone(read_ahead.begin("k", 1))          # not taken for read

    def test_a_slow_pc_gets_short_steps(self):
        self.engine.on_step = lambda: time.sleep(0.02 if len(self.engine.read) > 1 else 1.0)
        reading = read_ahead.begin("k", 1)
        read_ahead.read_steps(reading, self.engine.base, list(range(600)))
        self.assertLessEqual(len(self.engine.read[1]["prompt"]) - read_ahead.FIRST_STEP, 130)

    def test_nothing_is_read_twice(self):
        reading = read_ahead.begin("k", 1)
        self.assertIsNone(read_ahead.begin("k", 1))             # being read
        read_ahead.done(reading, True)
        self.assertIsNone(read_ahead.begin("k", 1))             # there
        self.assertIsNotNone(read_ahead.begin("k", 2))          # another engine process
        read_ahead.stop()
        read_ahead.slot_taken("chat", 2)
        self.assertIsNone(read_ahead.begin("chat", 2))          # a chat brought it
        self.assertTrue(read_ahead.used(2))
        other = read_ahead.begin("k", 2)
        self.assertIsNotNone(other)
        newer = read_ahead.begin("n", 2)                        # another session was opened
        self.assertTrue(other.off.is_set())
        read_ahead.done(other, True)                            # too late to count
        self.assertIsNone(read_ahead.begin("n", 2))
        read_ahead.done(newer, True)
        self.assertIsNone(read_ahead.begin("n", 2))

    def test_maya_reads_with_one_short_chat(self):
        reading = read_ahead.begin("k", 1)
        self.assertTrue(read_ahead.read_as_chat(reading, self.engine.base, self.request))
        self.assertEqual(self.engine.chats[0]["max_tokens"], 1)
        self.assertEqual(self.engine.chats[0]["messages"][0], self.request["messages"][0])

    def test_a_message_closes_mayas_chat(self):
        self.engine.hold.clear()
        reading, out = read_ahead.begin("k", 1), []

        def read():
            try:
                out.append(read_ahead.read_as_chat(reading, self.engine.base, self.request))
            except OSError:
                out.append(False)
        t = threading.Thread(target=read)
        t.start()
        until = time.monotonic() + 5
        while not self.engine.chats and time.monotonic() < until:
            time.sleep(0.01)
        read_ahead.stop()
        t.join(5)
        self.assertEqual(out, [False])
        self.assertTrue(self.engine.gone.wait(5))

    def test_every_other_use_of_the_model_ends_it(self):
        for use in (kv_disk.other_use, lambda: kv_disk.claim(CID, "sig"),
                    lambda: read_ahead.slot_taken("x", 1)):
            reading = read_ahead.begin("k", 1)
            use()
            self.assertTrue(reading.off.is_set())
            read_ahead.stop()


class WhenItReadsTests(unittest.TestCase):
    def setUp(self):
        _fresh_read_ahead(self)
        self.engine = FakeEngine()
        self.addCleanup(self.engine.close)
        self.chats = {"chats": {}, "order": []}
        self.log, self.asked, self.probes = [], [], []
        self.kind = "llama"

        def first_request(chat, client, mode, effort):
            self.asked.append((chat, client, mode, effort))
            return {"messages": [{"role": "system", "content": "s" * 900 + str(chat.get("project") or "")}]}
        llama = mock.Mock()
        llama.is_running.return_value = True
        llama.pid.return_value = 7
        llama.engine.side_effect = lambda: self.kind
        llama._append_log.side_effect = self.log.append
        for name, value in (("LLAMA", self.engine.base), ("_llama", llama), ("llama_ready", lambda **k: True),
                            ("get_chats", lambda: self.chats), ("_chat_cancels", {}),
                            ("_rt_trailing_system_ok", lambda: self.probes.append(len(self.engine.read))),
                            ("get_settings", lambda: {"reasoning_effort": "low", "composer_mode": "agent"})):
            p = mock.patch.object(head_start, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.llama = llama
        p = mock.patch.object(request_head, "first_request", first_request)
        p.start()
        self.addCleanup(p.stop)

    def run_it(self, chat_id="", client=None, mode="", effort=None):
        head_start._prepare(chat_id, client or head_start.this_pc(), mode, effort)

    def test_after_a_start_it_reads_for_a_new_chat(self):
        self.run_it()
        self.assertEqual(self.asked[0][0], {})
        self.assertEqual(self.asked[0][2:], ("agent", "low"))
        self.assertTrue(self.engine.read)
        self.assertIn("read in advance", self.log[-1])
        self.assertEqual(self.probes, [0])                       # asked before, not in between
        n = len(self.engine.read)
        self.run_it()                                            # nothing changed: nothing to read
        self.assertEqual(len(self.engine.read), n)

    def test_the_empty_session_the_page_opens_on_is_the_next_chat(self):
        self.chats.update(chats={"a": {"id": "a", "messages": [], "project": "pelican"}}, order=["a"])
        self.run_it()
        self.assertEqual(self.asked[0][0]["id"], "a")
        self.chats["chats"]["a"]["messages"] = [{"role": "user", "content": "hi"}]
        self.run_it()
        self.assertEqual(self.asked[1][0], {})

    def test_it_stays_out_of_the_way(self):
        self.chats["chats"]["w"] = {"id": "w", "messages": [{"role": "user", "content": "hi"}]}
        self.run_it("w")                                         # written in by now
        self.run_it("deleted")
        self.run_it(mode="research")
        self.run_it(mode="ide")                                  # the tools would still be the agent's
        self.run_it(client={**head_start.this_pc(), "execution_target": "mac-1"})
        self.chats["chats"]["r"] = {"id": "r", "messages": [], "last_mode": "research"}
        self.run_it("r")
        self.llama.is_running.return_value = False               # no model, or one the app didn't start
        self.run_it()
        self.llama.is_running.return_value = True
        with mock.patch.dict(head_start._chat_cancels, {"other": {}}):
            self.run_it()                                        # another chat is being answered
        self.assertEqual(self.engine.read, [])
        self.assertEqual(self.log, [])

    def test_a_chat_in_memory_is_only_moved_where_it_can_come_back(self):
        read_ahead.slot_taken("a chat", 7)
        with mock.patch.object(kv_disk, "can_set_aside", return_value=False):
            self.run_it()
        self.assertEqual(self.engine.read, [])
        with mock.patch.object(kv_disk, "can_set_aside", return_value=True) as aside:
            self.run_it()
            self.assertTrue(self.engine.read)
            self.run_it()                                        # the same start: the chat is left alone
            self.assertEqual(aside.call_count, 1)

    def test_only_what_is_new_is_read(self):
        old = {"messages": [{"role": "system", "content": "s" * 800 + "an older note"}]}
        read_ahead.slot_taken("a chat", 7, old)
        with mock.patch.object(kv_disk, "can_set_aside", return_value=True):
            self.run_it()
        self.assertEqual(len(self.engine.read[0]["prompt"]), len("<system>") + 900 + len("<user>"))
        self.assertEqual(len(self.engine.read), 1)

    def test_a_turn_that_starts_meanwhile_leaves_nothing_behind(self):
        turns = {}
        real = read_ahead.begin

        def begin(*a):
            turns["another"] = {}
            return real(*a)
        with mock.patch.object(head_start, "_chat_cancels", turns), mock.patch.object(read_ahead, "begin", begin):
            self.run_it()
            self.assertEqual(self.engine.read, [])
        self.run_it()                                            # not taken for "being read"
        self.assertTrue(self.engine.read)

    def test_maya_reads_only_before_the_first_chat(self):
        self.kind = "maya"
        self.run_it()
        self.assertEqual(len(self.engine.chats), 1)
        self.assertEqual(self.engine.read, [])
        read_ahead.slot_taken("a chat", 7)
        with mock.patch.object(kv_disk, "can_set_aside", return_value=True):
            self.run_it()
        self.assertEqual(len(self.engine.chats), 1)

    def test_an_engine_without_these_calls_works_as_before(self):
        self.engine.broken = True
        self.run_it()
        self.assertIn("could not read the instructions in advance", self.log[-1])
        self.engine.broken = False
        self.run_it()                                            # and a later try isn't blocked by it
        self.assertTrue(self.engine.read)


class SetAsideTests(unittest.TestCase):
    """kv_disk.can_set_aside: may a new chat's start push this chat out?"""

    def setUp(self):
        _fresh_read_ahead(self)
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        for name, new in (("KV_DIR", self.dir), ("_S", kv_disk._State()), ("_read_props", lambda: None),
                          ("_system_ram_info", lambda: (32.0, 20.0)), ("_slot_action", self.slot)):
            p = mock.patch.object(kv_disk, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.tokens, self.saves = 0, 0

    def slot(self, action, filename):
        self.saves += 1
        (self.dir / filename).write_bytes(b"k" * self.tokens)
        return {"n_saved": self.tokens, "n_written": self.tokens}

    def chat_in_memory(self, tokens, ram_cache):
        kv_disk.server_launched(1, "http://127.0.0.1:1", {"model": ["m", 1, 1]}, 200_000, ram_cache=ram_cache)
        kv_disk.claim(CID, "sig")
        self.tokens = tokens
        with mock.patch.object(kv_disk.threading, "Timer"):
            kv_disk.turn_done(CID, tokens)

    def test_a_long_chat_is_saved_first(self):
        self.chat_in_memory(50_000, ram_cache=10**6)
        self.assertTrue(kv_disk.can_set_aside())
        self.assertEqual(self.saves, 1)
        self.assertTrue((self.dir / f"{CID}.bin").exists())
        self.assertEqual(kv_disk._S.owner, "")

    def test_a_chat_too_big_to_be_kept_stays(self):
        self.chat_in_memory(50_000, ram_cache=55_000)            # one byte per token here
        self.assertFalse(kv_disk.can_set_aside())
        self.assertEqual(kv_disk._S.owner, CID)
        with mock.patch.object(kv_disk, "_system_ram_info", lambda: (32.0, 50_000 / 1e9)):
            self.chat_in_memory(50_000, ram_cache=10**6)
            self.assertFalse(kv_disk.can_set_aside())            # no free memory to keep it in

    def test_an_unfinished_turn_or_no_cache_stays(self):
        self.chat_in_memory(50_000, ram_cache=0)
        self.assertFalse(kv_disk.can_set_aside())
        self.chat_in_memory(50_000, ram_cache=10**6)
        kv_disk.claim("bbbbbbbbbbbb", "sig")                      # a turn that never reported its size
        self.assertFalse(kv_disk.can_set_aside())
        kv_disk._S.on = False
        self.assertFalse(kv_disk.can_set_aside())

    def test_what_llama_server_keeps_in_ram(self):
        self.assertEqual(kv_disk.ram_cache_bytes({}, ["llama-server"]), 0)
        caps = {"cache_ram": True}
        self.assertEqual(kv_disk.ram_cache_bytes(caps, ["llama-server", "-m", "x"]), 8192 * 2**20)
        self.assertEqual(kv_disk.ram_cache_bytes(caps, ["llama-server", "--cache-ram", "0"]), 0)
        self.assertEqual(kv_disk.ram_cache_bytes(caps, ["llama-server", "-cram", "2048"]), 2048 * 2**20)
        self.assertEqual(kv_disk.ram_cache_bytes(caps, ["llama-server", "--cache-ram=100"]), 100 * 2**20)
        self.assertGreater(kv_disk.ram_cache_bytes(caps, ["llama-server", "--cache-ram", "-1"]), 2**50)


class WhereItStartsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bridge.Handler.log_message = lambda self, fmt, *a: None
        cls.httpd = bridge.AccurettaHTTPServer(("127.0.0.1", 0), bridge.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def post(self, path, body):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.httpd.server_address[1]}{path}", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "X-Accuretta-Token": bridge._REQUEST_TOKEN})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())

    def test_opening_a_session_and_choosing_its_project(self):
        chats = {"chats": {}, "order": []}
        with bridge_patch("get_chats", lambda: chats), bridge_patch("save_json", lambda *a, **k: None), \
                bridge_patch("_project_workspace_metadata", lambda p: {"path": "x"} if p else None), \
                mock.patch.object(head_start, "prepare") as prepare:
            setup = {"mode": "ide", "reasoning_effort": "high", "client_context": PHONE}
            cid = self.post("/api/chats", {"title": "new session", **setup})["id"]
            (chat_id, client, mode, effort), _ = prepare.call_args
            self.assertEqual((chat_id, client["os"], mode, effort), (cid, "iOS", "ide", "high"))
            self.post(f"/api/chats/{cid}/project", {"project_workspace": {"path": "x"}, **setup})
            self.assertEqual(prepare.call_count, 2)
            chats["chats"][cid]["messages"] = [{"role": "user", "content": "hi"}]
            self.post(f"/api/chats/{cid}/project", {"project_workspace": {"path": "x"}, **setup})
            self.post("/api/chats", {"id": cid})                   # it was there already
            self.assertEqual(prepare.call_count, 2)

    def test_the_page_says_what_the_first_message_is_sent_with(self):
        page = (ROOT / "web" / "ui" / "ui-chat.js").read_text(encoding="utf-8")
        self.assertEqual(page.count("...firstMessageSetup()"), 2)
        sends = (ROOT / "web" / "ui" / "ui-send-stream.js").read_text(encoding="utf-8")
        for name in ("mode", "reasoning_effort", "client_context"):
            self.assertRegex(page, rf"\b{name}:")
            self.assertRegex(sends, rf"\b{name}:")

    def test_after_the_model_is_loaded_and_never_before_the_window(self):
        startup = (ROOT / "accuretta" / "server" / "startup.py").read_text(encoding="utf-8")
        at = startup.index("head_start.after_load()")
        self.assertLess(startup.index("res = _llama.start(last_model"), at)
        self.assertLess(at, startup.index("httpd.serve_forever()"))
        load = (ROOT / "accuretta" / "server" / "model_load.py").read_text(encoding="utf-8")
        self.assertRegex(load, r"_warmup_tool_grammar\(\)\s+head_start\.after_load\(\)")
        waiting = threading.Event()
        with mock.patch.object(head_start, "_prepare", lambda *a: waiting.wait(5)):
            t = time.monotonic()
            head_start.after_load()                               # start-up goes on at once
            self.assertLess(time.monotonic() - t, 1)
            waiting.set()


if __name__ == "__main__":
    unittest.main()
