# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for cross-platform remote helper devices (Windows, macOS, Linux):
join-code lifecycle, bearer auth & revocation, live Windows PowerShell helper
end-to-end execution, Unix Python helper syntax, Windows/Linux Soft gating,
and multi-device target switching.
"""
import ast
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import bridge
from _patching import bridge_patch
from accuretta.security import mac_gate
from accuretta.tools import remote_agent
from accuretta.tools import remote_helpers
from accuretta.tools import remote_machines
from accuretta.tools import remote_pairing
from accuretta.tools import remote_tools


def _clear_agent_state():
    with remote_agent._LOCK:
        remote_agent._JOIN_CODES.clear()
        remote_agent._LIVE_AGENTS.clear()


class _AgentTestHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _bearer(self):
        auth = str(self.headers.get("Authorization") or "").strip()
        return auth[7:].strip() if auth.lower().startswith("bearer ") else ""

    def _send_json(self, status, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.request.urlparse(self.path)
        qs = urllib.request.parse_qs(parsed.query)
        if parsed.path == "/api/remote/agent/script":
            script, err = remote_agent.render_agent_script(
                (qs.get("code") or [""])[0],
                (qs.get("os") or ["windows"])[0],
            )
            if not script:
                self.send_response(400)
                self.end_headers()
                self.wfile.write(err.encode("utf-8"))
                return
            data = script.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if parsed.path == "/api/remote/agent/source":
            script, err = remote_agent.render_agent_source(
                self._bearer(), (qs.get("os") or ["windows"])[0]
            )
            if not script:
                self.send_response(401)
                self.end_headers()
                self.wfile.write(err.encode("utf-8"))
                return
            data = script.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        body = json.loads(raw.decode("utf-8")) if raw else {}
        if self.path == "/api/remote/agent/register":
            res = remote_agent.register_agent(body, peer_ip="100.64.0.22")
            return self._send_json(200 if res.get("ok") else 400, res)
        if self.path == "/api/remote/agent/poll":
            st, res = remote_agent.poll_agent_job(self._bearer(), meta=body, wait_s=1.0)
            return self._send_json(st, res)
        if self.path == "/api/remote/agent/result":
            st, res = remote_agent.submit_agent_result(self._bearer(), body)
            return self._send_json(st, res)
        if self.path == "/api/remote/agent/disconnect":
            st, res = remote_agent.disconnect_agent_by_token(self._bearer())
            return self._send_json(st, res)
        self._send_json(404, {"ok": False})


class RemoteAgentLifecycleTests(unittest.TestCase):
    def setUp(self):
        _clear_agent_state()
        self.addCleanup(_clear_agent_state)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.machines_file = Path(self.tmp.name) / "machines.json"
        self.p1 = mock.patch.object(remote_machines, "REMOTE_MACHINES_FILE", self.machines_file)
        self.p2 = mock.patch.object(remote_pairing, "REMOTE_MACHINES_FILE", self.machines_file)
        self.p3 = mock.patch.object(remote_pairing, "REMOTE_DIR", Path(self.tmp.name))
        self.p4 = mock.patch.object(remote_agent, "broadcast_event")
        for p in (self.p1, self.p2, self.p3, self.p4):
            p.start()
            self.addCleanup(p.stop)

    def test_join_code_is_single_use_and_unix_script_parses(self):
        created = remote_agent.create_remote_connect_code(
            target_os="linux",
            label="DevBox",
            allowed_roots=["~/Projects"],
            autostart=False,
            base_url="https://home.tail.ts.net",
        )
        self.assertTrue(created["ok"])
        self.assertIn("curl -fsSL", created["command"])
        script, err = remote_agent.render_agent_script(created["code"], "unix")
        self.assertEqual(err, "")
        self.assertIsNotNone(script)
        ast.parse(script)  # Must be valid Python 3 syntax.

        reg1 = remote_agent.register_agent({
            "code": created["code"],
            "hostname": "devbox",
            "username": "alice",
            "os": "Linux",
            "home": "/home/alice",
            "resolved_roots": ["/home/alice/Projects"],
        }, peer_ip="100.64.0.9")
        self.assertTrue(reg1["ok"])
        self.assertEqual(reg1["label"], "DevBox")
        # Ephemeral session does not touch machines.json.
        self.assertFalse(self.machines_file.exists())

        # Second redemption of the same code must fail.
        reg2 = remote_agent.register_agent({"code": created["code"], "os": "Linux"})
        self.assertFalse(reg2["ok"])

        # Source endpoint works with issued bearer token and fails without it.
        src, err2 = remote_agent.render_agent_source(reg1["token"], "unix")
        self.assertEqual(err2, "")
        ast.parse(src)
        bad_src, _ = remote_agent.render_agent_source("wrong-token", "unix")
        self.assertIsNone(bad_src)

    def test_persistent_autostart_agent_reconnects_and_revokes(self):
        created = remote_agent.create_remote_connect_code(
            target_os="windows",
            label="Work Laptop",
            allowed_roots=["~/Desktop", "D:/Work"],
            autostart=True,
            base_url="https://home.tail.ts.net",
        )
        self.assertTrue(created["ok"])
        self.assertIn("powershell -NoProfile", created["command"])
        reg = remote_agent.register_agent({
            "code": created["code"],
            "hostname": "WORK-LAP",
            "username": "bob",
            "os": "Windows",
            "home": r"C:\Users\bob",
            "resolved_roots": [r"C:\Users\bob\Desktop", r"D:\Work"],
        }, peer_ip="100.64.0.15")
        self.assertTrue(reg["ok"])
        self.assertTrue(self.machines_file.exists())

        # Token is stored only as a SHA-256 hash, never plaintext.
        stored_text = self.machines_file.read_text(encoding="utf-8")
        self.assertNotIn(reg["token"], stored_text)
        self.assertIn(hashlib.sha256(reg["token"].encode()).hexdigest(), stored_text)

        # Simulate server restart (clear live in-memory map); saved machine shows offline.
        with remote_agent._LOCK:
            remote_agent._LIVE_AGENTS.clear()
        listed = remote_machines._list_all_remote_machines()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["status"], "offline")

        # Polling with the saved bearer token brings it back online automatically.
        st, body = remote_agent.poll_agent_job(reg["token"], wait_s=0.05)
        self.assertEqual(st, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(remote_machines._remote_machine(reg["machine_id"])["status"], "ready")

        # Removing the pairing revokes the token immediately.
        rem = remote_pairing.remove_remote_pairing(reg["machine_id"])
        self.assertTrue(rem["ok"])
        st2, body2 = remote_agent.poll_agent_job(reg["token"], wait_s=0.05)
        self.assertEqual(st2, 401)
        self.assertTrue(body2["disconnect"])


class RemoteWindowsAndLinuxGatingTests(unittest.TestCase):
    def test_windows_remote_paths_and_refusals(self):
        row = {
            "id": "agt-win1",
            "label": "Win Laptop",
            "os": "Windows",
            "transport": "agent",
            "home": r"C:\Users\bob",
            "allowed_roots": ["~/Desktop", "D:/Projects"],
            "resolved_roots": [r"C:\Users\bob\Desktop", r"D:\Projects"],
            "status": "ready",
        }
        self.assertEqual(
            remote_tools._normalize_remote_path(row, "~/Desktop/app.py"),
            r"C:\Users\bob\Desktop\app.py",
        )
        self.assertEqual(
            remote_tools._normalize_remote_path(row, "d:/projects/sub/a.txt"),
            r"d:\projects\sub\a.txt",
        )
        with self.assertRaises(ValueError):
            remote_tools._normalize_remote_path(row, r"C:\Windows\System32\drivers\etc\hosts")

        self.assertTrue(remote_tools._remote_command_is_read_only("netsh wlan show networks mode=bssid", "Windows"))
        self.assertTrue(remote_tools._remote_command_is_read_only("ipconfig /all", "Windows"))
        self.assertFalse(remote_tools._remote_command_is_read_only("ipconfig /flushdns", "Windows"))
        self.assertFalse(remote_tools._remote_command_is_read_only("whoami; del foo", "Windows"))

        for bad in (
            "diskpart /s wipe.txt",
            "Set-MpPreference -DisableRealtimeMonitoring $true",
            "netsh advfirewall set allprofiles state off",
            "reg delete HKLM\\Software\\Test",
            "Start-Process cmd -Verb RunAs",
        ):
            self.assertTrue(remote_tools._remote_command_refusal(bad, "Windows"), bad)

    def test_windows_and_linux_soft_gating(self):
        win_details = {
            "machine": "agt-win1",
            "remote_os": "Windows",
            "mac_home": r"C:\Users\bob",
            "mac_roots": [r"C:\Users\bob\Desktop", r"C:\Users\bob\Documents"],
        }
        self.assertEqual(mac_gate.mac_shell_concerns("Get-ChildItem ~/Desktop", win_details), [])
        self.assertTrue(mac_gate.mac_shell_concerns(r"reg add HKCU\Software\Run /v X /d Y", win_details))
        self.assertTrue(mac_gate.mac_shell_concerns("schtasks /create /tn X /tr calc.exe", win_details))
        self.assertTrue(mac_gate.mac_shell_concerns("Restart-Computer -Force", win_details))
        self.assertTrue(mac_gate.mac_shell_concerns(r"Remove-Item -Recurse -Force C:\Users\bob\Desktop\proj", win_details))
        self.assertEqual(
            mac_gate.mac_shell_concerns(r"Remove-Item -Recurse -Force C:\Users\bob\Desktop\proj\build", win_details),
            [],
        )

        lin_details = {
            "machine": "agt-lin1",
            "remote_os": "Linux",
            "mac_home": "/home/bob",
            "mac_roots": ["/home/bob/Desktop", "/home/bob/Projects"],
        }
        self.assertEqual(mac_gate.mac_shell_concerns("ls ~/Projects && git status", lin_details), [])
        self.assertTrue(mac_gate.mac_shell_concerns("systemctl restart nginx", lin_details))
        self.assertTrue(mac_gate.mac_shell_concerns("ufw disable", lin_details))

    def test_multi_os_target_switching(self):
        chat_id = "multi-os-switch-test"
        bridge._set_current_chat(chat_id)
        bridge._client_context_by_chat[chat_id] = {
            "execution_target": "host",
            "_user_text": "Check Wi-Fi channels on the Windows laptop.",
        }
        self.addCleanup(bridge._client_context_by_chat.pop, chat_id, None)
        self.addCleanup(bridge._set_current_chat, "")

        win_row = {"id": "agt-win", "label": "Friend Laptop", "hostname": "FRIEND-WIN", "os": "Windows", "status": "ready", "enabled": True}
        mac_row = {"id": "mac-1", "label": "My MacBook", "hostname": "my-mac", "os": "macOS", "status": "ready", "enabled": True}
        with bridge_patch("_ready_remote_machines", return_value=[win_row, mac_row]):
            res = bridge.tool_switch_execution_target({"target": "windows"})
            self.assertTrue(res["ok"])
            self.assertEqual(res["execution_target"], "agt-win")
            self.assertEqual(res["target_os"], "Windows")

            bridge._client_context_by_chat[chat_id]["_user_text"] = "Run it on My MacBook."
            res2 = bridge.tool_switch_execution_target({"target": "My MacBook"})
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["execution_target"], "mac-1")

    def test_http_handler_csrf_and_origin_guards(self):
        from accuretta.server import http_handler

        def make_req(command, path, headers=None, client_ip="100.64.0.10"):
            h = http_handler.Handler.__new__(http_handler.Handler)
            h.command = command
            h.path = path
            h.client_address = (client_ip, 50000)
            hdrs = {"Host": "home.tail.ts.net"}
            if headers:
                hdrs.update(headers)
            h.headers = hdrs
            return h

        # Helper POST endpoints allow non-browser Tailscale peers without CSRF token.
        for ep in ("/api/remote/agent/register", "/api/remote/agent/poll",
                   "/api/remote/agent/result", "/api/remote/agent/disconnect"):
            self.assertTrue(make_req("POST", ep)._request_ok(), ep)
            # Browser cross-site Origin must be rejected.
            self.assertFalse(make_req("POST", ep, {"Origin": "https://evil.example"})._request_ok(), ep)
            # Non-Tailscale LAN peer must be rejected.
            self.assertFalse(make_req("POST", ep, client_ip="192.168.1.50")._request_ok(), ep)

        # Browser-only connect/detach endpoints strictly require the CSRF token.
        for ep in ("/api/remote/agent/connect", "/api/remote/agent/detach"):
            self.assertFalse(make_req("POST", ep)._request_ok(), ep)
            self.assertTrue(
                make_req("POST", ep, {"X-Accuretta-Token": http_handler._REQUEST_TOKEN})._request_ok(),
                ep,
            )


@unittest.skipUnless(os.name == "nt", "Live PowerShell helper end-to-end test runs on Windows")
class LiveWindowsPowerShellHelperE2ETest(unittest.TestCase):
    def setUp(self):
        _clear_agent_state()
        self.addCleanup(_clear_agent_state)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.allowed = Path(self.tmp.name) / "Allowed"
        self.outside = Path(self.tmp.name) / "Outside"
        self.workspace = Path(self.tmp.name) / "Workspace"
        for d in (self.allowed, self.outside, self.workspace):
            d.mkdir(parents=True, exist_ok=True)
        (self.allowed / "hello.txt").write_bytes(b"hello from remote\n")
        (self.outside / "secret.txt").write_bytes(b"do not read\n")
        (self.workspace / "local.txt").write_bytes(b"from inference pc\n")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _AgentTestHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.p_bcast = mock.patch.object(remote_agent, "broadcast_event")
        self.p_bcast.start()
        self.addCleanup(self.p_bcast.stop)

    def test_powershell_helper_end_to_end(self):
        base = f"http://127.0.0.1:{self.port}"
        created = remote_agent.create_remote_connect_code(
            target_os="windows",
            label="TestWin",
            allowed_roots=[str(self.allowed)],
            autostart=False,
            base_url=base,
        )
        self.assertTrue(created["ok"])
        script, err = remote_agent.render_agent_script(created["code"], "windows")
        self.assertEqual(err, "")
        script_file = Path(self.tmp.name) / "run_agent.ps1"
        script_file.write_text(script, encoding="utf-8")

        proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_file)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        def _cleanup_proc():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        self.addCleanup(_cleanup_proc)

        # Wait up to 15s for the PowerShell helper to register.
        machine = None
        deadline = time.time() + 15.0
        while time.time() < deadline:
            agents = remote_agent.list_agent_machines()
            if agents:
                machine = agents[0]
                break
            if proc.poll() is not None:
                out, err_b = proc.communicate()
                self.fail(f"Helper exited early ({proc.returncode}): {out!r} {err_b!r}")
            time.sleep(0.2)
        self.assertIsNotNone(machine, "Windows PowerShell helper failed to register in time.")
        self.assertEqual(machine["os"], "Windows")
        self.assertEqual(machine["label"], "TestWin")

        chat_id = "e2e-win-agent"
        bridge._set_current_chat(chat_id)
        bridge._client_context_by_chat[chat_id] = {"execution_target": machine["id"]}
        self.addCleanup(bridge._client_context_by_chat.pop, chat_id, None)
        self.addCleanup(bridge._set_current_chat, "")

        with mock.patch.object(remote_tools, "request_approval", return_value={"decision": "approve"}), \
                mock.patch.object(remote_tools, "is_in_workspace", return_value=True), \
                mock.patch.object(remote_tools, "is_data_path", return_value=False):
            # 1. Read-only shell command runs directly.
            sh_res = remote_tools.tool_remote_shell({"command": "whoami"})
            self.assertTrue(sh_res.get("ok"), sh_res)
            self.assertTrue((sh_res.get("stdout") or "").strip())

            # 2. List allowed folder.
            ls_res = remote_tools.tool_remote_list_directory({"path": str(self.allowed)})
            self.assertTrue(ls_res.get("ok"), ls_res)
            self.assertIn("hello.txt", ls_res.get("stdout") or "")

            # 3. Read allowed file and verify SHA-256.
            rd_res = remote_tools.tool_remote_read_file({"path": str(self.allowed / "hello.txt")})
            self.assertTrue(rd_res.get("ok"), rd_res)
            self.assertEqual(rd_res["content"], "hello from remote\n")

            # 4. Reading outside allowed roots is rejected.
            esc_res = remote_tools.tool_remote_read_file({"path": str(self.outside / "secret.txt")})
            self.assertIn("error", esc_res)

            # 5. Write file + staleness protection.
            wr_res = remote_tools.tool_remote_write_file({
                "path": str(self.allowed / "new.txt"),
                "content": "created remotely\n",
            })
            self.assertTrue(wr_res.get("ok"), wr_res)
            self.assertEqual((self.allowed / "new.txt").read_text(encoding="utf-8"), "created remotely\n")

            stale_res = remote_tools.tool_remote_write_file({
                "path": str(self.allowed / "hello.txt"),
                "content": "overwrite",
                "expected_sha256": "0" * 64,
            })
            self.assertTrue(stale_res.get("stale"), stale_res)

            # 6. Copy to and from remote device.
            cp_to = remote_tools.tool_remote_copy_to({
                "source": str(self.workspace / "local.txt"),
                "destination": str(self.allowed / "copied.txt"),
            })
            self.assertTrue(cp_to.get("ok"), cp_to)
            self.assertEqual((self.allowed / "copied.txt").read_bytes(), b"from inference pc\n")

            cp_from = remote_tools.tool_remote_copy_from({
                "source": str(self.allowed / "copied.txt"),
                "destination": str(self.workspace / "roundtrip.txt"),
            })
            self.assertTrue(cp_from.get("ok"), cp_from)
            self.assertEqual((self.workspace / "roundtrip.txt").read_bytes(), b"from inference pc\n")

        # 7. Disconnect signal shuts down the PowerShell helper cleanly.
        disc = remote_agent.disconnect_agent(machine["id"], remove=False)
        self.assertTrue(disc["ok"])
        proc.wait(timeout=10)
        self.assertEqual(remote_agent.list_agent_machines(), [])


if __name__ == "__main__":
    unittest.main()
