"""On phones, a Settings row whose control is a list, a text box or a group
stacks (name, control, note). Side by side, a wide list took the whole row and
squeezed its name to one letter per line ("C / o / n / t / e / x / t") on
Projector device, the red-team proxy and the GitHub key (2026-12-20)."""
import re
import unittest

import bridge

FIELD = r':is\(select, input:not\(\[type="checkbox"\]\), \.field-group, \.autotune-kv-row\)'


class PhoneRowsStack(unittest.TestCase):
    def setUp(self):
        self.css = (bridge.ROOT / "web" / "css" / "phone.css").read_text(encoding="utf-8")
        self.phone = self.css[self.css.index("@media (max-width: 599px)"):]

    def test_wide_controls_get_one_column_on_phones(self):
        self.assertRegex(self.phone, r"\.form-row:has\(> label ~ " + FIELD + r"\) \{ grid-template-columns: minmax\(0, 1fr\); \}")
        self.assertRegex(self.phone, r"\.form-row:has\(> label ~ " + FIELD + r"\) > \* \{ grid-column: 1; grid-row: auto; \}")
        self.assertRegex(self.phone, r"\.form-row:has\(> label\) > " + FIELD + r" \{ justify-self: stretch; width: 100%; \}")

    def test_switches_keep_their_place(self):
        self.assertIn(".form-row:has(> label ~ :is(.sw, .btn)) { grid-template-columns: minmax(0, 1fr) auto; }", self.phone)
        self.assertNotIn(".sw", FIELD)


class SwitchesAreReal(unittest.TestCase):
    def test_every_switch_has_a_name_and_answers_to_the_keyboard(self):
        src = (bridge.ROOT / "web" / "ui" / "ui-settings.js").read_text(encoding="utf-8")
        body = src[src.index("function nameSwitches("):]
        body = body[:body.index("\n  }\n")]
        for needle in ('sw.setAttribute("role", "switch")', 'sw.setAttribute("aria-label", name)', '"aria-checked"', "sw.tabIndex = 0", 'e.key !== " " && e.key !== "Enter"'):
            self.assertIn(needle, body)
        self.assertIn("nameSwitches(body);", src)


if __name__ == "__main__":
    unittest.main()
