"""The tuner spreads a Qwen4-style model over VRAM, RAM and disk.

Qwen4's 11.5 GB n-gram table (per_layer_token_embd) never goes on the GPU.
llama.cpp can keep it in RAM or leave it on disk and read the 16 rows each
token needs from the file (--lazy-mode). The tuner gives RAM to expert layers
first (they buy context and speed), keeps the table in RAM when RAM holds both,
reads it from disk otherwise, and keeps it in RAM whenever the drive is too
slow for row reads. A model trained for more than 256k gets its trained length
as the context ceiling. None of this changes the weights or their precision.
"""
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from _sandbox import sandbox_user_files

A = "qwen4exp"
KEYS = {f"{A}.ssm.conv_kernel": 4, f"{A}.full_attention_interval": 4,
        f"{A}.attention.indexer.key_length": 128,
        f"{A}.attention.compress_ratios": [0, 0, 0, 4] * 10 + [4],
        f"{A}.ple.layers": [1], f"{A}.ple.head_vocab_sizes": [10000019] * 16,
        f"{A}.expert_shared_feed_forward_length": 512}
QWEN4 = {"size_gb": 24.7, "file_gb": 36.2, "ple_gb": 11.52, "ple_file": "m-00002-of-00002.gguf",
         "is_moe": True, "block_count": 41, "metadata_source": "gguf", "architecture": A,
         "head_count_kv": 2, "key_length": 256, "value_length": 256, "embedding_length": 2048,
         "expert_count": 256, "expert_used_count": 8, "expert_feed_forward_length": 512,
         "context_length": 1048576, "nextn_predict_layers": 0, "has_mtp": False, "keys": KEYS,
         "quant": "Q4_K_XL", "name": "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"}
# The same model trained for 256k and without a table: the old ceiling stands.
PLAIN = {**QWEN4, "ple_gb": 0.0, "ple_file": "", "file_gb": 24.7, "context_length": 262144,
         "keys": {k: v for k, v in KEYS.items() if ".ple." not in k}}
PER_LAYER_MIB = 24.7 * 1024 * 0.97 / 41          # the tuner's expert layer size at a 3% dense share


def tune(profile=QWEN4, *, iops=60000.0, ram=(64.0, 48.0), free_gb=22.9, floor=36, lazy_cap=True):
    """auto_tune on a 4090-like card with a fake llama-fit-params."""
    def fake_fit(model_path, ctx, *, ngl, n_cpu_moe, kv_k, kv_v, ubatch, batch, flash):
        kv = bridge._kv_total_bytes(profile, kv_k, ctx, kv_v) / 2 ** 20
        weights = profile["size_gb"] * 1024 - n_cpu_moe * PER_LAYER_MIB
        return {"devices": {"CUDA0": weights + kv + 1500}, "ctx": {"CUDA0": kv},
                "compute": {"CUDA0": 1500}, "host": 0.0}

    settings = {**bridge.DEFAULT_SETTINGS, "min_decode_tok_s": floor}
    gpu = [{"name": "RTX 4090", "total_gb": 24.0, "free_gb": free_gb, "bw_gbps": 1008.0,
            "bw_src": "4090"}]
    caps = {**bridge.llama_caps(""), "lazy_mode": lazy_cap, "probed": True}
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
         bridge_patch("storage_read_iops", lambda p: iops):
        return bridge.auto_tune("m.gguf", free_gb, profile=dict(profile), proven_cfg={})


class PlacementTests(unittest.TestCase):
    def setUp(self):
        sandbox_user_files(self)

    def test_full_trained_context_when_memory_and_speed_allow(self):
        r = tune()
        self.assertEqual(r["num_ctx"], 1048576)
        self.assertGreaterEqual(r["predicted_tok_s"], 36)
        self.assertFalse(r.get("does_not_fit"))
        # 48 GB free holds the offloaded experts and the table: no disk reads.
        self.assertEqual(r["ple_mode"], "resident")
        self.assertIn("kept in system RAM", " ".join(r["summary"]))

    def test_short_ram_goes_to_experts_and_the_table_is_read_from_disk(self):
        r = tune(ram=(32.0, 24.0))
        self.assertEqual(r["ple_mode"], "lazy")
        self.assertEqual(r["num_ctx"], 1048576)
        self.assertGreater(r["n_cpu_moe"], 0)
        # The offloaded experts alone fill what the RAM cap allows the table.
        ram_cap_mb = (24.0 - 1.0) * 1024 * 0.9
        self.assertGreater(r["n_cpu_moe"] * PER_LAYER_MIB + 11.52 * 1024, ram_cap_mb)
        self.assertIn("read from disk as needed", " ".join(r["summary"]))
        self.assertIn("first read of a long prompt", r["notes"])

    def test_disk_reads_count_in_the_speed_estimate(self):
        fast, slow = tune(ram=(32.0, 24.0)), tune(ram=(32.0, 24.0), iops=6000.0)
        self.assertEqual((fast["ple_mode"], slow["ple_mode"]), ("lazy", "lazy"))
        self.assertLess(slow["predicted_tok_s"], fast["predicted_tok_s"])

    def test_a_slow_drive_keeps_the_table_in_ram(self):
        r = tune(iops=150.0)
        self.assertEqual(r["ple_mode"], "resident")
        self.assertIn("too slow to read it per token", r["notes"])
        self.assertGreaterEqual(r["predicted_tok_s"], 36)

    def test_slow_drive_and_short_ram_still_runs_and_says_why(self):
        r = tune(iops=150.0, ram=(32.0, 14.0))
        self.assertEqual(r["ple_mode"], "lazy")             # RAM can't hold it beside the weights
        self.assertFalse(r.get("does_not_fit"))
        self.assertIn("an SSD would fix that", " ".join(r["summary"]))

    def test_a_build_without_the_flag_counts_the_table_in_ram(self):
        r = tune(lazy_cap=False)
        self.assertEqual(r["ple_mode"], "")
        self.assertIn("can't be told to read it from disk", r["notes"])

    def test_no_mtp_drafting_with_expert_layers_in_ram(self):
        # The real files carry one MTP head. With experts in RAM, drafting measured
        # 14 tok/s against 46-53 without, so the tuner leaves it off.
        r = tune({**QWEN4, "has_mtp": True, "nextn_predict_layers": 1}, ram=(32.0, 24.0))
        self.assertGreater(r["n_cpu_moe"], 0)
        self.assertEqual(r["spec_strategy"], "off")
        self.assertEqual(r["spec_draft_n_max"], 0)
        self.assertNotIn("MTP drafting", " ".join(r["summary"]))
        self.assertGreaterEqual(r["predicted_tok_s"], 36)

    def test_models_without_a_table_are_unchanged(self):
        r = tune(PLAIN)
        self.assertEqual(r["ple_mode"], "")
        self.assertNotIn("lookup table", " ".join(r["summary"]))
        self.assertNotIn("per-layer table", r["notes"])


class CeilingTests(unittest.TestCase):
    def setUp(self):
        sandbox_user_files(self)

    def test_models_trained_for_256k_keep_the_old_ceiling(self):
        r = tune(PLAIN, free_gb=47.0, ram=(128.0, 120.0))
        self.assertEqual(r["num_ctx"], 262144)

    def test_a_longer_trained_model_reaches_its_own_length_and_never_more(self):
        r = tune(free_gb=47.0, ram=(128.0, 120.0))
        self.assertEqual(r["num_ctx"], 1048576)
        self.assertEqual(r["n_cpu_moe"], 0)


class IndexerCacheTests(unittest.TestCase):
    def test_the_indexer_rows_are_counted(self):
        without = {**PLAIN, "keys": {k: v for k, v in PLAIN["keys"].items() if "indexer" not in k}}
        a = bridge._kv_total_bytes(PLAIN, "q8_0", 65536)
        b = bridge._kv_total_bytes(without, "q8_0", 65536)
        # 10 attention layers x (128 raw + 128 pooled) x q8_0 bytes per token.
        self.assertAlmostEqual((a - b) / 65536, 10 * 256 * 1.0625, delta=1)


class CapsAndLaunchTests(unittest.TestCase):
    def setUp(self):
        sandbox_user_files(self)

    def test_help_text_reports_lazy_mode(self):
        done = subprocess.CompletedProcess(["llama-server", "--help"], 0, stderr="", stdout=(
            "-lzm,  --lazy-mode MODE                on-demand reading of certain tensors\n"))
        bridge._LLAMA_CAPS_CACHE.clear()
        try:
            with patch.object(bridge.subprocess, "run", return_value=done):
                self.assertTrue(bridge.llama_caps("fake-llama-server.exe")["lazy_mode"])
        finally:
            bridge._LLAMA_CAPS_CACHE.clear()
        self.assertFalse(bridge.llama_caps("")["lazy_mode"])      # unprobed: fail closed

    def launch_cmd(self, ple_mode, profile, caps=None):
        bridge.save_json(bridge.SETTINGS_FILE, {"spec_strategy": "off", "mmproj_mode": "off",
                                                "num_ctx": 8192, "ple_mode": ple_mode})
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
        proc = bridge.LlamaProcess()
        with bridge_patch("find_llama_bin", return_value="llama-server.exe"), \
             bridge_patch("llama_caps", return_value=caps if caps is not None else {"lazy_mode": True}), \
             bridge_patch("inspect_model", return_value=dict(profile)), \
             bridge_patch("wait_for_llama", return_value=False), \
             patch.object(bridge._child_job, "assign", lambda p: None), \
             patch.object(bridge.subprocess, "Popen", side_effect=lambda cmd, **kw: seen.append(cmd) or Dead()), \
             patch.object(proc, "_start_log_reader", lambda p: None), \
             patch.object(proc, "_ensure_watchdog", lambda: None):
            proc._start_impl(model_path=str(model), wait=True, wait_seconds=1, port_override=port)
        return seen[0] if seen else []

    def test_the_tuners_choice_reaches_llama_cpp(self):
        cmd = self.launch_cmd("lazy", QWEN4)
        self.assertEqual(cmd[cmd.index("--lazy-mode") + 1], "on")
        cmd = self.launch_cmd("resident", QWEN4)
        self.assertEqual(cmd[cmd.index("--lazy-mode") + 1], "off")

    def test_no_flag_without_a_table_a_choice_or_a_build_that_knows_it(self):
        self.assertNotIn("--lazy-mode", self.launch_cmd("lazy", PLAIN))
        self.assertNotIn("--lazy-mode", self.launch_cmd("", QWEN4))
        self.assertNotIn("--lazy-mode", self.launch_cmd("lazy", QWEN4, caps={}))


if __name__ == "__main__":
    unittest.main()
