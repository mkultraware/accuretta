"""When this computer refuses to open the SSH socket (a VPN kill switch or firewall
blocking Tailscale traffic), ssh prints "connect to host ... Permission denied". The
agent once read that as a bad key on the Mac and had the user strip the key's safety
options. The remote tools now say plainly that the block is on this computer. A real
login failure ("Permission denied (publickey)") is left as ssh printed it."""
import sys
import unittest
from unittest.mock import patch

import agent_reliability
from accuretta.tools import remote_ssh

ROW = {"id": "mac-test", "label": "Test Mac", "ip": "100.101.102.103", "username": "tester"}
LOCAL_BLOCK = "ssh: connect to host 100.101.102.103 port 22: Permission denied\r\n"
BAD_KEY = "tester@100.101.102.103: Permission denied (publickey,password,keyboard-interactive).\r\n"


def _fake_ssh(stderr_text: str, code: int = 255):
    script = f"import sys; sys.stderr.write({stderr_text!r}); sys.exit({code})"
    return lambda row, accept_new=False: [sys.executable, "-c", script]


class LocalConnectBlock(unittest.TestCase):
    def _run(self, stderr_text):
        with patch.object(remote_ssh, "_refresh_remote_machine", side_effect=lambda r: r), \
             patch.object(remote_ssh, "_remote_ssh_argv", side_effect=_fake_ssh(stderr_text)), \
             patch.object(remote_ssh, "_append_cmd_history"), \
             patch.object(remote_ssh, "_public_remote_machine", side_effect=lambda r: {"id": r["id"]}):
            return remote_ssh._run_remote_process(ROW, "true", timeout=20, stream_name="")

    def test_detects_only_the_connect_form(self):
        self.assertTrue(remote_ssh._local_connect_block(LOCAL_BLOCK))
        self.assertTrue(remote_ssh._local_connect_block(
            "debug1: x\nssh: connect to host mac.example.ts.net port 22: Permission denied\n"))
        self.assertFalse(remote_ssh._local_connect_block(BAD_KEY))
        self.assertFalse(remote_ssh._local_connect_block(
            "ssh: connect to host 100.101.102.103 port 22: Connection timed out\r\n"))

    def test_local_block_is_explained(self):
        result = self._run(LOCAL_BLOCK)
        self.assertFalse(result["ok"])
        self.assertTrue(result["blocked_on_this_computer"])
        self.assertEqual(result["error"], remote_ssh.LOCAL_CONNECT_BLOCK_HINT)
        self.assertEqual(result["stderr"], remote_ssh.LOCAL_CONNECT_BLOCK_HINT)
        self.assertIn("Permission denied", result["ssh_stderr"])
        self.assertIn("100.64.0.0/10", result["error"])
        guided = agent_reliability.feedback("remote_shell", result)
        self.assertNotEqual(guided["failure_guidance"]["category"], "permission_denied")

    def test_login_failure_is_untouched(self):
        result = self._run(BAD_KEY)
        self.assertFalse(result["ok"])
        self.assertNotIn("blocked_on_this_computer", result)
        self.assertIn("(publickey", result["stderr"])


if __name__ == "__main__":
    unittest.main()
