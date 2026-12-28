# SPDX-License-Identifier: AGPL-3.0-only
"""What you send while a model works waits above the message box as a plain row (watchComposerInbox
in ui-file-tree.js): it shows until you press Hide, and it never turns into a card."""
import json
import re
import shutil
import subprocess
import unittest

import bridge

ROOT = bridge.ROOT
read = lambda path: (ROOT / path).read_text(encoding="utf-8").replace("\r\n", "\n")
TREE, DESIGN, BENCH, LOOKS = (read(p) for p in ("web/ui/ui-file-tree.js", "web/css/design.css", "web/css/workbench.css", "web/css/looks.css"))
STRIP = TREE[TREE.index("  const STRIP_CARDS = {"):TREE.index("  let approvalSyncStarted = false;")]

# Just enough of a page: elements with classes, and the few selectors the strip uses.
PAGE = """
class El {
  constructor(cls = "", kids = [], text = "") { this.names = new Set(cls.split(" ").filter(Boolean)); this.style = {}; this.kids = []; this.text = text; this.on = {}; this.attrs = {}; kids.forEach(k => this.appendChild(k)); }
  get children() { return this.kids; }
  get textContent() { return this.text + this.kids.map(k => k.textContent).join(""); }
  set textContent(t) { this.text = t; this.kids = []; }
  get classList() { const n = this.names; return { contains: c => n.has(c), add: c => n.add(c), remove: c => n.delete(c), toggle: (c, on = !n.has(c)) => { on ? n.add(c) : n.delete(c); } }; }
  appendChild(k) { k.parentElement = this; this.kids.push(k); return k; }
  is(one) { return [...one.replace(/:not\\((.*?)\\)/g, (_, x) => { one = this.is(x) ? "#never" : one; return ""; }).matchAll(/([.#])([\\w-]+)/g)].every(([, k, v]) => k === "." ? this.names.has(v) : this.id === v) && one !== "#never"; }
  matches(sel, scope) { const steps = sel.split(" > "); let el = this; for (const step of steps.reverse()) { if (!el || !(step === ":scope" ? el === scope : el.is(step))) return false; el = el.parentElement; } return true; }
  all() { return this.kids.flatMap(k => [k, ...k.all()]); }
  querySelectorAll(sel) { return this.all().filter(e => e.matches(sel, this)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  closest(sel) { for (let e = this; e; e = e.parentElement) if (e.matches(sel)) return e; return null; }
  contains(e) { return e === this || this.all().includes(e); }
  addEventListener(kind, f) { (this.on[kind] ||= []).push(f); }
  fire(kind, target) { (this.on[kind] || []).forEach(f => f({ target })); }
  setAttribute(k, v) { this.attrs[k] = v; } getAttribute(k) { return this.attrs[k]; }
}
const head = new El("message-queue-head", [], "Your updates"), list = new El("message-queue-list", [new El("queued-message", [], "one more thing")]);
const queue = Object.assign(new El("message-queue", [head, list]), { id: "message-queue" }), deck = Object.assign(new El("revealer-deck"), { id: "revealer-deck" });
const note = new El("bubble-editing-banner hidden", [], "a notice"), stack = new El("strip-stack", [deck, note, queue]), more = new El("strip-more");
const strip = new El("composer-projects", [new El("composer-inbox", [stack, more])]), outside = new El("chat");
const page = new El("", [strip, outside]);
globalThis.document = page; page.getElementById = id => page.all().find(e => e.id === id) || null;
globalThis.window = { Acc: {} }; let sync; globalThis.MutationObserver = class { constructor(f) { sync = f; } observe() {} };
globalThis.setTimeout = () => 0;
const click = el => { document.fire("pointerdown", el); stack.fire("click", el); sync(); };
const on = (el, cls) => el.classList.contains(cls);
const shown = () => on(queue, "strip-front") && on(queue, "strip-open");   // what the two style rules ask for
"""


def node(code):
    out = subprocess.run(["node", "-"], input=PAGE + STRIP + "watchComposerInbox();\nconst said = [];\n" + code + "\nconsole.log(JSON.stringify(said));",
                         capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr[-1500:]
    return json.loads(out.stdout)


@unittest.skipUnless(shutil.which("node"), "needs node")
class UntilYouPressHide(unittest.TestCase):
    def test_it_shows_at_once_and_hide_and_view_take_turns(self):
        self.assertEqual(node("said.push(shown()); click(head); said.push(shown()); click(head); said.push(shown());"), [True, False, True])

    def test_a_click_in_the_chat_leaves_it_as_it_was(self):
        self.assertEqual(node("click(outside); said.push(shown()); click(head); click(outside); said.push(shown());"), [True, False])

    def test_it_stays_hidden_for_the_next_update_and_shows_again_after_all_are_sent(self):
        self.assertEqual(node("""click(head); list.appendChild(new El("queued-message", [], "and this")); sync(); said.push(shown());
            queue.classList.add("hidden"); sync(); queue.classList.remove("hidden"); sync(); said.push(shown());"""), [False, True])

    def test_behind_a_notice_it_waits_in_the_list_and_opens_when_picked(self):
        self.assertEqual(node("""click(head); note.classList.remove("hidden"); sync(); said.push(shown(), more.textContent);
            more.fire("click", more); click(head); said.push(shown()); note.classList.add("hidden"); sync(); said.push(shown());"""), [False, "+1 more", True, True])

    def test_an_approval_in_the_chat_leaves_it_alone(self):
        self.assertEqual(node("window.Acc.makeRoomForApproval(['a']); sync(); said.push(shown()); window.Acc.makeRoomForApproval([]); said.push(shown());"), [True, True])

    def test_it_is_never_a_card(self):
        self.assertEqual(node("said.push(on(list, 'strip-body')); click(head); click(head); said.push(on(list, 'strip-body'));"), [False, False])


class TheRow(unittest.TestCase):
    def test_the_message_is_only_there_while_the_button_says_hide(self):
        self.assertRegex(DESIGN, r"#app \.strip-stack \.message-queue-list \{ display: none;")
        self.assertIn("#app .strip-stack .strip-front.strip-open > .message-queue-list { display: grid; }", DESIGN)
        self.assertIn('#app .strip-line.message-queue-head::after { content: "View";', BENCH)
        self.assertIn('#app .strip-front.strip-open > .strip-line.message-queue-head::after { content: "Hide"; }', BENCH)

    def test_no_theme_gives_it_a_look_of_its_own(self):
        self.assertFalse(re.search(r"message-queue|queued-message", LOOKS))

    def test_a_failed_update_has_the_phones_whole_width(self):
        self.assertIn('.queued-message[data-status="failed"] > .queued-message-body { flex-basis: 100%; }', read("web/css/phone.css"))


if __name__ == "__main__":
    unittest.main()
