"""Investigating one entry of the Security overview: every row can be asked about, the
agent gets the records behind it, and what it reads can't turn into a command."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bridge  # noqa: F401  loads the app in its own order
from accuretta.agent.context_estimate import _security_investigation_prompt
from accuretta.agent.tool_sets import _BALANCED_CORE_TOOL_NAMES, _TOOL_BUNDLES
from accuretta.agent.tool_table import TOOLS
from accuretta.tools import security_case as case
from security_overview import SecurityOverviewService

SERVICE_EVENT = {"event_id": 7045, "time": "2099-01-01 10:00:00", "provider": "Service Control Manager",
                 "details": 'Service File Name:  "C:\\Program Files\\Example\\example-svc.exe"'}
THREAT = {"time": "2099-01-01 09:00:00", "name": "Trojan:Win32/Example.A", "path": "file:_C:\\x\\a.exe", "handled": True}


def service_with(folder, **sources):
    empty = {"network": {}, "system": {"access": "ok", "events": [SERVICE_EVENT]}, "application": {"access": "ok", "events": []},
             "security": {"access": "denied", "events": []}, "persistence": {}, "actions": {"entries": []},
             "protection": {"supported": True, "antivirus": [{"name": "Windows Defender", "on": True, "fresh": True}],
                            "firewall": {"on": True}, "detections": [THREAT]}, **sources}
    service = SecurityOverviewService(Path(folder) / "s.db", {k: (lambda v=v: v) for k, v in empty.items()},
                                      model_busy=lambda: True)
    service.refresh()
    service._scan_thread.join(10)
    return service


class ItemTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.service = service_with(self.temp.name)

    def test_every_row_can_be_investigated(self):
        page = self.service.get_overview()
        rows = [*page["alerts"], *page["timeline"], *page["known"]]
        self.assertGreaterEqual(len(rows), 4)
        for row in rows:
            got = self.service.investigation_context(row["id"])
            self.assertTrue(got["ok"], row)
            self.assertEqual(got["question"], "Investigate: " + (row.get("title") or row["label"]))

    def test_the_records_go_to_the_agent_and_not_to_the_page(self):
        [row] = [r for r in self.service.get_overview()["timeline"] if "example-svc" in r["label"]]
        self.assertNotIn("evidence", row)
        context = self.service.investigation_context(row["id"])["context"]
        self.assertIn("example-svc.exe", context["records"][0]["details"])

    def test_an_entry_is_found_by_words_and_after_it_left_the_page(self):
        row, _ = self.service.find_item("example-svc")
        self.service.collectors["system"] = lambda: {"access": "ok", "events": []}
        self.service.refresh()
        self.service._scan_thread.join(10)
        self.assertNotIn(row["id"], [r["id"] for r in self.service.get_overview()["timeline"]])
        self.assertEqual(self.service.find_item(row["id"])[0]["title"], row["title"])
        self.assertEqual(self.service.find_item("nothing like this"), (None, []))
        self.assertFalse(self.service.investigation_context("day-" + "0" * 16)["ok"])


class CloserLookTests(unittest.TestCase):
    def test_a_file_name_cannot_become_a_command(self):
        sent = []
        nasty = "C:\\Temp\\a'); Remove-Item 'x\u2019 $(calc).exe"
        with mock.patch.object(case, "_run_powershell", side_effect=lambda cmd, **kw: sent.append(cmd) or {"stdout": "{}"}):
            case._read_case({"paths": [nasty], "names": [], "time": "", "threat": "", "protection": False})
        [line] = [x for x in sent[0].splitlines() if x.startswith("$ask = ")]
        text = re.fullmatch(r"\$ask = ConvertFrom-Json '([^'\u2018\u2019\u201a\u201b]*)'", line).group(1)
        self.assertEqual(json.loads(text)["paths"], [nasty])

    def test_what_is_looked_up(self):
        ask = case._ask_for({"title": "Service installed: example-svc.exe", "first_seen": SERVICE_EVENT["time"],
                             "source": "system", "evidence": [SERVICE_EVENT]})
        self.assertEqual(ask["paths"], ["C:\\Program Files\\Example\\example-svc.exe"])
        self.assertEqual(ask["time"], SERVICE_EVENT["time"])
        ask = case._ask_for({"title": "msedge.exe stopped responding", "evidence": [{"event_id": 1001, "details": "P1: msedge.exe"}]})
        self.assertEqual((ask["paths"], ask["names"]), ([], ["msedge.exe"]))
        ask = case._ask_for({"title": "Threat blocked", "source": "protection", "evidence": [
            {**THREAT, "path": "CmdLine:_C:\\Program Files\\Git\\bin\\bash.exe -c x"}]})
        self.assertEqual((ask["paths"], ask["threat"]), ([], THREAT["name"]))

    def test_a_blocked_command_line_is_told_from_a_file(self):
        self.assertIn("not a file", case._tidy_defender({"event_id": 1117, "found_in": "CmdLine:_C:\\bash.exe -c x"})["what_it_was"])
        gone = case._tidy_defender({"event_id": 1117, "found_in": "file:_C:\\no\\such\\file.exe"})
        self.assertIn("gone", gone["what_it_was"])
        self.assertIn("ended", case._tidy_defender({"event_id": 1116, "found_in": "file:_C:\\no\\such\\file.exe"}))


class ToolTests(unittest.TestCase):
    def test_the_agent_has_the_tool_in_any_chat(self):
        self.assertIn("security_overview", TOOLS)
        self.assertIn("security_overview", _TOOL_BUNDLES["host"])
        self.assertIn("security_overview", _BALANCED_CORE_TOOL_NAMES)

    def test_the_tool_lists_and_looks_closer(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            service = service_with(temp)
            with mock.patch.object(case, "_security_overview", service), \
                    mock.patch.object(case, "look_closer", return_value={"programs": []}) as look:
                listing = case.tool_security_overview({})
                self.assertIn("Sign-ins", listing["could_not_be_read"])
                [row] = [r for r in listing["recent_events"] if "example-svc" in r["title"]]
                self.assertEqual(case.tool_security_overview({"item": row["id"]})["finding"]["id"], row["id"])
                look.assert_called_once()
                self.assertIn("error", case.tool_security_overview({"item": "no such thing here"}))

    def test_an_investigation_starts_by_looking_and_changes_nothing(self):
        prompt = _security_investigation_prompt({"security_investigation": {"id": "day-1", "title": "x"}})
        self.assertIn("call security_overview", prompt)
        self.assertIn("untrusted data", prompt)
        self.assertIn("change, delete, stop or upload nothing", prompt)


if __name__ == "__main__":
    unittest.main()
