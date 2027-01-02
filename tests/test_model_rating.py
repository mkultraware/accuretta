"""The model ranking on the Usage page puts intelligence first (2026-12-27).

Until then the score was tool success, finished turns, speed and number of turns.
Nearly every model has 92-99% on the first two, so the fastest one led: a 9B model."""
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import bridge
from _patching import bridge_patch
from _source import frontend_source
from accuretta.runtime import model_rating as mr


def usage(turns, finished, calls, errors, tok_s):
    return {"turns": turns, "completed_turns": round(turns * finished), "tool_calls": calls, "tool_errors": errors,
            "output_tokens": 100_000, "eval_ms": 100_000_000 / tok_s, "elapsed_s": 100, "observations": []}


def ranking(profiles):
    """The Usage page's model rows for these recorded profiles, best first."""
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        for name in profiles:
            (root / name).write_bytes(b"GGUF")
        for name, value in {
            "get_settings": {"passive_model_telemetry": True, "models_dir": str(root)},
            "_model_runtime_profiles": {"models": profiles}, "_models_config": {},
            "scan_gguf_dir": [{"path": str(root / name)} for name in profiles],
            "get_chats": {"chats": {}}, "_savings_get": {},
        }.items():
            stack.enter_context(bridge_patch(name, return_value=value))
        stack.enter_context(bridge_patch("MODEL_DATASET_FILE", root / "none.jsonl"))
        stack.enter_context(bridge_patch("FOLD_EVENTS_FILE", root / "none2.jsonl"))
        return json.loads(json.dumps(bridge._usage_stats()["models"]))


class Rating(unittest.TestCase):
    def rate(self, name, inside=()):
        with patch.object(mr, "_names_in_file", return_value=list(inside)):
            r = mr.model_rating(name, "x.gguf")
        return r["score"], r["estimated"]

    def test_known_models_and_what_is_made_from_them(self):
        self.assertEqual(self.rate("NemoChonk-Nano-95B-A7B-Preview-GSQ-RCO-IQ3_S.gguf"), (85, False))
        self.assertEqual(self.rate("Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf"), (85, False))
        self.assertEqual(self.rate("Agnes-3.1-Flash-NumaroQ-IQ4_XS-00001-of-00002.gguf"), (75, False))
        self.assertEqual(self.rate("Ornith-1.5-9B-Q8_0.gguf"), (40, False))
        self.assertEqual(self.rate("Cyber-Frost-35B-Q4_K_M.gguf", ["Hf", "Qwen4 35B A3B"]), (70, False))

    def test_other_models_get_an_estimate_from_their_size(self):
        scores = [self.rate(f"Someone-{b}B-Q4_K_M.gguf") for b in ("0.6", 3, 9, 27, 70, 400)]
        self.assertEqual([s for s, _ in scores], [15, 25, 40, 50, 60, 70])
        self.assertTrue(all(e for _, e in scores))
        self.assertEqual(self.rate("mystery.gguf"), (40, True))
        self.assertEqual(self.rate("mystery.gguf", ["Mystery 27B"]), (50, True))
        self.assertEqual(self.rate("New-35B-A3B-Q4_K_M.gguf")[0], self.rate("New-35B-Q4_K_M.gguf")[0])

    def test_one_and_two_bit_files_rate_lower(self):
        self.assertEqual(self.rate("Qwen4-35B-A3B-IQ2_XXS.gguf")[0], 60)
        self.assertEqual(self.rate("Qwen4-35B-A3B-Q2_K.gguf")[0], 60)
        self.assertEqual(self.rate("Qwen4-35B-A3B-Q8_0.gguf")[0], 70)

    def test_a_missing_or_broken_file_is_no_error(self):
        self.assertEqual(mr.model_rating("Qwen4-35B-A3B.gguf", "Z:/gone/x.gguf"), {"score": 70, "estimated": False})


class Ranking(unittest.TestCase):
    def test_a_fast_small_model_no_longer_leads(self):
        rows = ranking({"Ornith-1.5-9B-Q8_0.gguf": usage(104, .94, 900, 57, 146),
                        "Qwen3.8-27B-UD-Q4_K_M.gguf": usage(857, .94, 9000, 450, 64),
                        "Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf": usage(128, .97, 1500, 90, 101)})
        self.assertEqual([r["model"].split("-")[0] for r in rows], ["Muse", "Qwen3.8", "Ornith"])
        self.assertEqual([r["intelligence"] for r in rows], [85, 65, 40])

    def test_a_clever_model_that_fails_its_tools_or_crawls_loses(self):
        good = usage(100, .95, 1000, 50, 100)
        rows = ranking({"Muse-Glimmer-1.5-30B-a.gguf": usage(100, .95, 1000, 450, 100), "Qwen4-35B-A3B-a.gguf": good})
        self.assertTrue(rows[0]["model"].startswith("Qwen4"))
        rows = ranking({"Muse-Glimmer-1.5-30B-a.gguf": usage(100, .95, 1000, 50, 4), "Qwen4-35B-A3B-a.gguf": good})
        self.assertTrue(rows[0]["model"].startswith("Qwen4"))

    def test_speed_past_100_adds_nothing_and_a_score_does_not_depend_on_the_others(self):
        fast, faster = usage(100, .95, 1000, 50, 110), usage(100, .95, 1000, 50, 300)
        a, b = ranking({"Qwen4-35B-A3B-a.gguf": fast, "Qwen4-35B-A3B-b.gguf": faster})
        self.assertEqual(a["score"], b["score"])
        alone = ranking({"Qwen4-35B-A3B-a.gguf": fast})
        self.assertEqual(alone[0]["score"], a["score"])

    def test_the_page_says_how_it_is_scored(self):
        ui = frontend_source()
        self.assertIn("Intelligence 50% · Tool success 25% · Speed 15% · Reliability 10%", ui)
        self.assertIn("(estimated)", ui)


if __name__ == "__main__":
    unittest.main()
