"""The vision projector runs on the CPU when the build supports it.

Measured on a 4090 with Qwen3.8-27B-UD-Q4_K_M at 100,352 ctx and the F16
mmproj: --no-mmproj-offload freed 1,136 MiB of VRAM (~30k more context) for
~7 s more per ~900-token screenshot; text decode stayed at 77-80 tok/s.
The tuner must only reserve projector VRAM when it actually lands on the GPU.
"""
import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
from _patching import bridge_patch

_DEFAULTS = bridge.llama_caps("")


def _caps(cpu: bool):
    return lambda *_a, **_k: {**_DEFAULTS, "no_mmproj_offload": cpu}


class CapsProbeTests(unittest.TestCase):
    def caps_for(self, help_text):
        done = subprocess.CompletedProcess(["llama-server", "--help"], 0, stdout=help_text, stderr="")
        bridge._LLAMA_CAPS_CACHE.clear()
        try:
            with patch.object(bridge.subprocess, "run", return_value=done):
                return bridge.llama_caps("fake-llama-server.exe")
        finally:
            bridge._LLAMA_CAPS_CACHE.clear()

    def test_flag_in_help_turns_it_on(self):
        caps = self.caps_for("--mmproj-offload, --no-mmproj-offload   whether to enable GPU offloading\n")
        self.assertTrue(caps["no_mmproj_offload"])
        self.assertTrue(bridge._mmproj_on_cpu(caps))

    def test_old_build_keeps_projector_on_gpu(self):
        caps = self.caps_for("-mm,   --mmproj FILE   path to a multimodal projector file\n")
        self.assertFalse(caps["no_mmproj_offload"])
        self.assertFalse(bridge._mmproj_on_cpu(caps))

    def test_unprobed_defaults_fail_closed(self):
        self.assertFalse(bridge._mmproj_on_cpu(_DEFAULTS))
        self.assertFalse(bridge._mmproj_on_cpu({}))


class TunerReserveTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        # Removed after each test: on Windows (NTFS) a truncated file is not
        # sparse, so every run left 0.9 GB per test in %TEMP% (86 GB by 2026-12-18).
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self.mmproj = tmp / "mmproj-F16.gguf"
        with open(self.mmproj, "wb") as fh:
            fh.truncate(900 * 1024 * 1024)       # ~0.9 GB, like the real F16 file

    def _tune(self, cpu: bool, **kw):
        prof = {"size_gb": 15.4, "is_moe": False, "block_count": 64, "quant": "Q4_K_M",
                "metadata_source": "headers"}
        with bridge_patch("_resolve_mmproj_for_tune", return_value=str(self.mmproj)), \
                bridge_patch("llama_caps", side_effect=_caps(cpu)):
            return bridge.auto_tune("m.gguf", 24.0, profile=prof, **kw)

    def test_cpu_projector_reserves_no_vram(self):
        on_cpu, on_gpu = self._tune(cpu=True), self._tune(cpu=False)
        self.assertIn("runs on the CPU", on_cpu["notes"])
        self.assertNotIn("MB reserved (mmproj", on_cpu["notes"])
        self.assertIn("vision projector: 900 MB reserved", on_gpu["notes"])
        self.assertGreaterEqual(on_cpu["num_ctx"], on_gpu["num_ctx"])

    def test_the_tune_records_what_the_projector_costs(self):
        self.assertEqual(self._tune(cpu=True)["vision_gpu_mb"], 0)
        self.assertEqual(self._tune(cpu=False)["vision_gpu_mb"], 900)

    def test_a_context_proven_under_another_projector_place_is_not_honored(self):
        """A context proven (or raised) with the projector off the GPU proves
        nothing once it is on the GPU: honoring it is the spill."""
        cpu_fit = self._tune(cpu=True)["num_ctx"]
        gpu_fit = self._tune(cpu=False)["num_ctx"]
        self.assertGreater(cpu_fit, gpu_fit)
        sized_off_gpu = {"num_ctx": cpu_fit, "proven_ctx": cpu_fit, "n_cpu_moe": 0,
                         "vision_gpu_mb": 0, "vision_sized": True}
        for proven in (sized_off_gpu, {"num_ctx": cpu_fit, "proven_ctx": cpu_fit}):
            with self.subTest(proven=proven):
                moved = self._tune(cpu=False, min_ctx=cpu_fit, proven_cfg=proven)
                self.assertEqual(moved["num_ctx"], gpu_fit)
                self.assertNotIn("honored proven ctx", moved["notes"])
        # An unrelated re-tune (same placement) stays grow-only from the proof.
        kept = self._tune(cpu=False, min_ctx=cpu_fit,
                          proven_cfg=dict(sized_off_gpu, vision_gpu_mb=900))
        self.assertEqual(kept["num_ctx"], cpu_fit)
        self.assertIn("honored proven ctx", kept["notes"])
        kept = self._tune(cpu=True, min_ctx=cpu_fit, proven_cfg=sized_off_gpu)
        self.assertIn("honored proven ctx", kept["notes"])


class VisionGpuMbTests(unittest.TestCase):
    """The one answer the tuner and the load-time check share."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)   # (not sparse on NTFS: see above)
        self.mmproj = tmp / "mmproj-F16.gguf"
        with open(self.mmproj, "wb") as fh:
            fh.truncate(858 * 1024 * 1024)

    def _mb(self, settings, cpu_capable=True, path=None):
        with bridge_patch("_resolve_mmproj_for_tune",
                          return_value=str(self.mmproj) if path is None else path), \
                bridge_patch("llama_caps", side_effect=_caps(cpu_capable)):
            return bridge._vision_gpu_mb("m.gguf", settings)

    def test_on_the_gpu_it_costs_its_file(self):
        self.assertAlmostEqual(self._mb({"mmproj_device": "gpu"}), 858.0)

    def test_on_the_cpu_it_costs_nothing(self):
        self.assertEqual(self._mb({"mmproj_device": "cpu"}), 0.0)

    def test_a_build_that_cant_move_it_keeps_it_on_the_gpu(self):
        self.assertAlmostEqual(self._mb({"mmproj_device": "cpu"}, cpu_capable=False), 858.0)

    def test_no_projector_costs_nothing(self):
        self.assertEqual(self._mb({"mmproj_device": "gpu"}, path=""), 0.0)


class ProjectorMovedRetuneTests(unittest.TestCase):
    """2026-12-18: Qwen4 tuned to 387k with the projector on the CPU, then the
    projector moved to the GPU: llama.cpp moved part of the model to the CPU
    (reading 5,300 -> 3,700 tok/s). A load must shorten the context by what the
    projector costs, and change nothing else the user saved."""

    MODEL = "m.gguf"

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.store = tmp / "models_config.json"
        self.settings = tmp / "settings.json"
        for name, path in (("MODELS_CONFIG_FILE", self.store), ("SETTINGS_FILE", self.settings)):
            p = bridge_patch(name, path)
            p.start()
            self.addCleanup(p.stop)
        self.calls = []
        # What a fresh fit gives at each projector price (the real Qwen4 numbers:
        # 371,712 with nothing on the GPU, 311,296 with the 858 MB projector).
        self.fits = {0: 371712, 858: 311296}
        self.places = {0: 0, 858: 0}

        def fake_tune(model_path, vram, profile=None, min_ctx=0, proven_cfg=None,
                      vision_gpu_mb=None, **kw):
            self.calls.append({"min_ctx": min_ctx, "proven_cfg": proven_cfg,
                               "vision_gpu_mb": vision_gpu_mb})
            mb = int(round(vision_gpu_mb or 0))
            return {"num_ctx": self.fits[mb], "n_cpu_moe": self.places[mb], "num_gpu": 99,
                    "n_ubatch": 0, "num_batch": 2048, "kv_cache_type": "q8_0",
                    "spec_draft_n_max": 2, "vision_gpu_mb": mb, "notes": "fit",
                    "does_not_fit": getattr(self, "no_fit", False)}

        for name, kw in (("auto_tune", {"side_effect": fake_tune}),
                         ("_tune_budget_gb", {"return_value": 24.0}),
                         ("inspect_model", {"return_value": {}}),
                         ("broadcast_event", {"return_value": None})):
            p = bridge_patch(name, **kw)
            p.start()
            self.addCleanup(p.stop)

    def _write(self, cfg, settings=None):
        self.store.write_text(json.dumps({self.MODEL: cfg}), encoding="utf-8")
        self.settings.write_text(json.dumps(settings or {
            "num_ctx": cfg.get("num_ctx"), "n_ubatch": 512, "spec_draft_n_max": 3,
            "n_cpu_moe": 0}), encoding="utf-8")

    def _load(self, now_mb):
        with bridge_patch("_vision_gpu_mb", return_value=now_mb):
            changed = bridge._retune_if_projector_moved(self.MODEL)
        return (changed, bridge.load_json(self.settings, {}),
                bridge.load_json(self.store, {})[self.MODEL])

    def _saved(self, ctx=387072, **extra):
        return {"num_ctx": ctx, "n_cpu_moe": 0, "n_ubatch": 512, "spec_draft_n_max": 3,
                "proven_ctx": ctx, "booted_at": 1, **extra}

    def test_projector_on_the_gpu_shortens_only_the_context(self):
        self._write(self._saved())
        changed, live, saved = self._load(858.0)
        self.assertTrue(changed)
        self.assertEqual([c["vision_gpu_mb"] for c in self.calls], [0.0, 858.0])
        self.assertTrue(all(c["min_ctx"] == 0 and c["proven_cfg"] == {} for c in self.calls))
        # 387,072 minus what the projector costs in context (371,712 - 311,296).
        self.assertEqual((live["num_ctx"], saved["num_ctx"]), (326656, 326656))
        # Everything else stays as the user had it.
        self.assertEqual((live["n_ubatch"], saved["n_ubatch"]), (512, 512))
        self.assertEqual((live["spec_draft_n_max"], saved["spec_draft_n_max"]), (3, 3))
        self.assertEqual(saved["vision_gpu_mb"], 858)
        self.assertEqual(saved["vision_ctx_from"], 387072)
        self.assertNotIn("proven_ctx", saved)

    def test_projector_back_on_the_cpu_restores_the_exact_context(self):
        self._write(self._saved(326656, vision_gpu_mb=858, vision_ctx_from=387072))
        changed, live, saved = self._load(0.0)
        self.assertTrue(changed)
        self.assertEqual(self.calls, [], "the way back needs no tune")
        self.assertEqual((live["num_ctx"], saved["num_ctx"]), (387072, 387072))
        self.assertEqual((live["n_ubatch"], saved["vision_gpu_mb"]), (512, 0))
        self.assertNotIn("vision_ctx_from", saved)

    def test_projector_off_the_gpu_without_a_memory_gives_the_room_back(self):
        self._write(self._saved(311296, vision_gpu_mb=858))
        changed, live, _ = self._load(0.0)
        self.assertTrue(changed)
        self.assertEqual(live["num_ctx"], 311296 + 60416)

    def test_a_placement_change_takes_the_new_fit_whole(self):
        self.places[858] = 4                    # the projector price moves experts
        self._write(self._saved())
        changed, live, saved = self._load(858.0)
        self.assertTrue(changed)
        self.assertEqual((live["num_ctx"], live["n_cpu_moe"]), (311296, 4))
        self.assertNotIn("vision_ctx_from", saved)

    def test_unchanged_projector_keeps_the_saved_tune(self):
        for had, now in ((858, 858.0), (0, 0.0), (None, 0.0), (858, 900.0)):
            with self.subTest(had=had, now=now):
                cfg = {"num_ctx": 387072}
                if had is not None:
                    # Written by a fit, so it states what the context was sized for.
                    cfg.update(vision_gpu_mb=had, vision_sized=True)
                self._write(cfg)
                changed, live, saved = self._load(now)
                self.assertFalse(changed)
                self.assertEqual(saved["num_ctx"], 387072)
        self.assertEqual(self.calls, [])

    def test_auto_tune_on_load_off_is_respected(self):
        self._write({"num_ctx": 387072}, {"auto_tune_on_load": False})
        changed, _, saved = self._load(858.0)
        self.assertFalse(changed)
        self.assertEqual((saved["num_ctx"], self.calls), (387072, []))

    def test_a_plan_that_cant_load_is_never_applied(self):
        self._write(self._saved())
        self.no_fit = True
        changed, _, saved = self._load(858.0)
        self.assertFalse(changed)
        self.assertEqual(saved["num_ctx"], 387072)

    def test_a_skipped_refit_says_why(self):
        self._write(self._saved())
        self.no_fit = True
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self._load(858.0)
        self.assertIn("vision projector", err.getvalue())
        self.assertIn("does not fit", err.getvalue())

    def test_a_save_carrying_the_context_keeps_the_moved_signal(self):
        """The stamp trap (2026-12-18): a settings save that carries num_ctx
        (a touched context field, an applied suggestion) after the projector
        moved to the GPU re-stamped the GPU price onto the old 387k, so every
        later load saw nothing to do and the spill stayed."""
        self._write(self._saved(vision_gpu_mb=0, vision_sized=True),
                    {"model_path": self.MODEL, "num_ctx": 387072, "n_ubatch": 512,
                     "spec_draft_n_max": 3, "n_cpu_moe": 0})
        with bridge_patch("_vision_gpu_mb", return_value=858.0):
            bridge.update_settings({"num_ctx": 387072, "mmproj_device": "gpu"})
        changed, live, saved = self._load(858.0)
        self.assertTrue(changed)
        self.assertEqual((live["num_ctx"], saved["num_ctx"]), (326656, 326656))

    def test_a_record_from_before_the_fix_is_checked_against_both_fits(self):
        # A GPU price stamped onto the CPU-sized 387k by an old save: the saved
        # context sits by the fit without the projector, so it gets shortened.
        self._write(self._saved(vision_gpu_mb=858))
        changed, live, saved = self._load(858.0)
        self.assertTrue(changed)
        self.assertEqual((live["num_ctx"], saved["num_ctx"]), (326656, 326656))
        self.assertTrue(saved["vision_sized"])

    def test_an_old_record_already_sized_for_the_gpu_is_not_shaved_twice(self):
        for cfg in (self._saved(311296, vision_gpu_mb=858),   # an old fresh tune's stamp
                    self._saved(311296)):                       # tuned before records existed
            with self.subTest(cfg=cfg):
                self._write(cfg)
                changed, live, saved = self._load(858.0)
                self.assertFalse(changed)
                self.assertEqual((live["num_ctx"], saved["num_ctx"]), (311296, 311296))
                self.assertEqual((saved["vision_gpu_mb"], saved.get("vision_sized")), (858, True))
        # Confirmed once, the next load costs nothing.
        self.calls.clear()
        self.assertFalse(self._load(858.0)[0])
        self.assertEqual(self.calls, [])

    def test_saving_a_context_records_the_projector_it_was_sized_for(self):
        # Spec (2026-12-18): the record is the projector price the saved
        # context was SIZED for, so only a fit writes it. A save that merely
        # carries num_ctx (and here runs under another projector price) must
        # leave it, or the next load can't see that the projector moved.
        self._write({"num_ctx": 326656, "vision_gpu_mb": 858, "vision_sized": True,
                     "vision_ctx_from": 387072})
        with bridge_patch("_vision_gpu_mb", return_value=0.0):
            # A projector switch alone leaves the record.
            bridge._save_model_config(self.MODEL, {"mmproj_mode": "auto"})
            ent = bridge.load_json(self.store, {})[self.MODEL]
            self.assertEqual((ent["vision_gpu_mb"], ent["vision_ctx_from"]), (858, 387072))
            # A hand-set context keeps the record and replaces the way-back memory.
            bridge._save_model_config(self.MODEL, {"num_ctx": 300000})
            ent = bridge.load_json(self.store, {})[self.MODEL]
            self.assertEqual((ent["vision_gpu_mb"], ent["vision_sized"]), (858, True))
            self.assertNotIn("vision_ctx_from", ent)
        # A fit records the price it was sized with.
        bridge._save_model_config(self.MODEL, {"num_ctx": 311296, "vision_gpu_mb": 0})
        ent = bridge.load_json(self.store, {})[self.MODEL]
        self.assertEqual((ent["vision_gpu_mb"], ent["vision_sized"]), (0, True))


class SwitchDropsManualProjectorTests(unittest.TestCase):
    """A switch to a model with no projector choice of its own turns a manual
    projector off (http_handler /api/models/load), but only AFTER the load-time
    re-fit ran. The re-fit priced the previous model's projector, so the new
    model booted with a context shortened for a projector it never loaded."""

    def setUp(self):
        import http.client
        import re
        import threading
        from tests._sandbox import sandbox_user_files
        sandbox_user_files(self)
        store = Path(tempfile.mkdtemp()) / "models_config.json"
        p = bridge_patch("MODELS_CONFIG_FILE", store)
        p.start()
        self.addCleanup(p.stop)
        folder = Path(tempfile.mkdtemp())
        self.target = str(folder / "target.gguf")
        Path(self.target).write_bytes(b"GGUF")
        # Sized with no projector on the GPU, and no projector choice of its own.
        store.write_text(json.dumps({self.target: {
            "num_ctx": 387072, "n_cpu_moe": 0, "n_ubatch": 512,
            "vision_gpu_mb": 0, "vision_sized": True}}), encoding="utf-8")
        bridge.save_json(bridge.SETTINGS_FILE, {
            "model_path": str(folder / "previous.gguf"), "model": "previous",
            "num_ctx": 65536, "mmproj_mode": "manual", "mmproj_auto": False,
            "mmproj_path": str(folder / "mmproj-previous.gguf"), "mmproj_device": "gpu"})

        def price(model_path, settings=None):
            s = settings if isinstance(settings, dict) else bridge.get_settings()
            return 858.0 if s.get("mmproj_mode") == "manual" else 0.0

        fits = {0: 371712, 858: 311296}

        def fake_tune(model_path, vram, profile=None, min_ctx=0, proven_cfg=None,
                      vision_gpu_mb=None, **kw):
            return {"num_ctx": fits[int(round(vision_gpu_mb or 0))], "n_cpu_moe": 0,
                    "num_gpu": 99, "vision_gpu_mb": int(round(vision_gpu_mb or 0))}

        class FakeLlama:
            def engine(self):
                return "llama.cpp"

            def loaded_model(self):
                return ""

            def is_running(self):
                return True

            def start(self, target, wait_seconds=120):
                return {"ok": True, "ready": True}

        for name, value in (("_vision_gpu_mb", price), ("auto_tune", fake_tune),
                            ("_tune_budget_gb", lambda *a, **k: 24.0),
                            ("inspect_model", lambda *a, **k: {}),
                            ("broadcast_event", lambda *a, **k: None),
                            ("_start_vision_fallback_if_needed", lambda *a, **k: None),
                            ("_warmup_tool_grammar", lambda *a, **k: None),
                            ("_llama", FakeLlama())):
            p = bridge_patch(name, value)
            p.start()
            self.addCleanup(p.stop)

        class QuietHandler(bridge.Handler):
            def log_message(self, *args):
                pass

        self.http = http.client
        self.server = bridge.AccurettaHTTPServer(("127.0.0.1", 0), QuietHandler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join, 1)
        self.addCleanup(self.server.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request("GET", "/")
            page = conn.getresponse().read()
        finally:
            conn.close()
        self.token = re.search(rb'name="accuretta-request-token" content="([^"]+)"', page)[1].decode()

    def test_the_context_matches_the_projector_that_actually_loads(self):
        conn = self.http.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            conn.request("POST", "/api/models/load", json.dumps({"path": self.target}),
                         {"X-Accuretta-Token": self.token, "Content-Type": "application/json"})
            self.assertEqual(conn.getresponse().status, 200)
        finally:
            conn.close()
        s = bridge.get_settings()
        self.assertEqual(s["mmproj_mode"], "off")
        saved = bridge.load_json(bridge.MODELS_CONFIG_FILE, {})[self.target]
        self.assertEqual((s["num_ctx"], saved["num_ctx"]), (387072, 387072))
        self.assertEqual(saved["vision_gpu_mb"], 0)


class StartupRefitTests(unittest.TestCase):
    def test_startup_refits_before_it_boots_the_saved_model(self):
        # Startup boots the saved settings directly (no load-time tune), so it
        # must run the projector re-fit before the spawn.
        src = (Path(__file__).resolve().parent.parent / "accuretta" / "server" / "startup.py"
               ).read_text(encoding="utf-8")
        refit = src.index("_retune_if_projector_moved(last_model)")
        self.assertLess(refit, src.index("_llama.start(last_model"))


if __name__ == "__main__":
    unittest.main()
