"""File rows in the chat: at most the latest three, the newest at the bottom, and a
live "Writing <file>" row whose "+N" climbs while the model writes.

The count comes from the bridge (tool_progress "added"); the rows are checked by
running the real ui-tool-card.js in a page.
"""
import json
import unittest
from pathlib import Path

import bridge
from accuretta.agent.tool_call_stream import _added_lines, _maybe_emit_call_progress

ROOT = Path(__file__).resolve().parent.parent


class AddedLinesTests(unittest.TestCase):
    def test_a_file_counts_like_its_finished_row(self):
        text = 'one "quoted"\nprint("a\\n")\n\tthree\n'
        raw = json.dumps({"path": "a.py", "content": text})
        self.assertEqual(_added_lines(raw), 3)            # the \n inside print() is not a line
        self.assertEqual(_added_lines(raw[:raw.index("three") + 2]), 3)
        self.assertIsNone(_added_lines('{"path": "a.py", "con'))

    def test_a_cut_anywhere_never_fails_or_goes_down(self):
        raw = json.dumps({"path": "a.py", "content": "å\n\"x\"\\\n\u2603 end\n" * 5})
        counts = [_added_lines(raw[:i]) or 0 for i in range(len(raw))]
        self.assertEqual(counts, sorted(counts))
        self.assertEqual(_added_lines(raw), 15)

    def test_an_edit_counts_only_its_new_lines(self):
        raw = json.dumps({"path": "a.css", "edits": [
            {"old_text": "a\nb", "new_text": "a\nnew 1\nnew 2\nb"},
            {"old_text": "c", "new_text": "d"}]})
        self.assertEqual(_added_lines(raw), 3)
        self.assertEqual(_added_lines(raw[:raw.index("new 2")]), 1)

    def test_text_style_calls_count_too(self):
        raw = "<parameter=path>\na.py\n</parameter>\n<parameter=content>\none\ntwo\nthr"
        self.assertEqual(_added_lines(raw), 3)


class ProgressEventTests(unittest.TestCase):
    def stream(self, name, args, step=14):
        events, sent, raw = [], {}, json.dumps(args)
        for i in range(step, len(raw) + step, step):
            _maybe_emit_call_progress(events.append, sent, 0, name, raw[:i])
        return events

    def test_a_file_is_reported_as_soon_as_its_path_is_known(self):
        events = self.stream("write_file", {"path": "page.html", "content": "<p>line</p>\n" * 300})
        self.assertLess(events[0]["bytes"], 80)
        self.assertEqual({e["path"] for e in events}, {"page.html"})
        self.assertEqual({e["call"] for e in events}, {"0"})
        added = [e["added"] for e in events if "added" in e]
        self.assertEqual(added, sorted(added))
        self.assertGreater(added[-1], 270)
        self.assertLess(len(events), 30)                  # still one event per ~256 characters at most

    def test_other_calls_stay_quiet_until_they_are_long(self):
        self.assertEqual(self.stream("run_python", {"code": "print(1)\n" * 40}), [])
        long = self.stream("run_python", {"code": "print(1)\n" * 400})
        self.assertGreaterEqual(long[0]["bytes"], 1024)
        self.assertNotIn("added", long[0])


_PAGE = """<!doctype html><div id="app"><div id="chat-inner"><div class="tool-stack"></div></div></div>"""
_SETUP = """() => {
  const esc = s => String(s);
  const short = p => String(p).split("/").pop();
  const none = () => "";
  const card = window.Acc.sections["tool-card"]({
    $: s => document.querySelector(s), TOOL_ICON_MAP: {}, TOOL_SVG: {}, WRENCH_SVG: "",
    buildCommandsCardHtml: none, buildMcpCardHtml: none, buildWritesCardHtml: none, ensureMcpLogos: none,
    esc, isCommandTool: () => false, mcpDisplayName: s => s, mcpLogoHtml: none, previewWorkspaceSource: none,
    renderWebSearchChips: none, shortPath: short, state: { settings: {} },
    toolResultFailed: r => !!(r && r.error),
  });
  const stack = document.querySelector(".tool-stack");
  const cards = new Map();
  let n = 0;
  window.t = {
    draft: (path, added, call = 0, name = "write_file") => card.showToolDraft(stack, { name, path, added, call: String(call) }),
    start: (path, name = "write_file", args = {}) => { const id = "c" + (++n);
      card.startToolActivity(stack, cards, { name, call_id: id, arguments: { path, ...args } }); return id; },
    end: (id, name, result) => card.finishToolActivity(stack, cards, { name: name || "write_file", call_id: id, result }),
    drop: () => card.dropToolDrafts(stack),
    rows: () => [...document.querySelectorAll(".tcard-flow > .tflow-item")].map(i => [
      i.querySelector(".tflow-verb").textContent, i.querySelector(".tflow-target").textContent,
      i.querySelector(".tflow-meta").textContent.trim(),
      i.querySelector(".tflow-text").classList.contains("tflow-shimmer")]),
    head: () => document.querySelector(".tcard-flow-summary .tflow-sum-line:last-child")?.textContent || "",
    done: (path, added) => { const id = window.t.start(path); window.t.end(id, "write_file", { ok: true, path, added, deleted: 0 }); },
  };
}"""


@unittest.skipUnless(bridge._HAVE_PLAYWRIGHT, "Playwright isn't installed")
class FileRowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        for channel in ("msedge", "chrome", None):
            try:
                cls.browser = cls.pw.chromium.launch(channel=channel, headless=True)
                break
            except Exception:
                continue
        else:
            raise unittest.SkipTest("no browser to run the page in")
        cls.addClassCleanup(cls.browser.close)

    def page(self, width=1280, **kw):
        page = self.browser.new_page(viewport={"width": width, "height": 800}, **kw)
        self.addCleanup(page.close)
        page.set_content(_PAGE)
        page.add_script_tag(content=(ROOT / "web" / "ui" / "ui-tool-card.js").read_text(encoding="utf-8"))
        page.evaluate(_SETUP)
        return page

    def test_only_the_latest_three_show_newest_last(self):
        page = self.page()
        for i in range(5):
            page.evaluate(f"t.done('f{i}.html', {i + 1})")
        self.assertEqual([r[1] for r in page.evaluate("t.rows()")], ["f2.html", "f3.html", "f4.html"])
        self.assertEqual(page.evaluate("t.head()"), "2 earlier edits")
        # the older ones are still in the card's list
        self.assertEqual(page.evaluate("document.querySelectorAll('.tcard-row:not(.tcard-row-promoted)').length"), 2)

    def test_a_file_being_written_is_the_bottom_row_and_counts_up(self):
        page = self.page()
        for i in range(3):
            page.evaluate(f"t.done('f{i}.html', 1)")
        page.evaluate("t.draft('new.html', 0)")
        page.wait_for_timeout(200)
        page.evaluate("t.draft('new.html', 40)")
        seen = []
        for _ in range(30):
            seen.append(page.evaluate("t.rows().at(-1)")[2])
            page.wait_for_timeout(20)
        rows = page.evaluate("t.rows()")
        self.assertEqual([r[1] for r in rows], ["f1.html", "f2.html", "new.html"])
        self.assertEqual(rows[-1], ["Writing", "new.html", "+40", True])
        self.assertFalse(rows[0][3])
        self.assertGreater(len(set(seen)), 4)              # it climbs instead of jumping
        # the same row becomes the finished one
        page.evaluate("document.querySelectorAll('.tflow-item')[2].id = 'same'")
        page.evaluate("window.id = t.start('new.html')")
        self.assertEqual(page.evaluate("t.rows().at(-1)"), ["Writing", "new.html", "+40", True])
        page.evaluate("t.end(window.id, 'write_file', { ok: true, path: 'new.html', added: 42, deleted: 0 })")
        self.assertEqual(page.evaluate("t.rows().at(-1)"), ["Wrote", "new.html", "+42 \u22120", False])
        self.assertEqual(page.evaluate("[...document.querySelectorAll('.tflow-item')].findIndex(e => e.id === 'same')"), 2)

    def test_several_files_in_one_reply_stay_within_three(self):
        page = self.page(reduced_motion="reduce")
        for i in range(4):
            page.evaluate(f"t.draft('p{i}.html', 9, {i})")
        self.assertEqual(page.evaluate("t.rows()"), [["Writing", "p1.html", "+9", False],
                                                     ["Writing", "p2.html", "+9", False],
                                                     ["Writing", "p3.html", "+9", True]])
        for i in range(4):
            page.evaluate(f"t.done('p{i}.html', 9)")
        self.assertEqual([r[0] + " " + r[1] for r in page.evaluate("t.rows()")],
                         ["Wrote p1.html", "Wrote p2.html", "Wrote p3.html"])

    def test_a_call_that_never_starts_leaves_nothing_behind(self):
        page = self.page()
        page.evaluate("t.draft('gone.html', 3)")
        page.evaluate("t.drop()")
        self.assertEqual(page.evaluate("document.querySelectorAll('.tcard').length"), 0)
        page.evaluate("t.done('kept.html', 1)")
        page.evaluate("t.draft('gone.html', 3)")
        page.evaluate("t.drop()")
        self.assertEqual([r[1] for r in page.evaluate("t.rows()")], ["kept.html"])

    def test_a_rewrite_of_the_last_file_uses_its_row(self):
        page = self.page(reduced_motion="reduce")
        page.evaluate("t.done('same.html', 5)")
        page.evaluate("t.draft('same.html', 7)")
        self.assertEqual(page.evaluate("t.rows()"), [["Writing", "same.html", "+7", True]])
        page.evaluate("t.done('same.html', 8)")
        self.assertEqual(page.evaluate("t.rows()"), [["Wrote", "same.html", "+8 \u22120", False]])

    def test_an_edited_row_opens_to_its_changes(self):
        page = self.page()
        page.evaluate("""() => { const id = t.start('a.css', 'edit_file', { edits: [{ old_text: 'was', new_text: 'is' }] });
            t.end(id, 'edit_file', { ok: true, path: 'a.css', added: 1, deleted: 1 }); }""")
        page.click(".tflow-line")
        self.assertEqual(page.evaluate("[...document.querySelectorAll('.tflow-dt')].map(e => e.textContent)"), ["was", "is"])

    def test_phones_show_the_same_writing_row(self):
        page = self.page(width=390)
        self.assertTrue(page.evaluate("t.draft('a.html', 3)"))
        self.assertEqual(page.evaluate("document.querySelectorAll('.tcard').length"), 1)


if __name__ == "__main__":
    unittest.main()
