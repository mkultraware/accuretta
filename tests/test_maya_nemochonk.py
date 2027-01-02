"""Mistral 5 Nano through Project Maya's maya-nemochonk engine.

2026-12-18: Project Maya (github.com/mw00/project-maya) runs Mistral 5 Nano
(NemoChonk-Nano-95B-A7B, architecture "nemochonk") on its own engine, which keeps
the most-used experts in VRAM, the next in RAM and the rest on the SSD. On an
RTX 4090 with 31 GB of RAM the 46 GB Maya-M file wrote ~45 tok/s and read
~750-1,050 tok/s at 512K-1M context. The bridge finds a built checkout (also
cloned straight onto a data drive, D:\\project-maya), sends every nemochonk GGUF
to it, and starts it with the flags measured there: lookup drafting on one card
under 60 GB (an edited file came back at 154 tok/s instead of 47), an 8-bit
cache from 128K, 2 GB of VRAM kept free on Windows and 4,096-token prompt
batches. The context is the user's, 256K by default on a 24 GB card. Stopping
it asks maya's server to unload first, so the engine saves which experts it
used most (killed, it never did: 39% of expert picks from VRAM instead of 64-85%).
"""
import http.server
import threading
import json
import os
import shutil
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from accuretta.runtime import llama_process
from accuretta.runtime import maya as maya_mod
from accuretta.runtime import maya_find
from accuretta.runtime import maya_sizing
from accuretta.runtime.auto_tune import _nemochonk_auto_tune
from tests._sandbox import sandbox_user_files


def _kv(key, typ, payload: bytes) -> bytes:
    return struct.pack("<Q", len(key)) + key.encode() + struct.pack("<I", typ) + payload


def _str(v: str) -> bytes:
    return struct.pack("<Q", len(v)) + v.encode()


def _gguf(path: Path, arch="nemochonk", ctx=1_048_576) -> str:
    kvs = [_kv("general.architecture", 8, _str(arch)),
           _kv(f"{arch}.block_count", 4, struct.pack("<I", 40)),
           _kv(f"{arch}.context_length", 4, struct.pack("<I", ctx)),
           _kv(f"{arch}.expert_count", 4, struct.pack("<I", 512))]
    path.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, len(kvs)) + b"".join(kvs))
    return str(path)


def _checkout(root: Path, exes=("maya-nemochonk",)) -> Path:
    py = (".venv", "Scripts", "python.exe") if os.name == "nt" else (".venv", "bin", "python")
    rels = [("serve", "server.py"), py, ("tools", "nemochonk_extract_tokenizer.py")]
    rels += [("build", e + (".exe" if os.name == "nt" else "")) for e in exes]
    for rel in rels:
        f = root.joinpath(*rel)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
    return root


class _Base(unittest.TestCase):
    def setUp(self):
        sandbox_user_files(self)
        bridge._MAYA_META_CACHE.clear()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.data = self.tmp / "data"
        self.data.mkdir()
        self.drive = self.tmp / "drive"          # stands for D:\
        self.drive.mkdir()
        self.models = self.tmp / "models"
        self.models.mkdir()
        self.model = _gguf(self.models / "NemoChonk-Nano-95B-A7B-Preview-Maya-M-IQ3_S-00001-of-00002.gguf")
        for patcher in (patch.object(bridge.Path, "home", lambda: self.home),
                        bridge_patch("DATA", self.data),
                        bridge_patch("_drive_roots", lambda: [self.drive]),
                        patch.dict(os.environ, {"ACCURETTA_MAYA_DIR": ""})):
            patcher.start()
            self.addCleanup(patcher.stop)


class FindAndRouteTests(_Base):
    def test_a_checkout_on_a_data_drive_is_found(self):
        self.assertEqual(maya_find.find_maya_engine("nemochonk"), {})
        root = _checkout(self.drive / "project-maya")
        eng = maya_find.find_maya_engine("nemochonk")
        self.assertEqual(Path(eng["root"]), root)
        self.assertEqual(eng["family"], "nemochonk")
        self.assertTrue(eng["engine"].endswith(("maya-nemochonk.exe", "maya-nemochonk")))
        self.assertTrue(eng["tokenizer_tool"].endswith("nemochonk_extract_tokenizer.py"))

    def test_the_nano_engine_is_not_the_inkling_one(self):
        _checkout(self.drive / "project-maya")
        self.assertEqual(maya_find.find_maya_engine(), {})           # no maya-ik2 there
        both = _checkout(self.home / "maya", exes=("maya-ik2", "maya-nemochonk"))
        self.assertEqual(maya_find.find_maya_engine()["family"], "ik2")
        self.assertEqual(Path(maya_find.find_maya_engine("nemochonk")["root"]), both)
        self.assertEqual(maya_find.find_maya_engine("glm"), {})

    def test_every_nemochonk_file_goes_to_it_when_built(self):
        self.assertEqual(bridge._maya_engine_for(self.model), {})   # not built: llama.cpp's
        _checkout(self.drive / "project-maya")
        self.assertEqual(bridge._maya_engine_for(self.model)["family"], "nemochonk")
        other = _gguf(self.models / "Qwen4.gguf", arch="qwen4")
        self.assertEqual(bridge._maya_engine_for(other), {})
        self.assertFalse(bridge._maya_only_model(self.model))       # llama.cpp may still run it


class LaunchFlagsTests(unittest.TestCase):
    def test_one_24_gb_card(self):
        got = maya_mod.nemochonk_launch("m.gguf", 524288, "cuda", [{"total_gb": 24.0}], windows=True)
        self.assertEqual(got["args"], ["--backend", "cuda", "--model", "m.gguf", "--max-context", "524288",
                                       "--kv", "q8", "--drafting", "auto", "--reserve-gb", "1.75"])
        self.assertEqual(got["env"], {
            "MAYA_NC_BATCH_MAX": "4096",
            "MAYA_NC_SLOT_KEEP": "1",
            "MAYA_NC_SLOT_CAP": "4",
            "MAYA_NC_SLOT_MIB": "1536",
            "MAYA_NC_SLOT_FILE_MIB": "4096",
            "MAYA_Q4_SNAPSHOTS": "16",
            "MAYA_Q4_SNAPSHOT_MIB": "1024",
            "MAYA_NC_MTP_VRAM": "64",
            "MAYA_NC_MTP_RAM": "192",
        })
        got32 = maya_mod.nemochonk_launch("m.gguf", 262144, "cuda", [{"total_gb": 24.0}], windows=True, ram_gb=32.0)
        self.assertEqual(got32["env"]["MAYA_NC_SLOT_MIB"], "2560")

    def test_drafting_off_only_when_the_user_says_so(self):
        got = maya_mod.nemochonk_launch("m", 262144, "cuda", [{"total_gb": 24.0}], drafting_allowed=False)
        self.assertEqual(got["drafting"], "off")
        self.assertNotIn("MAYA_NC_MTP_VRAM", got["env"])

    def test_big_cards_draft(self):
        two = [{"total_gb": 32.0}, {"total_gb": 32.0}]
        got_two = maya_mod.nemochonk_launch("m", 262144, "cuda", two, windows=True)
        self.assertEqual(got_two["drafting"], "auto")
        self.assertNotIn("MAYA_NC_MTP_VRAM", got_two["env"])
        got_big = maya_mod.nemochonk_launch("m", 262144, "cuda", [{"total_gb": 96.0}])
        self.assertEqual(got_big["drafting"], "auto")
        self.assertNotIn("MAYA_NC_MTP_VRAM", got_big["env"])
        self.assertEqual(maya_mod.nemochonk_launch("m", 262144, "cuda", two, drafting_allowed=False)["drafting"],
                         "off")
        # CPU backend falls back to lookup (no GPU MTP).
        self.assertEqual(maya_mod.nemochonk_launch("m", 32768, "cpu", [], windows=True)["drafting"], "lookup")

    def test_cache_type_follows_the_context(self):
        args = maya_mod.nemochonk_launch("m", 65536, "cuda", [{"total_gb": 24.0}])["args"]
        self.assertEqual(args[args.index("--kv") + 1], "f16")
        args = maya_mod.nemochonk_launch("m", 131072, "cuda", [{"total_gb": 24.0}])["args"]
        self.assertEqual(args[args.index("--kv") + 1], "q8")

    def test_reserve_only_on_windows_with_a_gpu(self):
        self.assertNotIn("--reserve-gb", maya_mod.nemochonk_launch("m", 32768, "cuda", [], windows=False)["args"])
        self.assertNotIn("--reserve-gb", maya_mod.nemochonk_launch("m", 32768, "cpu", [], windows=True)["args"])

    def test_pictures(self):
        cpu = maya_mod.nemochonk_launch("m", 32768, "cuda", [], mmproj="p.gguf")["args"]
        self.assertEqual(cpu[cpu.index("--mmproj"):], ["--mmproj", "p.gguf", "--vision-cpu"])
        gpu = maya_mod.nemochonk_launch("m", 32768, "cuda", [], mmproj="p.gguf", vision_gpu=True)["args"]
        self.assertEqual(gpu[-2:], ["--mmproj", "p.gguf"])

    def test_backend_from_the_engines_own_list(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        exe = tmp / "maya-nemochonk.exe"
        exe.write_bytes(b"x")
        for out, want in (("cpu cuda\n", "cuda"), ("cpu hip\n", "hip"), ("cpu\n", "cpu"), ("", "cpu")):
            maya_mod._NEMOCHONK_BACKENDS_CACHE.clear()
            with patch("subprocess.run", return_value=type("R", (), {"stdout": out})()):
                self.assertEqual(maya_mod.nemochonk_backend(str(exe)), want, out)
        self.assertEqual(maya_mod.nemochonk_backend(str(tmp / "gone.exe")), "cpu")


class TuneTests(_Base):
    def tune(self, total, min_ctx=0):
        with bridge_patch("detect_vram_gb", lambda: {"total_gb": total, "gpus": [{"total_gb": total}]}):
            return _nemochonk_auto_tune(self.model, total, min_ctx=min_ctx)

    def test_context_by_card(self):
        self.assertEqual(self.tune(24.0)["num_ctx"], 262144)
        self.assertEqual(self.tune(16.0)["num_ctx"], 131072)
        self.assertEqual(self.tune(24.0)["engine"], "maya")

    def test_a_users_larger_context_wins_up_to_the_trained_one(self):
        self.assertEqual(self.tune(24.0, min_ctx=524288)["num_ctx"], 524288)
        self.assertEqual(self.tune(24.0, min_ctx=4_000_000)["num_ctx"], 1_048_576)
        self.assertEqual(self.tune(24.0, min_ctx=65536)["num_ctx"], 262144)

    def test_auto_tune_routes_nano_here(self):
        _checkout(self.drive / "project-maya")
        with bridge_patch("detect_vram_gb", lambda: {"total_gb": 24.0, "gpus": [{"total_gb": 24.0}]}):
            out = bridge.auto_tune(self.model, 24.0, min_ctx=524288)
        self.assertEqual((out["num_ctx"], out["engine"]), (524288, "maya"))


class TokenizerTests(_Base):
    def test_made_once_by_the_checkouts_own_tool(self):
        root = _checkout(self.drive / "project-maya")
        eng = maya_find.find_maya_engine("nemochonk")
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            out = Path(cmd[-1])
            out.mkdir(parents=True, exist_ok=True)
            for name in ("tokenizer.json", "chat_template.jinja", "vocab.json"):
                (out / name).write_text("{}", encoding="utf-8")
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        with patch.object(maya_sizing.subprocess, "run", side_effect=run):
            tok = maya_sizing._maya_tokenizer_dir(eng, self.model)
            again = maya_sizing._maya_tokenizer_dir(eng, self.model)
        self.assertEqual(tok, again)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1:], [str(root / "tools" / "nemochonk_extract_tokenizer.py"), self.model, tok])
        self.assertTrue(Path(tok).is_relative_to(self.data))


class LaunchTests(_Base):
    def test_starts_maya_nemochonk_with_the_measured_flags(self):
        root = _checkout(self.drive / "project-maya")
        bridge.save_json(bridge.SETTINGS_FILE, {"num_ctx": 524288, "mmproj_mode": "off"})
        captured = {}
        proc = bridge.LlamaProcess()

        def spawn(cmd, **kw):
            captured.update(kw, cmd=cmd)
            return {"ok": True}

        tok = self.tmp / "tok"
        with patch.object(proc, "_spawn_and_track", side_effect=spawn), \
                bridge_patch("_maya_tokenizer_dir", lambda eng, m, log=None: str(tok)), \
                bridge_patch("_maya_cuda_dirs", lambda eng: ["X:/cuda/bin/x64"]), \
                bridge_patch("nemochonk_backend", lambda exe, env=None: "cuda"), \
                bridge_patch("detect_vram_gb", lambda: {"total_gb": 24.0, "gpus": [{"total_gb": 24.0}]}), \
                bridge_patch("_system_ram_info", lambda: (32.0, 20.0)), \
                bridge_patch("find_llama_bin", lambda: ""):
            res = proc._start_impl(self.model, wait=False, port_override=59872)
        self.assertTrue(res["ok"], res)
        cfg = json.loads(Path(captured["cmd"][captured["cmd"].index("--config") + 1]).read_text(encoding="utf-8"))
        self.assertEqual(captured["engine"], "maya")
        self.assertEqual(Path(captured["cwd"]), root)
        self.assertTrue(cfg["exe"].endswith(("maya-nemochonk.exe", "maya-nemochonk")))
        self.assertEqual(cfg["args"], ["--backend", "cuda", "--model", self.model, "--max-context", "524288",
                                       "--kv", "q8", "--drafting", "auto"]
                         + (["--reserve-gb", "1.75"] if os.name == "nt" else []))
        self.assertEqual(cfg["env"], {
            "MAYA_NC_BATCH_MAX": "4096",
            "MAYA_NC_SLOT_KEEP": "1",
            "MAYA_NC_SLOT_CAP": "4",
            "MAYA_NC_SLOT_MIB": "2560",
            "MAYA_NC_SLOT_FILE_MIB": "4096",
            "MAYA_Q4_SNAPSHOTS": "16",
            "MAYA_Q4_SNAPSHOT_MIB": "1024",
            "MAYA_NC_MTP_VRAM": "64",
            "MAYA_NC_MTP_RAM": "192",
            "MAYA_NC_SLOT_FILE": str(self.data / "maya" / "nemochonk.ncslots"),
        })
        self.assertEqual(Path(cfg["chat_template"]), tok / "chat_template.jinja")
        self.assertEqual(cfg["installer"]["family"], "nemochonk")
        self.assertGreaterEqual(captured["wait_seconds"], 600)      # a 46 GB model loads for minutes
        self.assertTrue(captured["env"]["PATH"].startswith("X:/cuda/bin/x64" + os.pathsep))
        self.assertEqual(proc._maya_launch["family"], "nemochonk")


class CleanUnloadTests(unittest.TestCase):
    """stop() asks maya's server to unload before it ends the process tree."""

    def serve(self, answer):
        hits = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                hits.append(self.path)
                body = json.dumps(answer).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1], hits

    def proc(self, port):
        p = type("P", (), {})()
        p.poll = lambda: None
        p._accuretta_tree = True
        p._accuretta_port = port
        return p

    def test_unloaded_cleanly(self):
        port, hits = self.serve({"model": "m", "status": {"value": "unloaded"}})
        self.assertTrue(llama_process._maya_clean_unload(self.proc(port)))
        self.assertEqual(hits, ["/models/unload"])

    def test_a_busy_or_gone_server_falls_back_to_ending_the_tree(self):
        port, _ = self.serve({"status": {"value": "busy"}})
        self.assertFalse(llama_process._maya_clean_unload(self.proc(port)))
        self.assertFalse(llama_process._maya_clean_unload(self.proc(1)))          # nothing listening
        self.assertFalse(llama_process._maya_clean_unload(self.proc(0)))          # no port known

    def test_stop_unloads_before_ending_the_tree(self):
        order = []
        proc = bridge.LlamaProcess()
        p = self.proc(5)
        proc._proc, proc._engine = p, "maya"
        with bridge_patch("_maya_clean_unload", lambda pp: order.append("unload") or True), \
                bridge_patch("_terminate_process_tree", lambda pp, why: order.append("tree") or True):
            proc.stop()
        self.assertEqual(order, ["unload", "tree"])

    def test_prewarm_skips_maya_so_live_cache_is_not_evicted(self):
        import email.message
        import io
        from accuretta.server import http_handler

        sent = []
        called_post = []
        fake_llama = type("L", (), {"engine": lambda self: "maya"})()
        raw = json.dumps({"model": "NemoChonk-Nano"}).encode("utf-8")
        hdrs = email.message.Message()
        hdrs["Host"] = "127.0.0.1:8787"
        hdrs["Content-Length"] = str(len(raw))
        hdrs["Content-Type"] = "application/json"
        inst = object.__new__(http_handler.Handler)
        inst.command = "POST"
        inst.path = "/api/prewarm"
        inst.client_address = ("127.0.0.1", 0)
        inst.headers = hdrs
        inst.rfile = io.BytesIO(raw)
        inst._request_ok = lambda: True
        inst._send_json = lambda code, payload: sent.append((code, payload))
        with patch.object(http_handler, "_llama", fake_llama), \
                patch.object(http_handler, "llama_post", lambda *a, **kw: called_post.append(a)):
            inst.do_POST()
        self.assertEqual(called_post, [])
        self.assertEqual(sent, [(200, {"ok": True, "model": "NemoChonk-Nano", "skipped": "maya"})])


if __name__ == "__main__":
    unittest.main()
