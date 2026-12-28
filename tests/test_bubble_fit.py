# SPDX-License-Identifier: AGPL-3.0-only
"""Your own message in the chat: as wide as its longest line (ui-bubble-fit.js), and in the
two Aperture themes one quiet tone without a line on its right."""
import json
import re
import shutil
import subprocess
import unittest

import bridge
from accuretta.server import http_handler

ROOT = bridge.ROOT
read = lambda path: (ROOT / path).read_text(encoding="utf-8").replace("\r\n", "\n")
FIT = read("web/ui/ui-bubble-fit.js")

# A page just real enough for the script: words with a measured width, in a box that wraps them.
PAGE = """
const styles = new Map(), S = (display, more = {}) => ({ display, overflowX: "visible", marginRight: "0px", ...more });
globalThis.getComputedStyle = el => styles.get(el);
globalThis.window = globalThis; globalThis.ResizeObserver = class { observe() {} };
globalThis.MutationObserver = class { constructor(f) { (globalThis.watchers ||= []).push(f); } observe() {} };
const words = right => ({ nodeType: 3, right });
const part = (display, childNodes, more = {}) => { const el = { nodeType: 1, childNodes, matches: () => !!more.list, getClientRects: () => [{ right: more.right, width: 9 }] }; styles.set(el, S(display, more)); return el; };
let at; const range = { selectNodeContents: node => { at = node; }, getClientRects: () => [].concat(at.right).map(right => ({ right, width: 9 })) };
// The box stands from 100 to 400 with 16 inside: its words may reach 384.
function message(childNodes, { taller = false, moves = 0 } = {}) {
  const b = { childNodes, isConnected: true, offsetWidth: 300, style: { width: "" } };
  b.getBoundingClientRect = () => {
    const set = b.style.width !== "", width = set ? parseFloat(b.style.width) : 300;
    if (set && moves) childNodes[0].childNodes[0].right = 380 - moves;   // a line broke earlier
    return { right: 100 + width, width, height: set && taller ? 72 : 48 };
  };
  styles.set(b, { paddingRight: "16px", borderRightWidth: "0px" });
  return b;
}
function run(...bubbles) {
  const row = b => ({ matches: () => true, querySelectorAll: () => [b] });
  const inner = { children: bubbles.map(row), clientWidth: 300, addEventListener() {}, querySelectorAll: () => bubbles };
  globalThis.document = { querySelector: () => inner, createRange: () => range, documentElement: {} };
  window.Acc.sections["bubble-fit"]();
  return bubbles.map(b => b.style.width);
}
"""


def node(code):
    out = subprocess.run(["node", "-"], input=PAGE + FIT + code, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr[-1500:]
    return json.loads(out.stdout)


@unittest.skipUnless(shutil.which("node"), "needs node")
class AsWideAsItsLongestLine(unittest.TestCase):
    def widths(self, *messages):
        return node("console.log(JSON.stringify(run(" + ", ".join(messages) + ")));")

    def test_wrapped_words_leave_no_empty_space(self):
        # Lines reach 340 and 361 of 384: 23 px too many, as on the phone.
        self.assertEqual(self.widths('message([part("block", [words([340, 361])])])'), ["277px"])

    def test_one_line_is_left_to_the_browser(self):
        self.assertEqual(self.widths('message([part("block", [words(384)])])', 'message([part("block", [words(382.5)])])'), ["", ""])

    def test_a_list_and_a_link_count_as_words(self):
        self.assertEqual(self.widths('message([part("grid", [part("list-item", [words(350)])], { list: true })])',
                                     'message([part("block", [words(300), part("inline-flex", [], { right: 352, marginRight: "2px" })])])'),
                         ["266px", "270px"])

    def test_code_and_tables_keep_the_whole_width(self):
        self.assertEqual(self.widths('message([part("block", [words(200)]), part("block", [words(900)], { overflowX: "auto" })])',
                                     'message([part("table", [])])', 'message([part("flex", [words(200)])])'), ["", "", ""])

    def test_a_message_that_would_get_taller_stays_as_it_was(self):
        self.assertEqual(self.widths('message([part("block", [words(350)])], { taller: true })'), [""])

    def test_words_that_break_elsewhere_and_leave_more_space_stay_as_they_were(self):
        # Atelier, a word without spaces: 8 px more on the right than before.
        self.assertEqual(self.widths('message([part("block", [words(380)])], { moves: 9 })'), [""])


class TheLook(unittest.TestCase):
    def test_aperture_has_no_line_beside_your_message(self):
        looks = read("web/css/looks.css")
        ours = r'(?<!:not\()\[data-theme\^?="aperture[^{]*\.bubble\.user'   # not "every theme but Aperture"
        self.assertTrue(re.search(ours, '[data-theme^="aperture"] #app .bubble.user { }'))
        self.assertFalse(re.search(ours, looks))
        colours = read("web/css/colors_and_type.css")
        for theme, mine in (("aperture", "#e1dfd6"), ("aperture-dark", "#272727")):
            block = re.search(r'\[data-theme="%s"\] \{([^}]*)\}' % theme, colours)[1]
            self.assertIn(f"--mine: {mine};", block)

    def test_lines_in_the_chat_are_filled_and_stay_put(self):
        # text-wrap: pretty breaks a reply's lines again for every word that comes in (Safari: 37 of 72 words moved
        # others), and ends the lines of your message early: 59 px stood empty on the right (a real iPhone, 2026-12-28).
        for sheet in ("app", "design", "looks", "phone", "workbench"):
            css = re.sub(r"/\*.*?\*/", "", read(f"web/css/{sheet}.css"), flags=re.S)
            for rule in re.findall(r"[^{}]*\{[^{}]*text-wrap: (?:pretty|balance)[^{}]*\}", css):
                self.assertNotRegex(rule.split("{")[0], r"bubble|chat|work-note|think")

    def test_measured_again_when_the_real_typeface_is_here(self):
        # Safari sends no loadingdone for a theme's typeface, so the width of the stand-in stayed.
        self.assertIn('document.fonts?.status === "loading"', FIT)
        self.assertIn("document.fonts.ready.then(() => { waiting = false; all(); });", FIT)

    def test_a_code_block_in_your_message_has_one_tone(self):
        design = read("web/css/design.css")
        both = design.index("#app .bubble.user :is(code, pre) { background: color-mix(")
        self.assertLess(both, design.index("#app .bubble.user pre code { background: none; }"))

    def test_a_code_block_in_your_message_is_black_except_in_aperture(self):
        looks = read("web/css/looks.css")
        rule = re.search(r'^:root:not\(\[data-theme\^="aperture"\]\) #app #chat-inner \.bubble\.user pre:not\(#plan-panel\) \{([^}]*)\}', looks, re.M)[1]
        # Dark box and light words go together: a theme that wins one of them is unreadable.
        self.assertIn("background: #0b0b0d;", rule)
        self.assertIn("--mine-ink: #f4f4f5;", rule)
        for line in looks.splitlines():
            if ".code-card" in line and "background" in line:
                self.assertLessEqual(line.split("{")[0].count("#plan-panel"), 1)

    def test_the_file_is_served_and_loaded_before_it_is_used(self):
        self.assertIn("web/ui/ui-bubble-fit.js", http_handler.STATIC_WHITELIST)
        page = read("index.html")
        self.assertLess(page.index("/web/ui/ui-bubble-fit.js"), page.index("/web/js/app.js"))
        self.assertIn('Acc.sections["bubble-fit"]();', read("web/js/app.js"))


if __name__ == "__main__":
    unittest.main()
