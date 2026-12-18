"""The effort picker keeps xHigh across a settings reload.

Picking a level saves a setting, and every save sends a settings:update that
reloads the settings. The reload used to accept only auto, low, medium and
high, so xHigh (Qwen's top level) went back to Default while the pill still
said xHigh: the slider reopened on its lowest stop and the next messages went
out at Default. Runs ui-data-loading.js in Node with stand-ins for the page.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
const fs = require("fs");
const vm = require("vm");
const [file, savedEffort] = process.argv.slice(-2);
const window = { Acc: { sections: {} } };
const ctx = vm.createContext({ window, localStorage: { getItem: () => null, setItem() {} },
                               console, setTimeout, Promise });
vm.runInContext(fs.readFileSync(file, "utf8"), ctx);
const state = { settings: {}, reasoningEffort: "xhigh" };
const rendered = [];
const section = window.Acc.sections["data-loading"]({
  $: () => null, api: async () => ({ reasoning_effort: savedEffort, theme: "light" }),
  currentClientHint() {}, detectClientOs() {}, esc: s => s, isMobile: () => false,
  normalizeTheme: t => t, refreshDraftPairs() {}, renderModelPill() {},
  renderReasoningEffort: () => rendered.push(state.reasoningEffort),
  renderRemoteAccess() {}, renderStatus() {}, renderWorkspaceIdentity() {},
  state, stopStreaming() {}, toast() {},
});
section.loadSettings().then(() => {
  process.stdout.write(JSON.stringify({ effort: state.reasoningEffort, rendered }));
}, e => { process.stdout.write(JSON.stringify({ error: String(e && e.stack || e) })); });
"""


@unittest.skipUnless(shutil.which("node"), "needs Node.js")
class EffortSurvivesReloadTests(unittest.TestCase):
    def reload_with(self, saved: str) -> dict:
        out = subprocess.run(["node", "-e", SCRIPT, str(ROOT / "web" / "ui" / "ui-data-loading.js"), saved],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        data = json.loads(out.stdout or "{}")
        self.assertNotIn("error", data, data.get("error"))
        return data

    def test_xhigh_stays_xhigh_and_the_pill_and_slider_are_redrawn(self):
        data = self.reload_with("xhigh")
        self.assertEqual(data["effort"], "xhigh")
        self.assertEqual(data["rendered"], ["xhigh"])

    def test_every_level_a_model_can_offer_survives(self):
        for level in ("auto", "minimal", "low", "medium", "high", "xhigh", "max"):
            self.assertEqual(self.reload_with(level)["effort"], level, level)

    def test_an_unknown_value_falls_back_to_default(self):
        self.assertEqual(self.reload_with("ludicrous")["effort"], "auto")


if __name__ == "__main__":
    unittest.main()
