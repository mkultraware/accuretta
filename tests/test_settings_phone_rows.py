"""On phones, a Settings row whose control is a list, a text box or a group
stacks (name, control, note). Side by side, a wide list took the whole row and
squeezed its name to one letter per line ("C / o / n / t / e / x / t") on
Projector device, the red-team proxy and the GitHub key (2026-12-20)."""
import re
import unittest

import bridge


class PhoneRowsStack(unittest.TestCase):
    def setUp(self):
        self.css = (bridge.ROOT / "web" / "css" / "workbench.css").read_text(encoding="utf-8")

    def _phone_block(self):
        start = self.css.index("/* Phones: a row whose control is a list")
        block = self.css[start:start + 1500]
        self.assertIn("@media (max-width: 600px)", block)
        return block

    def test_wide_controls_get_one_column_on_phones(self):
        block = self._phone_block()
        self.assertRegex(block, r"\.form-row:has\(> :is\(select, input:is\(\[type=\"text\"\], \[type=\"password\"\]\), div:not\(\.sw\)\)\)\s*\{\s*grid-template-columns: minmax\(0, 1fr\);")
        self.assertIn("grid-column: 1; grid-row: auto;", block)
        self.assertIn("min-width: 0 !important", block)  # beats the proxy box's inline min-width

    def test_switches_keep_their_place(self):
        # The stacking rule leaves .sw switches alone: they stay on the right.
        self.assertIn("div:not(.sw)", self._phone_block())

    def test_it_comes_after_the_side_by_side_rules(self):
        side = self.css.index("grid-template-columns: minmax(0, 1fr) auto")
        self.assertGreater(self.css.index("/* Phones: a row whose control is a list"), side)


if __name__ == "__main__":
    unittest.main()
