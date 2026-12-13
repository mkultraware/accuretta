"""llama.cpp's own free-VRAM figure, which its --fit check compares a launch
against. On Windows it is a fixed budget (23,036 MiB on an idle 4090 whatever
else is open), while nvidia-smi, the tuner's source, moved between 22,400 and
23,500. A context sized with nvidia-smi's larger figure was over llama.cpp's
check at every start, and part of Qwen4 ran on the CPU (138 -> 3.6 tok/s
writing, 2026-12-11). The launcher now notes llama.cpp's figure while the card
is idle and the tuner plans within it."""
import unittest
from unittest import mock

import bridge
from tests._sandbox import sandbox_user_files

from accuretta.runtime import llama_vram_budget as vb

LINE = ("0.00.669.280 I common_memory_breakdown_print: |   - CUDA0 (RTX 4090)   | "
        "24563 = 23036 + (15075 = 14399 +     163 +     512) +      -13547 |")


class LlamaVramBudgetTests(unittest.TestCase):
    def setUp(self):
        sandbox_user_files(self)

    def remember(self, seen):
        with mock.patch.object(vb, "measure_llama_free", return_value=seen):
            return vb.remember_llama_free("m.gguf")

    def test_reads_llama_cpps_memory_breakdown(self):
        self.assertEqual(vb._parse_breakdown(LINE + "\n" + LINE.replace("23036", "1")),
                         {"CUDA0": (24563, 23036)})       # the first breakdown counts
        self.assertEqual(vb._parse_breakdown("no breakdown here"), {})

    def test_keeps_the_highest_reading(self):
        # With another model loaded a new process sees a distorted, lower
        # figure (18,197 MiB with a 22 GB model); the idle one is kept.
        self.remember({"CUDA0": (24563, 23036)})
        self.remember({"CUDA0": (24563, 18197)})
        self.assertEqual(vb.llama_free_budget()["devices"]["CUDA0"], {"total": 24563, "free": 23036})
        self.assertEqual(vb.llama_usable_mib("CUDA0"), 23036 - vb.LLAMA_PLAN_MARGIN_MIB)

    def test_a_different_card_starts_over(self):
        self.remember({"CUDA0": (24563, 23036)})
        self.remember({"CUDA0": (32607, 30100)})
        self.assertEqual(vb.llama_free_budget()["devices"]["CUDA0"], {"total": 32607, "free": 30100})

    def test_nothing_measured_means_no_limit(self):
        self.remember({})
        self.assertIsNone(vb.llama_usable_mib("CUDA0"))
        self.assertEqual(vb.measure_llama_free("C:/no/such/model.gguf"), {})

    def test_the_plan_keeps_llama_cpps_own_default_margin(self):
        # Measured: 1,068 MiB spare ran whole on the card (134 tok/s); 917 put
        # 126 MiB in shared memory (102 tok/s). llama.cpp's own default is 1024.
        self.assertEqual(vb.LLAMA_PLAN_MARGIN_MIB, 1024)
        # The launch's --fit-target stays lower, so llama.cpp never moves a
        # plan that keeps the margin.
        self.assertLess(vb.LLAMA_FIT_TARGET_MIB, vb.LLAMA_PLAN_MARGIN_MIB)

    def test_the_launcher_notes_the_figure_before_a_start(self):
        import inspect
        from accuretta.runtime import llama_process
        src = inspect.getsource(llama_process.LlamaProcess._start_impl)
        i_wait = src.index("self._wait_vram_released(before)")
        i_note = src.index("remember_llama_free(model_path)")
        i_cmd = src.index("cmd = [")
        self.assertLess(i_wait, i_note)       # after the old model let go of the card
        self.assertLess(i_note, i_cmd)        # before the new one is started
        self.assertIn('"--fit-target", str(LLAMA_FIT_TARGET_MIB)', inspect.getsource(llama_process))


if __name__ == "__main__":
    unittest.main()
