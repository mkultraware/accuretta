"""Every model runs on the settings its maker recommends (temperature, top-p, repetition
penalty...), from its card or from the model file itself.

Before 2026-12-24 five model families had them; every other model ran on the general
values, and on 0.4 / 1.0 while working with tools, even when its file held the maker's."""
import json
import struct
import tempfile
import unittest
from pathlib import Path

import bridge
from _patching import bridge_patch
from _sandbox import sandbox_user_files
import test_nanbeige_model

YOURS = {"temperature": 0.5, "top_p": 0.9, "top_k": 40, "min_p": 0.05,
         "repeat_penalty": 1.1, "presence_penalty": 0, "frequency_penalty": 0}


def gguf(path: Path, keys: dict) -> str:
    """A model file with only a header: text, whole numbers and 32-bit floats."""
    def text(s):
        b = s.encode("utf-8")
        return struct.pack("<Q", len(b)) + b
    out = b"GGUF" + struct.pack("<IQQ", 3, 0, len(keys))
    for key, value in keys.items():
        out += text(key)
        if isinstance(value, str):
            out += struct.pack("<I", 8) + text(value)
        elif isinstance(value, int):
            out += struct.pack("<Ii", 5, value)
        else:
            out += struct.pack("<If", 6, value)
    path.write_bytes(out)
    return str(path)


class _Files(unittest.TestCase):
    def setUp(self):
        sandbox_user_files(self)
        self.dir = Path(tempfile.mkdtemp())
        store = bridge_patch("MODELS_CONFIG_FILE", self.dir / "models_config.json")
        store.start()
        self.addCleanup(store.stop)

    def file(self, name="Homemade-9B-Q4_K_M.gguf", **sampling):
        keys = {"general.architecture": "llama", **{f"general.sampling.{k}": v for k, v in sampling.items()}}
        return gguf(self.dir / name, keys)

    def load(self, path):
        s = bridge.get_settings()
        s["model_path"] = path
        bridge.save_json(bridge.SETTINGS_FILE, s)
        bridge._apply_model_sampling(path)

    def now(self):
        s = bridge.get_settings()
        return {k: s[k] for k in bridge._SAMPLING_KEYS}


class WhereItComesFromTests(_Files):
    def test_the_values_inside_the_file_are_used_and_the_rest_is_off(self):
        best = bridge.recommended_sampling(self.file(temp=0.7, top_p=0.95, top_k=20, penalty_repeat=1.05))
        self.assertEqual(best.source, "file")
        self.assertEqual(best.sampling, {"temperature": 0.7, "top_p": 0.95, "top_k": 20, "min_p": 0.0,
                                         "repeat_penalty": 1.05, "presence_penalty": 0.0,
                                         "frequency_penalty": 0.0})

    def test_a_file_without_a_temperature_or_with_nonsense_recommends_nothing(self):
        for name, sampling in {"a.gguf": {}, "b.gguf": {"top_k": 50}, "c.gguf": {"temp": 9.0},
                               "d.gguf": {"temp": float("nan")}}.items():
            self.assertEqual(bridge.recommended_sampling(self.file(name, **sampling)).sampling, {}, name)
        self.assertEqual(bridge.recommended_sampling("").sampling, {})
        self.assertEqual(bridge.recommended_sampling(str(self.dir / "gone.gguf")).sampling, {})

    def test_a_card_preset_beats_the_file(self):
        path = self.file("Nanbeige4.3-33B-Q4_K_M.gguf", temp=0.3)
        best = bridge.recommended_sampling(path)
        self.assertEqual((best.source, best.sampling["temperature"], best.no_tools), ("preset", 1.0, {"temperature": 0.6}))
        agnes = self.file("Agnes-3.1-Flash-NumaroQ-IQ4_XS-00001-of-00002.gguf", temp=0.5)
        agnes_rec = bridge.recommended_sampling(agnes)
        self.assertEqual((agnes_rec.source, agnes_rec.sampling["temperature"], agnes_rec.sampling["top_k"]), ("preset", 1.0, 20))
        self.assertIn("native_prior_thinking", bridge._model_features(agnes))

    def test_a_fine_tune_uses_the_model_it_was_made_from(self):
        path = gguf(self.dir / "Night-Owl-Q4_K_M.gguf", {
            "general.architecture": "qwen35", "general.name": "Night Owl",
            "general.base_model.0.name": "Qwen3.8 27B"})
        best = bridge.recommended_sampling(path)
        self.assertEqual((best.source, best.sampling["temperature"], best.sampling["top_k"]), ("family", 1.0, 20))
        self.assertEqual(best.no_think["presence_penalty"], 1.5)

    def test_older_files_go_by_the_family_in_their_name(self):
        for name, want in {"Qwen3.6-27B-UD-Q3_K_XL.gguf": (1.0, 0.95, 20, 1.0),
                           "Qwen3-Coder-30B-A3B-Instruct-Q6_K.gguf": (0.7, 0.8, 20, 1.05),
                           "Qwen3-30B-A3B-Instruct-2507-Q4_K_M.gguf": (0.7, 0.8, 20, 1.0),
                           "Qwen3-8B-Q4_K_M.gguf": (0.6, 0.95, 20, 1.0),
                           "gemma-4-31B-it-Q4_0.gguf": (1.0, 0.95, 64, 1.0),
                           "Nemotron-Labs-Cascade-3-30B-A3B-Q4_K_M.gguf": (1.0, 0.95, 0, 1.0)}.items():
            s = bridge.recommended_sampling(rf"D:\MODELS\{name}").sampling
            self.assertEqual((s["temperature"], s["top_p"], s["top_k"], s["repeat_penalty"]), want, name)

    def test_names_that_only_look_alike_are_left_alone(self):
        for name in ("Qwen3-VL-8B-Q4_K_M.gguf", "Qwen3.65-9B.gguf", "Qwen4.5-80B-A5B.gguf", "Homemade-7B.gguf"):
            self.assertEqual(bridge.recommended_sampling(rf"D:\MODELS\{name}").source, "", name)


class LoadingTests(_Files):
    def setUp(self):
        super().setUp()
        bridge.SETTINGS_FILE.write_text(json.dumps({**YOURS, "model_path": ""}), encoding="utf-8")
        self.a = self.file("Alpha-9B.gguf", temp=0.7, top_p=0.8, top_k=20)
        self.b = self.file("Beta-9B.gguf", temp=1.0, top_p=0.95, top_k=64)
        self.unknown = self.file("Gamma-9B.gguf")

    def test_each_model_loads_with_its_own_values_and_an_unknown_one_with_yours(self):
        self.load(self.a)
        self.assertEqual((self.now()["temperature"], self.now()["top_k"], self.now()["repeat_penalty"]), (0.7, 20, 1.0))
        self.load(self.b)
        self.assertEqual((self.now()["temperature"], self.now()["top_k"]), (1.0, 64))
        self.load(self.unknown)
        self.assertEqual(self.now(), YOURS)

    def test_saving_the_settings_window_does_not_turn_its_values_into_your_edits(self):
        self.load(self.b)
        # JavaScript sends 1.0 as 1; and the window posts every field.
        bridge.update_settings(json.loads('{"temperature": 1, "top_p": 0.95, "top_k": 64, "min_p": 0,'
                                          ' "repeat_penalty": 1, "presence_penalty": 0, "frequency_penalty": 0}'))
        self.assertEqual(bridge._model_sampling_own_edits(self.b), {})
        self.assertNotIn("sampling", bridge._models_config().get(self.b) or {})

    def test_picking_another_model_in_the_same_save_leaves_it_on_its_own_values(self):
        self.load(self.a)
        bridge.update_settings({**self.now(), "model_path": self.b})
        self.load(self.b)
        self.assertEqual((self.now()["temperature"], self.now()["top_k"]), (1.0, 64))

    def test_recommended_values_an_older_version_saved_as_yours_are_not_yours(self):
        qwen4 = r"D:\MODELS\Qwen4-35B-A3B-Q4_K_M.gguf"
        bridge.save_json(self.dir / "models_config.json", {qwen4: {"sampling": {
            "temperature": 1, "min_p": 0, "repeat_penalty": 1, "presence_penalty": 0, "frequency_penalty": 0}}})
        no_think = bridge._model_no_think_sampling(qwen4)
        self.assertEqual((no_think["temperature"], no_think["presence_penalty"]), (0.7, 1.5))

    def test_a_real_edit_stays_with_its_model_until_the_recommended_value_is_back(self):
        self.load(self.a)
        info = bridge.sampling_info(bridge.get_settings())
        self.assertEqual((info["model"], info["source"], info["edited"]), ("Alpha-9B.gguf", "file", []))
        cur = bridge.update_settings({"temperature": 0.3})
        self.assertEqual(bridge.sampling_info(cur)["edited"], ["temperature"])
        self.load(self.b)
        self.load(self.a)
        self.assertEqual(self.now()["temperature"], 0.3)
        cur = bridge.update_settings(dict(info["recommended"]))              # "Use recommended"
        self.assertEqual(bridge.sampling_info(cur)["edited"], [])
        self.load(self.b)
        self.load(self.a)
        self.assertEqual(self.now()["temperature"], 0.7)

    def test_the_settings_window_is_told_when_nothing_is_known(self):
        self.load(self.unknown)
        self.assertEqual(bridge.sampling_info(bridge.get_settings()),
                         {"model": "Gamma-9B.gguf", "recommended": {}, "source": "", "edited": []})


class WhatTheModelGetsTests(_Files):
    """The request itself: with tools the maker's values stay, and only a model nothing is
    known about gets the general agentic values."""
    payload_for = test_nanbeige_model.NanbeigeTurnPayloadTests.payload_for

    def test_with_and_without_tools(self):
        known = self.file("Alpha-9B.gguf", temp=0.7, top_p=0.8, top_k=20, penalty_repeat=1.05)
        settings = dict(bridge.recommended_sampling(known).sampling)
        for tools in (True, False):
            p = self.payload_for(known, tools, **settings)
            self.assertEqual((p["temperature"], p["top_p"], p["top_k"], p["min_p"], p["repeat_penalty"]),
                             (0.7, 0.8, 20, 0.0, 1.05), tools)
        self.assertEqual(self.payload_for(self.file("Gamma-9B.gguf"), True)["temperature"], 0.4)


if __name__ == "__main__":
    unittest.main()
