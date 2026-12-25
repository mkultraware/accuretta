"""Nothing in the chat moves without a reason: parts of a reply open and fold as one glide
(ui-steady.js), the page follows them without a jump (scrollToBottom), half-written marks
are held back (calmTail) and words that change do so where they stand."""
import json
import re
import shutil
import subprocess
import unittest

import bridge
from accuretta.server import http_handler

ROOT = bridge.ROOT
read = lambda path: (ROOT / path).read_text(encoding="utf-8").replace("\r\n", "\n")
APP, BENCH, DESIGN = read("web/css/app.css"), read("web/css/workbench.css"), read("web/css/design.css")
UTIL, SEND, STREAM = read("web/ui/ui-utilities.js"), read("web/ui/ui-send-stream.js"), read("web/ui/ui-streaming-fade.js")
STEADY, CARD = read("web/ui/ui-steady.js"), read("web/ui/ui-tool-card.js")


def node(code):
    out = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr[-1500:]
    return json.loads(out.stdout)


@unittest.skipUnless(shutil.which("node"), "needs node")
class HalfWrittenText(unittest.TestCase):
    def tail(self, *texts):
        return node("globalThis.window = globalThis;" + read("web/ui/ui-stream-helpers.js") + """
            const S = window.Acc.sections["stream-helpers"]({ _isKnownLang: () => true, isLikelyLiveWorkingNotes: () => false, maybeUnescapeJsonFence: x => x });
            console.log(JSON.stringify(%s.map(S.calmTail)));""" % json.dumps(texts))

    def test_a_bold_word_is_bold_from_its_first_letter(self):
        self.assertEqual(self.tail("The **three mis", "The **three**", "The **", "The *", "The **three*", "an *aside"),
                         ["The **three mis**", "The **three**", "The ", "The ", "The **three**", "an *aside*"])

    def test_code_and_links_come_whole(self):
        self.assertEqual(self.tail("Open `src/pas", "Open `src/passes.py`", "See [the no", "See [the notes](https://exa",
                                   "See [the notes](https://example.com) first", "**`half"),
                         ["Open ", "Open `src/passes.py`", "See ", "See ", "See [the notes](https://example.com) first", ""])

    def test_a_table_shows_whole_rows_and_never_as_text(self):
        head, rule = "| Check | Now |\n", "|---|--:|\n"
        self.assertEqual(self.tail("Done.\n\n| Che", "Done.\n\n" + head, "Done.\n\n" + head + "|--", head + rule, head + rule + "| Pas"),
                         ["Done.\n\n", "Done.\n\n", "Done.\n\n", head + rule, head + rule])

    def test_a_mark_that_has_only_begun_waits(self):
        self.assertEqual(self.tail("One.\n- ", "One.\n2.", "One.\n##", "One.\n- **"), ["One.\n"] * 4)

    def test_half_a_think_mark_is_never_shown(self):
        got = node("globalThis.window = globalThis;" + read("web/ui/ui-stream-helpers.js") + """
            const S = window.Acc.sections["stream-helpers"]({ _isKnownLang: () => true, isLikelyLiveWorkingNotes: () => false, maybeUnescapeJsonFence: x => x });
            console.log(JSON.stringify(["<", "<th", "<thinkin", "Done.</thin", "Hi <", "<th>", "a < b", "<div", "x</p", "<think>", "2 <3"].map(S.withoutHalfMark)));""")
        self.assertEqual(got, ["", "", "", "Done.", "Hi ", "<th>", "a < b", "<div", "x</p", "<think>", "2 <3"])

    def test_ordinary_text_is_left_alone(self):
        plain = ["2 * 3 is 6", "x ** y", "26 of 26 pass", "- a point\n- [ ] to do", "a `b` c **d** e", "Seen [1] in the list", "| a | b |\n|--|--|\n| 1 | 2 |\n"]
        self.assertEqual(self.tail(*plain), plain)

    def test_what_was_held_back_is_drawn_at_the_end(self):
        self.assertIn("&& !snapshot.heldBack", STREAM)
        self.assertIn("fence.inFence ? typed : calmTail(typed)", STREAM)


@unittest.skipUnless(shutil.which("node"), "needs node")
class Following(unittest.TestCase):
    """scrollToBottom against a small page: 500 px of window, `page.h` px of chat."""
    def follow(self, body):
        code = UTIL[UTIL.index("  let chatFollowBottom = true;"):UTIL.index("  function initChatJumpButton()")]
        return node("""
            let time = 0, frames = [], boxes = 0, above = 0;
            globalThis.window = { matchMedia: () => ({ matches: false }), Acc: { steady: { grown: () => { const b = { boxes, above }; boxes = above = 0; return b; }, hush() {} } } };
            globalThis.performance = { now: () => time };
            globalThis.requestAnimationFrame = fn => frames.push(fn);
            const page = { h: 900, min: 0, view: 500 }, state = { liveTurn: {} };
            const tall = () => Math.max(page.h, page.min);
            const inner = { lastElementChild: null, style: { get minHeight() { return page.min ? `${page.min}px` : ""; }, set minHeight(v) { page.min = parseFloat(v) || 0; } }, get offsetHeight() { return tall(); } };
            const scroller = { top: 0, get clientHeight() { return page.view; }, get scrollHeight() { return tall(); }, get scrollTop() { return this.top; }, set scrollTop(v) { this.top = Math.max(0, Math.min(v, tall() - page.view)); } };
            const $ = id => id === "#chat-scroll" ? scroller : inner;
            const step = () => { time += 8; const f = frames; frames = []; f.forEach(fn => fn(time)); return Math.round(scroller.top); };
        """ + code + body)

    def test_a_box_that_opens_is_kept_up_with_in_the_same_frame(self):
        got = self.follow("""scrollToBottom(true); time = 400; scrollToBottom();
            const out = []; for (let i = 0; i < 5; i++) { page.h += 20; boxes = 20; scrollToBottom(); out.push(scroller.top); }
            console.log(JSON.stringify(out));""")
        self.assertEqual(got, [420, 440, 460, 480, 500])

    def test_a_new_line_glides_and_never_overshoots(self):
        got = self.follow("""scrollToBottom(true); page.h += 24; scrollToBottom(); const out = [scroller.top];
            for (let i = 0; i < 60; i++) out.push(step()); console.log(JSON.stringify(out));""")
        self.assertEqual(got[0], 400, "the line comes in under the page, which stays for that frame")
        self.assertEqual(got[-1], 424)
        self.assertEqual(got, sorted(got))
        self.assertLessEqual(max(b - a for a, b in zip(got, got[1:])), 4)

    def test_what_folds_away_does_not_pull_the_page_down(self):
        got = self.follow("""scrollToBottom(true); const out = [scroller.top]; page.h -= 291; scroller.scrollTop = scroller.top; scrollToBottom(); out.push(scroller.top, page.min);
            page.h += 200; scrollToBottom(); out.push(scroller.top); scrollToBottom(true); out.push(page.min); console.log(JSON.stringify(out));""")
        self.assertEqual(got, [400, 400, 900, 400, 0])

    def test_a_plan_taller_than_the_window_folds_without_leaving_an_empty_page(self):
        # 100 px of message over an 800 px plan that folds to 40: the page comes back as far as
        # both are seen again, evenly along with the fold, and never the wrong way
        got = self.follow("""
            const at = h => ({ getBoundingClientRect: () => ({ top: 1000 - scroller.top, bottom: 1000 - scroller.top + h() }) });
            let plan = 800; page.h = 2000; const asked = at(() => 100), reply = { getBoundingClientRect: () => ({ bottom: 1100 - scroller.top + plan }) };
            inner.lastElementChild = Object.assign(reply, { classList: { contains: () => false } }); inner.querySelectorAll = () => [asked]; scroller.getBoundingClientRect = () => ({ top: 0 });
            page.h = 1900; scrollToBottom(true); time = 400; scrollToBottom(); const out = [scroller.top]; let was = 0;
            for (const p of [.1, .3, .6, .9, 1]) { plan = 800 - 760 * p; page.h = 1100 + plan; boxes = -760 * (p - was); window.Acc.steady.grown = () => ({ boxes, above: 0, busy: p < 1, rest: -760 * (1 - p), part: (p - was) / (1 - was) }); scroller.scrollTop = scroller.top; scrollToBottom(); was = p; out.push(Math.round(scroller.top)); }
            console.log(JSON.stringify([out, 1000 - scroller.top]));""")
        self.assertEqual(got, [[1400, 1358, 1273, 1146, 1018, 976], 24])

    def test_a_line_that_opens_over_the_reply_leaves_the_reply_where_it_is(self):
        # 38 px go away under the reply and come back over it, 8 at a time
        got = self.follow("""scrollToBottom(true); scrollToBottom(); page.h -= 38; scroller.scrollTop = scroller.top; scrollToBottom();
            let over = 0; const out = [];
            for (const px of [8, 10, 10, 10]) { over += px; page.h += px; boxes = above = px; scrollToBottom(); out.push(over - scroller.top); }
            console.log(JSON.stringify([out, frames.length]));""")
        self.assertEqual(got, [[-400] * 4, 0])

    def test_a_notice_over_the_message_box_moves_the_words_once_at_most(self):
        got = self.follow("""scrollToBottom(true); scrollToBottom(); const out = [];
            const see = view => { page.view = view; scroller.scrollTop = scroller.top; scrollToBottom(); out.push(scroller.top); for (let i = 0; i < 80; i++) step(); out.push(scroller.top); };
            see(448); see(500); see(448); see(500); page.h += 52; scrollToBottom(); out.push(scroller.top); console.log(JSON.stringify(out));""")
        # it comes: the words glide up. It goes and comes again: they stay, and the next words fill the room.
        self.assertEqual(got, [400, 452, 452, 452, 452, 452, 452, 452, 452])

    def test_the_phones_keyboard_is_no_notice(self):
        got = self.follow("""scrollToBottom(true); page.view = 260; scrollToBottom(); const out = [scroller.top]; page.view = 500;
            scroller.scrollTop = scroller.top; scrollToBottom(); out.push(scroller.top, page.min); console.log(JSON.stringify(out));""")
        self.assertEqual(got, [640, 400, 0])

    def test_a_reader_who_scrolled_up_is_left_there(self):
        got = self.follow("""scrollToBottom(true); setChatFollowBottom(false); scroller.top = 310; page.h += 300; scrollToBottom(); step();
            console.log(JSON.stringify([scroller.top, frames.length]));""")
        self.assertEqual(got, [310, 0])
        # also a little way up: the end being near doesn't pull them back
        listener = UTIL[UTIL.index('scroller.addEventListener("scroll"'):]
        self.assertLess(listener.index("scroller.scrollTop < lastTop - 1) chatFollowBottom = false"), listener.index("isNearBottom()"))

    def test_the_line_about_memory_does_not_scroll_hard(self):
        # scrollToBottom(true) means: another chat was opened. It ends every movement under way.
        lines = UTIL[UTIL.index("  function removeCompactionRow("):UTIL.index("  function hideToast(")]
        self.assertNotIn("scrollToBottom(true", lines)
        self.assertEqual(lines.count("openChatLine("), 5)
        self.assertNotIn("transform", re.search(r"@keyframes compaction-row-in \{.*?\n\}", APP, re.S).group(0))

    def test_the_browser_does_not_scroll_smoothly_by_itself(self):
        self.assertNotRegex(APP, r"\.chat-scroll \{[^}]*scroll-behavior: smooth")


class InPlace(unittest.TestCase):
    def test_words_and_rows_change_where_they_stand(self):
        css = APP + BENCH
        for name in ("words-in", "words-out", "tcard-row-in", "tcard-pop", "iac-morph-in", "scaleInBubble", "tl-row-in"):
            body = re.search(r"@keyframes %s \{(.*?)\n?\}\n" % name, css, re.S)
            self.assertIsNotNone(body, name)
            self.assertNotRegex(body.group(1), "transform|filter|top|margin", name)

    def test_the_active_step_is_not_bolder(self):
        rule = re.search(r"#plan-panel \.plan-step\.is-active \{([^}]*)\}", DESIGN).group(1)
        self.assertNotIn("font", rule)

    def test_a_file_name_keeps_its_place_when_writing_turns_into_wrote(self):
        self.assertIn(".tflow-verb::after { content: attr(data-wide);", DESIGN)
        self.assertIn("verbEl.dataset.wide = tflowEditVerb(name, true);", CARD)

    def test_a_part_takes_the_space_above_it_along(self):
        self.assertIn("#app #chat-inner .bubble-row:not(.user) > .bubble-col { gap: 0 var(--s4); margin-top: calc(-1 * var(--s16)); }", DESIGN)
        self.assertIn("#app #chat-inner .bubble-row:not(.user) > .bubble-col > * { margin-top: var(--s16); }", DESIGN)

    def test_moving_parts_respect_reduced_motion_and_a_hidden_window(self):
        self.assertIn("const still = () => !!calm?.matches || document.hidden;", STEADY)
        self.assertEqual(STEADY.count("still()"), 6)

    def test_the_file_is_served_and_loaded_before_it_is_used(self):
        self.assertIn("web/ui/ui-steady.js", http_handler.STATIC_WHITELIST)
        page = read("index.html")
        self.assertLess(page.index("/web/ui/ui-steady.js"), page.index("/web/js/app.js"))
        self.assertIn('Acc.sections["steady"]({ $, state });', read("web/js/app.js"))



class KeepsAFastScreensPace(unittest.TestCase):
    """A 240 Hz screen draws a picture every 4 ms. Fades wrapped again on every paint made
    a line of text cost 40 ms, and the page scrolled at 47 pictures a second."""
    def test_a_word_that_is_fading_is_not_wrapped_again(self):
        skip = re.search(r'STREAM_FADE_SKIP = "([^"]+)"', STREAM).group(1)
        self.assertIn(".stream-fresh", [s.strip() for s in skip.split(",")])

    def test_a_finished_fade_leaves_plain_text(self):
        self.assertIn('bubble.addEventListener("animationend", endStreamFade)', STREAM)
        end = STREAM[STREAM.index("function endStreamFade"):STREAM.index("function applyStreamFade")]
        self.assertIn("span.replaceWith(...span.childNodes)", end)
        self.assertIn("marked.containsNode(block, true)) return;", end, "words somebody is selecting stay as they are")

    def test_the_fade_makes_no_layers(self):
        fade = re.search(r"@keyframes stream-fresh-in \{(.*?)\n\}", APP, re.S).group(1)
        self.assertNotIn("opacity", fade)
        self.assertRegex(APP, r"\.stream-fresh \{ animation: stream-fresh-in [^;]*\); \}")   # nothing held after the end

    def test_the_jump_arrow_stays_away_while_the_page_follows(self):
        self.assertIn("const visible = distance > 140 && !(chatFollowBottom && followLag);", UTIL)

    def test_a_reply_has_its_finished_layout_while_it_is_written(self):
        holders = "#app :is(.bubble.agent, .stream-frozen, .stream-tail) > "
        for rule in ("* { margin: 0; }", ":is(p, ul, ol, blockquote, h1, h2, h3, h4) { max-width: 640px; }",
                     ":is(h1, h2, h3, h4) { margin-top: var(--s24); }"):
            self.assertIn(holders + rule, DESIGN)
        self.assertNotIn("#app .bubble.agent > ", DESIGN)

@unittest.skipUnless(shutil.which("node"), "needs node")
class TheWorkingLine(unittest.TestCase):
    def said(self, body):
        code = SEND[SEND.index("  const SAY_AFTER_MS"):SEND.index("  function updateThinkLine(")]
        return node("""
            let now = 0, timers = []; const said = [];
            globalThis.setTimeout = (fn, ms) => { const t = { fn, at: now + ms }; timers.push(t); return t; };
            globalThis.clearTimeout = t => { timers = timers.filter(x => x !== t); };
            const to = ms => { now = ms; const due = timers.filter(t => t.at <= now); timers = timers.filter(t => t.at > now); due.forEach(t => t.fn()); };
            const line = { _said: "Thinking…", classList: { contains: () => false } };
            const sayThinking = (c, text) => { if (text && c._said !== text) { c._said = text; said.push(now + " " + text); } };
        """ + code + body + "\nconsole.log(JSON.stringify(said));")

    def test_a_short_step_does_not_change_the_words(self):
        self.assertEqual(self.said('sayInTime(line, "Working…"); to(5); sayInTime(line, "Thinking…"); to(2000);'), [])

    def test_a_step_that_lasts_does(self):
        self.assertEqual(self.said('sayInTime(line, "Working…"); to(200); sayInTime(line, "Working…"); to(450); to(3000);'), ["450 Working…"])

    def test_a_label_that_keeps_counting_still_shows(self):
        got = self.said('for (let i = 0; i < 20; i++) { to(i * 100); sayInTime(line, `Writing a.py, ${i} KB`); } to(4000);')
        self.assertGreaterEqual(len(got), 3)

    def test_the_end_says_one_thing(self):
        self.assertIn("const finalLabel = window.Acc.workedLabel?.(row) ||", SEND)
        self.assertIn('answer.trim() && !isNote ? "Writing response" : thinkingLabel()', STREAM)


if __name__ == "__main__":
    unittest.main()
