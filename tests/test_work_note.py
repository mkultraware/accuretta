"""The model's words between its steps stay one line (ui-work-note.js): the newest
rolls in over the last, and only what is clearly the reply is shown full-size."""
import json
import re
import shutil
import subprocess
import unittest

import bridge

ROOT = bridge.ROOT
NOTE = (ROOT / "web/ui/ui-work-note.js").read_text(encoding="utf-8")
STREAM = (ROOT / "web/ui/ui-streaming-fade.js").read_text(encoding="utf-8")
PACING = (ROOT / "web/ui/ui-reveal-pacing.js").read_text(encoding="utf-8")
CSS = (ROOT / "web/css/app.css").read_text(encoding="utf-8")

# A page small enough to run the section in node: just the calls it makes.
RIG = r"""
const timers = [];
globalThis.window = globalThis;
globalThis.setTimeout = fn => timers.push(fn);
class El {
  constructor(tag) { this.tag = tag; this.kids = []; this.up = null; this.attrs = {}; this.on = {}; this.text = ""; this.scrollHeight = this.scrollTop = this.clientHeight = 0;
    const set = new Set(); this.set = set;
    this.classList = { add: c => set.add(c), remove: c => set.delete(c), contains: c => set.has(c), toggle: c => set.has(c) ? (set.delete(c), false) : (set.add(c), true) }; }
  set className(v) { this.set.clear(); v.split(" ").filter(Boolean).forEach(c => this.set.add(c)); }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(k, f) { this.on[k] = f; }
  set innerHTML(v) { this.html = v; this.kids = [...v.matchAll(/<(div|p)\b[^>]*>/g)].map(m => { const e = new El(m[1]); e.up = this; return e; }); }
  get firstElementChild() { return this.kids[0]; }
  get lastElementChild() { return this.kids[this.kids.length - 1]; }
  get childElementCount() { return this.kids.length; }
  get textContent() { return this.text; }
  set textContent(v) { this.text = v; }
  appendChild(e) { e.up = this; this.kids.push(e); }
  before(e) { e.up = this.up; this.up.kids.splice(this.up.kids.indexOf(this), 0, e); }
  remove() { if (this.up) this.up.kids = this.up.kids.filter(k => k !== this); this.up = null; }
  querySelector() { return this.kids.find(k => !k.set.has("out")) || null; }
}
globalThis.document = { createElement: t => new El(t) };
const col = new El("div"), bubble = new El("div"); col.appendChild(bubble);
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class WorkNoteTests(unittest.TestCase):
    def run_js(self, body):
        code = (RIG + NOTE + '\nconst N = window.Acc.sections["work-note"]({ esc: s => s });\n'
                "const row = {}; const notes = () => col.kids.filter(k => k !== bubble && !k.set.has('leaving'));\n"
                "const line = () => notes()[0]?.firstElementChild.querySelector()?.text;\n"
                "const flush = () => { while (timers.length) timers.shift()(); };\n" + body)
        out = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr[-1500:])
        return json.loads(out.stdout)

    def test_many_notes_are_one_line_showing_the_newest(self):
        got = self.run_js("""
            let all = "";
            for (let i = 1; i <= 30; i++) { all += `Step ${i}: checking the next file.\\u2063\\n\\n`; N.paintWorkNote(row, bubble, all, "", false); }
            const spans = notes()[0].firstElementChild.kids.length; flush();
            console.log(JSON.stringify({ count: notes().length, line: line(), after: notes()[0].firstElementChild.kids.length, kept: row._note.list.length, spans }));""")
        self.assertEqual((got["count"], got["line"], got["after"], got["kept"]),
                         (1, "Step 30: checking the next file.", 1, 30))

    def test_steps_without_a_marker_between_them_still_split_when_painted_together(self):
        got = self.run_js("""
            N.paintWorkNote(row, bubble, "First thing to look at.\\u2063\\n\\nSecond thing to look at.\\n\\n\\u2063", "", false);
            console.log(JSON.stringify({ n: row._note.list.length, line: line() }));""")
        self.assertEqual(got, {"n": 2, "line": "Second thing to look at."})

    def test_a_new_note_waits_for_a_few_words(self):
        got = self.run_js("""
            const before = "Looking at the parser first."; const seen = [];
            for (const live of ["", "F", "Found it", "Found it, the loop stops early"]) { N.paintWorkNote(row, bubble, before, live, false); seen.push(line()); }
            console.log(JSON.stringify(seen));""")
        self.assertEqual(got, ["Looking at the parser first."] * 3 + ["Found it, the loop stops early"])

    def test_what_counts_as_the_reply(self):
        got = self.run_js("""
            const is = (text, r = { _toolsRan: true }) => N.stepIsNote(r, text, 5);
            const twice = { _toolsRan: true }; N.stepIsNote(twice, "x".repeat(400), 5);
            console.log(JSON.stringify({
              first: is("On it.", {}), note: is("Found it, looking for the parser."), two: is("Hit a 403.\\n\\nTrying the browser."),
              long: is("word ".repeat(80)), heading: is("## Result"), table: is("| a | b |"), list: is("- one"), numbered: is("1. one"), code: is("```js"),
              stays: N.stepIsNote(twice, "x", 5), next: N.stepIsNote(twice, "x", 900), ending: is("Done.", { _toolsRan: true, _noteRelease: true }) }));""")
        self.assertEqual({k for k, v in got.items() if v}, {"note", "two", "next"})

    def test_the_line_makes_way_for_the_reply_unless_it_is_open(self):
        got = self.run_js("""
            N.paintWorkNote(row, bubble, "Looking at the parser first.", "", false); N.paintWorkNote(row, bubble, "Looking at the parser first.", "", true);
            const leaving = col.kids.filter(k => k.set.has("leaving")).length; flush(); const gone = col.kids.length;
            N.paintWorkNote(row, bubble, "Looking at the parser first.\\u2063Now the header of the file.", "", false);
            const el = notes()[0]; el.on.click(); N.paintWorkNote(row, bubble, "Looking at the parser first.\\u2063Now the header of the file.", "The answer itself", true); flush();
            const open = notes().length, html = el.lastElementChild.html; el.on.click(); flush();
            console.log(JSON.stringify({ leaving, gone, open, html, end: col.kids.length }));""")
        self.assertEqual((got["leaving"], got["gone"], got["open"], got["end"]), (1, 1, 1, 1))
        self.assertEqual(got["html"], "<p>Looking at the parser first.</p><p>Now the header of the file.</p>")

    def test_the_line_is_plain_words(self):
        got = self.run_js("""
            const show = t => { const r = {}; col.kids = [bubble]; N.paintWorkNote(r, bubble, t, "", false); return line() ?? null; };
            console.log(JSON.stringify([show("The `cf-ray` header\\n\\nis **there**, see [docs](https://x.y)."), show("## What I found\\n\\n| a | b |\\n|---|---|"), show("\\u2063\\n\\n")]));""")
        self.assertEqual(got, ["The cf-ray header is there, see docs.", "What I found", None])


class WorkNoteWiringTests(unittest.TestCase):
    def test_note_text_is_never_markup(self):
        self.assertIn("esc(note.", NOTE)
        self.assertNotRegex(NOTE, r"span[^\n]*innerHTML|cur\.innerHTML")

    def test_notes_never_go_back_into_the_reply(self):
        self.assertNotIn("answer-interim", STREAM + CSS)
        self.assertNotIn("stream-interim", STREAM)

    def test_text_in_the_line_returns_to_the_reply_when_the_turn_ends_early(self):
        finish = PACING[PACING.index("function streamPaceFinish"):]
        self.assertLess(finish.index("row._noteRelease = true"), finish.index("paintStreamDelta(p.ctx)"))

    def test_an_error_is_shown_even_if_the_reply_was_still_hidden(self):
        block = STREAM[STREAM.index('evt.type === "error"'):]
        block = block[:block.index("error: ${esc(evt.error)}")]
        self.assertIn('bubble.classList.remove("hidden")', block)

    def test_the_line_is_one_line_high_and_respects_reduced_motion(self):
        rule = re.search(r"\n\.work-note \{(.*?)\}", CSS, re.S).group(1)
        self.assertRegex(rule, r"height: 20px;")
        self.assertIn("white-space: nowrap", re.search(r"\.work-note-line > span \{(.*?)\}", CSS, re.S).group(1))
        self.assertRegex(CSS, r"prefers-reduced-motion: reduce\) \{\n  \.work-note, \.work-note-line > \.in \{ animation: none; \}")


if __name__ == "__main__":
    unittest.main()
