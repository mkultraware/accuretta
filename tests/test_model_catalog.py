"""The "Get a model" catalogue (Settings > Model): the strongest open model for
each kind of PC, every file pinned to a Hugging Face commit with its size and
sha256, downloaded into a folder of its own so projectors and drafters pair by
themselves. A download resumes, can be stopped, needs the disk space first and
is only kept when its checksum matches."""
import hashlib
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bridge
from _source import frontend_source
from accuretta.runtime import model_catalog as mc


def _reset():
    mc.DOWNLOAD_STATE.clear()
    mc.DOWNLOAD_STATE.update({"status": "idle"})
    mc.CANCEL.clear()


class _Resp:
    """A urlopen response: serves `data`, honouring a Range header unless told not to."""

    def __init__(self, data: bytes, request, honour_range=True, fail_after=None, on_read=None):
        self.status = 200
        start = 0
        rng = request.get_header("Range")
        if rng and honour_range:
            start = int(re.match(r"bytes=(\d+)-", rng).group(1))
            self.status = 206
        self.data = data[start:]
        self.headers = {"Content-Length": str(len(self.data))}
        self.fail_after = fail_after
        self.on_read = on_read
        self.sent = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, n=-1):
        if self.fail_after is not None and self.sent >= self.fail_after:
            raise OSError("connection reset")
        if self.on_read:
            self.on_read()
        n = len(self.data) if n < 0 else min(n, 4096)
        chunk, self.data = self.data[:n], self.data[n:]
        self.sent += len(chunk)
        return chunk


def _entry(blobs, save_as=None):
    files = []
    for i, blob in enumerate(blobs):
        f = {"path": f"sub/part{i}.gguf", "size": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}
        if save_as and i in save_as:
            f["save_as"] = save_as[i]
        files.append(f)
    return {"id": "tiny", "name": "Tiny", "maker": "Test", "blurb": "", "repo": "a/b",
            "revision": "0" * 40, "folder": "Tiny", "files": files,
            "min_vram_gb": 1.0, "min_ram_gb": 1.0, "license": "MIT"}


class CatalogueTests(unittest.TestCase):
    def test_every_entry_is_pinned_and_checksummed(self):
        ids = [e["id"] for e in mc.MODEL_CATALOG]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(mc.MODEL_CATALOG)
        for entry in mc.MODEL_CATALOG:
            self.assertRegex(entry["revision"], r"^[0-9a-f]{40}$", entry["id"])
            self.assertIn("/", entry["repo"])
            self.assertEqual(Path(entry["folder"]).name, entry["folder"])
            self.assertGreater(entry["min_vram_gb"], 0)
            self.assertGreater(entry["min_ram_gb"], 0)
            self.assertTrue(entry["files"])
            for f in entry["files"]:
                name = f.get("save_as") or f["path"]
                self.assertTrue(name.endswith(".gguf"), f)
                self.assertEqual(Path(f.get("save_as", "x")).name, f.get("save_as", "x"))
                self.assertRegex(f["sha256"], r"^[0-9a-f]{64}$")
                self.assertGreater(f["size"], 1_000_000)
                self.assertEqual("repo" in f, "revision" in f, f)
                if "repo" in f:
                    self.assertIn("/", f["repo"])
                    self.assertRegex(f["revision"], r"^[0-9a-f]{40}$")

    def test_qwen4_table_is_saved_as_the_builds_second_part(self):
        entry = mc.find_entry("qwen4-35b-a3b-gsq-rco-iq3-s")
        first, table = entry["files"][0]["path"], entry["files"][1]["save_as"]
        self.assertTrue(first.endswith("-00001-of-00002.gguf"))
        self.assertEqual(table, first.replace("-00001-of-00002", "-00002-of-00002"))

    def test_projectors_are_named_so_they_pair(self):
        for entry in mc.MODEL_CATALOG:
            for f in entry["files"]:
                if f.get("role") == "vision":
                    self.assertIn("mmproj", Path(f.get("save_as") or f["path"]).name.lower())

    def test_download_url_uses_the_pinned_revision(self):
        entry = mc.MODEL_CATALOG[0]
        url = mc.download_url(entry, entry["files"][0])
        self.assertIn(f"/resolve/{entry['revision']}/", url)
        self.assertTrue(url.endswith(entry["files"][0]["path"]))

    def test_glimmer_is_unsloths_file_with_metas_drafter_and_projector(self):
        entry = mc.find_entry("muse-glimmer-1.5-30b")
        model, drafter, vision = [mc.download_url(entry, f) for f in entry["files"]]
        self.assertTrue(model.startswith("https://huggingface.co/unsloth/Muse-Glimmer-1.5-30B-GGUF/resolve/"))
        self.assertTrue(model.endswith("/Muse-Glimmer-1.5-30B-UD-IQ4_XS.gguf"))
        for url in (drafter, vision):
            self.assertTrue(url.startswith("https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF/resolve/"))
        self.assertEqual([f.get("role") for f in entry["files"]], [None, "drafter", "vision"])


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        _reset()

    def _status(self, vram, ram):
        with mock.patch.object(mc, "get_settings", return_value={"models_dir": str(self.dir)}), \
             mock.patch.object(mc, "detect_vram_gb", return_value={"name": "GPU", "total_gb": vram}), \
             mock.patch.object(mc, "_system_ram_info", return_value=(ram, ram / 2)):
            return mc.catalog_status()

    def _best(self, st):
        return [e["id"] for e in st["entries"] if e["best"]]

    def test_best_fit_per_pc(self):
        self.assertEqual(self._best(self._status(24.0, 33.0)), ["muse-glimmer-1.5-30b"])
        self.assertEqual(self._best(self._status(12.0, 33.0)), ["qwen4-35b-a3b-gsq-rco-iq3-s"])
        self.assertEqual(self._best(self._status(8.0, 16.0)), ["nanbeige4.3-3b-q8-0"])

    def test_reasons_it_does_not_fit(self):
        st = {e["id"]: e for e in self._status(8.0, 16.0)["entries"]}
        self.assertFalse(st["muse-glimmer-1.5-30b"]["fits_vram"])
        qwen = st["qwen4-35b-a3b-gsq-rco-iq3-s"]
        self.assertTrue(qwen["fits_vram"])
        self.assertFalse(qwen["fits_ram"])
        self.assertFalse(qwen["fits"])

    def test_installed_needs_every_file_at_its_size(self):
        entry = mc.find_entry("nanbeige4.3-3b-q8-0")
        folder = self.dir / entry["folder"]
        folder.mkdir()
        dest = folder / entry["files"][0]["path"]
        dest.write_bytes(b"x")
        st = {e["id"]: e for e in self._status(24.0, 33.0)["entries"]}
        self.assertFalse(st[entry["id"]]["installed"])
        dest.unlink()
        (folder / (dest.name + ".part")).write_bytes(b"x" * 100)
        st = {e["id"]: e for e in self._status(24.0, 33.0)["entries"]}
        self.assertEqual(st[entry["id"]]["have"], 100)
        self.assertEqual(st[entry["id"]]["files"], 1)
        self.assertNotIn("sha256", str(st[entry["id"]]))

    def test_an_older_builds_drafter_and_projector_are_kept_but_nothing_is_resumed(self):
        # Someone with Meta's Glimmer has two of the three files: only the model is
        # left to download, and the button says Download.
        entry = mc.find_entry("muse-glimmer-1.5-30b")
        folder = self.dir / entry["folder"]
        folder.mkdir()
        with mock.patch.object(mc, "_file_done", side_effect=lambda e, f: e is entry and f is not entry["files"][0]):
            now = {e["id"]: e for e in self._status(24.0, 33.0)["entries"]}[entry["id"]]
        self.assertEqual((now["installed"], now["started"], now["files_left"]), (False, False, 1))
        self.assertEqual(now["size"] - now["have"], entry["files"][0]["size"])
        (folder / (entry["files"][0]["path"] + ".part")).write_bytes(b"x" * 10)
        now = {e["id"]: e for e in self._status(24.0, 33.0)["entries"]}[entry["id"]]
        self.assertEqual((now["started"], now["files_left"]), (True, 3))


class StartDownloadTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        _reset()

    def _start(self, entry_id, free=10 ** 13):
        with mock.patch.object(mc, "get_settings", return_value={"models_dir": str(self.dir)}), \
             mock.patch.object(mc, "_free_bytes", return_value=free), \
             mock.patch.object(mc.threading, "Thread") as thread:
            code, body = mc.start_catalog_download(entry_id)
        return code, body, thread

    def test_unknown_id_is_404(self):
        code, body, _ = self._start("nope")
        self.assertEqual((code, body["ok"]), (404, False))

    def test_offline_is_409(self):
        with mock.patch.object(mc, "_offline_active", True):
            code, _, thread = self._start(mc.MODEL_CATALOG[0]["id"])
        self.assertEqual(code, 409)
        thread.assert_not_called()

    def test_not_enough_disk_space_is_409(self):
        code, body, thread = self._start(mc.MODEL_CATALOG[0]["id"], free=2 * 10 ** 9)
        self.assertEqual(code, 409)
        self.assertIn("disk space", body["error"])
        thread.assert_not_called()

    def test_running_download_is_409(self):
        mc.DOWNLOAD_STATE.update({"status": "checking"})
        code, _, _ = self._start(mc.MODEL_CATALOG[0]["id"])
        self.assertEqual(code, 409)

    def test_starts_a_thread(self):
        code, body, thread = self._start(mc.MODEL_CATALOG[0]["id"])
        self.assertEqual((code, body["ok"]), (200, True))
        thread.assert_called_once()

    def test_cancel_only_while_running(self):
        self.assertEqual(mc.cancel_catalog_download()[0], 409)
        mc.DOWNLOAD_STATE.update({"status": "downloading"})
        self.assertEqual(mc.cancel_catalog_download()[0], 200)
        self.assertTrue(mc.CANCEL.is_set())


class RunDownloadTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        _reset()

    def _run(self, entry, opener, settings=None):
        settings = {"models_dir": str(self.dir)} if settings is None else settings
        with mock.patch.object(mc, "get_settings", return_value=settings), \
             mock.patch.object(mc, "broadcast_event") as events, \
             mock.patch.object(mc.urllib.request, "urlopen", side_effect=opener):
            mc._run_download(entry)
        return events

    def test_files_land_in_the_entry_folder_after_their_checksum(self):
        blobs = [b"a" * 10_000, b"b" * 7_000]
        entry = _entry(blobs, save_as={1: "Tiny-00002-of-00002.gguf"})
        events = self._run(entry, lambda req, timeout: _Resp(blobs[0] if "part0" in req.full_url else blobs[1], req))
        folder = self.dir / "Tiny"
        self.assertEqual((folder / "part0.gguf").read_bytes(), blobs[0])
        self.assertEqual((folder / "Tiny-00002-of-00002.gguf").read_bytes(), blobs[1])
        self.assertEqual(list(folder.glob("*.part")), [])
        self.assertEqual(mc.DOWNLOAD_STATE["status"], "done")
        self.assertIn({"type": "models:update"}, [c.args[0] for c in events.call_args_list])

    def test_a_bad_checksum_removes_the_file(self):
        blob = b"c" * 5_000
        entry = _entry([blob])
        entry["files"][0]["sha256"] = "0" * 64
        self._run(entry, lambda req, timeout: _Resp(blob, req))
        folder = self.dir / "Tiny"
        self.assertFalse((folder / "part0.gguf").exists())
        self.assertFalse((folder / "part0.gguf.part").exists())
        self.assertEqual(mc.DOWNLOAD_STATE["status"], "failed")
        self.assertIn("checksum", mc.DOWNLOAD_STATE["error"])

    def test_resume_asks_for_the_rest(self):
        blob = bytes(range(256)) * 40
        entry = _entry([blob])
        folder = self.dir / "Tiny"
        folder.mkdir()
        (folder / "part0.gguf.part").write_bytes(blob[:3000])
        seen = []

        def opener(req, timeout):
            seen.append(req.get_header("Range"))
            return _Resp(blob, req)
        self._run(entry, opener)
        self.assertEqual(seen, ["bytes=3000-"])
        self.assertEqual((folder / "part0.gguf").read_bytes(), blob)

    def test_resume_starts_over_when_the_server_sends_everything(self):
        blob = bytes(range(256)) * 40
        entry = _entry([blob])
        folder = self.dir / "Tiny"
        folder.mkdir()
        (folder / "part0.gguf.part").write_bytes(blob[:3000])
        self._run(entry, lambda req, timeout: _Resp(blob, req, honour_range=False))
        self.assertEqual((folder / "part0.gguf").read_bytes(), blob)
        self.assertEqual(mc.DOWNLOAD_STATE["status"], "done")

    def test_stop_keeps_the_part_for_later(self):
        blob = b"d" * 20_000
        entry = _entry([blob])
        self._run(entry, lambda req, timeout: _Resp(blob, req, on_read=mc.CANCEL.set))
        part = self.dir / "Tiny" / "part0.gguf.part"
        self.assertTrue(part.exists())
        self.assertEqual(mc.DOWNLOAD_STATE["status"], "cancelled")
        self.assertFalse(mc.CANCEL.is_set())

    def test_a_dropped_connection_keeps_the_part(self):
        blob = b"e" * 20_000
        entry = _entry([blob])
        self._run(entry, lambda req, timeout: _Resp(blob, req, fail_after=8192))
        self.assertTrue((self.dir / "Tiny" / "part0.gguf.part").exists())
        self.assertEqual(mc.DOWNLOAD_STATE["status"], "failed")
        self.assertIn("Download again to resume", mc.DOWNLOAD_STATE["error"])

    def test_an_empty_models_folder_setting_is_saved_through_settings(self):
        blob = b"f" * 1_000
        entry = _entry([blob])
        with mock.patch.object(mc.Path, "home", return_value=self.dir), \
             mock.patch.object(mc, "update_settings") as update:
            self._run(entry, lambda req, timeout: _Resp(blob, req), settings={})
        update.assert_called_once_with({"models_dir": str(self.dir / "models")})
        self.assertTrue((self.dir / "models" / "Tiny" / "part0.gguf").is_file())


class FrontendTests(unittest.TestCase):
    def test_settings_row_and_search_button(self):
        index = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="get-a-model-row"', index)
        self.assertIn('id="btn-get-a-model-search"', index)
        self.assertIn("Search for more", index)
        self.assertIn("ui-get-a-model.js", index)

    def test_section_escapes_text_and_calls_the_api(self):
        src = frontend_source()
        for route in ("/api/models/catalog", "/api/models/catalog/download",
                      "/api/models/catalog/cancel", "/api/models/catalog/search"):
            self.assertIn(route, src)
        self.assertIn('matchMedia("(max-width: 599px)")', src)
        self.assertIn("${esc(entry.name)}", src)
        self.assertIn("${esc(entry.blurb)}", src)
        css = (bridge.ROOT / "web" / "css" / "workbench.css").read_text(encoding="utf-8")
        self.assertIn("#get-a-model-row { display: none; }", css)

    def test_search_is_for_this_pc_only(self):
        src = (bridge.ROOT / "accuretta" / "server" / "http_handler.py").read_text(encoding="utf-8")
        route = src[src.index('if p == "/api/models/catalog/search":'):]
        # _from_this_pc, not _peer_is_loopback: a phone through Tailscale Serve
        # connects from localhost too
        self.assertLess(route.index("if not self._from_this_pc():"), route.index("open_hf_search"))

    def test_search_opens_the_browser_via_the_bridge(self):
        with mock.patch.object(mc.webbrowser, "open", return_value=True) as opener:
            code, body = mc.open_hf_search()
        self.assertEqual((code, body["ok"]), (200, True))
        opener.assert_called_once_with(mc.HF_SEARCH_URL, new=1)


if __name__ == "__main__":
    unittest.main()
