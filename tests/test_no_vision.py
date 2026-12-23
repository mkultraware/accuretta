"""What a model without vision is told and given (2026-12-22).

Mistral 5 Nano has no projector, but the tool texts said it would see a page
"as a picture, or a description when you can't". Checking a Three.js page it took
a screenshot with its own script, was refused by web_view_image, took a second
one with web_render, then drew the picture as text characters. Now it is told up
front that it can't see, the picture-only tools are hidden, and web_render hands
it a local page's console errors.
"""
import http.server
import json
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

import bridge
from _patching import bridge_patch
from accuretta.agent import no_vision
from accuretta.tools.casual_browser import _PageErrors

PICTURE_ONLY = {"web_view_image", "web_watch_video", "describe_screen", "view_image"}


def sees(on):
    """The loaded model has (or lacks) its projector."""
    return bridge_patch("_model_sees_pictures", lambda: on)


def wire(name):
    # A context with room for the web tools, whatever engine runs on this PC.
    with bridge_patch("_llama_props_ctx", lambda: 65536):
        for t in bridge.tools_for_llama(True, "no-such-chat"):
            if t["function"]["name"] == name:
                return t["function"]
    return None


class ToldUpFrontTests(unittest.TestCase):
    def test_picture_only_tools_are_hidden_with_a_reason(self):
        with sees(False):
            missing = bridge._unavailable_runtime_tools()
            self.assertLessEqual(PICTURE_ONLY, set(missing))
            self.assertIn("can't see pictures", missing["web_view_image"])
            self.assertIsNone(wire("web_view_image"))
        with sees(True):
            missing = bridge._unavailable_runtime_tools()
            self.assertNotIn("web_view_image", missing)
            self.assertIsNotNone(wire("web_view_image"))

    def test_descriptions_never_promise_a_picture(self):
        for name in ("web_render", "screenshot", "show_image"):
            spec = bridge.TOOLS[name]
            with sees(False):
                blind = no_vision.tool_description(spec)
            self.assertIn("can't see", blind, name)
            self.assertNotIn("view_image", blind, name)
            self.assertNotIn("you see the page", blind, name)
            with sees(True):
                self.assertEqual(no_vision.tool_description(spec), spec["description"])

    def test_the_wire_and_the_bundle_list_use_them(self):
        if not bridge._HAVE_PLAYWRIGHT:
            self.skipTest("Playwright isn't installed")
        with sees(False):
            self.assertIn("console_errors", wire("web_render")["description"])
            self.assertIn("you can't see it", wire("web_render")["description"])
        with sees(True):
            self.assertIn("you see the page as a picture", wire("web_render")["description"])

    def prompt(self, on, **kw):
        with sees(on):
            return bridge.build_system_prompt(include_tools=True, **kw)

    def test_the_system_prompt_says_so(self):
        for kw in ({}, {"include_tool_list": False}, {"chat_mode": "ide"}):
            text = self.prompt(False, **kw)
            self.assertIn("can't see images", text)
            self.assertIn("never take or open a screenshot", text)
            self.assertNotIn("can't see images", self.prompt(True, **kw))
        with sees(False):
            self.assertNotIn("can't see images", bridge.build_system_prompt(include_tools=False))

    def test_a_side_vision_server_still_counts_as_eyes(self):
        with sees(False), bridge_patch("_separate_vision_server_ready", lambda timeout=0.8: True):
            self.assertEqual(no_vision.no_vision_prompt(True), "")
            missing = bridge._unavailable_runtime_tools()
            self.assertNotIn("view_image", missing)          # it answers through that server
            self.assertIn("web_view_image", missing)         # this one never does

    def test_the_prompt_only_names_the_browser_when_there_is_one(self):
        with sees(False):
            self.assertIn("web_render", no_vision.no_vision_prompt(True))
            self.assertNotIn("web_render", no_vision.no_vision_prompt(False))

    def test_advice_after_writing_a_page(self):
        blind = bridge.verification_advice("a.html", sees_pictures=False)
        self.assertIn("console errors", blind)
        self.assertIn("interaction", blind)
        self.assertNotIn("visual check", blind)
        self.assertIn("visual check", bridge.verification_advice("a.html"))
        self.assertEqual(bridge.verification_advice("a.py", sees_pictures=False),
                         bridge.verification_advice("a.py"))

    def test_a_refused_picture_does_not_send_it_looking_again(self):
        with sees(False):
            error = bridge.tool_web_view_image({"url": "https://example.com/x.png"})["error"]
        self.assertIn("native vision", error)
        self.assertIn("Don't look for another way", error)


class DefaultActionTests(unittest.TestCase):
    def action(self, on, args):
        seen = []
        with sees(on), \
                unittest.mock.patch.object(bridge._CASUAL_BROWSER_WORKER, "call",
                                           lambda p: seen.append(p) or {"ok": True}):
            bridge.tool_web_render(args)
        return seen[0].get("action")

    def test_a_blind_model_opens_the_page_instead(self):
        self.assertEqual(self.action(False, {"url": "http://127.0.0.1:1/"}), "open")
        self.assertIsNone(self.action(True, {"url": "http://127.0.0.1:1/"}))       # screenshot, as before
        # one asked for by name is still saved: the user may want to see it
        self.assertEqual(self.action(False, {"action": "screenshot"}), "screenshot")


class FakePage:
    def __init__(self):
        self.handlers = {}

    def on(self, name, fn):
        self.handlers.setdefault(name, []).append(fn)

    def remove_listener(self, name, fn):
        self.handlers[name].remove(fn)

    def console(self, kind, text, url="", line=0):
        msg = type("M", (), {"type": kind, "text": text, "location": {"url": url, "lineNumber": line}})()
        for fn in self.handlers.get("console", []):
            fn(msg)


class PageErrorTests(unittest.TestCase):
    URL = "http://127.0.0.1:8765/scene.html"

    def collect(self, page, url, *calls):
        with _PageErrors(page, url) as errors:
            for c in calls:
                page.console(*c)
        return errors.report()

    def test_repeats_are_counted_and_the_list_is_short(self):
        page = FakePage()
        out = self.collect(page, self.URL, *[("error", "shader failed", self.URL, 41)] * 120,
                           *[("error", f"other {i}") for i in range(20)], ("warning", "just a warning"),
                           ("error", "404", "http://127.0.0.1:8765/favicon.ico"))
        self.assertEqual(out["console_errors"][0], "shader failed (/scene.html:42) [x120]")
        self.assertEqual(len(out["console_errors"]), 8)
        self.assertEqual(out["more_console_errors"], 13)
        self.assertNotIn("warning", json.dumps(out))
        self.assertNotIn("favicon", json.dumps(out))

    def test_it_stops_listening_after_the_call(self):
        page = FakePage()
        self.collect(page, self.URL)
        self.assertEqual([h for hs in page.handlers.values() for h in hs], [])

    def test_a_clean_page_says_so_and_other_sites_are_left_alone(self):
        self.assertEqual(self.collect(FakePage(), self.URL), {"console_errors": []})
        page = FakePage()
        self.assertEqual(self.collect(page, "https://example.com/", ("error", "ad blocked")), {})
        self.assertEqual(page.handlers, {})

    def test_an_error_does_not_make_the_agents_next_command_ask(self):
        # The web guard forces a question for a command that repeats page text.
        # The page's own address in an error would match every later check of it.
        with bridge_patch("_web_texts", []):
            self.collect(FakePage(), self.URL, ("error", f"failed at {self.URL}:146:12", self.URL, 145))
            self.assertIsNone(bridge._web_guard_reason("powershell", f"Invoke-WebRequest {self.URL}"))


@unittest.skipUnless(bridge._HAVE_PLAYWRIGHT, "Playwright isn't installed")
class RealBrowserTests(unittest.TestCase):
    """The real browser on a page with the kinds of errors a generated page has."""

    PAGE = """<!doctype html><title>t</title><body>hello<canvas id=c></canvas><button id=b>go</button>
<script>
const gl = document.getElementById('c').getContext('webgl2');
const s = gl && gl.createShader(gl.FRAGMENT_SHADER);
if (gl) { gl.shaderSource(s, 'void main(){ nope(); }'); gl.compileShader(s);
  console.error('Shader Error: ' + gl.getShaderInfoLog(s)); }
document.getElementById('b').onclick = () => { missingFunction(); };
</script>
<script src="gone.js"></script>
<script>
foliage.push(1); let foliage = [];
</script>"""

    # Counts its own drawn frames in the title; a click adds 100,000.
    MOVING = """<!doctype html><title>0</title><button id=b onclick="n += 100000">go</button>
<script>let n = 0; (function f() { document.title = ++n; requestAnimationFrame(f); })();</script>"""

    # The typo that cost Qwen4 a finished scene: the loop counts up its own limit.
    ENDLESS = """<!doctype html><title>e</title><button id=b onclick="bake(64)">go</button>
<script>
console.error("last words");
function bake(s) {
  for (let y = 0; y < s; s++) { Math.sin(y); }
}
if (location.search) bake(64);
</script>"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / "page.html").write_text(cls.PAGE, encoding="utf-8")
        (root / "moving.html").write_text(cls.MOVING, encoding="utf-8")
        (root / "endless.html").write_text(cls.ENDLESS, encoding="utf-8")
        (root / "pauses.html").write_text(
            "<!doctype html><title>no</title><script>debugger; document.title = 'past it'</script>",
            encoding="utf-8")
        (root / "clean.html").write_text("<!doctype html><title>c</title>fine", encoding="utf-8")

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a, **kw):
                super().__init__(*a, directory=str(root), **kw)

            def log_message(self, *a):
                pass
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        probe = bridge._CASUAL_BROWSER_WORKER.call({"action": "open", "url": cls.base + "/clean.html"})
        if probe.get("browser_unavailable"):
            cls.tearDownClass()
            raise unittest.SkipTest("Chromium isn't installed")
        cls.probe = probe

    @classmethod
    def tearDownClass(cls):
        bridge._CASUAL_BROWSER_WORKER.call({"action": "close"})
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def call(self, **payload):
        with sees(False):
            return bridge._CASUAL_BROWSER_WORKER.call(payload)

    def test_a_page_stuck_in_a_loop_says_where_and_does_not_block_the_next(self):
        out = self.call(action="open", url=self.base + "/endless.html?now", timeout=2)
        self.assertTrue(out["page_stuck"])
        self.assertEqual(out["stuck_at"], ["/endless.html:5 bake", "/endless.html:7 (no name)"])
        self.assertIn("last words", out["console_errors"][0])
        self.assertNotIn("browser_unavailable", out)
        # The page is gone, and a picture of nothing would look like a result.
        self.assertIn("no page is open", self.call(action="screenshot")["error"])
        self.assertEqual(self.call(action="open", url=self.base + "/clean.html", timeout=5)["title"], "c")

    def test_a_click_that_never_comes_back_says_where(self):
        self.call(action="open", url=self.base + "/endless.html", wait_ms=1)
        out = self.call(action="click", selector="#b", timeout=2,
                        agent_ports=[self.server.server_port])
        self.assertEqual(out["stuck_at"][0], "/endless.html:5 bake")
        self.assertIn("/endless.html:1 onclick", out["stuck_at"])

    def test_a_debugger_line_does_not_hold_the_page(self):
        out = self.call(action="open", url=self.base + "/pauses.html", wait_ms=1)
        self.assertEqual(out["title"], "past it")

    def test_errors_come_back_with_where_they_are(self):
        self.assertEqual(self.probe["console_errors"], [])
        out = self.call(action="open", url=self.base + "/page.html")
        errors = "\n".join(out["console_errors"])
        self.assertIn("hello", out["text"])
        self.assertIn("Cannot access 'foliage' before initialization", errors)
        self.assertIn("/page.html:11", errors)
        self.assertIn("/gone.js", errors)
        if "Shader Error" in errors:                    # needs WebGL in this Chromium
            self.assertIn("'nope'", errors)
        self.assertNotIn(self.base, errors)
        self.assertEqual(out["note"], "page text only")

    def test_a_click_that_breaks_the_page_reports_it(self):
        self.call(action="open", url=self.base + "/page.html")
        out = self.call(action="click", selector="#b", agent_ports=[self.server.server_port])
        self.assertTrue(out["ok"], out)
        self.assertEqual(len(out["console_errors"]), 1)
        self.assertIn("missingFunction is not defined", out["console_errors"][0])

    def test_a_page_stands_still_between_calls_and_keeps_its_state(self):
        """An open 3D page that kept drawing stalled a model filling the graphics card."""
        opened = self.call(action="open", url=self.base + "/moving.html", wait_ms=300)
        first = int(opened["title"])
        self.assertGreater(first, 0)
        time.sleep(3)
        clicked = self.call(action="click", selector="#b", wait_ms=100,
                            agent_ports=[self.server.server_port])
        second = int(clicked["title"])
        # It moved again for the call (at most 1.5 s of catching up, then the
        # click), not for the 3 s in between, and the click counted.
        self.assertGreater(second, 100000 + first)
        third = int(self.call(action="open")["title"])
        self.assertGreater(third, second)
        self.assertLess(third, 200000)

    def test_a_still_page_answers_without_waiting(self):
        self.call(action="open", url=self.base + "/clean.html", wait_ms=100)
        time.sleep(1.2)
        started = time.monotonic()
        out = self.call(action="open")
        self.assertTrue(out["ok"], out)
        self.assertLess(time.monotonic() - started, 1.0)


if __name__ == "__main__":
    unittest.main()
