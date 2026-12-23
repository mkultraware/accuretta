"""The first-run setup: engine, model and sandbox on one screen (ui-setup.js), the
work done by the bridge (server/setup_run.py).

Seen 2026-12-23: the old one was drawn on every start and only hidden once a scan
of all drives had come back, so it flashed by on PCs that had long been set up.
Now the bridge decides, before the page is drawn, whether it's needed."""
import contextlib
import errno
import hashlib
import http.client
import io
import json
import re
import tempfile
import threading
import time
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

import bridge
from _patching import bridge_patch
from tests._sandbox import sandbox_user_files
from accuretta.runtime import gpu_detect
from accuretta.runtime import llama_download
from accuretta.runtime import model_catalog
from accuretta.runtime import setup_scan
from accuretta.runtime import setup_state
from accuretta.server import http_handler
from accuretta.server import setup_run

ROOT = Path(bridge.__file__).resolve().parent
RTX = {"card": {"name": "RTX 4090", "gb": 24, "count": 1}, "kind": "CUDA", "ram_gb": 32}
SMALL = {"card": {"name": "RTX 4050 Laptop", "gb": 6, "count": 1}, "kind": "CUDA", "ram_gb": 16}
NO_CARD = {"card": None, "kind": "CPU", "ram_gb": 8}
FOUND = {"found": True, "path": "C:/llama.cpp/llama-server.exe", "folder": "C:/llama.cpp", "build": 13489, "ours": False}
MISSING = {"found": False, "kind": "CUDA", "bytes": 800, "build": 0, "can_download": True}


class _Setup(unittest.TestCase):
    """Scratch settings, scratch state file, idle jobs."""

    def setUp(self):
        sandbox_user_files(self)
        self.tmp = Path(tempfile.mkdtemp())
        self.patch("SETUP_STATE_FILE", self.tmp / "setup_state.json")
        self.reset()
        self.addCleanup(self.reset)

    def patch(self, name, *args, **kwargs):
        patcher = bridge_patch(name, *args, **kwargs)
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def reset(self):
        setup_run.STOP.clear()
        setup_run.RUN.clear()
        setup_run.RUN["status"] = "idle"
        model_catalog.DOWNLOAD_STATE.clear()
        model_catalog.DOWNLOAD_STATE["status"] = "idle"
        model_catalog.CANCEL.clear()
        llama_download.CANCEL.clear()

    def settings(self, **values):
        bridge.save_json(bridge.SETTINGS_FILE, values)

    def wait(self, *statuses, seconds=15):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            if setup_run.RUN["status"] in statuses:
                return setup_run.setup_progress()
            time.sleep(0.01)
        self.fail(f"still {setup_run.RUN}, wanted {statuses}")


class WhenItOpensTests(_Setup):
    def test_a_new_pc_needs_it_until_finished_or_skipped(self):
        self.assertTrue(setup_state.setup_needed())
        setup_state.mark_setup("started")
        self.assertTrue(setup_state.setup_needed(), "closed in the middle: it opens again")
        setup_state.mark_setup("done")
        self.assertFalse(setup_state.setup_needed())
        setup_state.mark_setup("started")
        self.assertFalse(setup_state.setup_needed(), "opened again from Settings: still set up")

    def test_a_pc_set_up_before_never_sees_it(self):
        for values in ({"model_path": "D:/MODELS/a.gguf"},
                       {"llama_bin": "C:/llama.cpp/llama-server.exe", "models_dir": "D:/MODELS"}):
            with self.subTest(values):
                setup_state.SETUP_STATE_FILE.unlink(missing_ok=True)
                self.settings(**values)
                self.assertFalse(setup_state.setup_needed())
                self.settings()             # emptied later on: remembered all the same
                self.assertFalse(setup_state.setup_needed())

    def test_half_of_it_is_not_set_up(self):
        self.settings(models_dir="D:/MODELS")
        self.assertTrue(setup_state.setup_needed())


class ServerTests(_Setup):
    def setUp(self):
        super().setUp()
        self.httpd = http_handler.AccurettaHTTPServer(("127.0.0.1", 0), http_handler.Handler)
        threading.Thread(target=self.httpd.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def ask(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=20)
        send = {"X-Accuretta-Token": http_handler._REQUEST_TOKEN, "Content-Type": "application/json", **(headers or {})}
        with contextlib.redirect_stderr(io.StringIO()):
            conn.request(method, path, None if body is None else json.dumps(body), send)
            answer = conn.getresponse()
            data = answer.read()
        conn.close()
        return answer, data

    def test_the_page_says_so_before_anything_is_drawn(self):
        tag = b'<meta name="accuretta-setup" content="open">'
        first, page = self.ask("GET", "/")
        self.assertIn(tag, page[:800])
        self.assertLess(page.index(tag), page.index(b"data-setup"))
        # Skipped: the page changes, and a browser holding the old one is told so.
        answer, data = self.ask("POST", "/api/setup/done", {})
        self.assertEqual((answer.status, json.loads(data)), (200, {"ok": True}))
        again, page = self.ask("GET", "/", headers={"If-None-Match": first.getheader("ETag") or "none"})
        self.assertEqual(again.status, 200)
        self.assertNotIn(tag, page)

    def test_the_scan_never_sends_the_settings(self):
        self.settings(github_pat="SECRET-TOKEN", models_dir=str(self.tmp))
        self.patch("setup_hardware", return_value=RTX)
        self.patch("setup_engine", return_value=dict(FOUND))
        self.patch("find_all_gguf_files", return_value=[])
        for path in ("/api/setup/scan", "/api/setup/progress"):
            answer, data = self.ask("GET", path)
            self.assertEqual(answer.status, 200)
            self.assertNotIn(b"SECRET-TOKEN", data)
            self.assertNotIn(b"github_pat", data)
        answer, data = self.ask("GET", "/api/setup/scan")
        scan = json.loads(data)
        self.assertEqual((scan["at_pc"], scan["run"]["status"], scan["found"]), (True, "idle", False))

    def test_the_old_endpoints_are_gone(self):
        for method, path in (("GET", "/api/setup/detect"), ("GET", "/api/setup/sysinfo"),
                             ("GET", "/api/setup/download-status"), ("POST", "/api/setup/download-llama")):
            answer, _ = self.ask(method, path, {} if method == "POST" else None)
            self.assertEqual(answer.status, 404, path)

    def test_starting_needs_the_page_token(self):
        answer, _ = self.ask("POST", "/api/setup/start", {"model": "x"}, headers={"X-Accuretta-Token": "wrong"})
        self.assertEqual(answer.status, 403)
        self.assertEqual(setup_run.RUN["status"], "idle")

    def test_it_takes_a_whole_page_of_requests_at_once(self):
        # Queue of 5: a busy PC refused some scripts and the page came up half loaded.
        self.assertGreaterEqual(http_handler.AccurettaHTTPServer.request_queue_size, 100)


class ChoicesTests(_Setup):
    def scan(self, hw, files=(), engine=None):
        self.patch("setup_hardware", return_value=hw)
        self.patch("setup_engine", return_value=dict(engine or MISSING))
        self.patch("find_all_gguf_files", return_value=list(files))
        self.patch("_models_dir", return_value=self.tmp / "models")
        return setup_scan.setup_scan()

    def test_the_first_choice_always_fits_the_pc(self):
        for hw in (RTX, SMALL, NO_CARD):
            with self.subTest(hw["card"]):
                scan = self.scan(hw)
                self.assertEqual(scan["models"][0]["needs"], {})
                self.assertFalse(scan["models"][0]["here"])
                self.assertGreater(scan["models"][0]["size"], 1e9)
        self.assertTrue(any("card" in m["needs"] for m in self.scan(SMALL)["models"]))

    def test_card_names_are_short(self):
        for long, short in (("NVIDIA GeForce RTX 4090", "RTX 4090"), ("AMD Radeon RX 7800 XT", "RX 7800 XT"),
                            ("NVIDIA GeForce RTX 4050 Laptop GPU", "RTX 4050 Laptop")):
            self.assertEqual(setup_scan.short_card_name(long), short)


class RunTests(_Setup):
    """The job itself, with the downloads, the tuner and the load stood in for."""

    def setUp(self):
        super().setUp()
        self.models = self.tmp / "models"
        self.patch("_models_dir", return_value=self.models)
        self.patch("_free_bytes", return_value=500 * 10 ** 9)
        self.patch("setup_hardware", return_value=RTX)
        self.engine = self.patch("setup_engine", return_value=dict(FOUND))
        self.tune = self.patch("_tune")
        self.load = self.patch("load_model", return_value=(200, {"ok": True, "ready": True}))
        self.sandbox = self.patch("start_sandbox_setup", return_value={"started": True})
        self.blob = b"GGUF" + b"x" * 60000
        self.entry = {**model_catalog.MODEL_CATALOG[0], "files": [
            {"path": "small.gguf", "size": len(self.blob), "sha256": hashlib.sha256(self.blob).hexdigest()}]}
        self.patch("find_entry", side_effect=lambda i: self.entry if i == self.entry["id"] else None)
        self.gate = threading.Event()
        self.gate.set()
        self.cut = 0                         # close the connection after this many bytes, once
        self.serve = self.blob
        patcher = mock.patch.object(model_catalog.urllib.request, "urlopen", side_effect=self.answer)
        patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, request, *args, **kwargs):
        test = self
        rng = request.get_header("Range") if hasattr(request, "get_header") else None
        start = int(re.match(r"bytes=(\d+)-", rng).group(1)) if rng else 0

        class Answer:
            status = 206 if rng else 200
            data = test.serve[start:]
            headers = {"Content-Length": str(len(test.serve) - start)}
            sent = 0

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                if self.sent and not test.gate.is_set():
                    test.gate.wait(10)
                if test.cut and start + self.sent >= test.cut:
                    test.cut = 0
                    self.data = b""
                n = min(4096, len(self.data) if n < 0 else n)
                chunk, self.data = self.data[:n], self.data[n:]
                self.sent += len(chunk)
                return chunk
        return Answer()

    def begin(self, **body):
        code, answer = setup_run.start_setup({"model": self.entry["id"], **body})
        self.assertEqual((code, answer), (200, {"ok": True}))

    def file(self):
        return next(self.models.rglob("small.gguf"))

    def test_download_tune_load_ready(self):
        self.begin(sandbox=True)
        done = self.wait("ready", "failed")
        self.assertEqual(done["status"], "ready", done)
        self.assertEqual(self.file().read_bytes(), self.blob)
        self.tune.assert_called_once_with(str(self.file()))
        self.load.assert_called_once_with(str(self.file()))
        self.sandbox.assert_called_once()
        self.assertFalse(setup_state.setup_needed())
        self.assertEqual((done["model"]["status"], done["model"]["written"]), ("done", len(self.blob)))

    def test_the_sandbox_is_only_set_up_when_asked(self):
        self.begin()
        self.wait("ready")
        self.sandbox.assert_not_called()

    def test_stop_keeps_what_arrived_and_the_next_start_resumes(self):
        self.gate.clear()
        self.begin()
        until = time.monotonic() + 10
        while not (setup_run.setup_progress().get("model") or {}).get("written") and time.monotonic() < until:
            time.sleep(0.01)
        setup_run.stop_setup()
        self.gate.set()
        self.wait("stopped")
        self.load.assert_not_called()
        self.assertTrue(setup_state.setup_needed(), "stopped half way: it opens again")
        part = next(self.models.rglob("*.part"))
        self.assertGreater(part.stat().st_size, 0)
        self.begin()                         # right away, on top of the stop
        self.assertGreater(setup_run.RUN["had"], 0)
        self.assertEqual(self.wait("ready", "failed", "stopped")["status"], "ready")
        self.assertEqual(self.file().read_bytes(), self.blob)

    def test_a_cut_connection_keeps_the_part_and_says_who_stopped(self):
        self.cut = 20000
        self.begin()
        failed = self.wait("failed", "ready")
        self.assertEqual((failed["status"], failed["part"], failed["reason"]), ("failed", "model", "network"))
        self.assertGreaterEqual(failed["model"]["written"], 20000)
        self.assertTrue(list(self.models.rglob("*.part")))
        self.begin()
        self.assertEqual(self.wait("ready", "failed")["status"], "ready")

    def test_a_damaged_file_is_removed_and_said_so(self):
        self.serve = b"BAD!" + self.blob[4:]
        self.begin()
        failed = self.wait("failed", "ready")
        self.assertEqual((failed["part"], failed["reason"]), ("model", "damaged"))
        self.assertFalse(list(self.models.rglob("*.gguf*")))

    def test_a_model_that_wont_load_says_why_and_can_be_tried_again(self):
        self.load.return_value = (200, {"ok": False, "error": "out of memory"})
        self.begin()
        failed = self.wait("failed", "ready")
        self.assertEqual((failed["part"], failed["error"]), ("load", "out of memory"))
        self.assertTrue(setup_state.setup_needed())
        setup_run.stop_setup()               # Pick another model
        self.assertEqual(setup_run.setup_progress(), {"status": "idle"})
        self.load.return_value = (200, {"ok": True, "ready": True})
        self.begin()
        self.assertEqual(self.wait("ready", "failed")["status"], "ready")

    def test_only_one_run_at_a_time(self):
        self.gate.clear()
        self.begin()
        code, answer = setup_run.start_setup({"model": self.entry["id"]})
        self.assertEqual((code, answer["ok"]), (409, False))
        setup_run.stop_setup()
        self.gate.set()
        self.wait("stopped")

    def test_it_refuses_what_cannot_work(self):
        self.assertEqual(setup_run.start_setup({"model": "nope"})[0], 400)
        self.assertEqual(setup_run.start_setup({"model": str(self.tmp / "gone.gguf")})[0], 400)
        with bridge_patch("_free_bytes", return_value=10 ** 9):
            code, answer = setup_run.start_setup({"model": self.entry["id"]})
            self.assertEqual(code, 409)
            self.assertIn("Not enough room", answer["error"])
        with bridge_patch("_offline_active", True):
            code, answer = setup_run.start_setup({"model": self.entry["id"]})
            self.assertEqual(code, 409)
            self.assertIn("Offline", answer["error"])
        self.assertEqual(setup_run.RUN["status"], "idle")
        self.assertTrue(setup_state.setup_needed())


class EngineDownloadTests(unittest.TestCase):
    def test_the_reasons_the_screen_can_name(self):
        reason = llama_download.download_reason
        self.assertEqual(reason(urllib.error.HTTPError("u", 503, "busy", None, None)), "server")
        self.assertEqual(reason(urllib.error.URLError("no route")), "network")
        self.assertEqual(reason(ConnectionResetError()), "network")
        self.assertEqual(reason(http.client.IncompleteRead(b"")), "network")
        self.assertEqual(reason(OSError(errno.ENOSPC, "full")), "disk")
        self.assertEqual(reason(PermissionError(13, "no")), "folder")
        self.assertEqual(reason(llama_download.DownloadDamaged("x")), "damaged")
        self.assertEqual(reason(ValueError("x")), "")

    def test_a_stop_leaves_nothing_behind(self):
        box = io.BytesIO()
        with zipfile.ZipFile(box, "w") as z:
            z.writestr("llama-server.exe", b"x" * 300000)
        data, cancel, home = box.getvalue(), threading.Event(), Path(tempfile.mkdtemp())

        class Answer(io.BytesIO):
            headers = {"Content-Length": str(len(data))}

            def read(self, n=-1):
                cancel.set()
                return super().read(64)
        progress = {}
        assets = [{"name": "a.zip", "url": "https://example.invalid/a.zip", "size": len(data)}]
        with bridge_patch("MANAGED_LLAMA_DIR", home), \
             bridge_patch("_latest_llama_release_assets", return_value=("b1", assets)), \
             mock.patch.object(llama_download.urllib.request, "urlopen", return_value=Answer(data)):
            with self.assertRaises(llama_download.DownloadCancelled):
                llama_download.fetch_llama_release("CUDA", progress, threading.Lock(), cancel=cancel)
        self.assertEqual([p for p in home.rglob("*") if p.is_file()], [])

    @unittest.skipUnless(gpu_detect.os.name == "nt", "Windows registry")
    def test_cards_are_found_without_wmic(self):
        for card in gpu_detect._registry_adapters():
            self.assertTrue(card["name"])
            self.assertGreaterEqual(card["total_gb"], 0)
        self.assertNotIn('"wmic"', Path(gpu_detect.__file__).read_text(encoding="utf-8"))


class PageTests(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.css = (ROOT / "web/css/setup.css").read_text(encoding="utf-8")
        self.js = (ROOT / "web/ui/ui-setup.js").read_text(encoding="utf-8")

    def test_hidden_unless_the_bridge_says_so(self):
        self.assertIn("#setup { display: none; }", self.css)
        self.assertIn("html[data-setup] #setup { display: block; }", self.css)
        head = self.html[:self.html.index("</head>")]
        self.assertRegex(head, r"querySelector\('meta\[name=\"accuretta-setup\"\]'\)")
        self.assertNotIn("setup-overlay", self.html)

    def test_every_button_does_something(self):
        shown = set(re.findall(r'button\("([a-z]+)"', self.js)) | set(re.findall(r'data-act="([a-z]+)"', self.js)) \
            | set(re.findall(r'link\("([a-z]+)"', self.js))
        handled = set(re.findall(r'act === "([a-z]+)"', self.js))
        self.assertEqual(shown, handled)

    def test_every_part_it_draws_is_on_the_page(self):
        for part in set(re.findall(r'(?:\bel|\bset|\bline)\("(su-[a-z0-9-]+)"', self.js)) - {"su-sbx", "su-left"}:
            self.assertIn(f'id="{part}"', self.html, part)

    def test_the_settings_box_after_the_old_styles_still_parses(self):
        # A stray "=====*/" in front of it made browsers drop the sandbox box's styling.
        app = (ROOT / "web/css/app.css").read_text(encoding="utf-8")
        bare = re.sub(r"/\*.*?\*/", "", app, flags=re.S)
        self.assertNotIn("*/", bare)
        self.assertIn(".setup-scanner-card {", bare)
        self.assertNotIn(".setup-overlay", bare)


if __name__ == "__main__":
    unittest.main()
