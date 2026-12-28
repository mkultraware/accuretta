# SPDX-License-Identifier: AGPL-3.0-only
"""Links in the chat (ui-autolinker.js): an address shows its site, the rest of it stays in the
text so copying gives the whole address, and nothing is asked of another server to draw one."""
import json
import re
import shutil
import subprocess
import unittest

import bridge

ROOT = bridge.ROOT
read = lambda path: (ROOT / path).read_text(encoding="utf-8").replace("\r\n", "\n")
LINKS, DESIGN = read("web/ui/ui-autolinker.js"), read("web/css/design.css")

# What the chat's markdown does first: every text is escaped. Then what one sees, copies and opens.
RUN = """
const { autolinkChatHtml } = Acc.sections.autolinker();
const esc = s => s.replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const plain = s => s.replace(/<[^>]*>/g, "").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, "&");
const look = text => { const html = autolinkChatHtml(esc(text)); return { seen: plain(html.replace(/<span class="chat-link-rest">.*?<\\/span>/g, "")), copied: plain(html), opens: [...html.matchAll(/href="([^"]*)"/g)].map(m => plain(m[1])) }; };
"""


def node(code):
    out = subprocess.run(["node", "-"], input="globalThis.window = globalThis;" + LINKS + RUN + code, capture_output=True,
                         text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr[-1500:]
    return json.loads(out.stdout)


def look(*texts):
    return node(f"console.log(JSON.stringify({json.dumps(texts)}.map(look)));")


@unittest.skipUnless(shutil.which("node"), "needs node")
class WhatALinkShows(unittest.TestCase):
    def test_the_site_is_seen_and_the_whole_address_is_copied_and_opened(self):
        url = "https://github.com/a/b/blob/main/how-it-works.md?x=1&y=2#top"
        got, = look(f"It is in {url}, and more.")
        self.assertEqual(got, {"seen": "It is in github.com, and more.", "copied": f"It is in {url}, and more.", "opens": [url]})

    def test_punctuation_quotes_and_brackets_stay_outside(self):
        for text, seen, url in (("read https://a.com/b.", "read a.com.", "https://a.com/b"), ('"https://a.com/b"', '"a.com"', "https://a.com/b"),
                                ("(see 'https://a.com/b')", "(see 'a.com')", "https://a.com/b"), ("<https://a.com/b>", "<a.com>", "https://a.com/b"),
                                ("(https://en.wikipedia.org/wiki/Foo_(bar)).", "(en.wikipedia.org).", "https://en.wikipedia.org/wiki/Foo_(bar)")):
            got, = look(text)
            self.assertEqual((got["seen"], got["opens"], got["copied"]), (seen, [url], text))

    def test_it_shows_where_an_address_really_goes(self):
        trick, port, www = look("https://google.com@evil.com/x", "http://127.0.0.1:8787/p", "www.Example.com/Page")
        self.assertEqual((trick["seen"], port["seen"], www["seen"]), ("evil.com", "127.0.0.1:8787", "example.com"))
        self.assertEqual(www["opens"], ["https://www.Example.com/Page"])

    def test_its_own_words_are_kept_and_an_address_as_words_is_an_address(self):
        words, address, wiki = look("[Terms & more](https://a.com/t)", "[https://a.com/t](https://b.com/t)", "[Foo](https://en.wikipedia.org/wiki/Foo_(bar))")
        self.assertEqual((words["seen"], words["opens"]), ("Terms & more", ["https://a.com/t"]))
        self.assertEqual(address["seen"], "b.com")      # never the address it claims to be
        self.assertEqual((wiki["seen"], wiki["opens"]), ("Foo", ["https://en.wikipedia.org/wiki/Foo_(bar)"]))

    def test_nothing_written_in_an_address_becomes_markup(self):
        for text in ('https://a.com/"onmouseover="x', "[x](https://a.com/'\"onclick=1)", "[<img src=x onerror=1>](https://a.com)", "https://<b>a.com"):
            tags = node(f"console.log(JSON.stringify(autolinkChatHtml(esc({json.dumps(text)})).match(/<[^>]*>/g) || []));")
            for tag in tags:
                self.assertRegex(tag, r'^(</?span( class="chat-link-(rest|text)")?>|</a>|<a class="chat-link" href="[^"]*" target="_blank" rel="noopener noreferrer" data-link-url="[^"]*" data-link-host="[^"]*">)$')

    def test_while_it_is_written_the_words_stand_still_once_the_site_is_there(self):
        seen = node("""const url = "https://github.com/example/loader/blob/main/how-it-works.md?x=1", from = "https://github.com".length;
            console.log(JSON.stringify([...new Set([...url].slice(from).map((_, i) => look("in " + url.slice(0, from + i + 1)).seen))]));""")
        self.assertEqual([s.rstrip("/.?-") for s in seen], ["in github.com"] * len(seen))


class HowItIsDrawn(unittest.TestCase):
    def test_no_other_server_is_asked_for_an_icon(self):
        code = re.sub(r"/\*[\s\S]*?\*/|^\s*//.*$", "", LINKS, flags=re.M)
        self.assertIn("chat-link-text", code)
        self.assertFalse(re.search(r"<img|\.ico\b|https?://[a-z]|offline_active", code))

    def test_the_rest_of_the_address_takes_no_room(self):
        self.assertIn(":is(#app .bubble, .compare-pane-body, .doc-md) .chat-link-rest { font-size: 0; line-height: 0; white-space: nowrap; }", DESIGN)
        self.assertNotIn(".chat-link {", read("web/css/app.css"))      # the old box that could not break

    def test_the_hover_card_always_has_the_whole_address(self):
        card = read("web/ui/ui-hover-popover.js")
        self.assertIn("j.url ||= url;", card)
        self.assertIn('urlEl.textContent = data.url || "";', card[card.index("if (data.error)"):card.index("const host = data.host")])
        self.assertIn("const j = { error: String(e), url };", card)
        self.assertIn(".chat-link-popover-url { overflow: visible; white-space: normal; overflow-wrap: anywhere; }", DESIGN)


if __name__ == "__main__":
    unittest.main()
