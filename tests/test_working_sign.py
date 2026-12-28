# SPDX-License-Identifier: AGPL-3.0-only
"""The turning square that shows which chat is working, on the tab and in the sidebar."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
read = lambda p: (ROOT / p).read_text(encoding="utf-8")
TABS, ROWS = read("web/ui/ui-session-tabs.js"), read("web/ui/ui-command-palette.js")
CSS, EVENTS = read("web/css/design.css"), read("web/ui/ui-live-events.js")

RUN = """
globalThis.window = globalThis; let now = 1000; performance.now = () => now;
eval(require("fs").readFileSync(process.argv[1], "utf8"));
const { wbSign } = Acc.sections["session-tabs"]({});
const out = {}, see = (k, ...a) => { const s = wbSign(...a); out[k] = [s.ending, s.html.match(/wb-sign ([\\w-]+)/)?.[1] || ""]; };
see("idle", "a", ""); see("working", "a", "live"); now += 5000; see("ended", "a", ""); now += 300;
see("ended_redrawn", "a", ""); now += 400; see("later", "a", "");
see("asking", "b", "needs-you"); see("answered", "b", ""); see("other", "c", "");
console.log(JSON.stringify(out));
"""


class WorkingSignTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_it_ends_once_and_only_after_work(self):
        out = subprocess.run(["node", "-e", RUN, str(ROOT / "web/ui/ui-session-tabs.js")], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), {
            "idle": [False, ""], "working": [False, "live"], "ended": [True, "done"], "ended_redrawn": [True, "done"],
            "later": [False, ""], "asking": [False, "needs-you"], "answered": [False, ""], "other": [False, ""]})

    def test_the_tab_and_the_sidebar_show_the_same_sign(self):
        self.assertIn("wbSign(id, st).html", TABS)
        self.assertIn("${sign.html}", ROWS)
        self.assertNotIn("ph-circle-notch wb-spin", ROWS)
        self.assertIn("wbSyncSigns(strip)", TABS)
        self.assertIn("wbSyncSigns(wrap)", ROWS)

    def test_while_it_works_only_transform_and_opacity_move(self):
        for name in ("sign-turn", "sign-corners"):
            block = re.search(rf"@keyframes {name} \{{(.*)\}}\n", CSS)[1]
            moved = set(re.findall(r"([\w-]+):", block)) - {"animation-timing-function"}
            self.assertLessEqual(moved, {"transform", "opacity"})

    def test_reduced_motion_stands_still(self):
        calm = CSS[CSS.index("@media (prefers-reduced-motion: reduce) {\n  .wb-sign"):]
        self.assertIn("animation: none !important", calm[:260])

    def test_the_list_is_read_again_when_a_turn_has_ended(self):
        ended = EVENTS[EVENTS.index('if (evt.type === "chat_end")'):EVENTS.index('kind: "ok", key: "chat-finished"')]
        self.assertIn("loadChats().then(renderChatList)", ended)


if __name__ == "__main__":
    unittest.main()
