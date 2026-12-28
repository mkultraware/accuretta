"""Models that come as several GGUF files (name-00001-of-00002.gguf).

Seen 2026-12-04 with unsloth/Qwen4-35B-A3B-GGUF: every quant is two files, the
second holding only the 11.5 GB n-gram table (per_layer_token_embd). The model
menu listed the second file as a model of its own (it can't load alone), sizes
counted only the first file, and the tuner charged the table to the GPU. Now a
split model is listed once with every part's size, a missing part is named
before anything is stopped, and the table is measured apart from the weights.
"""
import struct
import tempfile
import unittest
from pathlib import Path

from accuretta.runtime.gguf_split import (gguf_split_index, gguf_split_parts, gguf_split_size,
                                          is_secondary_split, model_storage_layout,
                                          read_gguf_tensor_sizes)
from accuretta.runtime.model_files import scan_gguf_dir
from accuretta.runtime.model_inspect import inspect_model
from _source import frontend_source


def _str(s: str) -> bytes:
    b = s.encode()
    return struct.pack("<Q", len(b)) + b


def write_gguf(path: Path, kvs: dict, tensors: dict, alignment: int = 32) -> str:
    """A tiny but valid GGUF: string/u32 metadata and F32-typed tensors whose
    data is `tensors[name]` bytes long."""
    head = bytearray(b"GGUF") + struct.pack("<IQQ", 3, len(tensors), len(kvs))
    for k, v in kvs.items():
        head += _str(k)
        if isinstance(v, int):
            head += struct.pack("<I", 4) + struct.pack("<I", v)
        else:
            head += struct.pack("<I", 8) + _str(str(v))
    off = 0
    blobs = []
    for name, nbytes in tensors.items():
        head += _str(name) + struct.pack("<I", 1) + struct.pack("<Q", max(nbytes // 4, 1))
        head += struct.pack("<I", 0) + struct.pack("<Q", off)
        blobs.append((off, nbytes))
        off += (nbytes + alignment - 1) // alignment * alignment
    pad = (-len(head)) % alignment
    data = bytearray(off)
    path.write_bytes(bytes(head) + b"\x00" * pad + bytes(data))
    return str(path)


class SplitNameTests(unittest.TestCase):
    def test_part_numbers_from_the_name(self):
        self.assertEqual(gguf_split_index("Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf"), (2, 2))
        self.assertEqual(gguf_split_index("Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"), (1, 2))
        self.assertEqual(gguf_split_index("plain-Q4_K_M.gguf"), (1, 1))
        self.assertEqual(gguf_split_index("odd-00003-of-00002.gguf"), (1, 1))
        self.assertTrue(is_secondary_split(r"C:\m\x-00002-of-00003.gguf"))
        self.assertFalse(is_secondary_split("x-00001-of-00003.gguf"))


class MtpSideFileTests(unittest.TestCase):
    """The menu offered "mtp-NemoChonk-Nano-....gguf", which holds one layer, as a
    model of its own. The engine refuses it: "this file holds only the MTP block"."""

    def test_only_a_file_without_the_first_layer_is_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            head = {"general.architecture": "nemochonk", "nemochonk.block_count": 41,
                    "nemochonk.nextn_predict_layers": 1}
            layer, full = {"blk.40.attn_q.weight": 64}, {"blk.0.attn_q.weight": 64, "blk.40.attn_q.weight": 64}
            write_gguf(d / "mtp-Nano-MXFP4.gguf", head, layer)
            write_gguf(d / "Nano-IQ3_S.gguf", head, full)
            write_gguf(d / "Coder-35B-MTP-Q4_K_M.gguf", head, full)
            write_gguf(d / "Big-MTP-Q4_K_M-00001-of-00002.gguf", head, {"token_embd.weight": 64})
            write_gguf(d / "Big-MTP-Q4_K_M-00002-of-00002.gguf", head, full)
            (d / "mtp-unreadable.gguf").write_bytes(b"gguf")
            shown = {m["name"] for m in scan_gguf_dir(str(d))}
            everything = {m["name"] for m in scan_gguf_dir(str(d), include_drafts=True)}
        self.assertEqual(shown, {"Nano-IQ3_S.gguf", "Coder-35B-MTP-Q4_K_M.gguf",
                                 "Big-MTP-Q4_K_M-00001-of-00002.gguf", "mtp-unreadable.gguf"})
        self.assertIn("mtp-Nano-MXFP4.gguf", everything)


class SplitScanTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.first = write_gguf(self.dir / "Toy-Q4_K_M-00001-of-00002.gguf",
                                {"general.architecture": "qwen4exp",
                                 "qwen4exp.ple.layers": "1"}, {"blk.0.ffn_down_exps.weight": 4096})
        self.second = write_gguf(self.dir / "Toy-Q4_K_M-00002-of-00002.gguf",
                                 {"general.architecture": "qwen4exp"},
                                 {"per_layer_token_embd.weight": 8192})
        write_gguf(self.dir / "Plain-Q8_0.gguf", {"general.architecture": "llama"},
                   {"token_embd.weight": 1024})

    def test_listed_once_with_every_part_counted(self):
        by_name = {m["name"]: m for m in scan_gguf_dir(str(self.dir))}
        self.assertNotIn("Toy-Q4_K_M-00002-of-00002.gguf", by_name)
        toy = by_name["Toy-Q4_K_M-00001-of-00002.gguf"]
        total = Path(self.first).stat().st_size + Path(self.second).stat().st_size
        self.assertEqual(toy["size"], total)
        self.assertEqual((toy["parts"], toy["parts_missing"]), (2, 0))
        self.assertNotIn("parts", by_name["Plain-Q8_0.gguf"])
        self.assertEqual(gguf_split_size(self.first), total)

    def test_a_missing_part_is_reported(self):
        Path(self.second).unlink()
        toy = {m["name"]: m for m in scan_gguf_dir(str(self.dir))}["Toy-Q4_K_M-00001-of-00002.gguf"]
        self.assertEqual(toy["parts_missing"], 1)
        self.assertEqual(gguf_split_parts(self.first)["missing"], [self.second])

    def test_tensor_sizes_come_from_the_offsets(self):
        sizes = read_gguf_tensor_sizes(self.second)
        self.assertEqual(sizes, {"per_layer_token_embd.weight": 8192})
        odd = write_gguf(self.dir / "odd.gguf", {"general.alignment": 64},
                         {"a.weight": 100, "b.weight": 300}, alignment=64)
        self.assertEqual(read_gguf_tensor_sizes(odd), {"a.weight": 128, "b.weight": 320})

    def test_the_table_is_measured_apart_from_the_weights(self):
        lay = model_storage_layout(self.first, {"qwen4exp.ple.layers": "1"})
        self.assertEqual(lay["ple_bytes"], 8192)
        self.assertEqual(lay["ple_file"], self.second)
        self.assertEqual(lay["file_bytes"], gguf_split_size(self.first))
        prof = inspect_model(self.first)
        gib = 1024 ** 3
        self.assertAlmostEqual(prof["ple_gb"], round(8192 / gib, 2))
        self.assertEqual(prof["file_gb"], round(lay["file_bytes"] / gib, 2))
        self.assertEqual(prof["parts_missing"], [])

    def test_a_single_file_model_reads_no_tensor_table(self):
        plain = str(self.dir / "Plain-Q8_0.gguf")
        lay = model_storage_layout(plain, {"general.architecture": "llama"})
        self.assertEqual((lay["ple_bytes"], lay["missing"]), (0, []))


class MissingPartUiTests(unittest.TestCase):
    def test_menu_names_the_missing_part_instead_of_an_update(self):
        src = frontend_source()
        self.assertIn("Part of this model is missing", src)       # model menu badge
        self.assertIn("a part of it is missing", src)             # settings dropdown
        self.assertIn("entry.parts_missing", src)                 # loadModelByPath toast


if __name__ == "__main__":
    unittest.main()
