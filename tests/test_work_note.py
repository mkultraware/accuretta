"""The model's words between its steps (ui-work-note.js): one note at a time, always whole,
under the plan step it is about or over the tools, and never mixed up with the reply."""
import json
import re
import shutil
import subprocess
import unittest

import bridge

ROOT = bridge.ROOT
read = lambda path: (ROOT / path).read_text(encoding="utf-8").replace("\r\n", "\n")
NOTE, STREAM, PACING = read("web/ui/ui-work-note.js"), read("web/ui/ui-streaming-fade.js"), read("web/ui/ui-reveal-pacing.js")
SEND, PLAN, STEADY = read("web/ui/ui-send-stream.js"), read("web/ui/ui-task-progress.js"), read("web/ui/ui-steady.js")
CSS, DESIGN = read("web/css/app.css"), read("web/css/design.css")

# A page small enough to run the section in node: a tree, a few selectors and a clock.
RIG = r"""
let time = 5000; const timers = [], moves = [];
globalThis.window = globalThis;
globalThis.performance = { now: () => time };
globalThis.setTimeout = (fn, ms = 0) => timers.push({ fn, at: time + ms });
const later = ms => { time += ms; for (const t of timers.splice(0).sort((a, b) => a.at - b.at)) t.at <= time ? t.fn() : timers.push(t); };
const fits = (e, s) => { const no = [...s.matchAll(/:not\(\.([\w-]+)\)/g)].map(m => m[1]); s = s.replace(/:not\([^)]*\)/g, "");
  return !no.some(c => e.set.has(c)) && (s.match(/[.#]?[\w-]+/g) || []).every(p => p[0] === "." ? e.set.has(p.slice(1)) : p[0] === "#" ? e.id === p.slice(1) : e.tag === p); };
class El {
  constructor(tag, cls = "") { this.tag = tag; this.kids = []; this.up = null; this.attrs = {}; this.on = {}; this.text = ""; this.style = {}; this.scrollHeight = this.scrollTop = this.clientHeight = 0; this.offsetHeight = 20; this.id = "";
    const set = this.set = new Set(cls.split(" ").filter(Boolean));
    this.classList = { add: c => set.add(c), remove: c => set.delete(c), contains: c => set.has(c), toggle: (c, on = !set.has(c)) => (on ? set.add(c) : set.delete(c), on) }; }
  set className(v) { this.set.clear(); v.split(" ").filter(Boolean).forEach(c => this.set.add(c)); }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(k, f) { this.on[k] = f; }
  set innerHTML(v) { this.html = v; this.kids = [...v.matchAll(/<(div|p)\b(?: class="([^"]*)")?>/g)].map(m => { const e = new El(m[1], m[2]); e.up = this; return e; }); }
  get parentElement() { return this.up; }
  get isConnected() { let e = this; while (e.up) e = e.up; return e === row; }
  get firstElementChild() { return this.kids[0]; }
  get lastElementChild() { return this.kids[this.kids.length - 1]; }
  get childElementCount() { return this.kids.length; }
  get previousElementSibling() { return this.up?.kids[this.up.kids.indexOf(this) - 1]; }
  get nextElementSibling() { return this.up?.kids[this.up.kids.indexOf(this) + 1]; }
  get textContent() { return this.text; }
  set textContent(v) { this.text = v; }
  appendChild(e) { e.remove(); e.up = this; this.kids.push(e); return e; }
  before(e) { e.remove(); e.up = this.up; this.up.kids.splice(this.up.kids.indexOf(this), 0, e); }
  after(e) { e.remove(); e.up = this.up; this.up.kids.splice(this.up.kids.indexOf(this) + 1, 0, e); }
  remove() { if (this.up) this.up.kids = this.up.kids.filter(k => k !== this); this.up = null; }
  closest(s) { let e = this; while (e && !fits(e, s)) e = e.up; return e; }
  querySelectorAll(s) { if (s.startsWith(":scope > ")) return this.kids.filter(k => fits(k, s.slice(9))); const last = s.split(" ").pop(); return this.kids.flatMap(k => [...(fits(k, last) ? [k] : []), ...k.querySelectorAll(last)]); }
  querySelector(s) { return this.querySelectorAll(s)[0] || null; }
}
globalThis.document = { createElement: t => new El(t) };
globalThis.getComputedStyle = () => ({ marginTop: "8px", marginBottom: "-8px" });
const row = new El("div", "bubble-row"), col = row.appendChild(new El("div", "bubble-col")), think = col.appendChild(new El("div", "think-line"));
const stack = col.appendChild(new El("div", "tool-stack")), bubble = col.appendChild(new El("div", "bubble"));
row._toolsRan = true;
window.Acc = { steady: { open: el => moves.push("open"), swap: (old, el) => { moves.push("swap"); old.remove(); }, resize: (el, change) => { moves.push("resize"); change(); }, close: (el, done) => { moves.push("close"); done(); }, stop() {} } };
const plan = (...states) => { let p = col.querySelector("#plan-panel"); if (!p) { p = new El("div"); p.id = "plan-panel"; p.steps = p.appendChild(new El("div", "plan-steps")); states.forEach(() => p.steps.appendChild(new El("div"))); think.after(p); }
  p.steps.querySelectorAll(":scope > div:not(.work-note)").forEach((s, i) => s.className = "plan-step is-" + states[i]); p.classList.toggle("plan-complete", states.every(s => s === "done")); return p; };
const notes = () => row.querySelectorAll(".work-note"), words = () => notes().map(n => n.firstElementChild.querySelector(":scope > p:not(.out)").text);
const place = () => notes().map(n => n.up.set.has("plan-steps") ? "step " + n.up.querySelectorAll(":scope > .plan-step").indexOf(n.previousElementSibling) : n.nextElementSibling === stack ? "over the tools" : "?");
"""


def node(code):
    out = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr[-1500:]
    return json.loads(out.stdout)


@unittest.skipUnless(shutil.which("node"), "needs node")
class WorkNoteTests(unittest.TestCase):
    def run_js(self, body):
        return node(RIG + NOTE + """
            const N = window.Acc.sections["work-note"]({ esc: s => s });
            const said = (text, wait = 2000) => { later(wait); N.addNote(row, text); N.paintWorkNote(row, bubble, "", false); };
        """ + body)

    def test_one_note_at_a_time_and_all_of_them_on_a_click(self):
        got = self.run_js("""for (let i = 1; i <= 30; i++) said(`Step ${i}: checking the next file.`);
            const el = notes()[0], one = [notes().length, words()]; el.on.click(); const all = el.lastElementChild.html.match(/<p>/g).length, last = el.lastElementChild.html.split("<p>").pop();
            said("One more while it is open."); const grown = el.lastElementChild.html.match(/<p>/g).length; el.on.click(); later(2000);
            console.log(JSON.stringify({ one, all, last, grown, open: el.set.has("open"), after: words(), same: notes()[0] === el }));""")
        self.assertEqual(got, {"one": [1, ["Step 30: checking the next file."]], "all": 30, "last": "Step 30: checking the next file.</p>",
                               "grown": 31, "open": False, "after": ["One more while it is open."], "same": True})

    def test_it_stands_under_the_step_it_is_about(self):
        got = self.run_js("""const out = []; const see = () => out.push([place(), words(), moves.splice(0)]);
            plan("active", "pending", "pending"); said("The project is empty."); see();
            said("Writing the score first."); see();
            plan("done", "active", "pending"); N.paintWorkNote(row, bubble, "", false); see();
            said("Now the page."); see();
            console.log(JSON.stringify(out));""")
        self.assertEqual(got, [[["step 0"], ["The project is empty."], ["open"]],
                               [["step 0"], ["Writing the score first."], ["resize"]],
                               [["step 0"], ["Writing the score first."], []],   # nothing moves until there is something new to say
                               [["step 1"], ["Now the page."], ["swap"]]])

    def test_without_a_plan_it_stands_over_the_tools_and_the_first_plan_takes_it_in(self):
        got = self.run_js("""said("Looking at the folder."); const before = place(); const p = plan("active", "pending"); const room = window.Acc.noteIntoPlan(p);
            console.log(JSON.stringify([before, room, place(), words(), window.Acc.noteIntoPlan(p)]));""")
        self.assertEqual(got, [["over the tools"], 20, ["step 0"], ["Looking at the folder."], 0])

    def test_quick_notes_do_not_chase_each_other(self):
        got = self.run_js("""said("The first."); const seen = []; for (const t of ["The second.", "The third.", "The fourth."]) { said(t, 100); seen.push(words()[0]); }
            later(1400); seen.push(words()[0]); console.log(JSON.stringify([seen, moves, row._note.list.length]));""")
        self.assertEqual(got, [["The first."] * 3 + ["The fourth."], ["open", "resize"], 4])

    def test_words_wait_until_their_call_comes_or_they_are_the_reply(self):
        got = self.run_js("""const is = (text, r = {}, wait = 0) => { const one = Object.assign(Object.create(row), { _answerAt: -1, _heldAt: -1 }, r); const now = N.stepIsNote(one, text, 5); if (!wait) return now; time += wait; return N.stepIsNote(one, text, 5); };
            const out = { note: is("Found it, looking for the parser."), two: is("Hit a 403.\\n\\nTrying the browser."), long: is("word ".repeat(80)), heading: is("## Result"),
              table: is("| a | b |"), list: is("- one"), numbered: is("1. one"), code: is("```js"), ending: is("Done.", { _noteRelease: true }), waited: is("Done, all of it.", {}, 2600),
              called: is("word ".repeat(80), { _callAt: 5 }), first: is("The parser is in src.", { _toolsRan: false }), few: is("The", { _toolsRan: false }),
              sets_out: is("I\\u2019ll look at the folder", { _toolsRan: false }), sets_out_long: is("Let me explain how it works", { _toolsRan: false }, 1300) };
            plan("active", "pending", "pending"); out.steps_left = is("Now the page, then the lookups.", {}, 9000); plan("done", "done", "active"); out.last_step = is("All of it works.", {}, 2600); plan("done", "done", "done"); out.all_done = is("Done.");
            console.log(JSON.stringify(out));""")
        self.assertEqual({k for k, v in got.items() if v}, {"note", "two", "called", "few", "sets_out", "steps_left"})

    def test_it_makes_way_for_the_reply_unless_it_is_open(self):
        got = self.run_js("""said("Looking at the parser first."); N.paintWorkNote(row, bubble, "", true); const gone = notes().length;
            said("Now the header of the file."); notes()[0].on.click(); N.paintWorkNote(row, bubble, "", true); const open = notes().length; notes()[0].on.click();
            console.log(JSON.stringify([gone, open, notes().length, moves]));""")
        self.assertEqual(got, [0, 1, 0, ["open", "close", "open", "resize", "close"]])

    def test_a_result_that_stays_as_text_is_no_note(self):
        got = self.run_js("""N.addNote(row, "Forty is the answer."); N.paintWorkNote(row, bubble, "", false, "Forty is the answer."); const none = notes().length;
            said("Saving it."); console.log(JSON.stringify([none, words()]));""")
        self.assertEqual(got, [0, ["Saving it."]])

    def test_plain_whole_words(self):
        got = self.run_js("""const show = t => { row._note?.el?.remove(); row._note = null; said(t); return words()[0] ?? null; };
            console.log(JSON.stringify([show("The `cf-ray` header\\n\\nis **there**, see [docs](https://x.y)."), show("## What I found\\n\\n| a | b |\\n|---|---|"), show("\\u2063\\n\\n"),
              show("A".repeat(20) + " word".repeat(70)).length, show("This is a whole sentence. ".repeat(40))]));""")
        self.assertEqual(got[:4], ["The cf-ray header is there, see docs.", "What I found", None, 370])
        self.assertTrue(got[4].endswith("sentence.") and 500 < len(got[4]) <= 600, got[4][-40:])


@unittest.skipUnless(shutil.which("node"), "needs node")
class BetweenThinkMarks(unittest.TestCase):
    """The app asks models to put their status between think marks. The note then stopped in
    the middle of a sentence the moment the closing mark came."""
    def words(self, buf, **row):
        split = SEND[SEND.index("  function splitThinking(buf) {"):SEND.index("  // Some reasoning templates stream an untagged scratchpad")]
        step = STREAM[STREAM.index("  function stepWords(row, split) {"):STREAM.index("  function paintStreamDelta(ctx) {")]
        fits = NOTE[NOTE.index("  const NOTE_MAX"):NOTE.index("  const HOLD_MS")] + NOTE[NOTE.index("  const fitsNote"):NOTE.index("  function noteWords")]
        half = read("web/ui/ui-stream-helpers.js"); half = half[half.index("  const HIDDEN_MARKS"):half.index("  // Does an unlabeled (or labeled) fence body")]
        return node(split + step + fits + half + """const splitCascade = content => ({ content });
            const state = { settings: { enable_thinking: %s }, reasoningCapability: { supported: true } };
            console.log(JSON.stringify(stepWords(%s, splitThinking(withoutHalfMark(%s)))));""" % (json.dumps(row.pop("thinking", True)), json.dumps(row), json.dumps(buf)))

    SAID = "the project is empty. i'll use a dependency-free python server with a static frontend."

    def test_the_whole_sentence_is_there_before_and_after_the_mark_closes(self):
        for buf in (f"<think>{self.SAID}", f"<think>{self.SAID}</th", f"<think>{self.SAID}</think>", f"<think>{self.SAID}</think>\n\n"):
            self.assertEqual(self.words(buf, _channelThinking=True), self.SAID, buf[-12:])
        self.assertEqual(self.words(f"<think>{self.SAID}</think>", thinking=False), self.SAID)

    def test_text_outside_the_marks_wins_and_real_thinking_stays_private(self):
        self.assertEqual(self.words(f"<think>{self.SAID}</think>Now the page.", _channelThinking=True), "Now the page.")
        self.assertEqual(self.words(f"<think>{self.SAID}</think>"), "")   # this model thinks out loud between the marks
        self.assertEqual(self.words("<think>" + "hm " * 200 + "</think>", _channelThinking=True), "")

    def test_each_step_is_read_by_itself(self):
        paint = STREAM[STREAM.index("  function paintStreamDelta(ctx) {"):STREAM.index("  // The engine's running speed")]
        self.assertIn("splitThinkingMemo(row, withoutHalfMark(_base ? newBuf.slice(_base) : newBuf))", paint)
        self.assertIn("splitThinking(buf.slice(row._answerBufBase || 0))", STREAM)


class WorkNoteWiringTests(unittest.TestCase):
    def test_note_text_is_never_markup(self):
        self.assertIn("esc(note.", NOTE)
        self.assertIn("p.textContent = text;", NOTE)

    def test_notes_never_go_back_into_the_reply(self):
        self.assertNotIn("answer-interim", STREAM + CSS)
        self.assertNotIn("stream-interim", STREAM)

    def test_held_text_returns_to_the_reply_when_the_turn_ends_early(self):
        finish = PACING[PACING.index("function streamPaceFinish"):]
        self.assertLess(finish.index("row._noteRelease = true"), finish.index("paintStreamDelta(p.ctx)"))

    def test_an_error_is_shown_even_if_the_reply_was_still_hidden(self):
        block = STREAM[STREAM.index('evt.type === "error"'):]
        block = block[:block.index("${esc(evt.error)}")]
        self.assertIn('bubble.classList.remove("hidden")', block)

    def test_words_said_with_a_change_of_the_plan_wait_for_it(self):
        self.assertIn('row._planComing = evt.name === "update_plan";', STREAM)
        self.assertIn("if (!row._planComing) paintWorkNote(", STREAM)
        plan = STREAM[STREAM.index('evt.type === "plan"'):STREAM.index('evt.type === "chat:note"')]
        self.assertLess(plan.index("renderPlanPanel("), plan.index("scheduleStreamPaint("))

    def test_a_note_is_never_cut_and_only_its_height_is_moved(self):
        rules = "".join(re.findall(r"[^\n]*work-note[^\n]*", CSS + DESIGN))
        self.assertNotRegex(rules, "ellipsis|nowrap|line-clamp|transform")
        self.assertRegex(CSS, r"prefers-reduced-motion: reduce\) \{\n  \.work-note-now > \.in \{ animation: none; \}")

    def test_the_plan_keeps_its_rows_apart_from_the_note(self):
        self.assertNotIn("stepsWrap.children", PLAN)
        self.assertIn("height: `${room}px`, opacity: 0", STEADY)


class StillThinking(unittest.TestCase):
    """With every step done the plan folds to one line. It says what the model still does
    until the reply starts: it looked finished while the summary was being thought up."""
    def test_the_folded_line_goes_on_with_what_the_model_does(self):
        self.assertIn('class="plan-done-now"', PLAN)
        say = SEND[SEND.index("  function sayThinking("):SEND.index("  // A finished plan is one line")]
        self.assertIn('sayBeside(container, /^Writing\\b/.test(text) ? "" : text)', say)
        self.assertIn("if (writing) sayBeside(container, \"\");", SEND)
        settle = SEND[SEND.index("  function settleThinking("):SEND.index("  window.Acc.sayThinking = sayThinking;")]
        self.assertIn('sayBeside(container, "");', settle)
        render = PLAN[PLAN.index("  function renderPlanPanel("):PLAN.index("  // The current step says when")]
        self.assertLess(render.index("window.Acc.sayThinking?.(think)"), render.index("settle?.();"))
        self.assertIn(".d-plan-folded .plan-done-now.on { opacity: 1; }", DESIGN)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_it_comes_once_and_goes_when_the_reply_starts(self):
        got = node("""const timers = []; globalThis.setTimeout = fn => timers.push(fn); const calls = [];
            const sayThinking = (el, text) => { calls.push(text); el.firstElementChild.textContent = text; };
            const set = new Set(), now = { firstElementChild: { textContent: "" }, classList: { toggle: (c, on) => on ? set.add(c) : set.delete(c) } };
            const line = { parentElement: { querySelector: () => now } }, out = []; const see = () => out.push([set.has("on"), now.firstElementChild.textContent]);
        """ + SEND[SEND.index("  function sayBeside("):SEND.index("  /** Done or stopped: the drawn arrow fades")] + """
            sayBeside(line, "Thinking"); sayBeside(line, "Thinking"); see(); sayBeside(line, ""); see(); timers.shift()(); see();
            sayBeside({ parentElement: { querySelector: () => null } }, "Thinking"); console.log(JSON.stringify([out, calls]));""")
        self.assertEqual(got, [[[True, "Thinking"], [False, "Thinking"], [False, ""]], ["Thinking"]])


if __name__ == "__main__":
    unittest.main()
