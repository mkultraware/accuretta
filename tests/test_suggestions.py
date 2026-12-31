# SPDX-License-Identifier: AGPL-3.0-only
"""Suggestions under a reply: the app's own buttons, under the newest reply only, and a press
sends one as the user's own visible message (2026-12-31)."""
import json
import re
import shutil
import subprocess
import threading
import unittest
import urllib.request

import bridge
from _patching import bridge_patch

ROOT = bridge.ROOT
read = lambda path: (ROOT / path).read_text(encoding="utf-8").replace("\r\n", "\n")
SEND, STREAM = read("web/ui/ui-send-stream.js"), read("web/ui/ui-streaming-fade.js")
PALETTE, HELPERS = read("web/ui/ui-command-palette.js"), read("web/ui/ui-render-helpers.js")
DESIGN = read("web/css/design.css")
LOOPBACK = ".".join(("127", "0", "0", "1"))


def cut(text, start, end):
    at = text.index(start)
    return text[at:text.index(end, at)]


PARSER = cut(SEND, "  function splitCascade(buf) {", "  // Status label for the pure-reasoning phase")
PAINT = cut(STREAM, "  function paintSuggestions(col, list) {", "  function paintStreamDelta(ctx) {")
PRESS = cut(HELPERS, '      const suggestion = e.target.closest(".suggestions > .btn");', "      const thinkHeader")
ESC = 'const esc = t => String(t).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");\n'


def node(code):
    out = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr[-1500:]
    return json.loads(out.stdout)


@unittest.skipUnless(shutil.which("node"), "needs node")
class WhatTheModelWrote(unittest.TestCase):
    def split(self, *texts):
        return node(ESC + PARSER + f"console.log(JSON.stringify({json.dumps(texts)}.map(t => splitCascade(t))));")

    def test_words_and_quote_marks(self):
        for written, words in (
                ('["Commit the fix", "Run it"]', ["Commit the fix", "Run it"]),
                ("['Commit the fix', 'Run it']", ["Commit the fix", "Run it"]),
                ("[‘Commit the fix’]", ["Commit the fix"]),
                ('[&quot;Run it&quot;]', ["Run it"]),
                # An apostrophe used to make every suggestion of the reply disappear.
                ('["Don\'t change it", "Show Anna’s list"]', ["Don't change it", "Show Anna’s list"])):
            got = self.split(f"Done.\n\n<cascade>{written}</cascade>")[0]
            self.assertEqual(got, {"cascade": words, "content": "Done."}, written)

    def test_nothing_to_press_is_no_suggestion(self):
        for written in ("[]", '["", "  "]', '[{"a": 1}, 3, null]', '"Run it"', "Run it", "{}"):
            self.assertEqual(self.split(f"Done. <cascade>{written}</cascade>")[0], {"cascade": None, "content": "Done."}, written)

    def test_half_a_tag_stays_hidden_while_it_arrives(self):
        for got in self.split("Done. <casc", 'Done. <cascade>["Run', "Done."):
            self.assertEqual(got, {"cascade": None, "content": "Done."})

    def test_they_are_plain_buttons_and_never_markup(self):
        html = node(ESC + PARSER + 'console.log(JSON.stringify([suggestionsHtml(["Run it", " <img src=x onerror=alert(1)> "]), suggestionsHtml(null), suggestionsHtml([])]));')
        self.assertEqual(html, ['<div class="suggestions" role="group" aria-label="Suggestions"><button type="button" class="btn">Run it</button>'
                                '<button type="button" class="btn">&lt;img src=x onerror=alert(1)&gt;</button></div>', "", ""])


@unittest.skipUnless(shutil.which("node"), "needs node")
class WhileAReplyArrives(unittest.TestCase):
    def test_a_button_is_not_replaced_unless_its_words_change(self):
        got = node(ESC + PARSER + """
            let made = 0; const col = { kids: [], querySelector() { return this.kids.at(-1) || null; }, get lastElementChild() { return this.kids.at(-1); },
              insertAdjacentHTML(where, html) { made++; this.kids.push({ html, remove: () => { col.kids.length = 0; } }); } };
            """ + PAINT + """
            const seen = []; for (const list of [null, ["Run it"], ["Run it"], ["Run it"], ["Run it", "Stop"], null, null]) { paintSuggestions(col, list); seen.push([made, col.kids.length]); }
            console.log(JSON.stringify(seen));""")
        self.assertEqual(got, [[0, 0], [1, 1], [1, 1], [1, 1], [2, 1], [2, 0], [2, 0]])

    def test_the_end_of_the_reply_has_the_last_word(self):
        final = cut(STREAM, "scheduleFinishBatch(lastRow, () => {", "updateThinkLine(lastRow, false);")
        self.assertIn("paintSuggestions(finalBubble.parentNode, splitCascade(finalContent).cascade);", final)


@unittest.skipUnless(shutil.which("node"), "needs node")
class APress(unittest.TestCase):
    def press(self, outcome, streaming=False):
        return node("""const sent = [], group = { hidden: false }, button = { textContent: "Run it", parentElement: group };
            const e = { target: { closest: s => s === ".suggestions > .btn" ? button : null } }, state = { streaming: %s };
            globalThis.document = { addEventListener: (name, f) => { select = f; } }; let select, kept = [];
            const send = opts => { sent.push(opts); return %s; };
            const press = () => { %s };
            press(); const during = group.hidden;
            for (const detail of [1, 2]) select({ detail, preventDefault: () => kept.push(detail) });
            setTimeout(() => console.log(JSON.stringify([sent, during, group.hidden, kept])), 5);""" % (json.dumps(streaming), outcome, PRESS))

    def test_it_is_the_users_own_message(self):
        sent, during, _, unselected = self.press("Promise.resolve(true)")
        self.assertEqual(sent, [{"prompt": "Run it", "suggested": True}])   # not invisible
        self.assertTrue(during, "a second click has nothing to press")
        self.assertEqual(unselected, [2], "nor any text to select")

    def test_they_come_back_when_nothing_was_sent(self):
        self.assertFalse(self.press("Promise.resolve(false)")[2])
        self.assertFalse(self.press('Promise.reject(new Error("no"))')[2])
        self.assertFalse(self.press("Promise.resolve(false)", streaming=True)[2])

    def test_they_stay_away_while_the_message_waits_in_the_queue(self):
        self.assertTrue(self.press("Promise.resolve(true)", streaming=True)[2])
        queue = read("web/ui/ui-attachments.js")
        self.assertIn("suggested: !!opts.suggested,", queue)
        self.assertIn("suggested: item.suggested,", queue)

    def test_a_refused_message_leaves_them_on_screen(self):
        refused = cut(SEND, "agentRow._refused = true;", "if (userRow) userRow.remove();")
        self.assertIn('agentRow.classList.add("was-refused");', refused)


class TheirPlace(unittest.TestCase):
    def test_last_under_the_newest_reply_only(self):
        self.assertRegex(DESIGN, r"> \.suggestions \{[^}]*order: 11;")
        self.assertRegex(DESIGN, r"\.bubble-row:has\(~ \.bubble-row:not\(\.was-refused\)\) > \.bubble-col > \.suggestions, [^{]*\.suggestions\[hidden\] \{ display: none; \}")
        self.assertRegex(DESIGN, r"\.bubble-row:has\(> \.bubble-col > \.suggestions\):not\([^{]* \{ content-visibility: visible; \}")
        others = [int(n) for n in re.findall(r"\border: (\d+);", "\n".join(line for line in DESIGN.splitlines() if ".bubble-col" in line and ".suggestions" not in line))]
        self.assertLess(max(others), 11)
        # A saved reply has them under its time line too, as a new one does.
        row = cut(PALETTE, "row.innerHTML = `\n      ${avatar}", "</div>`;")
        self.assertLess(row.index('class="bubble-meta"'), row.index("${suggestions}"))

    def test_the_old_look_is_gone(self):
        for path in ("web/css/app.css", "web/ui/ui-command-palette.js", "web/ui/ui-streaming-fade.js", "web/ui/ui-render-helpers.js"):
            self.assertNotRegex(read(path), "cascade-c|ph-sparkle\"></i>\\$\\{esc\\(text\\)", path)


class WhatTheServerDoesWithIt(unittest.TestCase):
    """Drives the real POST /api/chat with the model's turn stubbed."""
    @classmethod
    def setUpClass(cls):
        bridge.Handler.log_message = lambda self, fmt, *a: None
        cls.httpd = bridge.AccurettaHTTPServer((LOOPBACK, 0), bridge.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.chats = {"chats": {}, "order": []}
        settings = {"model": "stub", "model_path": "", "summarize_history": False, "desktop_enabled": False,
                    "red_team_enabled": False, "rt_mission_state": False, "max_tool_rounds": 4}
        for name, stub in {"get_chats": lambda: self.chats, "save_json": lambda *a, **k: None, "get_settings": lambda: dict(settings),
                           "broadcast_event": lambda evt: None, "run_chat_turn": lambda *a, **k: {"role": "assistant", "content": "Done."}}.items():
            patcher = bridge_patch(name, stub)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(bridge._USER_WORDS.pop, "suggested", None)

    def say(self, text, **more):
        body = json.dumps({"chat_id": "suggested", "message": text, "mode": "agent", **more}).encode()
        request = urllib.request.Request(f"http://{LOOPBACK}:{self.httpd.server_address[1]}/api/chat", data=body,
                                         headers={"Content-Type": "application/json", "X-Accuretta-Token": bridge._REQUEST_TOKEN})
        urllib.request.urlopen(request, timeout=20).read()
        return [m for m in self.chats["chats"]["suggested"]["messages"] if m["role"] == "user"][-1]

    def test_it_is_saved_as_a_message_everyone_sees(self):
        saved = self.say("Push it to GitHub", suggested=True)
        self.assertEqual(saved["content"], "Push it to GitHub")
        self.assertNotIn("invisible", saved)

    def test_the_models_words_do_not_approve_an_action(self):
        push = "pushes to a remote (git push)"
        self.say("Push it to GitHub", suggested=True)
        self.assertFalse(bridge._concern_authorized(push, "suggested", "git push origin main"))
        self.say("Push it to GitHub")   # typed
        self.assertTrue(bridge._concern_authorized(push, "suggested", "git push origin main"))


if __name__ == "__main__":
    unittest.main()
