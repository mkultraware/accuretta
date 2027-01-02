"""Accuretta's chat-saving fix for llama.cpp, swapped into app-downloaded builds.

Official llama.cpp copies a chat's memory into ordinary RAM when it saves a slot;
on 2026-12-13 a save on an RTX 4090 that already logged driver errors ended in a
blue screen. ggml-org/llama.cpp#34590 copies through a pinned buffer instead.
Until llama.cpp ships it, .github/workflows/llama-fix.yml builds llama.dll with
the change for each new release and the app swaps it into the builds it
downloaded itself: only over the exact official file, staged in the background,
swapped right before llama-server starts, and put back when it doesn't start.
"""
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from _source import frontend_source
from accuretta.runtime import llama_fix as lf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "llama-fix"))
import llama_fix_job as job  # noqa: E402

OFFICIAL = b"MZ official llama.dll b13171"
FIXED = b"MZ accuretta llama.dll b13171 with the pinned save"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@unittest.skipUnless(os.name == "nt", "the swap is for Windows builds")
class FixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.releases = self.tmp / "bin" / "llama" / "releases"
        p = patch.object(lf, "MANAGED_LLAMA_DIR", self.releases)
        p.start()
        self.addCleanup(p.stop)
        self.pub = self.tmp / "published"
        self.pub.mkdir()
        e = patch.dict(os.environ, {"ACCURETTA_LLAMA_FIX_DIR": str(self.pub)})
        e.start()
        self.addCleanup(e.stop)
        lf._STATUS.clear()
        self.addCleanup(lf._STATUS.clear)

    def build(self, tag="b13171", kind="cuda", dll=OFFICIAL) -> str:
        folder = self.releases / tag / kind
        folder.mkdir(parents=True)
        (folder / "llama-server.exe").write_bytes(b"MZ server")
        (folder / "llama.dll").write_bytes(dll)
        return str(folder / "llama-server.exe")

    def publish(self, build=13171, fixed=FIXED, official=(OFFICIAL,), fixed_from=0, zipped=None,
                patches=None):
        name = f"llama-fix-b{build}-win-x64.zip"
        with zipfile.ZipFile(self.pub / name, "w") as z:
            z.writestr("llama.dll", zipped if zipped is not None else fixed)
        entry = {
            "tag": f"b{build}", "asset": name, "fixed_sha256": _sha(fixed),
            "official_sha256": [_sha(o) for o in official],
        }
        if patches is not None:
            entry["patches"] = list(patches)
        status = {"version": 1, "fixed_upstream_from": fixed_from, "builds": {str(build): entry}}
        (self.pub / "status.json").write_text(json.dumps(status), encoding="utf-8")

    def test_only_builds_the_app_downloaded_across_windows_backends(self):
        self.publish()
        elsewhere = self.tmp / "my-llama" / "llama-server.exe"
        elsewhere.parent.mkdir()
        elsewhere.write_bytes(b"MZ")
        (elsewhere.parent / "llama.dll").write_bytes(OFFICIAL)
        self.assertEqual(lf.fix_state(str(elsewhere), fetch=True), "")
        self.assertFalse(lf.stage(str(elsewhere)))
        for kind in ("cuda", "vulkan", "cpu"):
            self.assertEqual(lf.fix_state(self.build(kind=kind), fetch=True), "available")

    def test_stage_then_swap_keeps_the_official_file(self):
        self.publish(patches=["pinned-state-save", "qwen4exp-shared-layers"])
        server = self.build()
        folder = Path(server).parent
        self.assertEqual(lf.fix_state(server, fetch=True), "available")
        self.assertTrue(lf.stage(server))
        self.assertEqual((folder / "llama.dll").read_bytes(), OFFICIAL, "staging must not touch the live file")
        self.assertEqual(lf.fix_state(server), "staged")
        logged = []
        self.assertTrue(lf.swap_in(server, log=logged.append))
        self.assertEqual((folder / "llama.dll").read_bytes(), FIXED)
        self.assertEqual((folder / "llama.dll.official").read_bytes(), OFFICIAL)
        self.assertIn("ggml-org/llama.cpp#34590", logged[0])
        self.assertIn("shared-layer deduplication", logged[0])
        self.assertEqual(lf.fix_state(server), "applied")
        self.assertFalse(lf.swap_in(server), "nothing left to swap")

    def test_upgrading_an_already_patched_build_keeps_original_official_backup(self):
        self.publish(fixed=FIXED, patches=["pinned-state-save"])
        server = self.build()
        folder = Path(server).parent
        self.assertTrue(lf.stage(server))
        self.assertTrue(lf.swap_in(server))
        self.assertEqual((folder / "llama.dll").read_bytes(), FIXED)
        self.assertEqual((folder / "llama.dll.official").read_bytes(), OFFICIAL)

        fixed_v2 = b"MZ accuretta llama.dll b13171 with pinned save + qwen4exp dedup"
        self.publish(fixed=fixed_v2, patches=["pinned-state-save", "qwen4exp-shared-layers"])
        lf._STATUS.clear()
        self.assertEqual(lf.fix_state(server, fetch=True), "available")
        self.assertTrue(lf.stage(server))
        self.assertEqual(lf.fix_state(server), "staged")
        self.assertTrue(lf.swap_in(server))
        self.assertEqual((folder / "llama.dll").read_bytes(), fixed_v2)
        self.assertEqual((folder / "llama.dll.official").read_bytes(), OFFICIAL)
        self.assertEqual(lf.fix_state(server), "applied")
        self.assertTrue(lf.undo(server, "start-up failed"))
        self.assertEqual((folder / "llama.dll").read_bytes(), OFFICIAL)

    def test_a_build_the_user_changed_is_left_alone(self):
        self.publish()
        server = self.build(dll=b"MZ someone's own llama.dll")
        self.assertEqual(lf.fix_state(server, fetch=True), "unknown")
        self.assertFalse(lf.stage(server))
        self.assertEqual((Path(server).parent / "llama.dll").read_bytes(), b"MZ someone's own llama.dll")

    def test_a_download_that_does_not_match_its_checksum_is_refused(self):
        self.publish(zipped=b"MZ tampered")
        server = self.build()
        self.assertFalse(lf.stage(server))
        self.assertFalse((Path(server).parent / lf.STAGED).exists())

    def test_staged_file_changed_on_disk_is_not_swapped(self):
        self.publish()
        server = self.build()
        self.assertTrue(lf.stage(server))
        (Path(server).parent / lf.STAGED).write_bytes(b"MZ changed after staging")
        self.assertFalse(lf.swap_in(server))
        self.assertEqual((Path(server).parent / "llama.dll").read_bytes(), OFFICIAL)

    def test_undo_puts_the_official_file_back_for_good(self):
        self.publish()
        server = self.build()
        folder = Path(server).parent
        lf.stage(server)
        lf.swap_in(server)
        self.assertTrue(lf.undo(server, "llama-server exited (code 3)"))
        self.assertEqual((folder / "llama.dll").read_bytes(), OFFICIAL)
        self.assertEqual(lf.fix_state(server, fetch=True), "failed")
        self.assertFalse(lf.stage(server))
        self.assertFalse(lf.swap_in(server))

    def test_nothing_is_swapped_once_llama_cpp_has_the_change(self):
        self.publish(fixed_from=13171)
        server = self.build()
        self.assertEqual(lf.fix_state(server, fetch=True), "not_needed")
        self.assertFalse(lf.stage(server))

    def test_a_build_with_no_published_fix_yet(self):
        self.publish(build=13170)
        server = self.build()
        self.assertEqual(lf.fix_state(server, fetch=True), "unknown")
        self.assertFalse(lf.stage(server))


class WiringTests(unittest.TestCase):
    def test_swap_happens_right_before_llama_server_starts_and_is_undone_on_exit(self):
        src = (ROOT / "accuretta" / "runtime" / "llama_process.py").read_text(encoding="utf-8")
        spawn = src[src.index("def _spawn_and_track("):]
        self.assertLess(spawn.index("llama_fix.swap_in("), spawn.index("subprocess.Popen("))
        self.assertIn('if engine == "llama":', spawn[:spawn.index("llama_fix.swap_in(")])
        fail = spawn[spawn.index("if p.poll() is not None:"):]
        self.assertIn("if fix_swapped:", fail)
        self.assertIn("llama_fix.undo(", fail)

    def test_downloads_and_start_up_stage_the_fix(self):
        dl = (ROOT / "accuretta" / "runtime" / "llama_download.py").read_text(encoding="utf-8")
        fetch = dl[dl.index("def fetch_llama_release("):dl.index("def download_and_extract_llama(")]
        self.assertIn("llama_fix.stage(", fetch)
        boot = (ROOT / "accuretta" / "server" / "startup.py").read_text(encoding="utf-8")
        self.assertIn("llama_fix.stage_in_background(", boot)

    def test_settings_shows_when_the_fix_is_in_use(self):
        js = frontend_source()
        self.assertIn('st.fix === "applied"', js)
        self.assertIn(" · patched", js)


class JobTests(unittest.TestCase):
    """tools/llama-fix/llama_fix_job.py runs on GitHub's machines; its decisions are
    checked here with GitHub's answers stubbed."""

    def releases(self, tag="b13180"):
        return [{"tag_name": tag, "draft": False, "assets": [
            {"name": f"llama-{tag}-bin-win-cpu-x64.zip"},
            {"name": f"llama-{tag}-bin-win-cuda-12.4-x64.zip"}]}]

    def run_plan(self, status, pr, compare=None):
        def api(path, ok404=False):
            if path.startswith(f"repos/{job.UPSTREAM}/releases?"):
                return self.releases()
            if path == f"repos/{job.UPSTREAM}/pulls/{job.UPSTREAM_PR}":
                return pr
            if "/compare/" in path:
                return compare or {}
            raise AssertionError(path)
        out = {}
        with patch.object(job, "_api", api), patch.object(job, "_load_status", lambda: status), \
                patch.object(job, "_output", lambda **kw: out.update(kw)):
            job.plan()
        return out

    def test_builds_a_new_release(self):
        out = self.run_plan({"builds": {}}, {"merged": False})
        self.assertEqual((out["action"], out["tag"], out["build"]), ("build", "b13180", 13180))
        self.assertEqual(out["patches"], "pinned-state-save,qwen4exp-shared-layers")

    def test_skips_only_when_already_built_with_same_patches(self):
        cur_sha = job._patches_sha256(list(job.PATCHES))
        self.assertEqual(
            self.run_plan({"builds": {"13180": {"patches_sha256": cur_sha}}}, {"merged": False})["action"],
            "skip",
        )
        # An older single-patch build for the same tag gets rebuilt with the new patch set.
        self.assertEqual(
            self.run_plan({"builds": {"13180": {"patches_sha256": "old"}}}, {"merged": False})["action"],
            "build",
        )

    def test_drops_merged_patch_while_building_remaining_patches(self):
        merged = {"merged": True, "merge_commit_sha": "abc"}
        out = self.run_plan({"builds": {}}, merged, {"status": "ahead"})
        self.assertEqual(out["action"], "build")
        self.assertEqual(out["patches"], "qwen4exp-shared-layers")
        self.assertEqual(out["newly_fixed"], "pinned-state-save=13180")
        behind = self.run_plan({"builds": {}}, merged, {"status": "behind"})
        self.assertEqual(behind["patches"], "pinned-state-save,qwen4exp-shared-layers")

    def test_records_mark_fixed_only_when_every_patch_is_upstream(self):
        single_patch = (job.PATCHES[0],)
        merged = {"merged": True, "merge_commit_sha": "abc"}
        with patch.object(job, "PATCHES", single_patch):
            self.assertEqual(self.run_plan({"builds": {}}, merged, {"status": "ahead"})["action"], "mark_fixed")
            self.assertEqual(
                self.run_plan({"fixed_upstream_from": 13175, "builds": {}}, {"merged": False})["action"],
                "skip",
            )

    def test_reads_what_official_files_take_from_llama_dll(self):
        sample = ("Dump of file llama-server-impl.dll\n\n  Section contains the following imports:\n\n"
                  "    ggml.dll\n             180001000 Import Address Table\n"
                  "                          0 ggml_backend_load\n\n"
                  "    llama.dll\n             180002000 Import Address Table\n"
                  "                          0 llama_init_from_model\n"
                  "                         12 ?llama_model_decision_label@@YAPEBDPEBUllama_model@@I@Z\n\n"
                  "    KERNEL32.dll\n                         10 GetLastError\n\n  Summary\n")
        with patch.object(job, "_dumpbin", lambda *a: sample):
            self.assertEqual(job._imports_from_llama(Path("x.dll")),
                             ["llama_init_from_model", "?llama_model_decision_label@@YAPEBDPEBUllama_model@@I@Z"])

    def test_the_job_builds_like_llama_cpps_own_windows_job(self):
        wf = (ROOT / ".github" / "workflows" / "llama-fix.yml").read_text(encoding="utf-8")
        for flag in ("-DGGML_BACKEND_DL=ON", "-DGGML_NATIVE=OFF", "-DGGML_CPU_ALL_VARIANTS=ON",
                     "x64-windows-llvm.cmake", "--target llama"):
            self.assertIn(flag, wf)
        self.assertIn("contents: write", wf)
        self.assertRegex(wf, r"cron: \"[^\"]+\"")
        self.assertIn("llama_fix_job.py apply llama-src", wf)
        for p in job.PATCHES:
            self.assertTrue((ROOT / "tools" / "llama-fix" / p["file"]).is_file())

    def test_the_patches_are_clean_ascii(self):
        save_patch = (ROOT / "tools" / "llama-fix" / "pinned-state-save.patch").read_text(encoding="utf-8")
        self.assertIn("class llama_io_write_file", save_patch)
        self.assertIn("ggml_backend_dev_host_buffer_type", save_patch)
        self.assertNotRegex(save_patch, r"[^\x00-\x7f]")

        dedup_patch = (ROOT / "tools" / "llama-fix" / "qwen4exp-shared-layers.patch").read_text(encoding="utf-8")
        self.assertIn("shared_layer_src", dedup_patch)
        self.assertIn("post_arch_tensors", dedup_patch)
        self.assertIn("LLAMA_QWEN4EXP_DEDUP", dedup_patch)
        self.assertNotRegex(dedup_patch, r"[^\x00-\x7f]")


if __name__ == "__main__":
    unittest.main()
