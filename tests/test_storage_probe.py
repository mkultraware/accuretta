"""The drive check behind reading Qwen4's table from disk (see storage_probe)."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
from accuretta.runtime import storage_probe
from _sandbox import sandbox_user_files


class StorageProbeTests(unittest.TestCase):
    def setUp(self):
        sandbox_user_files(self)
        self.file = Path(tempfile.mkdtemp()) / "table.bin"
        self.file.write_bytes(b"\x01" * (8 * 1024 * 1024 + 4096))

    def test_a_real_measurement_reads_the_drive(self):
        self.assertGreater(storage_probe._measure(str(self.file), seconds=0.15, threads=4), 0)

    def test_the_best_round_counts(self):
        # Something else reading the drive only slows a round down.
        rounds = iter([6300.0, 63000.0, 59000.0])
        with patch.object(storage_probe, "_measure_round", lambda *a: next(rounds)):
            self.assertEqual(storage_probe._measure(str(self.file)), 63000.0)

    def test_measured_once_per_drive(self):
        calls = []
        with patch.object(storage_probe, "_measure", lambda p: calls.append(p) or 50000.0):
            self.assertEqual(storage_probe.storage_read_iops(str(self.file)), 50000.0)
            self.assertEqual(storage_probe.storage_read_iops(str(self.file)), 50000.0)
        self.assertEqual(len(calls), 1)
        self.assertTrue(bridge.load_json(bridge.SETTINGS_FILE, {}).get("_storage_read_probe"))

    def test_nothing_cached_when_it_cannot_be_measured(self):
        with patch.object(storage_probe, "_measure", lambda p: 0.0):
            self.assertEqual(storage_probe.storage_read_iops(str(self.file)), 0.0)
        self.assertFalse(bridge.load_json(bridge.SETTINGS_FILE, {}).get("_storage_read_probe"))
        self.assertEqual(storage_probe.storage_read_iops(str(self.file.with_name("missing"))), 0.0)


if __name__ == "__main__":
    unittest.main()
