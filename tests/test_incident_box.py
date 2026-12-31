"""The message box while the incident response guide is loaded (web/ui/ui-incident-box.js)."""
import json
import shutil
import subprocess
import unittest

import bridge

ROOT = bridge.ROOT
read = lambda name: (ROOT / name).read_text(encoding="utf-8")

PAGE = r"""
const made = [], timers = [], listeners = {};
const classes = () => { const s = new Set(); return { add: c => s.add(c), remove: c => s.delete(c), contains: c => s.has(c) }; };
const input = { placeholder: "Ask, build or instruct", addEventListener: (n, f) => { listeners[n] = f; }, removeEventListener: n => { delete listeners[n]; } };
const wrap = { clientWidth: 306, clientHeight: 48, append: e => made.push(e) };
const box = { classList: classes(), querySelector: () => wrap };
const pen = { scale() {}, clearRect() {}, fillRect() {} };
globalThis.window = { devicePixelRatio: 2 };
globalThis.document = { hidden: false, querySelector: s => s === "#composer-input" ? input : box,
  createElement: () => ({ style: {}, setAttribute() {}, getContext: () => pen, remove() { made.splice(made.indexOf(this), 1); } }) };
globalThis.matchMedia = () => ({ matches: REDUCED });
globalThis.getComputedStyle = () => ({ color: "#111" });
globalThis.requestAnimationFrame = () => 1; globalThis.cancelAnimationFrame = () => {};
globalThis.setTimeout = f => timers.push(f); globalThis.clearTimeout = () => {};
"""
PLAY = r"""
const state = { chatId: "a", activeSkill: { name: "incident-response" }, chats: { chats: { a: { messages: [] }, b: { messages: [{ role: "user" }] } } } };
const { columns } = window.Acc.sections["dot-board"]({ scenes: {} });
const update = window.Acc.sections["incident-box"]({ columns, state });
const look = () => ({ dots: made.length, edge: box.classList.contains("guide-on"), grey: input.placeholder });
const out = {};
update(true); out.loading = look(); update(); out.redrawn = look(); listeners.input?.(); out.typed = look();
update(true); timers.at(-1)?.(); out.ended = look();
state.activeSkill = null; update(); out.unloaded = look();
state.activeSkill = { name: "incident-response" }; state.chatId = "b"; update(); out.used_chat = look();
state.activeSkill = { name: "other" }; update(true); out.other_skill = look();
state.activeSkill = { name: "incident-response" }; state.streaming = true; update(true); timers.at(-1)?.(); out.answering = look();
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class IncidentBoxTests(unittest.TestCase):
    def run_box(self, reduced):
        code = PAGE.replace("REDUCED", str(reduced).lower()) + read("web/ui/ui-dot-board.js") + read("web/ui/ui-incident-box.js") + PLAY
        done = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr[-1500:])
        return json.loads(done.stdout)

    ASK, USUAL = "Describe what happened", "Ask, build or instruct"

    def test_dots_play_once_and_stop_for_typing(self):
        out = self.run_box(False)
        self.assertEqual(out["loading"], {"dots": 1, "edge": False, "grey": self.USUAL})
        self.assertEqual(out["redrawn"]["dots"], 1, "a redraw of the label does not cut the dots off")
        self.assertEqual(out["typed"], {"dots": 0, "edge": True, "grey": self.ASK})
        self.assertEqual(out["ended"], {"dots": 0, "edge": True, "grey": self.ASK})

    def test_the_box_follows_the_chat(self):
        out = self.run_box(False)
        self.assertEqual(out["unloaded"], {"dots": 0, "edge": False, "grey": self.USUAL})
        self.assertEqual(out["used_chat"], {"dots": 0, "edge": True, "grey": self.USUAL}, "a chat under way is not asked again")
        self.assertEqual(out["other_skill"], {"dots": 0, "edge": False, "grey": self.USUAL})
        self.assertEqual(out["answering"], {"dots": 0, "edge": True, "grey": self.USUAL}, "loaded while the model answers")

    def test_reduced_motion_shows_the_end_state(self):
        self.assertEqual(self.run_box(True)["loading"], {"dots": 0, "edge": True, "grey": self.ASK})

    def test_the_person_loads_a_skill_directly(self):
        # invoke_tool refuses the same call after a few times; a click must always work.
        menu, server = read("web/ui/ui-mention-menu.js"), read("accuretta/server/http_handler.py")
        self.assertIn('api("/api/skills/load"', menu)
        self.assertNotIn("/api/tools/call", menu)
        route = server[server.index('if p == "/api/skills/load":'):server.index('if p == "/api/skills/clear":')]
        self.assertIn("tool_load_skill(", route)


if __name__ == "__main__":
    unittest.main()
