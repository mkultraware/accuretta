"""Long chats saved to disk come back after a restart instead of being re-read.

Measured on the owner's 4090 (2026-12-10): 139,730 tokens loaded back in 3.3 s
after a restart, against 33 s to read them again. These tests drive kv_disk
against a fake llama-server that saves and loads slot files.
"""
import json
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import bridge  # noqa: F401  (loads the app the way the suite does)
from _patching import bridge_patch

from accuretta.runtime import kv_disk
from accuretta.runtime import llama_process

CHAT = "aaaaaaaaaaaa"
OTHER = "bbbbbbbbbbbb"


class FakeLlama:
    """Just enough llama-server: /props and /slots save/restore into a folder."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.tokens = 0              # what the slot holds right now
        self.actions = []
        self.fail_restore = False
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/props":
                    return self._json(200, {"build_info": "b-test",
                                            "default_generation_settings": {"n_ctx": 200_000}})
                self._json(404, {})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                action = self.path.split("action=")[-1]
                name = body.get("filename", "")
                fake.actions.append((action, name))
                path = fake.folder / name
                if action == "save":
                    data = b"k" * (fake.tokens * 10)
                    path.write_bytes(data)
                    return self._json(200, {"n_saved": fake.tokens, "n_written": len(data)})
                if action == "restore":
                    if fake.fail_restore or not path.exists():
                        return self._json(400, {"error": "failed to restore"})
                    fake.tokens = path.stat().st_size // 10
                    return self._json(200, {"n_restored": fake.tokens, "n_read": path.stat().st_size})
                self._json(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class KvDiskTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        for name, new in (("KV_DIR", self.dir), ("_S", kv_disk._State())):
            p = bridge_patch(name, new)
            p.start()
            self.addCleanup(p.stop)
        self.llama = FakeLlama(self.dir)
        self.addCleanup(self.llama.close)
        self.fp = {"model": ["m.gguf", 1, 1], "flags": "x"}
        self.sig = kv_disk.prompt_signature([{"role": "system", "content": "you are helpful"}], None)

    def launch(self, pid=1, fp=None):
        kv_disk.server_launched(pid, self.llama.base, fp or self.fp, 200_000)

    def finish_turn(self, chat, tokens):
        """A turn of `chat` that leaves `tokens` in the slot, then the idle save."""
        kv_disk.claim(chat, self.sig)
        self.llama.tokens = tokens
        with mock.patch.object(kv_disk.threading, "Timer") as timer:
            kv_disk.turn_done(chat, tokens)
        if timer.called:
            kv_disk._idle_save(*timer.call_args.kwargs["args"])

    def test_flag_only_where_it_works(self):
        self.assertEqual(kv_disk.launch_flags({"slot_save": True}, 1), ["--slot-save-path", str(self.dir)])
        self.assertEqual(kv_disk.launch_flags({"slot_save": True}, 2), [])
        self.assertEqual(kv_disk.launch_flags({}, 1), [])

    def test_fingerprint_ignores_where_it_runs_but_not_what_it_computes(self):
        base = ["llama-server", "-m", "m.gguf", "--port", "8080", "-c", "300000", "-b", "2048",
                "--cache-type-k", "q8_0", "--flash-attn", "on", "--spec-type", "draft-mtp", "-ngl", "-1"]
        fp = kv_disk.fingerprint(base, "m.gguf")["flags"]
        moved = ["llama-server", "-m", "m.gguf", "--port", "9", "-c", "100000", "-b", "512",
                 "--cache-type-k", "q8_0", "--flash-attn", "on", "--n-cpu-moe", "20", "-ngl", "30"]
        self.assertEqual(kv_disk.fingerprint(moved, "m.gguf")["flags"], fp)
        for change in (["--cache-type-k", "f16"], ["--flash-attn", "off"],
                       ["--override-kv", "qwen.context_length=int:400000"]):
            other = base + change
            self.assertNotEqual(kv_disk.fingerprint(other, "m.gguf")["flags"], fp, change)

    def test_saved_after_a_turn_and_loaded_after_a_restart(self):
        self.launch(pid=1)
        self.finish_turn(CHAT, 50_000)
        self.assertEqual(self.llama.actions, [("save", f"{CHAT}.new.bin")])
        self.assertFalse((self.dir / f"{CHAT}.new.bin").exists())      # moved into place
        meta = json.loads((self.dir / f"{CHAT}.json").read_text())
        self.assertEqual(meta["n_tokens"], 50_000)
        self.assertEqual(meta["fp"]["build"], "b-test")
        # Restart: a new server process; the slot is empty.
        self.llama.tokens = 0
        self.launch(pid=2)
        loaded = kv_disk.claim(CHAT, self.sig)
        self.assertEqual(loaded["tokens"], 50_000)
        self.assertEqual(self.llama.actions[-1], ("restore", f"{CHAT}.bin"))
        # Later rounds of the same chat don't load it again.
        self.assertIsNone(kv_disk.claim(CHAT, self.sig))
        self.assertEqual(len(self.llama.actions), 2)

    def test_not_loaded_into_a_different_model_or_prompt(self):
        self.launch()
        self.finish_turn(CHAT, 50_000)
        self.launch(pid=2, fp={"model": ["other.gguf", 1, 1], "flags": "x"})
        self.assertIsNone(kv_disk.claim(CHAT, self.sig))
        self.launch(pid=3)
        changed = kv_disk.prompt_signature([{"role": "system", "content": "folded history..."}], None)
        self.assertIsNone(kv_disk.claim(CHAT, changed))
        self.assertEqual([a for a, _ in self.llama.actions], ["save"])
        self.assertTrue((self.dir / f"{CHAT}.bin").exists())   # kept for the model it fits

    def test_short_chats_and_side_calls_are_not_saved(self):
        self.launch()
        self.finish_turn(CHAT, 3_000)
        self.assertEqual(self.llama.actions, [])
        kv_disk.claim(CHAT, self.sig)
        self.llama.tokens = 50_000
        with mock.patch.object(kv_disk.threading, "Timer") as timer:
            kv_disk.turn_done(CHAT, 50_000)
        kv_disk.other_use(self.llama.base)          # a summary took the slot
        kv_disk._idle_save(*timer.call_args.kwargs["args"])
        self.assertEqual(self.llama.actions, [])
        kv_disk.other_use("http://127.0.0.1:1")     # the vision helper is another server
        self.assertEqual(kv_disk._S.owner, "")

    def test_small_growth_waits_but_a_stop_saves_it(self):
        self.launch(pid=7)
        self.finish_turn(CHAT, 50_000)
        self.finish_turn(CHAT, 52_000)               # +2k: not worth 2 GB of writing yet
        self.assertEqual(len(self.llama.actions), 1)
        kv_disk.server_stopping(7)
        self.assertEqual(len(self.llama.actions), 2)
        self.assertEqual(json.loads((self.dir / f"{CHAT}.json").read_text())["n_tokens"], 52_000)
        self.assertIsNone(kv_disk.claim(CHAT, self.sig))   # stopped: nothing more happens

    def test_a_slot_that_holds_something_else_never_replaces_the_chat(self):
        """2026-12-24: 158 tokens of another request were saved over a 61,000-token chat."""
        self.launch(pid=7)
        self.finish_turn(CHAT, 61_000)
        kv_disk.claim(CHAT, self.sig)
        with mock.patch.object(kv_disk.threading, "Timer"):
            kv_disk.turn_done(CHAT, 63_000)
        self.llama.tokens = 158                      # a program asked the server directly
        kv_disk.server_stopping(7)
        self.assertEqual(json.loads((self.dir / f"{CHAT}.json").read_text())["n_tokens"], 61_000)
        self.assertFalse((self.dir / f"{CHAT}.new.bin").exists())
        self.launch(pid=8)
        self.assertEqual(kv_disk.claim(CHAT, self.sig)["tokens"], 61_000)

    def test_a_file_saved_that_way_earlier_is_not_loaded(self):
        self.launch(pid=7)
        self.finish_turn(CHAT, 61_000)
        meta = json.loads((self.dir / f"{CHAT}.json").read_text())
        (self.dir / f"{CHAT}.bin").write_bytes(b"k" * 1580)
        (self.dir / f"{CHAT}.json").write_text(json.dumps({**meta, "n_tokens": 158, "bytes": 1580}))
        self.launch(pid=8)
        self.assertIsNone(kv_disk.claim(CHAT, self.sig))

    def test_save_and_close_saves_the_chat_before_the_summary_takes_its_place(self):
        self.launch(pid=7)
        kv_disk.claim(CHAT, self.sig)
        self.llama.tokens = 50_000
        with mock.patch.object(kv_disk.threading, "Timer"):
            kv_disk.turn_done(CHAT, 50_000)          # closed before the idle save
        kv_disk.save_before_close()
        kv_disk.other_use(self.llama.base)
        self.assertEqual(json.loads((self.dir / f"{CHAT}.json").read_text())["n_tokens"], 50_000)

    def test_another_servers_stop_changes_nothing(self):
        self.launch(pid=7)
        kv_disk.claim(CHAT, self.sig)
        self.llama.tokens = 50_000
        with mock.patch.object(kv_disk.threading, "Timer"):
            kv_disk.turn_done(CHAT, 50_000)
        kv_disk.server_stopping(99)                  # the vision helper stopping
        self.assertEqual(self.llama.actions, [])
        self.assertTrue(kv_disk._S.on)

    def test_a_failed_load_reads_the_chat_instead(self):
        self.launch()
        self.finish_turn(CHAT, 50_000)
        self.launch(pid=2)
        self.llama.fail_restore = True
        self.assertIsNone(kv_disk.claim(CHAT, self.sig))
        self.assertFalse((self.dir / f"{CHAT}.bin").exists())

    def test_deleting_the_chat_deletes_its_file_and_it_is_not_saved_again(self):
        self.launch(pid=5)
        self.finish_turn(CHAT, 50_000)
        self.finish_turn(CHAT, 60_000)
        kv_disk.forget(CHAT)
        self.assertEqual(list(self.dir.iterdir()), [])
        kv_disk.server_stopping(5)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_startup_sweep(self):
        self.launch()
        self.finish_turn(CHAT, 50_000)
        self.finish_turn(OTHER, 50_000)
        (self.dir / "discord.bin").write_bytes(b"x" * 10)        # saved, then cut short: no meta
        (self.dir / f"{CHAT}.new.bin").write_bytes(b"x" * 10)    # its newer save was cut short
        kv_disk._S.on = False
        self.assertEqual(kv_disk.sweep({CHAT}), 2)                # OTHER was deleted; discord cut short
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), [f"{CHAT}.bin", f"{CHAT}.json"])

    def test_stays_within_the_disk_budget(self):
        self.launch()
        with mock.patch.object(kv_disk, "BUDGET_MAX", 700_000):
            self.finish_turn(OTHER, 40_000)                       # 400 KB
            self.finish_turn(CHAT, 40_000)                        # 400 KB more: OTHER goes
        self.assertFalse((self.dir / f"{OTHER}.bin").exists())
        self.assertTrue((self.dir / f"{CHAT}.bin").exists())

    def test_switching_to_a_saved_chat_saves_the_one_in_the_slot_first(self):
        self.launch()
        self.finish_turn(CHAT, 50_000)
        self.launch(pid=2)
        kv_disk.claim(OTHER, self.sig)
        self.llama.tokens = 40_000
        with mock.patch.object(kv_disk.threading, "Timer"):
            kv_disk.turn_done(OTHER, 40_000)                      # not idle long enough to save
        kv_disk.claim(CHAT, self.sig)
        self.assertEqual(self.llama.actions[-2:], [("save", f"{OTHER}.new.bin"), ("restore", f"{CHAT}.bin")])

    def test_stop_saves_before_the_process_ends(self):
        proc = mock.Mock(spec=["pid", "poll", "terminate", "wait", "kill"], pid=43)
        proc.poll.return_value = None
        lp = llama_process.LlamaProcess()
        lp._proc = proc
        with mock.patch.object(kv_disk, "server_stopping") as stopping:
            lp.stop()
        stopping.assert_called_once_with(43)
        proc.terminate.assert_called_once()


if __name__ == "__main__":
    unittest.main()
