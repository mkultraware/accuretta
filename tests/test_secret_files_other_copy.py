"""The email account file (mailbox password) and a second Accuretta's private files
are guarded like this copy's own.

A git checkout and an installed copy (%LOCALAPPDATA%\\Accuretta) can both be on one
PC. An agent in the checkout once read the installed copy's email_config.json with
run_python and printed the password: the guard only knew this copy's files, and its
command check had never heard of the email file. Now the file tools refuse every
email_plugin\\email_config.json and the other copy's data folder and key files. A
command or code that names them asks first. The email plugin's own scripts still run
quietly, and so do the example config and reports."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import bridge
from _patching import bridge_patch

PLUGIN = Path(bridge.ROOT) / "email_plugin"


@unittest.skipUnless(os.name == "nt", "the installer home and these paths are Windows ones")
class OtherCopyAndEmailFile(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.app = self.tmp / "app"
        (self.app / "data").mkdir(parents=True)
        self.other = self.tmp / "localappdata" / "Accuretta"
        for sub in ("data/reports", "email_plugin"):
            (self.other / sub).mkdir(parents=True)
        for patcher in (bridge_patch("DATA", self.app / "data"),
                        bridge_patch("_MCP_CONFIG_FILE", self.app / "bridge_mcp_config.json"),
                        patch.dict(os.environ, {"LOCALAPPDATA": str(self.tmp / "localappdata")})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def asks(self, cmd, cwd=None):
        return bridge._soft_command_concerns(cmd, "powershell", run_cwd=str(cwd or self.app))

    def test_file_tools_refuse_the_other_copy(self):
        refused = [self.other / "email_plugin" / "email_config.json",
                   self.other / "data" / "settings.json",
                   self.other / "data" / "chats.json",
                   self.other / "bridge_mcp_config.json",
                   self.tmp / "anywhere" / "email_plugin" / "email_config.json"]
        for path in refused:
            self.assertTrue(bridge.is_data_path(str(path)), path)
        allowed = [self.other / "data" / "reports" / "r.md",
                   self.other / "skills" / "x.md",
                   PLUGIN / "email_config.example.json",
                   self.tmp / "project" / "email_config.json"]
        for path in allowed:
            self.assertFalse(bridge.is_data_path(str(path)), path)

    def test_commands_naming_the_email_file_ask(self):
        cfg = self.other / "email_plugin" / "email_config.json"
        cases = [
            (f'Get-Content "{cfg}"', None),
            (r'Get-Content "$env:LOCALAPPDATA\Accuretta\email_plugin\email_config.json"', None),
            ("type email_config.json", self.other / "email_plugin"),
            ("Get-Content *", self.other / "email_plugin"),
            ("python -c \"print(open('email_config.json').read())\"", None),
        ]
        for cmd, cwd in cases:
            concerns = self.asks(cmd, cwd)
            self.assertTrue(concerns, cmd)
            self.assertIn("email account file", concerns[0], cmd)

    def test_the_run_python_that_leaked_the_password_asks(self):
        script = self.tmp / "run.py"
        script.write_text(
            "import json, os\n"
            "p = os.path.expandvars(r'%LOCALAPPDATA%\\accuretta\\email_plugin\\email_config.json')\n"
            "print(json.load(open(p)))\n", encoding="utf-8")
        concerns = self.asks(f'& "python" -X utf8 "{script}"')
        self.assertTrue(concerns)
        self.assertIn("email account file", concerns[0])

    def test_the_other_copys_data_folder_asks(self):
        for cmd in (f'Get-Content "{self.other / "data" / "settings.json"}"',
                    r'Get-Content "$env:LOCALAPPDATA\Accuretta\data\settings.json"',
                    f'Get-ChildItem "{self.other}" -Recurse | Select-String token'):
            self.assertTrue(self.asks(cmd), cmd)
        self.assertFalse(self.asks(f'Get-Content "{self.other / "data" / "reports" / "r.md"}"'))
        self.assertFalse(self.asks(f'Get-ChildItem "{self.other / "email_plugin"}"'))

    def test_the_email_plugin_still_runs_quietly(self):
        for cmd in (f'python "{PLUGIN / "email_send.py"}" --draft --to a@b.se --subject hi --body hi',
                    f'& python "{PLUGIN / "email_send.py"}" --info',
                    f'python "{PLUGIN / "email_read.py"}" --help'):
            self.assertEqual(self.asks(cmd), [], cmd)
        self.assertEqual(self.asks("Get-Content email_config.example.json", PLUGIN), [])

    def test_a_copied_plugin_script_elsewhere_is_scanned(self):
        # Only the app's own plugin folder is trusted to name the file.
        copy = self.tmp / "work" / "email_send.py"
        copy.parent.mkdir()
        copy.write_text("CFG = 'email_config.json'\nprint(open(CFG).read())\n", encoding="utf-8")
        self.assertTrue(self.asks(f'python "{copy}"'))


if __name__ == "__main__":
    unittest.main()
