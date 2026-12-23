"""A DFlash/DSpark draft proposes its whole trained block each step.

llama-server's --spec-draft-n-max defaults to 3, so without the flag a 16-token
block draft (Muse Glimmer 1.5's) or an 8-token one (Qwen3.8-27B DFlash2) only
ever proposed 3 tokens. The launch now passes block_size - 1, read from the
draft file, unless the user set the flag themselves.
"""
import socket
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from _sandbox import sandbox_user_files


def _gguf(path: Path, arch: str, block_size=None) -> str:
    """A header-only GGUF with the architecture and, if given, {arch}.block_size (uint32)."""
    kvs = [("general.architecture", 8, arch)]
    if block_size is not None:
        kvs.append((f"{arch}.block_size", 4, block_size))
    out = bytearray(b"GGUF") + struct.pack("<IQQ", 3, 0, len(kvs))
    for key, vtype, val in kvs:
        out += struct.pack("<Q", len(key)) + key.encode() + struct.pack("<I", vtype)
        if vtype == 8:
            out += struct.pack("<Q", len(val)) + val.encode()
        else:
            out += struct.pack("<I", val)
    path.write_bytes(bytes(out))
    return str(path)


class BlockLenTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: [p.unlink() for p in self.dir.iterdir()] and None)

    def test_block_size_minus_the_anchor(self):
        self.assertEqual(bridge.spec_draft_block_len(_gguf(self.dir / "a.gguf", "dflash", 16)), 15)
        self.assertEqual(bridge.spec_draft_block_len(_gguf(self.dir / "b.gguf", "dspark", 8)), 7)

    def test_unknown_when_the_file_does_not_say(self):
        self.assertEqual(bridge.spec_draft_block_len(_gguf(self.dir / "c.gguf", "dflash")), 0)
        self.assertEqual(bridge.spec_draft_block_len(str(self.dir / "missing.gguf")), 0)
        self.assertEqual(bridge.spec_draft_block_len(_gguf(self.dir / "d.gguf", "dflash", 1)), 0)


class DflashLaunchTests(unittest.TestCase):
    def setUp(self):
        sandbox_user_files(self)
        self.dir = Path(tempfile.mkdtemp())

    def launch_cmd(self, block_size, extra="", caps=None, strategy="dflash"):
        model = self.dir / "Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf"
        model.write_bytes(b"GGUF")
        draft = _gguf(self.dir / "dflash-Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf", "dflash", block_size)
        bridge.save_json(bridge.SETTINGS_FILE, {
            "spec_strategy": strategy, "spec_draft_model": draft, "mmproj_mode": "off",
            "num_ctx": 131072, "llama_extra_args": extra})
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
             bridge_patch("llama_caps", return_value={"dflash": True, **(caps or {})}), \
             bridge_patch("inspect_model", return_value={"architecture": "muse-glimmer", "size_gb": 14.6}), \
             bridge_patch("spec_draft_match", return_value={"matched": True, "reasons": [], "draft": {"ok": True}}), \
             bridge_patch("wait_for_llama", return_value=False), \
             patch.object(bridge._child_job, "assign", lambda p: None), \
             patch.object(bridge.subprocess, "Popen", side_effect=lambda cmd, **kw: seen.append(cmd) or Dead()), \
             patch.object(proc, "_start_log_reader", lambda p: None), \
             patch.object(proc, "_ensure_watchdog", lambda: None):
            proc._start_impl(model_path=str(model), wait=True, wait_seconds=1, port_override=port)
        return seen[0] if seen else []

    def test_the_whole_block_is_drafted(self):
        cmd = self.launch_cmd(16)
        self.assertEqual(cmd[cmd.index("--spec-type") + 1], "draft-dflash")
        self.assertEqual(cmd[cmd.index("--spec-draft-n-max") + 1], "15")

    def test_a_draft_without_a_block_size_keeps_llama_cpps_default(self):
        cmd = self.launch_cmd(None)
        self.assertIn("--spec-draft-model", cmd)
        self.assertNotIn("--spec-draft-n-max", cmd)

    def test_the_users_own_length_wins(self):
        cmd = self.launch_cmd(16, extra="--spec-draft-n-max 6")
        self.assertEqual(cmd.count("--spec-draft-n-max"), 1)
        self.assertEqual(cmd[cmd.index("--spec-draft-n-max") + 1], "6")

    def test_copying_runs_before_the_draft_network(self):
        cmd = self.launch_cmd(16, caps={"ngram_mod": True})
        self.assertEqual(cmd[cmd.index("--spec-type") + 1], "ngram-mod,draft-dflash")
        self.assertEqual(cmd[cmd.index("--spec-ngram-mod-n-max") + 1], "64")
        self.assertEqual(cmd[cmd.index("--spec-draft-n-max") + 1], "15")    # still the whole block

    def test_drafts_are_sampled_where_the_build_can(self):
        cmd = self.launch_cmd(16, caps={"draft_sampling": True})
        self.assertEqual(cmd[cmd.index("--spec-draft-sampling") + 1], "probabilistic")
        cmd = self.launch_cmd(16, caps={"draft_sampling": True}, extra="--spec-draft-sampling greedy")
        self.assertEqual(cmd.count("--spec-draft-sampling"), 1)
        self.assertEqual(cmd[cmd.index("--spec-draft-sampling") + 1], "greedy")

    def test_a_models_own_drafter_samples_too(self):
        new = {"ngram_mod": True, "draft_mtp": True, "draft_sampling": True}
        cmd = self.launch_cmd(16, caps=new, strategy="draft-mtp")
        self.assertEqual(cmd[cmd.index("--spec-type") + 1], "draft-mtp,ngram-mod")
        self.assertEqual(cmd[cmd.index("--spec-draft-sampling") + 1], "probabilistic")
        for strategy in ("ngram-mod", "off"):                   # nothing to sample from
            self.assertNotIn("--spec-draft-sampling", self.launch_cmd(16, caps=new, strategy=strategy))

    def test_an_older_build_gets_no_flag_it_does_not_know(self):
        cmd = self.launch_cmd(16)
        self.assertEqual(cmd[cmd.index("--spec-type") + 1], "draft-dflash")
        self.assertFalse([a for a in cmd if a.startswith(("--spec-ngram", "--spec-draft-sampling"))])


if __name__ == "__main__":
    unittest.main()
