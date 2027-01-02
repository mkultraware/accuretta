"""An MoE with expert layers in system RAM reads prompts several times faster.

For a prompt, llama.cpp copies every RAM-held expert to the GPU once per
ubatch and computes there. Measured 2026-12-06 on an RTX 4090 (PCIe 4.0
x16, 32 GB RAM) with Qwen4-35B-A3B UD-Q4_K_M, 27 of 41 expert layers in RAM:

- ubatch 512 → 2048: prompts 999 → 2,776 tok/s, writing unchanged;
- unmapped experts (--load-mode none): 2,776 → 3,305 at 2048, 999 → 1,313 at
  512, and the first prompt after a load 340 → ~1,250;
- the MoE expert cache, ~40% slower with mapped experts, wrote faster
  unmapped: 67 → 87 tok/s with 2 GB; at 400k context, ubatch 2048 and a
  3 GB cache: 3,150 tok/s reading, 89-101 tok/s writing.

So the tuner picks ubatch 2048 for such a model, loads the experts unmapped
when free RAM holds them beside a reserve, sizes a cache from the card, and
gives what is left to context.
"""
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from accuretta.runtime.llama_vram_budget import LLAMA_PLAN_MARGIN_MIB
from _sandbox import sandbox_user_files
from test_qwen4_tune import PER_LAYER_MIB, QWEN4

# Qwen4's compute buffer grows with context x ubatch: 8,966 MiB at 612,352 x 4096.
QWEN4_COMPUTE = 8966.0 / (612352 * 4096)
# Inkling 2's (dense relative bias) grows far faster: 12.9 GB at 128k x 512.
INKLING_COMPUTE = 12.9 * 1024 / (131072 * 512)


def tune(profile=QWEN4, *, ram=(31.1, 26.0), free_gb=22.9, compute_k=QWEN4_COMPUTE, extra="",
         fit=True, caps_extra=None, min_ctx=0, proven=None, llama_free=None):
    """auto_tune on a 4090-like card; the fake llama-fit-params prices a
    compute buffer that grows with context x ubatch."""
    def fake_fit(model_path, ctx, *, ngl, n_cpu_moe, kv_k, kv_v, ubatch, batch, flash):
        if not fit:
            return None
        kv = bridge._kv_total_bytes(profile, kv_k, ctx, kv_v) / 2 ** 20
        weights = profile["size_gb"] * 1024 - n_cpu_moe * PER_LAYER_MIB
        compute = 600.0 + compute_k * ctx * ubatch
        return {"devices": {"CUDA0": weights + kv + compute}, "ctx": {"CUDA0": kv},
                "compute": {"CUDA0": compute}, "host": 0.0}

    settings = {**bridge.DEFAULT_SETTINGS, "min_decode_tok_s": 36, "llama_extra_args": extra}
    gpu = [{"name": "RTX 4090", "total_gb": 24.0, "free_gb": free_gb, "bw_gbps": 1008.0,
            "bw_src": "4090"}]
    caps = {**bridge.llama_caps(""), "lazy_mode": True, "moe_cache": True, "probed": True,
            **(caps_extra or {})}
    with bridge_patch("get_settings", lambda: settings), \
         bridge_patch("_fit_params_measure", fake_fit), \
         bridge_patch("_tune_gpus", lambda vram: gpu), \
         bridge_patch("_running_instance_mem_mb", lambda: (0.0, 0.0)), \
         bridge_patch("find_spec_draft_for", lambda p: {}), \
         bridge_patch("_system_ram_info", lambda: ram), \
         bridge_patch("_ram_bandwidth_gbps", lambda: 82.0), \
         bridge_patch("_typical_fill_tokens", lambda p: (32768, "test")), \
         bridge_patch("_decode_calibration", lambda p, f: (1.0, 0)), \
         bridge_patch("llama_caps", lambda *a: dict(caps)), \
         bridge_patch("storage_read_iops", lambda p: 60000.0), \
         bridge_patch("llama_usable_mib", lambda d: (llama_free - LLAMA_PLAN_MARGIN_MIB) if llama_free else None):
        return bridge.auto_tune("m.gguf", free_gb, profile=dict(profile), min_ctx=min_ctx,
                                proven_cfg=dict(proven or {}))


class PinRuleTests(unittest.TestCase):
    def test_unmapped_when_free_ram_holds_the_experts_beside_a_reserve(self):
        # 32 GB of RAM: ~14.5 GB of experts, ~25 GB free of 31 GB.
        self.assertTrue(bridge._pin_expert_offload(14.5, 25.0, 31.1))
        self.assertFalse(bridge._pin_expert_offload(14.5, 20.0, 31.1))   # 6.2 GB reserve not met
        self.assertFalse(bridge._pin_expert_offload(0.0, 25.0, 31.1))
        self.assertFalse(bridge._pin_expert_offload(14.5, 0.0, 31.1))

    def test_the_reserve_is_a_fifth_of_ram_on_big_machines(self):
        self.assertTrue(bridge._pin_expert_offload(80.0, 106.0, 128.0))    # 25.6 GB reserve
        self.assertFalse(bridge._pin_expert_offload(80.0, 105.0, 128.0))
        self.assertTrue(bridge._pin_expert_offload(10.0, 16.0))            # total unknown: 6 GB

    def test_large_offload_loads_unmapped_when_ram_allows(self):
        new = {"load_mode": True, "no_mmap": False}
        self.assertEqual(bridge._no_mmap_flags(new, -1, 27, cpu_share_gb=14.5, ram_free_gb=25.0,
                                               ram_total_gb=31.1, pin_large=True),
                         ["--load-mode", "none"])
        self.assertEqual(bridge._no_mmap_flags(new, -1, 27, cpu_share_gb=14.5, ram_free_gb=19.0,
                                               ram_total_gb=31.1, pin_large=True), [])
        self.assertEqual(bridge._no_mmap_flags(new, -1, 27, cpu_share_gb=14.5, ram_free_gb=25.0,
                                               ram_total_gb=31.1, pin_large=True,
                                               extra_args="--mmap"), [])

    def test_other_models_keep_the_old_unmap_rule(self):
        # Without pin_large (every model but Qwen4) a large share stays mapped,
        # and a small one still unmaps, as before.
        new = {"load_mode": True, "no_mmap": False}
        self.assertEqual(bridge._no_mmap_flags(new, -1, 27, cpu_share_gb=14.5, ram_free_gb=25.0,
                                               ram_total_gb=31.1), [])
        self.assertEqual(bridge._no_mmap_flags(new, -1, 4, cpu_share_gb=3.0, ram_free_gb=25.0,
                                               ram_total_gb=31.1), ["--load-mode", "none"])


class TunerTests(unittest.TestCase):
    def setUp(self):
        sandbox_user_files(self)

    def test_experts_in_ram_get_a_big_ubatch_and_a_cache(self):
        r = tune()
        self.assertGreater(r["n_cpu_moe"], 0)
        self.assertEqual(r["n_ubatch"], 2048)
        self.assertEqual(r["num_batch"], 2048)
        self.assertEqual(r["moe_cache_mib"], 3072)            # 24 GB card x 128 MiB
        self.assertFalse(r.get("does_not_fit"))
        self.assertIn("MoE expert cache: 3072 MiB", r["notes"])

    def test_the_cache_and_batch_come_out_of_context(self):
        plain = tune(caps_extra={"moe_cache": False})
        self.assertEqual(plain["moe_cache_mib"], 0)
        cached = tune()
        self.assertLess(cached["num_ctx"], plain["num_ctx"])
        self.assertEqual(plain["n_ubatch"], 2048)

    def test_no_cache_when_ram_cannot_hold_the_experts_unmapped(self):
        r = tune(ram=(31.1, 18.0))
        self.assertEqual(r["moe_cache_mib"], 0)
        self.assertEqual(r["n_ubatch"], 2048)                  # reading still gains mapped
        self.assertIn("MoE expert cache: off", r["notes"])

    def test_a_compute_buffer_that_eats_context_halves_the_ubatch(self):
        # Inkling-like: context x ubatch dominates, so each halving roughly
        # doubles the context; the old bar applies below 512.
        r = tune(compute_k=INKLING_COMPUTE)
        self.assertLess(r["n_ubatch"], 512)

    def test_qwen4s_compute_buffer_keeps_2048(self):
        r = tune()
        self.assertEqual(r["n_ubatch"], 2048)

    def test_a_cache_size_in_extra_args_is_the_users(self):
        r = tune(extra="--moe-cache-mib 1024")
        self.assertEqual(r["moe_cache_mib"], 1024)
        self.assertIn("from your extra llama-server args", r["notes"])

    def test_without_llama_cpps_estimate_the_safe_sizes_stand(self):
        r = tune(fit=False)
        self.assertEqual(r["n_ubatch"], 512)
        self.assertEqual(r["moe_cache_mib"], 0)

    def test_other_moe_models_keep_the_old_rules(self):
        # The new batch/cache/MTP rules are for Qwen4 only.
        other = {**QWEN4, "architecture": "qwen35moe"}
        r = tune(other)
        self.assertGreater(r["n_cpu_moe"], 0)
        self.assertEqual(r["n_ubatch"], 512)
        self.assertEqual(r["moe_cache_mib"], 0)
        self.assertNotIn("MoE expert cache", r["notes"])

    def test_full_gpu_models_are_unchanged(self):
        small = {**QWEN4, "size_gb": 12.0, "ple_gb": 0.0, "ple_file": "", "file_gb": 12.0,
                 "context_length": 131072,
                 "keys": {k: v for k, v in QWEN4["keys"].items() if ".ple." not in k}}
        r = tune(small)
        self.assertEqual(r["n_cpu_moe"], 0)
        self.assertEqual(r["moe_cache_mib"], 0)
        self.assertNotEqual(r["n_ubatch"], 512)


class WholeOnGpuTests(unittest.TestCase):
    """A Qwen4 file that holds 256k whole on the GPU keeps every expert there.

    The ladder takes the longest context over the speed floor, even by moving
    expert layers to RAM: the 3.5-bit GSQ-RCO IQ3_S got 656k with 31 of 41 in
    RAM. Whole on the GPU it read 8,150-8,460 tok/s and wrote ~150 (with MTP +
    n-gram drafts: code 244, edits 560) on an RTX 4090, against ~3,100
    and 90-100 for Q4_K_M with experts in RAM. Qwen4 only, on purpose; the
    user picks the file, the tuner fits it."""
    # Sizes as inspect_model reads the real files (main file + per-layer table).
    IQ3S = {**QWEN4, "size_gb": 15.47, "file_gb": 26.2, "ple_gb": 10.73, "quant": "IQ3_S"}
    Q4KM = {**QWEN4, "size_gb": 22.04, "file_gb": 32.77, "ple_gb": 10.73, "quant": "Q4_K_M"}

    def setUp(self):
        sandbox_user_files(self)

    def test_a_qwen4_file_that_fits_whole_stays_on_the_gpu(self):
        r = tune(self.IQ3S)
        self.assertEqual(r["n_cpu_moe"], 0)
        self.assertGreater(r["num_ctx"], 262144)            # the exact fit grows past the probe
        self.assertEqual(r["moe_cache_mib"], 0)
        self.assertEqual(r["num_thread"], 0)
        self.assertEqual(r["quant_downshift"], "")
        self.assertFalse(r.get("does_not_fit"))
        self.assertIn("whole model on the GPU: at 262,144 tokens", r["notes"])
        self.assertIn("expert layers in RAM", r["notes"])  # names the plan it replaced

    def test_a_qwen4_file_too_big_for_256k_whole_keeps_its_offload(self):
        r = tune(self.Q4KM)
        self.assertGreater(r["n_cpu_moe"], 0)
        self.assertEqual(r["n_ubatch"], 2048)
        self.assertGreater(r["num_ctx"], 262144)
        self.assertIn("would need", r["notes"])

    def test_other_moe_models_keep_the_ladder(self):
        r = tune({**self.IQ3S, "architecture": "qwen35moe"})
        self.assertGreater(r["n_cpu_moe"], 0)
        self.assertNotIn("whole model on the GPU", r["notes"])

    def test_without_llama_cpps_estimate_nothing_changes(self):
        r = tune(self.IQ3S, fit=False)
        self.assertGreater(r["n_cpu_moe"], 0)
        self.assertNotIn("whole model on the GPU", r["notes"])

    def test_a_saved_context_is_never_cut(self):
        # Grow-only: the whole-GPU plan is checked at the saved context, and a
        # saved context it can't hold keeps the offload that reaches it.
        fits = tune(self.IQ3S, min_ctx=300000)
        self.assertEqual(fits["n_cpu_moe"], 0)
        self.assertGreaterEqual(fits["num_ctx"], 300000)
        big = tune(self.IQ3S, min_ctx=600000)
        self.assertGreater(big["n_cpu_moe"], 0)
        self.assertGreaterEqual(big["num_ctx"], 600000)
        self.assertIn("whole model on the GPU: 600,000 tokens would need", big["notes"])

    def test_a_file_that_fits_whole_only_at_ubatch_512_keeps_it(self):
        # Qwen4's compute buffer grows with context x ubatch: at the auto ubatch
        # the whole plan is over, at 512 it fits. It used to move expert layers
        # to RAM; now the plan stays whole and carries the 512 to the launch.
        r = tune(self.IQ3S, free_gb=20.6)
        self.assertEqual(r["n_cpu_moe"], 0)
        self.assertEqual(r["n_ubatch"], 512)
        self.assertIn("fits on the GPU only at this ubatch", r["notes"])

    def test_llama_cpps_own_limit_caps_the_plan(self):
        # llama.cpp checks a launch against its own free figure (on Windows a
        # fixed budget, unlike nvidia-smi's): a plan past it gets part of the
        # model moved to the CPU at every start (138 -> 3.6 tok/s, 2026-12-11).
        plain = tune(self.IQ3S, free_gb=22.9)
        capped = tune(self.IQ3S, free_gb=22.9, llama_free=21600)
        self.assertEqual(capped["n_cpu_moe"], 0)
        self.assertLess(capped["num_ctx"], plain["num_ctx"])
        self.assertIn(f"of {21600 - LLAMA_PLAN_MARGIN_MIB:,} MiB usable", capped["notes"])
        # A figure above what nvidia-smi allows changes nothing.
        loose = tune(self.IQ3S, free_gb=22.9, llama_free=30000)
        self.assertEqual(loose["num_ctx"], plain["num_ctx"])

    def test_a_model_already_whole_on_the_gpu_is_not_moved_to_ram(self):
        # Its saved context sits just past what fits whole: the owner turned
        # down the offload that keeps it (2026-12-09). It stays whole at the
        # longest context that fits.
        r = tune(self.IQ3S, min_ctx=600000, proven={"n_cpu_moe": 0})
        self.assertEqual(r["n_cpu_moe"], 0)
        self.assertGreater(r["num_ctx"], 262144)
        self.assertLess(r["num_ctx"], 600000)
        self.assertIn("stays there at the longest context that fits", r["notes"])

    def test_mtp_is_priced_like_llama_server_allocates_it(self):
        # Measured on a 4090: the draft's f16 cache holds the indexer too (one
        # of ten attention layers of the main cache) and its compute buffer is
        # half the main one. Priced on top, Qwen4 only.
        mtp = {**self.IQ3S, "has_mtp": True, "nextn_predict_layers": 1}
        q4 = tune(mtp, free_gb=23.4)
        other = tune({**mtp, "architecture": "qwen35moe"}, free_gb=23.4)
        self.assertEqual(q4["n_cpu_moe"], 0)
        self.assertEqual(q4["spec_strategy"], "draft-mtp")
        self.assertNotIn("whole model on the GPU", other["notes"])   # other archs untouched

    def test_mtp_is_priced_into_the_whole_gpu_plan(self):
        plain = tune(self.IQ3S, free_gb=23.4)
        mtp = tune({**self.IQ3S, "has_mtp": True, "nextn_predict_layers": 1}, free_gb=23.4)
        self.assertEqual(mtp["n_cpu_moe"], 0)
        self.assertEqual(mtp["spec_strategy"], "draft-mtp")   # MTP pays off with no experts in RAM
        self.assertLess(mtp["num_ctx"], plain["num_ctx"])     # its heads and drafts cost context


class SharedDraftComputeTests(unittest.TestCase):
    """From llama.cpp b13338 (#34202) a draft runs in its target's compute
    buffers. Qwen4 IQ3_S + MTP at 361,472 ctx on a 4090 (2026-12-17): the
    draft took 1,774 MiB on b13171 and 1,402 on b13417, and the tuner kept
    pricing the old figure, so the freed memory never became context."""

    def setUp(self):
        sandbox_user_files(self)

    def test_the_shared_buffer_becomes_context(self):
        mtp = {**WholeOnGpuTests.IQ3S, "has_mtp": True, "nextn_predict_layers": 1}
        old = tune(mtp, free_gb=23.4)
        new = tune(mtp, free_gb=23.4, caps_extra={"draft_shares_compute": True})
        plain = tune(WholeOnGpuTests.IQ3S, free_gb=23.4)
        self.assertEqual(new["n_cpu_moe"], 0)
        self.assertEqual(new["spec_strategy"], "draft-mtp")
        self.assertGreater(new["num_ctx"], old["num_ctx"])
        self.assertLess(new["num_ctx"], plain["num_ctx"])     # heads and draft cache still cost
        self.assertIn("shares it", new["notes"])
        self.assertNotIn("shares it", old["notes"])

    def caps_for(self, build):
        import subprocess
        done = subprocess.CompletedProcess(["llama-server", "--help"], 0,
                                           stdout="--spec-type draft-mtp\n", stderr="")
        bridge._LLAMA_CAPS_CACHE.clear()
        try:
            with patch.object(bridge.subprocess, "run", return_value=done), \
                 patch("accuretta.runtime.llama_update.llama_build_number", return_value=build):
                return bridge.llama_caps("fake-llama-server.exe")
        finally:
            bridge._LLAMA_CAPS_CACHE.clear()

    def test_the_build_number_says_whether_drafts_share(self):
        self.assertTrue(self.caps_for(13338)["draft_shares_compute"])
        self.assertTrue(self.caps_for(13417)["draft_shares_compute"])
        self.assertFalse(self.caps_for(13337)["draft_shares_compute"])
        self.assertFalse(self.caps_for(0)["draft_shares_compute"])      # unknown build: old price
        self.assertFalse(bridge.llama_caps("")["draft_shares_compute"])


class LaunchTests(unittest.TestCase):
    def setUp(self):
        sandbox_user_files(self)

    def launch_cmd(self, ram, extra="", arch=None):
        bridge.save_json(bridge.SETTINGS_FILE, {
            "spec_strategy": "off", "mmproj_mode": "off", "num_ctx": 409600, "ple_mode": "lazy",
            "n_cpu_moe": 27, "num_batch": 2048, "n_ubatch": 2048, "moe_cache_mib": 3072,
            "llama_extra_args": extra})
        model = Path(tempfile.mkdtemp()) / "Qwen4-35B-A3B-Q4_K_M-00001-of-00002.gguf"
        model.write_bytes(b"GGUF")
        seen = []

        class Dead:
            pid, returncode, stdout = 4242, 1, None

            def poll(self):
                return 1

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        caps = {"lazy_mode": True, "n_cpu_moe": True, "moe_cache": True, "load_mode": True}
        proc = bridge.LlamaProcess()
        with bridge_patch("find_llama_bin", return_value="llama-server.exe"), \
             bridge_patch("llama_caps", return_value=caps), \
             bridge_patch("inspect_model", return_value={
                 **QWEN4, "size_gb": 22.0, **({"architecture": arch} if arch else {})}), \
             bridge_patch("_system_ram_info", return_value=ram), \
             bridge_patch("wait_for_llama", return_value=False), \
             patch.object(bridge._child_job, "assign", lambda p: None), \
             patch.object(bridge.subprocess, "Popen", side_effect=lambda cmd, **kw: seen.append(cmd) or Dead()), \
             patch.object(proc, "_start_log_reader", lambda p: None), \
             patch.object(proc, "_ensure_watchdog", lambda: None):
            proc._start_impl(model_path=str(model), wait=True, wait_seconds=1, port_override=port)
        return seen[0] if seen else []

    def test_unmapped_launch_gets_the_cache(self):
        cmd = self.launch_cmd((31.1, 25.0))
        self.assertEqual(cmd[cmd.index("--load-mode") + 1], "none")
        self.assertEqual(cmd[cmd.index("--moe-cache-mib") + 1], "3072")
        self.assertEqual(cmd[cmd.index("-ub") + 1], "2048")

    def test_mapped_launch_skips_the_cache(self):
        cmd = self.launch_cmd((31.1, 15.0))
        self.assertNotIn("--load-mode", cmd)
        self.assertNotIn("--moe-cache-mib", cmd)

    def test_other_models_launch_as_before(self):
        # Not Qwen4: the large offload stays mapped and a saved cache size is
        # passed on as it always was.
        cmd = self.launch_cmd((31.1, 25.0), arch="qwen35moe")
        self.assertNotIn("--load-mode", cmd)
        self.assertEqual(cmd[cmd.index("--moe-cache-mib") + 1], "3072")

    def test_users_cache_flag_replaces_ours(self):
        cmd = self.launch_cmd((31.1, 25.0), extra="--moe-cache-mib 1024")
        self.assertEqual(cmd.count("--moe-cache-mib"), 1)
        self.assertEqual(cmd[cmd.index("--moe-cache-mib") + 1], "1024")


class SharedLayerAndDisplayMarginTests(unittest.TestCase):
    """Deduplicated/shared-weight MoE models occupy less VRAM than their file
    size, and non-uniform skipped layers need binary search rather than linear
    division when pulling excess experts back onto the GPU. MoE-cached runs on
    display GPUs also keep an extra 320 MiB fallback margin when llama.cpp's own
    free budget is not available."""

    DEDUP = {**QWEN4, "size_gb": 22.42, "file_gb": 33.15, "ple_gb": 10.73,
             "block_count": 49, "quant": "IQ4_XS",
             "name": "Agnes-3.1-Flash-NumaroQ-IQ4_XS-00001-of-00002.gguf"}

    def setUp(self):
        sandbox_user_files(self)

    def _run_dedup(self, *, dedup_saved_mib=3433.0, skipped_range=(16, 24),
                   floor=70, free_gb=22.9, ram=(31.1, 25.0), llama_free=None,
                   caps_extra=None):
        """Simulate a shared-layer model where layers in `skipped_range` cost 0 MiB."""
        base_w = self.DEDUP["size_gb"] * 1024 - dedup_saved_mib
        layer_mib = 408.0

        def fake_fit(model_path, ctx, *, ngl, n_cpu_moe, kv_k, kv_v, ubatch, batch, flash):
            kv = bridge._kv_total_bytes(self.DEDUP, kv_k, ctx, kv_v) / 2 ** 20
            real_off = sum(1 for il in range(min(n_cpu_moe, 49))
                           if not (skipped_range[0] <= il < skipped_range[1]))
            weights = max(1500.0, base_w - real_off * layer_mib)
            compute = 600.0 + QWEN4_COMPUTE * ctx * ubatch
            return {"devices": {"CUDA0": weights + kv + compute}, "ctx": {"CUDA0": kv},
                    "compute": {"CUDA0": compute}, "host": 0.0}

        settings = {**bridge.DEFAULT_SETTINGS, "min_decode_tok_s": floor}
        gpu = [{"name": "RTX 4090", "total_gb": 24.0, "free_gb": free_gb,
                "bw_gbps": 1008.0, "bw_src": "4090"}]
        caps = {**bridge.llama_caps(""), "lazy_mode": True, "moe_cache": True,
                "probed": True, **(caps_extra or {})}
        with bridge_patch("get_settings", lambda: settings), \
             bridge_patch("_fit_params_measure", fake_fit), \
             bridge_patch("_tune_gpus", lambda vram: gpu), \
             bridge_patch("_running_instance_mem_mb", lambda: (0.0, 0.0)), \
             bridge_patch("find_spec_draft_for", lambda p: {}), \
             bridge_patch("_system_ram_info", lambda: ram), \
             bridge_patch("_ram_bandwidth_gbps", lambda: 82.0), \
             bridge_patch("_typical_fill_tokens", lambda p: (32768, "test")), \
             bridge_patch("_decode_calibration", lambda p, f: (1.0, 0)), \
             bridge_patch("llama_caps", lambda *a: dict(caps)), \
             bridge_patch("storage_read_iops", lambda p: 60000.0), \
             bridge_patch("llama_usable_mib",
                          lambda d: (llama_free - LLAMA_PLAN_MARGIN_MIB) if llama_free else None):
            return bridge.auto_tune("agnes.gguf", free_gb, profile=dict(self.DEDUP),
                                    min_ctx=0, proven_cfg={})

    def test_measured_dedup_weights_cut_cpu_moe_offload(self):
        stock = self._run_dedup(dedup_saved_mib=0.0, skipped_range=(0, 0), floor=70)
        dedup = self._run_dedup(dedup_saved_mib=3433.0, skipped_range=(16, 24), floor=70)
        self.assertLess(dedup["n_cpu_moe"], stock["n_cpu_moe"])
        self.assertIn("measured GPU weights (llama-fit-params)", dedup["notes"])
        self.assertNotIn("measured GPU weights (llama-fit-params)", stock["notes"])

    def test_binary_search_pullback_crosses_skipped_layers(self):
        # Layers 16..23 are skipped (0 MiB each). Even when exact-fit settles
        # tightly, binary search strips all 0-cost skipped layers from n_cpu_moe
        # (21 -> 16), and with spare VRAM at 256k it pulls below 16 too.
        tight = self._run_dedup(dedup_saved_mib=3433.0, skipped_range=(16, 24), floor=70)
        self.assertEqual(tight["n_cpu_moe"], 16)
        self.assertEqual(tight["quant_downshift"], "")
        self.assertGreaterEqual(tight["num_ctx"], 262144)

        roomy = self._run_dedup(dedup_saved_mib=3433.0, skipped_range=(16, 24), floor=90)
        self.assertLess(roomy["n_cpu_moe"], 16)
        self.assertEqual(roomy["quant_downshift"], "")
        self.assertGreaterEqual(roomy["num_ctx"], 262144)

    def test_display_gpu_keeps_extra_margin_when_moe_cache_is_active_without_llama_usable(self):
        # Without llama_usable_mib (Vulkan/Linux/first boot), a cached MoE plan
        # subtracts an extra 320 MiB on device 0 (640 MiB + user GPU reserve).
        cached = tune()
        plain = tune(caps_extra={"moe_cache": False})
        expected_plain = int(round(22.9 * 1024 - 320.0 - 0.25 * 1024))
        expected_cached = int(round(22.9 * 1024 - 640.0 - 0.25 * 1024))
        self.assertIn(f"of {expected_plain:,} MiB usable", plain["notes"])
        self.assertIn(f"of {expected_cached:,} MiB usable", cached["notes"])


if __name__ == "__main__":
    unittest.main()
