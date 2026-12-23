"""Switching models from a phone: the page always says what is happening, and a request
the phone dropped half-way is followed up (model_load.load_status, ui-utilities.js)."""
import json
import shutil
import subprocess
import unittest

import bridge
from accuretta.server import model_load
from _patching import bridge_patch

ROOT = bridge.ROOT
read = lambda path: (ROOT / path).read_text(encoding="utf-8")


class LoadStatusTests(unittest.TestCase):
    def setUp(self):
        model_load._load_status.clear()
        self.addCleanup(model_load._load_status.clear)
        self.events = []
        p = bridge_patch("broadcast_event", self.events.append)
        p.start()
        self.addCleanup(p.stop)

    def load(self, result):
        def run(target):
            model_load._set_load_status(target, "loading")
            self.assertEqual(model_load.load_status()["state"], "loading")
            if isinstance(result, Exception):
                raise result
            return result
        with bridge_patch("_load_model", run):
            return model_load.load_model(" D:/m/a.gguf ")

    def test_ready_and_failed_are_remembered_and_told_to_every_page(self):
        self.assertEqual(self.load((200, {"ok": True, "ready": True}))[0], 200)
        self.assertEqual(model_load.load_status(), {"path": "D:/m/a.gguf", "state": "ready", "error": ""})
        self.load((500, {"ok": False, "error": "out of memory"}))
        self.assertEqual(model_load.load_status()["error"], "out of memory")
        self.assertEqual([e["state"] for e in self.events], ["loading", "ready", "loading", "failed"])

    def test_a_crash_while_loading_does_not_leave_it_loading(self):
        with self.assertRaises(RuntimeError):
            self.load(RuntimeError("boom"))
        self.assertEqual(model_load.load_status()["state"], "failed")

    def test_a_refused_model_never_shows_as_loading(self):
        code, _ = model_load.load_model("D:/not/there.gguf")
        self.assertEqual((code, model_load.load_status(), self.events), (400, {}, []))


@unittest.skipUnless(shutil.which("node"), "needs node")
class FollowLoadTests(unittest.TestCase):
    def follow(self, answers):
        code = """
        globalThis.window = globalThis; globalThis.setTimeout = f => { queueMicrotask(f); };
        const asked = []; const answers = %s; const state = {};
        const api = async (url, opts) => { if (opts) throw new TypeError("Load failed"); const a = answers.shift(); asked.push(1); if (a === "offline" || a === undefined) throw new TypeError("offline"); return a; };
        %s
        const any = new Proxy({ api, state }, { get: (t, k) => k in t ? t[k] : () => {}, has: () => true });
        const out = window.Acc.sections["utilities"](any);
        out.requestModelLoad("m.gguf").then(() => "ready", e => "error: " + e.message).then(r => console.log(JSON.stringify([r, asked.length, state.modelLoad?.state || ""])));
        """ % (json.dumps(answers), read("web/ui/ui-utilities.js"))
        out = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr[-1500:])
        return json.loads(out.stdout)

    def test_a_dropped_request_is_followed_until_the_model_is_up(self):
        loading = {"path": "m.gguf", "state": "loading", "error": ""}
        self.assertEqual(self.follow([loading, "offline", loading, {**loading, "state": "ready"}]), ["ready", 4, "ready"])

    def test_the_pcs_own_reason_is_shown(self):
        self.assertEqual(self.follow([{"path": "m.gguf", "state": "failed", "error": "out of memory"}])[0], "error: out of memory")

    def test_a_request_that_never_arrived_says_so(self):
        self.assertIn("no answer from the PC", self.follow([{}])[0])
        self.assertIn("no answer from the PC", self.follow(["offline"] * 25)[0])


class PhonePageTests(unittest.TestCase):
    PHONE = read("web/css/phone.css")

    def test_the_start_screen_shows_notices(self):
        self.assertIn("body.m-now #app .composer-wrap > .composer-projects:not(:has(.strip-front.notifications)) { display: none", self.PHONE)
        self.assertIn(".composer-wrap:has(> .composer-projects .strip-front.notifications) { z-index: 3; }", self.PHONE)

    def test_your_own_words_use_the_pages_colour(self):
        rule = self.PHONE.split(".bubble.user :is(p, li, strong, em, span, a, code, pre)")[1].split("}")[0]
        self.assertIn("color: inherit !important", rule)
        self.assertIn("-webkit-text-fill-color: currentColor !important", rule)

    def test_a_long_name_gives_way_to_the_buttons_beside_it(self):
        desk = read("web/css/workbench.css")
        self.assertIn("#model-pill .model-pill-name { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis;", desk)
        self.assertIn("#model-pill > :not(.model-pill-name) { flex: none; }", desk)

    def test_the_button_names_the_model_being_loaded(self):
        pill = read("web/ui/ui-mobile-preview.js")
        self.assertIn('state.modelLoad?.state === "loading"', pill)
        self.assertIn('evt.type === "models:load"', read("web/ui/ui-live-events.js"))


if __name__ == "__main__":
    unittest.main()
