"""The cards that open from the strip above the message box, and the animations they use.

The strip is one line high. An opened progress card (security assessment, passive
intelligence, frontend audit, research) was squeezed into that line, so only a sliver of
it showed under "Hide".
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = {p.name: re.sub(r"/\*.*?\*/", "", p.read_text(encoding="utf-8"), flags=re.S)
       for p in sorted((ROOT / "web" / "css").glob("*.css"))}


def rules(css: str, selector: str) -> str:
    """The declarations of every rule that names the selector as a whole."""
    found = re.findall(r"([^{}]+)\{([^{}]*)\}", css)
    return " ".join(body for names, body in found if selector in [n.strip() for n in names.split(",")])


class StripCardTests(unittest.TestCase):
    def test_an_opened_card_keeps_its_own_height(self):
        card = rules(CSS["workbench.css"], "#app .strip-stack .strip-card.strip-shown")
        self.assertRegex(card, r"flex:\s*0 0 auto")
        self.assertRegex(card, r"max-height:\s*min\(")      # and still scrolls when it is very tall

    def test_every_progress_card_has_its_line(self):
        source = (ROOT / "web" / "ui" / "ui-file-tree.js").read_text(encoding="utf-8")
        block = source.split("const STRIP_CARDS = {", 1)[1].split("};", 1)[0]
        made = {"attack-rail": "ui/ui-assessment-progress.js", "osint-card": "ui/ui-osint-card.js",
                "secret-rail": "ui/ui-exposure-rail.js", "research-rail": "js/research-ui.js"}
        self.assertEqual(set(re.findall(r'"([a-z-]+)": \[', block)), set(made))
        for kind, script in made.items():
            html = (ROOT / "web" / script).read_text(encoding="utf-8")
            parts = re.findall(r'"\.([a-z-]+)"', block.split(f'"{kind}": [', 1)[1].split("]", 1)[0])
            self.assertEqual(len(parts), 3, kind)
            for part in parts:
                self.assertIn(part, html, f"{kind} has no .{part} for its line")

    def test_a_long_address_stays_inside_its_card(self):
        who = rules(CSS["step-card.css"], ".sc-who")
        self.assertRegex(who, r"min-width:\s*0")
        self.assertRegex(who, r"text-overflow:\s*ellipsis")

    def test_shimmering_words_never_go_blank(self):
        # "Thinking…" vanished for part of every sweep: see-through letters, and a band that didn't repeat
        for name, css in CSS.items():
            for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
                if re.search(r"animation:\s*(shimmer|tcard-shine)\b", body) or selector.strip() == ".shimmer":
                    self.assertNotIn("no-repeat", body, f"{name}: {selector.strip()}")
        sweep = CSS["app.css"].split("@keyframes shimmer {", 1)[1][:200]
        self.assertRegex(sweep, r"166\.6667% 0;[\s\S]*?background-position: 0 0;")

    def test_every_animation_that_is_used_exists(self):
        everything = "\n".join(CSS.values())
        defined = set(re.findall(r"@keyframes\s+([\w-]+)", everything))
        self.assertGreater(len(defined), 100)
        words = {"none", "infinite", "both", "forwards", "backwards", "ease", "ease-in", "ease-out", "ease-in-out",
                 "linear", "alternate", "normal", "reverse", "alternate-reverse", "running", "paused", "step-end",
                 "step-start", "inherit", "initial", "unset", "important"}
        missing = set()
        for name, value in re.findall(r"[\s;{]animation(-name)?:\s*([^;}]+)", everything):
            while re.search(r"\([^()]*\)", value):      # cubic-bezier(...), steps(...), calc(var(...))
                value = re.sub(r"[\w-]*\([^()]*\)", " ", value)
            for word in re.findall(r"(?<![\w.-])[a-zA-Z][\w-]*", value):
                if word not in words and word not in defined:
                    missing.add(word)
        self.assertEqual(missing, set())


class RoomForApprovalTests(unittest.TestCase):
    """An open card lies over the end of the chat, right where an approval shows up."""

    SOURCE = (ROOT / "web" / "ui" / "ui-file-tree.js").read_text(encoding="utf-8").replace("\r\n", "\n")

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def run_steps(self, steps: str) -> list:
        start = self.SOURCE.index("    function makeRoomForApproval(ids) {")
        body = self.SOURCE[start:self.SOURCE.index("\n    }\n", start) + 7]
        code = ("let trayOpen = false, aside = null, askedFor = '', pinned = null; const opened = new Set(['card']);"
                "const gone = new Set(); const stack = {contains: el => !gone.has(el)}; const sync = () => {}; const seen = [];"
                "const look = () => seen.push([...opened]);\n" + body + steps + "\nconsole.log(JSON.stringify(seen));")
        out = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_the_card_folds_for_an_approval_and_comes_back(self):
        seen = self.run_steps("makeRoomForApproval(['1']); look(); makeRoomForApproval(['2']); look(); makeRoomForApproval([]); look();")
        self.assertEqual(seen, [[], [], ["card"]])

    def test_a_card_opened_while_it_waits_is_left_alone(self):
        seen = self.run_steps("makeRoomForApproval(['1']); opened.add('card'); makeRoomForApproval(['1']); look();")
        self.assertEqual(seen, [["card"]])

    def test_a_card_whose_run_ended_does_not_come_back(self):
        seen = self.run_steps("makeRoomForApproval(['1']); gone.add('card'); makeRoomForApproval([]); look();")
        self.assertEqual(seen, [[]])

    def test_every_redraw_of_the_approvals_asks_for_room(self):
        place = self.SOURCE.split("function placeApprovals() {", 1)[1].split("const approvals = deckApprovals;", 1)[0]
        self.assertIn("makeRoomForApproval", place)


if __name__ == "__main__":
    unittest.main()
