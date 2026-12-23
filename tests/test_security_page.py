# SPDX-License-Identifier: AGPL-3.0-only
"""The Security overview page: the dot display, its pictures, and the wiring around them."""
import re
import unittest
from pathlib import Path

import security_overview
from accuretta.server import http_handler

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


HTML = read("index.html")
PAGE = HTML[HTML.index('<section class="security-page"'):HTML.index("<!-- ====== SHUTDOWN MODAL")]
SCRIPT = read("web/ui/ui-security-overview.js")
BOARD = read("web/ui/ui-dot-board.js")
SCENES = read("web/ui/ui-dot-scenes.js")
CSS = read("web/css/security.css")


class SecurityPageTests(unittest.TestCase):
    def test_the_old_full_screen_animation_is_gone(self):
        self.assertFalse((ROOT / "web/js/security-scan-field.js").exists())
        for name in ("index.html", "web/js/app.js", "web/ui/ui-render-helpers.js", "web/css/app.css", "accuretta/server/http_handler.py"):
            self.assertNotRegex(read(name), r"security-scan|SecurityScanIntro|security-intro", name)

    def test_every_element_the_script_asks_for_is_there(self):
        ids = set(re.findall(r'\bid="([\w-]+)"', HTML))
        asked = set(re.findall(r'\$\("#((?:so|security|watch|btn-security|btn-refresh)-[\w-]+)"\)', SCRIPT))
        asked |= {"so-known-head", "so-day-head", "so-watch-head", "so-checked-head", "so-known", "so-day", "so-watch", "so-checked"}
        asked |= set(re.findall(r'"(watch-[a-z]+)"', SCRIPT))
        self.assertGreater(len(asked), 25)
        self.assertEqual(asked - ids, set())

    def test_every_source_has_a_word_the_display_can_spell_and_a_picture(self):
        letters = set(re.findall(r'(?:^|[\s{])"?([0-9A-Z/-])"?: "[0-9A-F]{10}"', BOARD))
        scenes = set(re.findall(r'(?m)^    "?([A-Z-]+)"?\(put, t, w, h\)', SCENES))
        for source, (label, word) in security_overview._SOURCES.items():
            self.assertTrue(label and set(word) <= letters, (source, word))
            self.assertIn(word, scenes, source)
        for word in ("CHECKING", "READY", "STOPPED", "ALL CLEAR", "TO CHECK", "ACT NOW", "0123456789"):
            self.assertTrue(set(word) - {" "} <= letters, word)

    def test_the_new_files_are_served(self):
        for name in ("web/ui/ui-dot-scenes.js", "web/ui/ui-dot-board.js", "web/ui/ui-security-overview.js"):
            self.assertIn(name, http_handler.UI_SECTION_FILES)
        self.assertIn("web/css/security.css", http_handler.STATIC_WHITELIST)
        self.assertRegex(HTML, r'href="/web/css/security\.css\?v=\d+"')

    def test_words_and_motion(self):
        shown = re.sub(r"<[^>]+>", " ", PAGE) + SCRIPT
        self.assertNotRegex(shown, r"(?i)>\s*whitelist|whitelisted|% confidence|read-only local monitoring")
        self.assertIn("prefers-reduced-motion: reduce", CSS)
        self.assertIn("prefers-reduced-motion: reduce", BOARD)
        self.assertIn('aria-hidden="true"><canvas id="so-board">', PAGE)
        sizes = [float(n) for n in re.findall(r"font(?:-size)?:[^;]*?([\d.]+)px", CSS)]
        self.assertGreaterEqual(min(sizes), 12.5)

    def test_messages_show_on_the_page_not_behind_it(self):
        self.assertIn('id="so-note" role="status"', PAGE)
        self.assertEqual(re.findall(r"(?<![\w.])toast\(.*", SCRIPT.replace("\r\n", "\n")), ["toast(message, kind, ms);"])

    def test_stop_allow_and_undo_reach_the_app(self):
        routes = read("accuretta/server/http_handler.py")
        for path in set(re.findall(r'"(/api/security/[\w/]+)"', SCRIPT)):
            self.assertIn(f'"{path}"', routes)
        self.assertIn('"/api/security/server/stop"', SCRIPT)


if __name__ == "__main__":
    unittest.main()
