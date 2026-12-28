"""What the progress cards say while a run works and once it is over.

One card shape serves the security assessment, passive intelligence, frontend audit and
deep research: the last steps in plain words while it runs, the outcome when it ends.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "web" / "ui"

# A card that only writes down what it is told, so the sections can run without a page.
STUB = """
globalThis.window = globalThis;
const made = [];
const deck = { dataset: {}, appendChild() {}, querySelector: () => null };
globalThis.document = {
  getElementById: () => deck,
  querySelector: (s) => s.startsWith('#revealer-deck .') ? (made.at(-1)?.el ?? null) : deck,
};
"""
CARD = """
const words = Acc.sections['step-card']();
const stepCard = { ...words, create(spec) {
  const card = { spec, rows: [], total: '', status: '', done: false, el: { classList: { add() {} } },
    who() {}, start(step) { card.rows.push(step.text); }, finish(r) { card.rows.push(r?.text ?? r); },
    note(text, o = {}) { card.rows.push([text, o.result]); }, sum(text, tone) { card.total = [text, tone || '']; },
    state(text) { card.status = text; }, settle(rows, state) { card.done = true; card.final = rows; card.status = state; } };
  card.el._card = card; made.push(card); return card;
} };
const row = { _attackRailEnabled: true, querySelector: () => null };
"""
ASSESSMENT = """
const a = Acc.sections['assessment-progress']({ stepCard, isFrontendSecretAudit: () => false, isPassiveOsint: () => false });
a.attackRailMission(row, { status: 'active', target: 'example.com' });
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class StepCardTests(unittest.TestCase):
    def run_js(self, body: str, *sections: str):
        scripts = "".join((UI / f"ui-{name}.js").read_text(encoding="utf-8") + "\n" for name in ("step-card", *sections))
        out = subprocess.run(["node", "-"], input=STUB + scripts + CARD + body, capture_output=True, text=True,
                             encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr[-1500:])
        return json.loads(out.stdout)

    def test_steps_read_as_plain_words(self):
        seen = self.run_js("""console.log(JSON.stringify([
          stepCard.describe('http_request', { method: 'post', url: 'https://example.com/login' }).text,
          stepCard.describe('http_request', null).text, stepCard.describe('some_new_tool', {})]))""")
        self.assertEqual(seen[0], "POST /login")
        self.assertNotIn("undefined", seen[1])
        self.assertIsNone(seen[2])        # no words for it: no line, never a raw tool name

    def test_every_recon_tool_has_words(self):
        table = (ROOT / "accuretta" / "agent" / "tool_table.py").read_text(encoding="utf-8")
        tools = re.findall(r'^    "(recon_\w+)": \{', table, flags=re.M)
        self.assertGreater(len(tools), 8)
        seen = self.run_js(f"console.log(JSON.stringify({json.dumps(tools)}.map(t => stepCard.describe(t, {{}})?.text ?? '')))")
        self.assertEqual([t for t, text in zip(tools, seen) if not text or "_" in text or "undefined" in text], [])

    def test_odd_results_never_break_a_step(self):
        seen = self.run_js("""
          const odd = [null, undefined, 'text', 7, [], {}, { error: 'x' }, { error: { a: 1 } }, { count: null }];
          const tools = ['http_request', 'recon_dns', 'web_search', 'web_fetch', 'run_python', 'jwt_tool', 'some_new_tool'];
          console.log(JSON.stringify(tools.flatMap(t => odd.map(r => {
            const o = stepCard.outcome(t, r); return String(o?.text ?? o ?? ''); }))))""")
        self.assertEqual(len(seen), 63)
        for text in seen:
            self.assertNotRegex(text, r"undefined|NaN|\[object|null")

    def test_only_confirmed_findings_are_counted(self):
        first, both, end = self.run_js(ASSESSMENT + """
          const f = (id, title, severity, status) => a.attackRailToolResult(row, 'record_finding', { finding: { id, title, severity, status } });
          const card = made[0], out = [];
          f('1', 'Version in a header', 'low', 'candidate'); out.push(card.total);
          f('2', 'Admin page is open', 'high', 'validated');
          f('3', 'Not real', 'high', 'candidate'); f('3', 'Not real', 'high', 'false_positive'); out.push(card.total);
          a.attackRailToolResult(row, 'rt_generate_report', { mission_status: 'closed', unresolved_planned_checks: 2 });
          out.push(card.final.map(r => [r.text, r.result])); console.log(JSON.stringify(out));""", "assessment-progress")
        self.assertEqual(first, ["1 unconfirmed", "warm"])
        self.assertEqual(both, ["1 finding", "hot"])
        self.assertEqual(end, [["Admin page is open", "high"], ["Version in a header", "unconfirmed"],
                               ["Report ready", "2 checks unresolved"]])

    def test_a_stopped_assessment_does_not_claim_a_report(self):
        end = self.run_js(ASSESSMENT + """a.attackRailFinalize(row);
          console.log(JSON.stringify([made[0].done, made[0].status, made[0].final.map(r => r.text)]));""", "assessment-progress")
        self.assertEqual(end, [True, "Stopped before report", ["No confirmed findings", "Stopped before report"]])

    def test_the_audit_card_never_shows_a_key(self):
        end = self.run_js("""
          const a = Acc.sections['exposure-rail']({ stepCard });
          a.secretRailMission(row, { engagement: 'frontend_secrets', status: 'active', target: 'https://example.com/' });
          a.secretRailToolStart(row, 'scan_js_secrets');
          a.secretRailToolResult(row, 'scan_js_secrets', { files_scanned: 3, verified_structure_count: 1, high_confidence_count: 0,
            candidates_included: true, candidate_count: 1, endpoint_count: 4, findings: [
              { confidence: 'verified_structure', source: 'https://example.com/js/main.js?token=IN-THE-ADDRESS', value: 'THE-KEY', match: 'THE-KEY' },
              { confidence: 'candidate', source: 'https://example.com/js/maybe.js', value: 'THE-KEY' }] });
          console.log(JSON.stringify([made[0].rows, made[0].total, made[0].final, made[0].status]));""", "exposure-rail")
        text = json.dumps(end)
        self.assertNotIn("THE-KEY", text)
        self.assertNotIn("IN-THE-ADDRESS", text)
        self.assertIn("main.js", text)
        self.assertNotIn("maybe.js", text)      # uncertain ones are not listed as keys
        self.assertIn("1 exposed key", text)


if __name__ == "__main__":
    unittest.main()
