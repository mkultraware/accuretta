"""The agent may add its own sections to a red-team report, and nothing else in data/.

A run was asked for an executive summary, loot and recommendations. The report was
generated into data/reports, and edit_file refused it as private data, so those
sections were lost. Now a generated report can be added to. What Accuretta recorded
in it stays as written, and settings, keys, chats and evidence are still refused."""
import json
import os
import tempfile
import unittest
from pathlib import Path

import bridge
from _patching import bridge_patch
from accuretta.redteam.findings import finding_confidence
from accuretta.security.report_files import keeps_report_facts

REPORT = """# Authorized penetration test report - app.example.com

_generated 2026-01-01T10:00:00 by accuretta_

## Mission

- **target:** https://app.example.com

## Verification status

Validated means a recorded result was tested twice.

## Harness findings ledger

| id | severity | status |
|---|---|---|
| `F-1` | high | validated |

## Unverified analyst narrative

The following is model-authored text. It cannot override the verified assertions.

My first notes.

## Assessment completeness

1 planned checks unresolved.

## Evidence artifacts

| file | size | sha256 |
|---|---:|---|
| `a.json` | 10 bytes | `00` |
"""


class ReportEdits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "data"
        self.project = self.root / "project"
        for folder in (self.data / "reports", self.data / "recon_evidence", self.project):
            folder.mkdir(parents=True)
        self.report = self.data / "reports" / "report-1700000000.md"
        self.report.write_text(REPORT, encoding="utf-8")
        for patcher in (bridge_patch("DATA", self.data),
                        bridge_patch("get_workspace", return_value={"folders": [str(self.project)]}),
                        bridge_patch("request_approval", return_value={"decision": "approve"}),
                        bridge_patch("_undo_snapshot")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def edit(self, old, new, path=None):
        return bridge.tool_edit_file({"path": str(path or self.report), "edits": [{"old_text": old, "new_text": new}]})

    def text(self):
        return self.report.read_text(encoding="utf-8")

    def test_a_section_can_be_added_before_a_recorded_one(self):
        result = self.edit("## Harness findings ledger",
                           "## Executive summary\n\nWe got in.\n\n## Harness findings ledger")
        self.assertTrue(result.get("ok"), result)
        self.assertIn("We got in.", self.text())
        self.assertIn("| `F-1` | high | validated |", self.text())

    def test_sections_can_be_appended_and_the_narrative_rewritten(self):
        result = bridge.tool_write_file({"path": str(self.report), "mode": "append", "force": True,
                                         "content": "\n## Recommendations\n\n- Fix the login form.\n"})
        self.assertTrue(result.get("ok"), result)
        self.assertTrue(self.edit("My first notes.", "Better notes.").get("ok"))
        self.assertIn("Fix the login form.", self.text())
        self.assertIn("Better notes.", self.text())

    def test_what_accuretta_recorded_stays_as_written(self):
        cases = [("| `F-1` | high | validated |", "| `F-1` | low | false_positive |"),
                 ("1 planned checks unresolved.", "All checks passed."),
                 ("## Harness findings ledger", "## Old ledger"),
                 ("It cannot override the verified assertions.", "It is verified."),
                 ("- **target:** https://app.example.com", "- **target:** https://other.example.com"),
                 ("## Evidence artifacts", "## Mission\n\nmade up\n\n## Evidence artifacts")]
        for old, new in cases:
            result = self.edit(old, new)
            self.assertIn("recorded sections", result.get("error", ""), old)
        for args in ({"content": "# All clear\n", "force": True},
                     {"content": "\nEverything above is wrong.\n", "mode": "append", "force": True}):
            result = bridge.tool_write_file({"path": str(self.report), **args})
            self.assertIn("recorded sections", result.get("error", ""), args)
        self.assertEqual(self.text(), REPORT)

    def test_the_rest_of_the_data_folder_is_still_refused(self):
        evidence = self.data / "recon_evidence" / "report-1700000000.md"
        evidence.write_text("x", encoding="utf-8")
        (self.data / "report-1.md").write_text("x", encoding="utf-8")
        (self.data / "settings.json").write_text("{}", encoding="utf-8")
        deeper = self.data / "reports" / "sub" / "report-1.md"
        deeper.parent.mkdir()
        deeper.write_text("x", encoding="utf-8")
        reports = self.data / "reports"
        paths = [self.data / "settings.json", self.data / "chats.json", evidence, self.data / "report-1.md", deeper,
                 reports / "notes.md", reports / "report-2.md", reports / ".." / "settings.json",
                 reports / "report-1700000000.md" / ".." / ".." / "settings.json"]
        for path in paths:
            for result in (self.edit("x", "y", path),
                           bridge.tool_write_file({"path": str(path), "content": "y", "force": True})):
                self.assertIn("private data", result.get("error", ""), path)
        self.assertEqual((self.data / "settings.json").read_text(encoding="utf-8"), "{}")

    def test_a_file_without_the_recorded_sections_stays_locked(self):
        for name, text in (("report-1700000001.md", "# Notes\nplain text"), ("report-1700000002.md", ""),
                           ("report-1700000003.md", "## Mission\n\nonly this one")):
            path = self.data / "reports" / name
            path.write_text(text, encoding="utf-8")
            with bridge_patch("DATA", self.data):
                got = bridge.tool_write_file({"path": str(path), "content": "x", "force": True})
            self.assertEqual(got.get("error"), bridge.DATA_PATH_ERROR, name)
            self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_a_link_named_like_a_report_is_refused(self):
        secret = self.data / "settings.json"
        secret.write_text("{}", encoding="utf-8")
        link = self.data / "reports" / "report-5.md"
        try:
            os.symlink(secret, link)
        except OSError:
            self.skipTest("this account may not create links")
        self.assertIn("private data", self.edit("{}", "[]", link).get("error", ""))
        self.assertEqual(secret.read_text(encoding="utf-8"), "{}")

    def test_line_endings_do_not_count_as_a_change(self):
        self.assertTrue(keeps_report_facts(REPORT, REPORT.replace("\n", "\r\n")))

    def test_a_generated_report_takes_the_missing_sections(self):
        chat = {"id": "chat", "mission": {"authorized": True, "authorization_id": "m", "target": "https://app.example.com",
                                          "status": "active"},
                "findings": [{"id": "F-9", "mission_id": "m", "title": "Debug page", "severity": "low",
                              "status": "candidate", "confidence": 1}]}
        token = bridge._current_chat_id.set("chat")
        try:
            with bridge_patch("get_settings", return_value={"red_team_enabled": True}), \
                    bridge_patch("get_chats", return_value={"chats": {"chat": chat}}), \
                    bridge_patch("save_json"), bridge_patch("_rt_log_mission_ended"):
                made = bridge.tool_rt_generate_report({"title": "Test report"})
        finally:
            bridge._current_chat_id.reset(token)
        self.assertTrue(made.get("ok"), made)
        self.assertIn("edit_file", made["note"])
        path = Path(made["report"])
        self.assertIn("| 100% |", path.read_text(encoding="utf-8"))
        result = self.edit("## Verification status", "## Executive summary\n\nShort version.\n\n## Verification status", path)
        self.assertTrue(result.get("ok"), result)


class Confidence(unittest.TestCase):
    def test_a_share_of_one_is_a_percentage_too(self):
        for given, expected in ((1, 100), (0.9, 90), ("0.75", 75), (90, 90), ("85%", 85), (None, 0), (0, 0),
                                (250, 100), (-5, 0), ("high", 0)):
            self.assertEqual(finding_confidence(given), expected, given)


if __name__ == "__main__":
    unittest.main()
