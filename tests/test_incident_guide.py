"""The incident response guide: a skill the person loads from the Blue team playbook
(#quick-incident-response). No message loads it."""
import unittest
from pathlib import Path

import bridge
from accuretta.agent.skills import SKILL_BODY_CAP_CHARS


class IncidentGuideTests(unittest.TestCase):
    def test_only_the_person_loads_a_skill(self):
        # Automatic loading is off: a skill only loads when the user picks it.
        server = (bridge.ROOT / "accuretta/server/http_handler.py").read_text(encoding="utf-8")
        routes = server[server.index('if p == "/api/skills/load":'):]
        routes = routes[:routes.index("if p ==", routes.index('if p == "/api/skills/clear":') + 10)]
        self.assertEqual(server.count("tool_load_skill("), 2)
        self.assertEqual(routes.count("tool_load_skill("), 2)

    def test_the_guide_fits_and_reaches_the_model(self):
        entry = bridge._scan_skills()["incident-response"]
        self.assertLess(entry["body_chars"], min(7000, SKILL_BODY_CAP_CHARS))
        section = bridge._active_skill_section({"active_skill": "incident-response"})
        self.assertIn("incident-log.md", section)
        self.assertTrue(Path(entry["path"]).read_text(encoding="utf-8").isascii())


if __name__ == "__main__":
    unittest.main()
