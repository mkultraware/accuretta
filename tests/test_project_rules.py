"""AGENTS.md reaches the model: the right folder's file, and all of it.

2026-12-24: only the first workspace folder's file was read, and only its first
800 characters. Real files hold 16,000 characters and more, in the project folder;
not one word of those arrived.
"""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bridge  # noqa: F401
from accuretta.agent import context_share, project_rules, tool_contracts
from accuretta.agent.system_prompt import build_system_prompt


class ProjectRulesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.shop, self.api = self.root / "shop", self.root / "shop" / "api"
        self.api.mkdir(parents=True)
        for p in (mock.patch.object(project_rules, "get_workspace", lambda: {"folders": [str(self.root)]}),
                  mock.patch.object(project_rules, "_workspace_root_for",
                                    lambda p: str(self.root) if str(p).startswith(str(self.root)) else None),
                  mock.patch.object(project_rules, "_project_workspace_metadata", lambda raw: raw),
                  mock.patch.object(context_share, "_llama_props_ctx", lambda: 262144)):
            p.start()
            self.addCleanup(p.stop)

    def rules(self, folder=None):
        return project_rules.project_rules({"project_workspace": {"path": str(folder)}} if folder else {})

    def test_the_projects_whole_file_arrives(self):
        (self.shop / "AGENTS.md").write_text("start\n" + "x" * 18_000 + "\nlast rule: use tabs", encoding="utf-8")
        text, digest = self.rules(self.shop)
        self.assertIn("last rule: use tabs", text)
        self.assertTrue(digest)
        self.assertEqual(self.rules(), ("", ""))             # none for the folder above

    def test_outer_and_inner_files_both_count_outer_first(self):
        (self.root / "AGENTS.md").write_text("outer", encoding="utf-8")
        (self.api / "AGENTS.md").write_text("inner", encoding="utf-8")
        text, _ = self.rules(self.api)
        self.assertLess(text.index("outer"), text.index("inner"))
        self.assertIn("outer", self.rules()[0])              # no project: the workspace folder's

    def test_a_small_context_keeps_its_room_and_says_where_the_rest_is(self):
        (self.shop / "AGENTS.md").write_text("start " + "x" * 18_000, encoding="utf-8")
        with mock.patch.object(context_share, "_llama_props_ctx", lambda: 8192):
            text, small = self.rules(self.shop)
        self.assertLess(len(text), 2_600)
        self.assertIn("read_file", text)
        self.assertEqual(small, self.rules(self.shop)[1])    # another context is not another set of rules

    def test_a_folder_the_agent_enters_brings_its_file_once(self):
        (self.shop / "AGENTS.md").write_text("use tabs", encoding="utf-8")
        (self.shop / "a.py").write_text("x = 1", encoding="utf-8")
        talk = [{"role": "system", "content": "rules"}]
        got = project_rules.rules_for_touched_folder("read_file", {"path": str(self.shop / "a.py")}, talk)
        self.assertIn("use tabs", got)
        talk.append({"role": "tool", "content": "x = 1" + got})
        self.assertEqual(project_rules.rules_for_touched_folder(
            "run_powershell", {"command": "dir", "cwd": str(self.shop)}, talk), "")
        self.assertEqual(project_rules.rules_for_touched_folder("web_fetch", {"path": str(self.shop)}, []), "")
        self.assertEqual(project_rules.rules_for_touched_folder("read_file", {"path": r"C:\Windows\x.ini"}, []), "")

    def test_a_link_to_a_file_the_tools_refuse_is_not_read(self):
        (self.shop / "AGENTS.md").write_text("private", encoding="utf-8")
        with mock.patch.object(project_rules.os.path, "islink", lambda p: True):
            with mock.patch.object(project_rules, "_fw_check_path", lambda p: (p, {"error": "outside"})):
                self.assertNotIn("private", self.rules(self.shop)[0])
            with mock.patch.object(project_rules, "_fw_check_path", lambda p: (p, None)):
                self.assertIn("private", self.rules(self.shop)[0])   # a link inside the project is fine

    def test_the_system_prompt_carries_what_it_is_given(self):
        prompt = build_system_prompt(True, project_text="active project: shop", rules_text="follow these: use tabs")
        self.assertIn("active project: shop", prompt)
        self.assertIn("follow these: use tabs", prompt)


class OutputCapTests(unittest.TestCase):
    def test_command_output_arrives_whole_where_there_is_room(self):
        with mock.patch.object(context_share, "_llama_props_ctx", lambda: 262144):
            self.assertEqual(tool_contracts._tool_result_cap("run_powershell"), 16_000)
            self.assertEqual(tool_contracts._tool_result_cap("web_fetch"), 16_000)
            self.assertEqual(tool_contracts._tool_result_cap("write_file"), 4_000)
        with mock.patch.object(context_share, "_llama_props_ctx", lambda: 8192):
            self.assertEqual(tool_contracts._tool_result_cap("run_powershell"), 4_000)

    def test_the_failure_in_the_middle_of_a_test_run_is_seen(self):
        from accuretta.agent.tool_output import compress_tool_result
        lines = [f"tests/test_units.py::test_{i:03d} PASSED" for i in range(300)]
        lines[150] = "tests/test_units.py::test_150 FAILED: should be 212.0, got 203.0"
        with mock.patch.object(context_share, "_llama_props_ctx", lambda: 262144):
            cap = tool_contracts._tool_result_cap("run_powershell")
        shown = compress_tool_result("run_powershell", {"stdout": "\n".join(lines), "exit_code": 1}, cap)
        self.assertIn("got 203.0", shown)


class WorkingRulesTests(unittest.TestCase):
    def test_both_prompts_ask_to_run_the_change_and_to_change_course(self):
        from accuretta.agent import system_prompt
        for variant in ("compact", "full"):
            s = {**system_prompt.get_settings(), "agent_prompt_variant": variant}
            with mock.patch.object(system_prompt, "get_settings", lambda s=s: s):
                p = build_system_prompt(True)
            self.assertIn("the program itself on real input", p)
            self.assertIn("same approach fails twice", p)
            self.assertNotIn("TRUST it", p)


if __name__ == "__main__":
    unittest.main()
